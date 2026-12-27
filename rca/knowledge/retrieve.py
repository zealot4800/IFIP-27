"""Escalating, layer-aware retrieval (Algorithm 1) and the flat-RAG retriever.

Escalating retrieval for one incident:
  query    built from the evidence records (layer, protocol, signal, state,
           device role), not free text
  stage 1  knowledge entries at the symptoms' layer whose protocol or signals
           match the evidence (spec, impl, runbook partitions)
  stage 2  follow the cross-layer links from the observed symptoms to their
           candidate causes and retrieve those causes' entries, ranked by text
           match fused with cause weight (each link votes 1/fan-out for its
           causes, so specific symptoms count more), keeping slots for
           lower-layer (L2) causes when the symptoms are L3
  stage 3  the nearest past cases from case memory (never the incident itself)

Each stage ranks candidates with BM25 and dense similarity fused by reciprocal
rank, then reranks the top candidates with a cross-encoder when one is set.

Flat retrieval: one query over every chunk (all partitions, no tags, no links),
same total number of chunks.
"""
import time
from collections import Counter

import numpy as np

from ..evidence.views import role_line
from .embed import rrf
from .kb import chunk_text
from .symptoms import symptom_layers, symptoms

LAYER_ORDER = {"L1": 0, "L2": 1, "L2/L3": 1.5, "L3": 2, "-": 9}


def evidence_query(compiled, inv, syms, max_lines=20):
    ev = [e for e in compiled["evidence"] if e["signal"] != "log_other" and e["severity"] >= 0.3]
    ev = sorted(ev, key=lambda e: (-e["severity"], e["id"]))[:max_lines]
    lines = [role_line(e, inv) for e in ev]
    if syms:
        lines.append("symptoms: " + " ".join(sorted(syms)))
    return "\n".join(lines) or "no evidence; all quiet"


class Searcher:
    def __init__(self, kb, reranker=None, pool=20):
        self.kb, self.reranker, self.pool = kb, reranker, pool
        self.timing = Counter()

    def search(self, query, cand, k):
        if not cand or k <= 0:
            return []
        t = time.time()
        bm = self.kb.bm25.scores(query, cand)
        rankings = [sorted(cand, key=lambda i: (-bm[i], i))]
        if self.kb.dense is not None:
            q = self.kb.embedder.embed([query])[0]
            d = self.kb.dense[cand] @ q
            rankings.append([cand[j] for j in np.argsort(-d, kind="stable")])
        fused = rrf(rankings)[: max(self.pool, k)]
        self.timing["hybrid_ms"] += (time.time() - t) * 1000
        if self.reranker is not None and len(fused) > 1:
            t = time.time()
            s = self.reranker.score(query, [chunk_text(self.kb.chunks[i]) for i in fused])
            fused = [i for _, i in sorted(zip(s, fused), key=lambda x: (-x[0], x[1]))]
            self.timing["rerank_ms"] += (time.time() - t) * 1000
        return fused[:k]


def _hit(kb, i, stage):
    c = kb.chunks[i]
    return {"id": c["id"], "partition": c["partition"], "layer": c.get("layer"),
            "stage": stage, "text": chunk_text(c)}


