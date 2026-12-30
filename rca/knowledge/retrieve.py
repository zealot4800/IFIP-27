"""Escalating, layer-aware retrieval (Algorithm 1). Its queries are built from the evidence
records, not from free text.

  stage 1  knowledge at the symptoms' own layer whose protocol or signals match the evidence
  stage 2  follow the cross-layer links from the symptoms to their possible causes, and get
           knowledge about those causes. Each link shares one vote among its causes, so a
           specific symptom counts more than one with many causes. When all symptoms are at
           L3, some places are kept for lower-layer causes.
  stage 3  the nearest past cases, never the incident itself
"""
import time
from collections import Counter

from ..evidence.views import role_line
from .kb import chunk_key, chunk_text
from .search import Searcher, fuse
from .symptoms import symptom_layers, symptoms

PER_STAGE = 5     # chunks from stage 1 and from stage 2
PAST_CASES = 3    # chunks from stage 3
LOWER_PLACES = 2  # of stage 2, kept for causes below L3
LOWER_LAYERS = {"L1", "L2", "L2/L3"}
WEAK = 0.3        # evidence below this severity does not shape the query


class EscalatingRetriever:
    def __init__(self, kb, embedder=None, reranker=None):
        self.kb = kb
        self.search = Searcher([chunk_key(c) for c in kb.chunks], [chunk_text(c) for c in kb.chunks],
                               embedder, reranker, kb.folder).search
        self.knowledge = [i for i, c in enumerate(kb.chunks) if c["partition"] != "case"]
        self.cases = [i for i, c in enumerate(kb.chunks) if c["partition"] == "case"]

    def retrieve(self, inc, compiled):
        started, evidence = time.time(), compiled["evidence"]
        seen, layers = symptoms(evidence, inc.inv), symptom_layers(evidence)
        query = _query(evidence, inc.inv, seen)
        first = self._same_layer(query, evidence, layers)
        links, votes = self._follow_links(seen)
        second = self._possible_causes(query, votes, layers, exclude=first)
        third = self._past_cases(inc, evidence)
        hits = [{"id": self.kb.chunks[i]["id"], "stage": stage, "text": chunk_text(self.kb.chunks[i])}
                for stage, found in enumerate((first, second, third), 1) for i in found]
        return {"symptoms": seen, "links": links, "hits": hits, "ms": round((time.time() - started) * 1000, 1)}

    def _same_layer(self, query, evidence, layers):
        strong = [e for e in evidence if e["severity"] >= WEAK]
        protocols, signals = {e["protocol"] for e in strong}, {e["signal"] for e in strong}

        def matches(c):
            return c["layer"] in layers and (c["protocol"] in protocols or signals & set(c["signals"]))
        return self.search(query, [i for i in self.knowledge if matches(self.kb.chunks[i])], PER_STAGE)

    def _follow_links(self, seen):
        """(links to show the model, votes per possible cause)."""
        links, votes = [], Counter()
        for symptom, ids in seen.items():
            link = self.kb.xlinks.get(symptom)
            if link:
                links.append({"symptom": symptom, "causes": link["causes"], "why": link["why"], "evidence": ids[:6]})
                for cause in link["causes"]:
                    votes[cause] += 1.0 / len(link["causes"])
        return links, votes

    def _possible_causes(self, query, votes, layers, exclude):
        causes = {i: [c for c in self.kb.chunks[i]["causes"] if c in votes] for i in self.knowledge if i not in exclude}
        candidates = [i for i in causes if causes[i]]
        by_text = self.search(query + "\ncandidate causes: " + " ".join(c for c, _ in votes.most_common()),
                              candidates, Searcher.POOL)
        by_votes = sorted(candidates, key=lambda i: (-max(votes[c] for c in causes[i]), i))
        ranked = fuse([by_text, by_votes])
        best = ranked[:PER_STAGE]
        if "L2" not in layers:
            lower = [i for i in ranked if self.kb.chunks[i]["layer"] in LOWER_LAYERS][:LOWER_PLACES]
            missing = [i for i in lower if i not in best]
            best = set(best[:PER_STAGE - len(missing)] + missing)
            best = [i for i in ranked if i in best]
        return best

    def _past_cases(self, inc, evidence):
        query = "\n".join(role_line(e, inc.inv) for e in evidence if e["signal"] != "log_other") or "quiet"
        others = [i for i in self.cases if self.kb.chunks[i]["incident_id"] != inc.id]
        return self.search(query, others, PAST_CASES)


def _query(evidence, inv, seen, max_records=20):
    strong = [e for e in evidence if e["signal"] != "log_other" and e["severity"] >= WEAK]
    strong.sort(key=lambda e: (-e["severity"], e["id"]))
    lines = [role_line(e, inv) for e in strong[:max_records]]
    if seen:
        lines.append("symptoms: " + " ".join(sorted(seen)))
    return "\n".join(lines) or "no evidence; all quiet"
