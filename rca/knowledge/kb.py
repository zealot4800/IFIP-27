"""Layer-aware knowledge base: sources, cross-layer links, case memory, index.

Partitions (from the research plan):
  spec      protocol specifications, one chunk per section    kb/sources/spec.md
  impl      FRR / OVS / OpenFlow / iproute2 / tc behaviour    kb/sources/impl.md
  runbook   our runbooks, one entry per chunk                 kb/sources/runbooks.md
  xlinks    L3 symptom -> possible causes (graph edges)       kb/sources/xlinks.json
  case      development-split incidents: evidence, truth, fix (built from data)

Build an index (chunks + embeddings) once, then the retrievers load it:

  python -m rca kb build --cases-from data/t1-dev --case-split dev \
      --embedder ollama:bge-m3 --out kb/index

Case memory uses only incidents whose label split equals --case-split (dev by
default), so test incidents never leak into retrieval.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter

from ..evidence import compiled_for
from ..evidence.views import role_line, select_evidence
from ..incident import CATALOGUE, Incident, find_incidents
from ..paths import KB_INDEX as DEFAULT_INDEX
from ..paths import KB_SOURCES as SOURCES
from ..paths import default_testbed
from .embed import BM25, EmbeddingCache, make_embedder

LISTS = ("states", "signals", "causes")


# ---------------------------------------------------------------- sources
def parse_md(path, partition):
    chunks, cur, body = [], None, []

    def flush():
        if cur is not None:
            cur["text"] = "\n".join(body).strip()
            chunks.append(cur)

    in_head = False
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("@@ id:"):
                flush()
                cur, body, in_head = {"id": line.split(":", 1)[1].strip(), "partition": partition}, [], True
                continue
            if cur is None:
                continue
            if in_head:
                m = re.match(r"^([a-z_]+):\s*(.*)$", line)
                if m:
                    k, v = m.group(1), m.group(2).strip()
                    cur[k] = [x.strip() for x in v.split(",") if x.strip()] if k in LISTS else v
                    continue
                in_head = False
            body.append(line)
    flush()
    for c in chunks:
        for k in LISTS:
            c.setdefault(k, [])
        c.setdefault("layer", "-")
        c.setdefault("protocol", "-")
        c.setdefault("kind", partition)
    return chunks


def load_sources(src=SOURCES):
    chunks = []
    for name, part in (("spec.md", "spec"), ("impl.md", "impl"), ("runbooks.md", "runbook")):
        p = os.path.join(src, name)
        if os.path.exists(p):
            chunks += parse_md(p, part)
    ids = Counter(c["id"] for c in chunks)
    dup = [i for i, n in ids.items() if n > 1]
    if dup:
        raise ValueError(f"duplicate KB ids: {dup}")
    return chunks


def load_xlinks(src=SOURCES):
    with open(os.path.join(src, "xlinks.json")) as f:
        return {l["symptom"]: l for l in json.load(f)["links"]}


LABEL = re.compile(r"^(?:[A-Z][a-z]+(?: [a-z]+)?:|- )")


def unwrap(text):
    """Join hard-wrapped lines into paragraphs; keep blank lines and 'Label:' lines."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            out.append("")
        elif out and out[-1] and not LABEL.match(line):
            out[-1] += " " + line.strip()
        else:
            out.append(line.strip())
    return "\n".join(out).strip()


def chunk_text(c):
    """What the LLM sees for a KB chunk."""
    if c["partition"] == "case":
        return c["text"]
    return f"{c['title']}\n{unwrap(c['text'])}"


def chunk_key(c):
    """What retrieval matches on (text plus tags)."""
    if c["partition"] == "case":
        return c["key"]
    tags = " ".join([c.get("layer", ""), c.get("protocol", "")] + c["states"] + c["signals"] + c["causes"])
    return f"{c.get('title', '')}\n{tags}\n{c['text']}"


# ---------------------------------------------------------------- case memory
def _case_line(e):
    """Short evidence line for a past case: no ID (only the current incident's
    IDs may be cited), no detail."""
    v, b = e.get("value"), e.get("baseline")
    loc = e["device"] + (f":{e['iface']}" if e.get("iface") else "")
    s = f"- {e['layer']} {e['signal']} on {loc}"
    if e.get("peer"):
        s += f" (peer {e['peer']})"
    if v is not None and not isinstance(v, (dict, list)):
        s += f" = {v}"
    if b is not None and not isinstance(b, (dict, list)):
        s += f", was {b}"
    d = e.get("detail") or {}
    for k in ("expected", "received", "local_mtu", "neighbor_mtu", "new_mac_owner", "ip_owner",
              "mac_owner", "prefix", "nexthop_device", "victim"):
        if k in d and not isinstance(d[k], (dict,)):
            s += f", {k} {d[k]}"
    return s[:160]


