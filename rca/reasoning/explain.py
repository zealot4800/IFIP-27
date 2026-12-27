"""Explain the grounding checker's verdict on one LLM result, step by step.

    python -m rca explain RESULT_JSON --data DATA_DIR [DATA_DIR ...] \
        [--testbed PATH/testbed] [--ref-seconds 20] [--all-rounds]

RESULT_JSON is one cached result, <llm-cache>/<method>/<incident>.r<run>.json
(by default under the evaluation's --out folder, in llm/). The incident is found
by its ID under the --data folders and compiled again, so the evidence IDs are
the same ones the model saw (same --ref-seconds as the run).

For every causal-chain step it prints each cited ID, whether the checker
accepted it and why, each number, IP or protocol state in the step with the
record value it matched (or that it matched nothing), and any device that is
not near the cited records. It also prints the verdict stored in the result
next to the verdict of the current checker, so a change in the checker shows.
"""
import argparse
import json
import os
import sys

from ..evidence import compile_incident
from ..incident import Incident, find_incidents
from ..paths import default_testbed
from .grounding import check
from .llm import parse_json
from .reasoner import _normalise


def find_incident(iid, roots):
    for d in find_incidents(roots):
        if os.path.basename(os.path.normpath(d)) == iid:
            return d
        try:
            with open(os.path.join(d, "label.json")) as f:
                found = json.load(f).get("incident_id") == iid
            if found:
                return d
        except (OSError, ValueError):
            pass
    return None


def answers(rec, all_rounds):
    """The model's answers in order (each grounding retry is a new round)."""
    msgs = rec.get("messages") or []
    outs = [m["content"] for m in msgs if m.get("role") == "assistant"]
    if not outs and rec.get("final_output"):
        outs = [rec["final_output"]]
    return outs if all_rounds else outs[-1:]


def show(diag, compiled, inv, use_graph):
    res = check(diag, compiled, inv, use_graph=use_graph)
    print(f"  fault {diag.get('fault_raw') or diag.get('fault')!r}, layer {diag.get('layer')!r}, "
          f"locations {[(l['device'], l['iface']) for l in diag.get('locations', [])]}")
    for st in res["steps"]:
        tr = st["trace"]
        mark = "GROUNDED" if st["grounded"] else "not grounded"
        print(f"\n  step {st['step']}: {mark}" + (f"  [{', '.join(st['flags'])}]" if st["flags"] else ""))
        print(f"    \"{tr['text']}\"")
        if not tr["ids"]:
            print("    cited: nothing")
        for t in tr["ids"]:
            ok = "accepted" if t["accepted"] else "REJECTED"
            ids = f" -> {', '.join(t['ids'])}" if t["ids"] else ""
            print(f"    cited {t['cited']!r}{ids}: {ok} ({t['why']})")
        for v in tr["values"]:
            print(f"    value {v['value']}: {'ok' if v['ok'] else 'NOT SUPPORTED'} ({v['why']})")
        if tr["far_devices"]:
            print(f"    devices not near the cited records: {', '.join(tr['far_devices'])}")
    print(f"\n  verdict: {res['grounded_steps']} of {res['n_steps']} steps grounded, "
          f"hallucinated={res['hallucinated']}, checker ok={res['ok']}")
    for e in res["errors"]:
        print(f"    error: {e}")
    for w in res["warnings"]:
        print(f"    warning: {w}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca explain", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("result")
    ap.add_argument("--data", nargs="+", required=True, help="dataset folder(s) holding the incident")
    ap.add_argument("--testbed", nargs="+", default=None)
    ap.add_argument("--ref-seconds", type=float, default=20.0)
    ap.add_argument("--all-rounds", action="store_true",
                    help="also explain the answers the checker sent back for correction")
    ap.add_argument("--no-graph", action="store_true", help="as for ablations run without the graph")
    a = ap.parse_args(argv)

    with open(a.result) as f:
        obj = json.load(f)
    rec = obj.get("record", obj)
    iid = rec.get("incident")
    d = find_incident(iid, a.data)
    if not d:
        sys.exit(f"incident {iid} not found under {a.data}")
    inc = Incident(d, a.testbed or default_testbed(), ref_seconds=a.ref_seconds)
    compiled = compile_incident(inc)
    ids = [e["id"] for e in compiled["evidence"]]
    print(f"{iid}  method {rec.get('method')}  true type {inc.truth['type']} at "
          f"{inc.truth['device']}:{inc.truth['interface'] or '-'}")
    print(f"evidence: {len(ids)} records, {ids[0] if ids else '-'} to {ids[-1] if ids else '-'}")
    stored = rec.get("grounding")
    if stored:
        print(f"stored verdict: {stored.get('grounded_steps')} of {stored.get('n_steps')} steps grounded, "
              f"hallucinated={stored.get('hallucinated')}, ok={stored.get('ok')}")
    outs = answers(rec, a.all_rounds)
    if not outs:
        sys.exit("the result holds no model answer (skipped or failed incident)")
    for k, content in enumerate(outs, 1):
        diag_raw, err = parse_json(content)
        print(f"\n== answer {k} of {len(outs)}" + (" (final)" if k == len(outs) else ""))
        if diag_raw is None:
            print(f"  not valid JSON: {err}")
            continue
        show(_normalise(diag_raw), compiled, inc.inv, use_graph=not a.no_graph)
    return 0


if __name__ == "__main__":
    sys.exit(main())
