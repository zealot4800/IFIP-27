"""Compile incidents to evidence records and a dependency graph (JSON).

  python -m rca compile INCIDENT_OR_DATASET_DIR [...] [--out OUT_DIR] \\
      [--ref-seconds 20] [--print] [--testbed PATH/testbed]

Writes <OUT_DIR>/<incident_id>.evidence.json (default OUT_DIR: ./evidence) and
prints, per incident, the record count and a rough size comparison of raw
telemetry against compiled evidence (characters / 4 as a token estimate; use
the LLM's own tokenizer for the paper's RQ5 numbers).
"""
import argparse
import json
import os
import sys

from .. import __version__
from ..incident import Incident, find_incidents
from ..paths import default_testbed
from .compiler import compile_incident, detection


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca compile", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--testbed", nargs="+", default=None)
    ap.add_argument("--out", default="evidence")
    ap.add_argument("--ref-seconds", type=float, default=20.0)
    ap.add_argument("--print", action="store_true", help="print the evidence records")
    a = ap.parse_args(argv)
    testbed = a.testbed or default_testbed()
    dirs = find_incidents(a.paths)
    if not dirs:
        print("no incident folders (with label.json) found", file=sys.stderr)
        return 1
    os.makedirs(a.out, exist_ok=True)
    tot_raw = tot_ev = 0
    for d in dirs:
        inc = Incident(d, testbed, ref_seconds=a.ref_seconds)
        c = compile_incident(inc)
        c["version"], c["ref_end"] = __version__, inc.ref_end
        with open(os.path.join(a.out, f"{inc.id}.evidence.json"), "w") as f:
            json.dump(c, f, indent=1)
        raw = sum(os.path.getsize(os.path.join(d, n)) for n in ("samples.jsonl", "controller.jsonl")
                  if os.path.exists(os.path.join(d, n)))
        ev = len(json.dumps(c["evidence"], separators=(",", ":")))
        tot_raw, tot_ev = tot_raw + raw, tot_ev + ev
        det, t = detection(c["evidence"])
        delay = f"{t - inc.truth['t_inject']:+.1f}s" if det else "-"
        print(f"{inc.id}  {'+'.join(inc.truth['types']):22} {len(c['evidence']):3} records  "
              f"raw ~{raw // 4:>7} tok  evidence ~{ev // 4:>5} tok  detected {det!s:5} {delay}")
        if a.print:
            for e in c["evidence"]:
                print("   ", json.dumps(e, separators=(",", ":")))
    if len(dirs) > 1:
        print(f"total: {len(dirs)} incidents, raw ~{tot_raw // 4} tok, evidence ~{tot_ev // 4} tok "
              f"({tot_raw / max(1, tot_ev):.0f}x smaller)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
