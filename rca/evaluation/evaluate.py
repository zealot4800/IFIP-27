"""Score XLRCA on labelled incidents.

  python -m rca evaluate --data DATA_DIR [DATA_DIR ...] [--testbed PATH/src] \\
      [--split dev] [--llm ollama] [--model qwen3:8b] [--runs 3] [--out results/dev]

Prints detection, diagnosis, location, grounding and cost figures. With --out it also
writes results.json, predictions.csv and every model answer (llm/).
"""
import argparse
import json
import os
import sys
import time
from collections import Counter

from .. import __version__
from ..evidence import THRESHOLD, compiled_for
from ..incident import Incident, find_incidents
from ..paths import default_testbed
from . import report, runner
from .metrics import score


def load(paths, testbed, split, ref_seconds, skip_errors, log):
    dirs = find_incidents(paths)
    incs, skipped = [], Counter()
    for d in dirs:
        try:
            inc = Incident(d, testbed, ref_seconds=ref_seconds)
        except (OSError, ValueError, KeyError) as e:
            skipped[f"unreadable ({type(e).__name__})"] += 1
            log(f"  skip {d}: {e}")
            continue
        if split not in (None, "all") and inc.split != split:
            skipped[f"split {inc.split}"] += 1
            continue
        if skip_errors and inc.truth["inject_errors"]:
            skipped["injection failed"] += 1
            continue
        if not inc.samples:
            skipped["no samples"] += 1
            continue
        incs.append(inc)
    return incs, skipped


def score_run(incs, results, kb, a):
    s = score([{"truth": i.truth, "pred": p, "inv": i.inv} for i, (p, _) in zip(incs, results)])
    recs = [rec for _, rec in results]
    s["llm"] = report.llm_summary(recs, a.price_in, a.price_out)
    s["llm"]["retrieval_recall"] = report.retrieval_recall(recs, incs, kb)
    return s


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="rca evaluate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", nargs="+", required=True, help="dataset folder(s) of incidents")
    ap.add_argument("--testbed", nargs="+", default=None,
                    help="testbed folder (for topologies/build/<topo>/inventory.json)")
    ap.add_argument("--split", default="all", help="label split to evaluate (dev, test, ... or all)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--ref-seconds", type=float, default=20.0,
                    help="reference window at the start of each recording (default 20)")
    ap.add_argument("--threshold", type=float, default=THRESHOLD, help="detection threshold")
    ap.add_argument("--keep-inject-errors", action="store_true",
                    help="keep incidents whose injection failed (skipped by default)")
    ap.add_argument("--cache", default=None, help="folder for compiled evidence JSON")
    ap.add_argument("--out", default=None, help="write results.json and predictions.csv here")
    ap.add_argument("--quiet", action="store_true")
    runner.add_args(ap)
    a = ap.parse_args(argv)
    if a.llm_cache is None and a.out:
        a.llm_cache = os.path.join(a.out, "llm")
    return a


def main(argv=None):
    a = parse_args(argv)
    log = (lambda *x: None) if a.quiet else (lambda *x: print(*x, file=sys.stderr))

    t0 = time.time()
    incs, skipped = load(a.data, a.testbed or default_testbed(), a.split, a.ref_seconds,
                         not a.keep_inject_errors, log)
    log(f"loaded {len(incs)} incidents from {', '.join(a.data)}"
        + (f"; skipped {dict(skipped)}" if skipped else ""))
    if not incs:
        print("no incidents to evaluate", file=sys.stderr)
        return 1
    log("  types: " + ", ".join(f"{k} {v}" for k, v in sorted(Counter(i.truth["type"] for i in incs).items())))
    comps = [compiled_for(i, a.cache) for i in incs]
    log(f"  compiled evidence in {time.time() - t0:.1f} s "
        f"(mean {sum(len(c['evidence']) for c in comps) / len(comps):.1f} records per incident)")

    kb = runner.load_kb(a)
    runs = runner.run_all(incs, comps, a, kb, log)
    scores = [score_run(incs, r, kb, a) for r in runs]
    first = scores[0]
    print(report.fmt_scores(first))
    print(report.fmt_llm(first["llm"]))
    if len(runs) > 1:
        first["runs"] = [report.run_row(s) for s in scores]
        print(report.fmt_runs(first["runs"]))
    print()
    report.print_details(incs, [p for p, _ in runs[0]], first)

    if a.out:
        os.makedirs(a.out, exist_ok=True)
        meta = {"version": __version__, "n": len(incs), "skipped": dict(skipped), "args": vars(a)}
        with open(os.path.join(a.out, "results.json"), "w") as f:
            json.dump({"meta": meta, "xlrca": first}, f, indent=1, default=str)
        report.write_predictions(os.path.join(a.out, "predictions.csv"), incs, runs)
        log(f"wrote {a.out}/results.json and predictions.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