def case_chunk(inc, compiled, max_lines=8):
    t = inc.truth
    ev = [e for e in compiled["evidence"] if e["signal"] != "log_other"]
    ev = select_evidence(ev, max_lines)
    f = t["faults"][0]
    loc = f"{f['device']}" + (f":{f['interface']}" if f.get("interface") else "")
    fixes = [c["cmd"] for x in t["faults"] for c in (x.get("revert_commands") or [])][:2]
    text = [f"Past case on {inc.topology}: diagnosed {'+'.join(t['types'])} "
            f"(root layer {t['root_layer']}) at {loc}"
            + (f", peer {f['peer']}" if f.get("peer") else "") + ". Its evidence (not citable here):"]
    text += [_case_line(e) for e in ev] or ["- no evidence"]
    if len(compiled["evidence"]) > len(ev):
        text.append(f"- ... {len(compiled['evidence']) - len(ev)} more records")
    text.append(f"Verified fix: {f.get('fix', '?')}" + (f"; {' ; '.join(c[:160] for c in fixes)}" if fixes else ""))
    key = "\n".join(role_line(e, inc.inv) for e in ev) or "no evidence quiet normal"
    return {"id": f"case.{inc.id}", "partition": "case", "incident_id": inc.id,
            "topology": inc.topology, "split": inc.split, "fault": t["type"],
            "layer": CATALOGUE.get(t["type"], ("-",))[0], "protocol": "case",
            "states": [], "signals": sorted({e["signal"] for e in ev}), "causes": t["types"],
            "title": f"case {inc.id}", "text": "\n".join(text), "key": key}


# ---------------------------------------------------------------- index
class KB:
    """Loaded index: chunks, BM25 over keys, optional dense matrix."""

    def __init__(self, folder=DEFAULT_INDEX, embedder=None, sources=SOURCES):
        p = os.path.join(folder, "chunks.jsonl")
        if os.path.exists(p):
            with open(p) as f:
                self.chunks = [json.loads(l) for l in f if l.strip()]
        else:  # no index built yet: sources only, no cases
            self.chunks = load_sources(sources)
        self.folder = folder
        self.xlinks = load_xlinks(sources)
        self.keys = [chunk_key(c) for c in self.chunks]
        self.bm25 = BM25(self.keys)
        self.embedder = embedder
        self.dense = None
        if embedder is not None:
            cache = EmbeddingCache(folder if os.path.isdir(folder) else None, embedder)
            self.dense = cache.get(self.keys)
        self.by_id = {c["id"]: i for i, c in enumerate(self.chunks)}

    def stats(self):
        return dict(Counter(c["partition"] for c in self.chunks))


def build(args):
    chunks = load_sources(args.sources)
    n_case = 0
    if args.cases_from:
        testbed = args.testbed or default_testbed()
        for d in find_incidents(args.cases_from):
            try:
                inc = Incident(d, testbed, ref_seconds=args.ref_seconds)
            except (OSError, ValueError, KeyError) as e:
                print(f"  skip {d}: {e}", file=sys.stderr)
                continue
            if args.case_split != "all" and inc.split != args.case_split:
                continue
            if inc.truth["inject_errors"] or not inc.samples:
                continue
            chunks.append(case_chunk(inc, compiled_for(inc, args.cache)))
            n_case += 1
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "chunks.jsonl"), "w") as f:
        for c in chunks:
            f.write(json.dumps(c) + "\n")
    meta = {"sources": os.path.abspath(args.sources), "cases_from": args.cases_from,
            "case_split": args.case_split, "partitions": dict(Counter(c["partition"] for c in chunks))}
    emb = make_embedder(args.embedder, args.ollama_url, args.device)
    if emb is not None:
        EmbeddingCache(args.out, emb).get([chunk_key(c) for c in chunks])
        meta["embedder"] = emb.name
    with open(os.path.join(args.out, "meta.json"), "w") as f:
        json.dump(meta, f, indent=1)
    toks = sum(len(chunk_text(c)) for c in chunks) // 4
    print(f"wrote {len(chunks)} chunks to {args.out} ({meta['partitions']}, {n_case} cases, "
          f"~{toks} tokens of text){'; embeddings ' + emb.name if emb else ''}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca kb", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the index (chunks, case memory, embeddings)")
    b.add_argument("--sources", default=SOURCES)
    b.add_argument("--out", default=DEFAULT_INDEX)
    b.add_argument("--cases-from", nargs="*", default=None, help="dataset folder(s) for case memory")
    b.add_argument("--case-split", default="dev", help="label split used for case memory (default dev)")
    b.add_argument("--testbed", nargs="+", default=None)
    b.add_argument("--cache", default=None, help="compiled evidence cache folder")
    b.add_argument("--ref-seconds", type=float, default=20.0)
    b.add_argument("--embedder", default="ollama:bge-m3")
    b.add_argument("--ollama-url", default=os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    b.add_argument("--device", default=None)
    s = sub.add_parser("show", help="list chunks in an index or the sources")
    s.add_argument("--index", default=DEFAULT_INDEX)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        return build(a)
    kb = KB(a.index)
    for c in kb.chunks:
        print(f"{c['id']:45} {c['partition']:8} {c.get('layer', '-'):5} {c.get('protocol', '-'):9} "
              f"causes={','.join(c['causes'])}")
    print(kb.stats())
    return 0


if __name__ == "__main__":
    sys.exit(main())
