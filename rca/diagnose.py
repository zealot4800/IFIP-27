"""Diagnose one recorded incident and compare the answer with the truth.

  python -m rca diagnose data/full/t2-leafspine/t2-test_seen-0004
      [--evidence]        also print the compiled evidence records
      [--why]             also print how the checker judged every citation and value
      [--stored RESULTS]  show the answer an evaluation kept there instead of asking the model
"""
import argparse
import json
import os
import sys

from .evidence import compile_incident, describe, opening_record
from .evidence.views import ev_line
from .incident import Incident, find_incidents, root_layer
from .pipeline import Pipeline, add_options
from .reasoning.grounding import check


def show(inc, compiled, record, why=False):
    """Print a diagnosis the way an operator would want to read it."""
    diagnosis = record.get("diagnosis")
    if record.get("skipped"):
        print("\nDiagnosis    normal: no evidence is strong enough to open an incident")
    elif diagnosis is None:
        print("\nDiagnosis    none: the model gave no valid answer")
    elif diagnosis["fault"] == "normal":
        print("\nDiagnosis    normal")
    else:
        first = (diagnosis["locations"] or [{"device": "an unknown place", "iface": ""}])[0]
        print(f"\nRoot cause   {diagnosis['fault']} (layer {root_layer(diagnosis['fault'])}) at {_place(first)}")
        others = [_place(l) for l in diagnosis["locations"][1:]]
        if others:
            print(f"             less likely: {', '.join(others)}")
    if diagnosis is not None:
        _show_chain(diagnosis, check(diagnosis, compiled, inc.inv), why)
        for title, lines in (("Fix", diagnosis["fix"]), ("Then check", diagnosis["checks"])):
            for k, line in enumerate(lines):
                print(f"{title if k == 0 else '':12} {line}")
    if record["calls"]:
        total = {k: sum(c.get(k) or 0 for c in record["calls"]) for k in ("prompt_tokens", "completion_tokens", "latency_s")}
        print(f"Model        {len(record['calls'])} call(s), {total['prompt_tokens']} tokens in, "
              f"{total['completion_tokens']} out, {total['latency_s']:.1f} s"
              + (f"; the checker sent {record['corrections']} answer(s) back" if record["corrections"] else ""))


def _place(location):
    return location["device"] + (f":{location['iface']}" if location["iface"] else "")


def _show_chain(diagnosis, verdict, why):
    for k, step in enumerate(verdict["steps"], 1):
        print(f"{'Why' if k == 1 else '':12} {k}. {step['text']} [{', '.join(step['valid_ids']) or 'no evidence'}]"
              + ("" if step["grounded"] else "  <- not supported by what it cites"))
        if why:
            for c in step["citations"]:
                print(f"{'':16} cites {c['text']!r}: " + ("; ".join(filter(None, (
                    f"{', '.join(c['ids'])} ({c['read_as']})" if c["ids"] else "",
                    f"{', '.join(c['invented'])} does not exist" if c["invented"] else ""))) or c["read_as"]))
            for v in step["values"]:
                print(f"{'':16} states {v['value']}: {'ok' if v['ok'] else 'NOT SUPPORTED'} ({v['why']})")
    if verdict["steps"]:
        print(f"{'Grounding':12} {verdict['grounded_steps']} of {verdict['n_steps']} steps are supported by the "
              "evidence they cite")
    for error in verdict["errors"]:
        print(f"{'':12} problem: {error}")


def show_truth(inc, prediction):
    truth = inc.truth
    if truth["type"] == "normal":
        print(f"\nTruth        normal  ->  {'right' if prediction['type'] == 'normal' else 'false alarm'}")
        return
    for f in truth["faults"]:
        peer = inc.inv.peer_of(f["device"], f.get("interface"))[0] or f.get("peer")
        print(f"\nTruth        {f['type']} (layer {f['root_layer']}) at "
              + _place({"device": f["device"], "iface": f.get("interface")}) + (f", towards {peer}" if peer else ""))
        for c in f.get("revert_commands", [])[:2]:
            print(f"             undone with: {c['cmd'][:150]} (on {c['node']})")
    places = {place for f in truth["faults"]
              for place in (f["device"], f.get("peer"), inc.inv.peer_of(f["device"], f.get("interface"))[0])}
    print(f"             fault type {'right' if prediction['type'] in truth['types'] else 'WRONG'}, "
          f"device {'right' if prediction['devices'][:1] and prediction['devices'][0] in places else 'WRONG'}")


def stored_answer(results, inc):
    path = os.path.join(results, "answers", f"{inc.id}.r0.json")
    try:
        with open(path) as f:
            stored = json.load(f)
    except FileNotFoundError:
        raise SystemExit(f"no stored answer: {path}") from None
    return stored["prediction"], stored["record"]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca diagnose", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("incident", help="incident folder")
    ap.add_argument("--evidence", action="store_true", help="print the evidence records")
    ap.add_argument("--why", action="store_true", help="print how the checker judged each step")
    ap.add_argument("--stored", metavar="RESULTS", help="results folder of an evaluation to read the answer from")
    add_options(ap)
    a = ap.parse_args(argv)
    folders = find_incidents([a.incident])
    if len(folders) != 1:
        raise SystemExit(f"{a.incident}: expected one incident folder (with a label.json), found {len(folders)}")
    inc = Incident(folders[0])
    compiled = compile_incident(inc)
    opener = opening_record(compiled["evidence"])
    print(f"Incident     {inc.id} on {inc.topology}\nEvidence     {compiled['stats']['raw_records']} telemetry records "
          f"-> {len(compiled['evidence'])} evidence records" + (f", opened by {describe(opener)}" if opener else ""))
    if a.evidence:
        for e in compiled["evidence"]:
            print("  " + ev_line(e))
    prediction, record = stored_answer(a.stored, inc) if a.stored else Pipeline(a).run(inc)
    show(inc, compiled, record, a.why)
    show_truth(inc, prediction)
    return 0


if __name__ == "__main__":
    sys.exit(main())
