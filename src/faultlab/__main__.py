"""faultlab command line.

  python3 -m faultlab --inv topologies/build/t1-campus/inventory.json [--backend clab|netns] CMD

  list                         fault types with root and symptom layers
  health                       OSPF/BGP/probe health check
  pick TYPE [--seed N]         show the target a fault would hit, without injecting
  run [--count N] [--types a,b] [--seed N] [--out DIR] [--baseline S] [--window S]
      [--transient-frac F] [--composite-frac F] [--normal-frac F] [--split NAME]
"""
import argparse
import json
import random
import sys

from .faults import FAULT_TYPES, REGISTRY
from .lab import Lab
from .record import check_health
from .runner import run_many


def main(argv=None):
    ap = argparse.ArgumentParser(prog="faultlab")
    ap.add_argument("--inv", required=True)
    ap.add_argument("--backend", default="clab", choices=["clab", "netns"])
    ap.add_argument("--ctrl-log", default="/var/tmp/faultlab/controller.jsonl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("health")
    p = sub.add_parser("pick")
    p.add_argument("type")
    p.add_argument("--seed", type=int)
    r = sub.add_parser("run")
    r.add_argument("--count", type=int, default=1)
    r.add_argument("--types", default="all")
    r.add_argument("--seed", type=int)
    r.add_argument("--out", default="data/incidents")
    r.add_argument("--baseline", type=float, default=60)
    r.add_argument("--window", type=float, default=120)
    r.add_argument("--interval", type=float, default=5)
    r.add_argument("--transient-frac", type=float, default=0.0)
    r.add_argument("--composite-frac", type=float, default=0.0)
    r.add_argument("--normal-frac", type=float, default=0.1)
    r.add_argument("--split", default="dev")
    a = ap.parse_args(argv)

    lab = Lab(a.inv, backend=a.backend)
    if a.cmd == "list":
        for n, f in REGISTRY.items():
            print(f"{n:24} {f.root_layer:>5} -> {f.symptom_layer:<4} fix: {f.fix}")
    elif a.cmd == "health":
        ok, problems = check_health(lab)
        print("healthy" if ok else "UNHEALTHY:\n  " + "\n  ".join(problems))
        return 0 if ok else 1
    elif a.cmd == "pick":
        print(json.dumps(REGISTRY[a.type].pick(lab, random.Random(a.seed)), indent=1))
    elif a.cmd == "run":
        types = FAULT_TYPES if a.types == "all" else a.types.split(",")
        bad = [t for t in types if t not in REGISTRY]
        if bad:
            sys.exit(f"unknown fault types: {bad}")
        normal = 0.0 if a.types != "all" else a.normal_frac
        run_many(lab, a.count, a.out, seed=a.seed, types=types, normal_frac=normal,
                 transient_frac=a.transient_frac, composite_frac=a.composite_frac,
                 split=a.split, baseline=a.baseline, window=a.window,
                 interval=a.interval, ctrl_log=a.ctrl_log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
