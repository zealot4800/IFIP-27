"""The knowledge base: protocol knowledge, runbooks, past cases and cross-layer links.

  spec      protocol specifications, one chunk per section     kb/sources/spec.md
  impl      FRR, OVS, OpenFlow, iproute2 and tc behaviour      kb/sources/impl.md
  runbook   one entry per fault type or symptom                kb/sources/runbooks.md
  case      recorded incidents with their verified fix         taken from the dataset
  xlinks    symptom -> possible causes, the edges that         kb/sources/xlinks.json
            stage 2 of retrieval follows

  python -m rca kb build --cases-from data/full    write the index, kb/index/chunks.jsonl
  python -m rca kb show                            list its entries

Past cases come from one split of the dataset only (dev), so test incidents never leak
into retrieval. Build again after editing the sources or recording more dev incidents.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from ..evidence import compile_incident
from ..evidence.views import role_line, select_evidence
from ..incident import CATALOGUE, Incident, load_incidents
from ..paths import KB_INDEX, KB_SOURCES

SOURCES = {"spec.md": "spec", "impl.md": "impl", "runbooks.md": "runbook"}
LISTS = ("states", "signals", "causes")
LABEL = re.compile(r"^(?:[A-Z][a-z]+(?: [a-z]+)?:|- )")
CASE_RECORDS = 8  # evidence lines kept per past case
CASE_DETAILS = ("expected", "received", "local_mtu", "neighbor_mtu", "new_mac_owner", "ip_owner", "mac_owner",
                "prefix", "nexthop_device", "victim")


# ---------------------------------------------------------------- sources
def parse_entries(path, partition):
    """The entries of a source file. Each is a line '@@ id: <id>', 'key: value' lines, a
    blank line and the text."""
    with open(path) as f:
        entries = re.split(r"^@@ id:", f.read(), flags=re.M)[1:]
    chunks = []
    for entry in entries:
        head, _, text = entry.partition("\n\n")
        entry_id, *fields = head.splitlines()
        c = {"id": entry_id.strip(), "partition": partition, "layer": "-", "protocol": "-",
             **{k: [] for k in LISTS}}
        for field in fields:
            key, _, value = field.partition(":")
            c[key] = [x.strip() for x in value.split(",") if x.strip()] if key in LISTS else value.strip()
        chunks.append({**c, "text": text.strip()})
    return chunks


def load_sources():
    chunks = [c for name, partition in SOURCES.items()
              for c in parse_entries(os.path.join(KB_SOURCES, name), partition)]
    repeated = [i for i, n in Counter(c["id"] for c in chunks).items() if n > 1]
    if repeated:
        raise SystemExit(f"kb/sources: these IDs are used more than once: {', '.join(repeated)}")
    return chunks


def load_xlinks():
    with open(os.path.join(KB_SOURCES, "xlinks.json")) as f:
        return {l["symptom"]: l for l in json.load(f)["links"]}


# ---------------------------------------------------------------- past cases
def _case_line(e):
    """One evidence record of a past case, without its ID: only the current incident's IDs
    may be cited."""
    def plain(v):
        return v is not None and not isinstance(v, (dict, list))
    line = f"- {e['layer']} {e['signal']} on {e['device']}" + (f":{e['iface']}" if e.get("iface") else "")
    if e.get("peer"):
        line += f" (peer {e['peer']})"
    if plain(e.get("value")):
        line += f" = {e['value']}"
    if plain(e.get("baseline")):
        line += f", was {e['baseline']}"
    detail = e.get("detail") or {}
    line += "".join(f", {k} {detail[k]}" for k in CASE_DETAILS if k in detail and not isinstance(detail[k], dict))
    return line[:160]


def case_chunk(inc, compiled):
    """A recorded incident as a past case: its strongest evidence, the truth and the fix that worked."""
    truth = inc.truth
    fault = truth["faults"][0]
    evidence = select_evidence([e for e in compiled["evidence"] if e["signal"] != "log_other"], CASE_RECORDS)
    place = fault["device"] + (f":{fault['interface']}" if fault.get("interface") else "")
    lines = [f"Past case on {inc.topology}: diagnosed {'+'.join(truth['types'])} (root layer {truth['root_layer']}) "
             f"at {place}" + (f", peer {fault['peer']}" if fault.get("peer") else "")
             + ". Its evidence (not citable here):"]
    lines += [_case_line(e) for e in evidence] or ["- no evidence"]
    if len(compiled["evidence"]) > len(evidence):
        lines.append(f"- ... {len(compiled['evidence']) - len(evidence)} more records")
    commands = [c["cmd"][:160] for f in truth["faults"] for c in f.get("revert_commands") or []][:2]
    lines.append("; ".join([f"Verified fix: {fault.get('fix', '?')}"] + ([" ; ".join(commands)] if commands else [])))
    return {"id": f"case.{inc.id}", "partition": "case", "incident_id": inc.id, "topology": inc.topology,
            "split": inc.split, "layer": CATALOGUE[truth["type"]][0], "protocol": "case", "states": [],
            "signals": sorted({e["signal"] for e in evidence}), "causes": truth["types"], "text": "\n".join(lines),
            "key": "\n".join(role_line(e, inc.inv) for e in evidence) or "no evidence quiet normal"}


# ---------------------------------------------------------------- index
def _unwrap(text):
    """Join hard-wrapped lines into paragraphs; keep blank lines, lists and 'Label:' lines."""
    out = []
    for line in text.splitlines():
        if line.strip() and out and out[-1] and not LABEL.match(line):
            out[-1] += " " + line.strip()
        else:
            out.append(line.strip())
    return "\n".join(out).strip()


def chunk_text(c):
    """What the model and the reranker read."""
    return c["text"] if c["partition"] == "case" else f"{c['title']}\n{_unwrap(c['text'])}"


def chunk_key(c):
    """What a query is matched against: the text and its tags."""
    if c["partition"] == "case":
        return c["key"]
    tags = " ".join([c["layer"], c["protocol"], *c["states"], *c["signals"], *c["causes"]])
    return f"{c['title']}\n{tags}\n{c['text']}"


class KB:
    """The index in memory. Before the first build it holds the sources only, without past cases."""

    def __init__(self, folder=KB_INDEX):
        self.folder = folder
        self.xlinks = load_xlinks()
        try:
            with open(os.path.join(folder, "chunks.jsonl")) as f:
                self.chunks = [json.loads(line) for line in f]
        except FileNotFoundError:
            self.chunks = load_sources()
        content = json.dumps([self.chunks, self.xlinks], sort_keys=True)
        self.digest = hashlib.sha1(content.encode()).hexdigest()[:12]

    def partitions(self):
        return dict(Counter(c["partition"] for c in self.chunks))


def _case_from(path):
    inc = Incident(path)
    return case_chunk(inc, compile_incident(inc))


def build(folder, case_folders, case_split):
    chunks = load_sources()
    if case_folders:
        incidents, _ = load_incidents(case_folders, [case_split])
        if not incidents:
            raise SystemExit(f"no {case_split} incidents under {', '.join(case_folders)}")
        with ProcessPoolExecutor() as pool:
            chunks += pool.map(_case_from, [inc.path for inc in incidents], chunksize=8)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "chunks.jsonl"), "w") as f:
        f.writelines(json.dumps(c) + "\n" for c in chunks)
    return KB(folder)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca kb", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write the index")
    b.add_argument("--cases-from", nargs="+", metavar="DIR", help="dataset folders to take past cases from")
    b.add_argument("--case-split", default="dev", help="split that becomes past cases (default dev)")
    b.add_argument("--kb-index", default=KB_INDEX, help="index folder (default kb/index)")
    s = sub.add_parser("show", help="list the entries")
    s.add_argument("--kb-index", default=KB_INDEX, help="index folder (default kb/index)")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        kb = build(a.kb_index, a.cases_from, a.case_split)
        print(f"wrote {len(kb.chunks)} entries to {a.kb_index}: {kb.partitions()}")
    else:
        kb = KB(a.kb_index)
        for c in kb.chunks:
            print(f"{c['id']:45} {c['partition']:8} {c['layer']:5} {c['protocol']:9} causes={','.join(c['causes'])}")
        print(kb.partitions())
    return 0


if __name__ == "__main__":
    sys.exit(main())
