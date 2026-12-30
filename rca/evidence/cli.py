"""Compile recorded incidents into evidence records: what the model will see, without asking it.

  python -m rca compile data/full/t2-leafspine/t2-dev-0000 --print    the records of one incident
  python -m rca compile data/full                                     one summary line per incident
      [--out DIR]    also write DIR/<incident>.evidence.json with the records and the dependency graph

The summary compares the size of the raw telemetry with that of the records, at four
characters to a token.
"""
import argparse
import json
import os
import sys

from ..incident import load_incidents
from .compiler import compile_incident
from .detection import opening_record
from .views import ev_line


def tokens(characters):
    return characters // 4


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca compile", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", metavar="DIR", help="incident or dataset folders")
    ap.add_argument("--print", action="store_true", help="print the evidence records")
    ap.add_argument("--out", metavar="DIR", help="write the records and the graph there as JSON")
    a = ap.parse_args(argv)
    incidents, skipped = load_incidents(a.paths)
    if not incidents:
        raise SystemExit(f"no recorded incidents under {', '.join(a.paths)}")
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    raw_total = kept_total = 0
    for inc in incidents:
        compiled = compile_incident(inc)
        evidence = compiled["evidence"]
        raw = sum(os.path.getsize(os.path.join(inc.path, name)) for name in ("samples.jsonl", "controller.jsonl")
                  if os.path.exists(os.path.join(inc.path, name)))
        kept = len(json.dumps(evidence, separators=(",", ":")))
        raw_total, kept_total = raw_total + raw, kept_total + kept
        opener = opening_record(evidence)
        print(f"{inc.id:26} {'+'.join(inc.truth['types']):24} {len(evidence):3} records  "
              f"~{tokens(raw):7} -> ~{tokens(kept):5} tokens  "
              + (f"opens {opener['t_first'] - inc.truth['t_inject']:+.1f} s after the injection" if opener else "stays quiet"))
        if a.print:
            print("\n".join("  " + ev_line(e) for e in evidence))
        if a.out:
            with open(os.path.join(a.out, f"{inc.id}.evidence.json"), "w") as f:
                json.dump(compiled, f, indent=1)
        inc.unload()
    if len(incidents) > 1:
        print(f"{len(incidents)} incidents: ~{tokens(raw_total)} -> ~{tokens(kept_total)} tokens "
              f"({raw_total / max(1, kept_total):.0f} times smaller)" + (f"; left out: {dict(skipped)}" if skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