class EscalatingRetriever:
    def __init__(self, kb, reranker=None, k_stage=5, k_cases=3, use_links=True, use_cases=True,
                 single_stage=False, l2_slots=2):
        self.kb = kb
        self.s = Searcher(kb, reranker)
        self.k_stage, self.k_cases = k_stage, k_cases
        self.use_links, self.use_cases, self.single = use_links, use_cases, single_stage
        self.l2_slots = l2_slots

    def retrieve(self, inc, compiled):
        kb, ev = self.kb, compiled["evidence"]
        self.s.timing = Counter()
        syms = symptoms(ev, inc.inv)
        layers = symptom_layers(ev)
        protos = {e["protocol"] for e in ev if e["severity"] >= 0.3}
        sigs = {e["signal"] for e in ev if e["severity"] >= 0.3}
        q = evidence_query(compiled, inc.inv, syms)
        docs = [i for i, c in enumerate(kb.chunks) if c["partition"] != "case"]
        out = {"query": q, "symptoms": syms, "symptom_layers": layers, "links": [], "hits": []}
        t0 = time.time()

        # stage 1: the symptoms' layer, matching protocol or signals
        c1 = [i for i in docs if kb.chunks[i].get("layer") in layers
              and (kb.chunks[i].get("protocol") in protos or set(kb.chunks[i]["signals"]) & sigs)]
        k1 = self.k_stage * (2 if self.single else 1)
        s1 = self.s.search(q, c1, k1)
        out["hits"] += [_hit(kb, i, 1) for i in s1]

        # stage 2: cross-layer links from symptoms to candidate causes
        if self.use_links and not self.single:
            # Each cross-layer edge votes for its causes with weight 1/fan-out, so a
            # specific symptom (one possible cause) outweighs broad ones (route churn,
            # widespread loss) that link to many causes.
            causes = Counter()
            for s, ids in syms.items():
                l = kb.xlinks.get(s)
                if not l:
                    continue
                out["links"].append({"symptom": s, "causes": l["causes"], "why": l["why"],
                                     "evidence": ids[:6]})
                for c in l["causes"]:
                    causes[c] += 1.0 / len(l["causes"])
            out["cause_weights"] = {c: round(w, 3) for c, w in causes.most_common()}
            cs = set(causes)
            c2 = [i for i in docs if i not in s1 and set(kb.chunks[i]["causes"]) & cs]
            q2 = q + "\ncandidate causes: " + " ".join(c for c, _ in causes.most_common())
            spec = sorted(c2, key=lambda i: (-max(causes[c] for c in kb.chunks[i]["causes"] if c in cs), i))
            text = self.s.search(q2, c2, min(len(c2), self.s.pool))
            ranked = rrf([text, spec])
            pick = ranked[: self.k_stage]
            if self.l2_slots and "L2" not in layers:
                lower = [i for i in ranked if LAYER_ORDER.get(kb.chunks[i].get("layer"), 9) < 2]
                need = [i for i in lower[: self.l2_slots] if i not in pick]
                if need:
                    keep = [i for i in pick if i not in need][: self.k_stage - len(need)]
                    pick = [i for i in ranked if i in keep or i in need]
            out["hits"] += [_hit(kb, i, 2) for i in pick]

        # stage 3: nearest past cases (leave-one-out: never the incident itself)
        if self.use_cases and self.k_cases:
            cc = [i for i, c in enumerate(kb.chunks) if c["partition"] == "case"
                  and c.get("incident_id") != inc.id]
            key = "\n".join(role_line(e, inc.inv) for e in ev if e["signal"] != "log_other") or "quiet"
            s3 = self.s.search(key, cc, self.k_cases)
            out["hits"] += [_hit(kb, i, 3) for i in s3]
        out["timing_ms"] = {"total": round((time.time() - t0) * 1000, 1),
                            **{k: round(v, 1) for k, v in self.s.timing.items()}}
        return out


class FlatRetriever:
    def __init__(self, kb, reranker=None, k=13):
        self.kb, self.k = kb, k
        self.s = Searcher(kb, reranker)

    def retrieve(self, inc, compiled):
        self.s.timing = Counter()
        t0 = time.time()
        q = evidence_query(compiled, inc.inv, None)
        cand = [i for i, c in enumerate(self.kb.chunks)
                if not (c["partition"] == "case" and c.get("incident_id") == inc.id)]
        hits = [_hit(self.kb, i, 0) for i in self.s.search(q, cand, self.k)]
        return {"query": q, "symptoms": {}, "links": [], "hits": hits,
                "timing_ms": {"total": round((time.time() - t0) * 1000, 1),
                              **{k: round(v, 1) for k, v in self.s.timing.items()}}}
