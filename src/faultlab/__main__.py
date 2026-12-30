"""Command line of the fault lab. It needs root, except for list, plan, status and check.

  python3 -m faultlab list                        the fault types and their layers
  python3 -m faultlab health TOPOLOGY             are OSPF, BGP and all probes as they should be?
  python3 -m faultlab record TOPOLOGY --out DIR   record a few incidents, with faults of your choice
  python3 -m faultlab check DIR                   does every recorded incident show its fault?

The full dataset, usually through ops/labctl.sh, which knows the settings of each lab:

  python3 -m faultlab plan --data DIR             fix which incidents will be recorded
  python3 -m faultlab queue TOPOLOGY --data DIR   record those that are missing
  python3 -m faultlab status --data DIR           how far it is
"""
import argparse
import os
import sys

from . import check, plan, status
from .faults import FAULT_TYPES, REGISTRY
from .guards import online_cpus
from .lab import STATE, TOPOLOGIES, Lab
from .queue import Queue
from .record import wait_healthy
from .runner import record_some


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="faultlab", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="clab", choices=["clab", "netns"], help="what runs the lab (default clab)")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND")
    labs = sorted(d for d in os.listdir(TOPOLOGIES) if os.path.isdir(os.path.join(TOPOLOGIES, d)))

    def command(name, about, lab=False, data=False, timing=False):
        p = sub.add_parser(name, help=about, description=about)
        if lab:
            p.add_argument("topology", choices=labs)
        if data:
            p.add_argument("--data", required=True, help="dataset folder")
        if timing:
            p.add_argument("--ctrl-log", help=f"log of the lab's controller (default {STATE}/TOPOLOGY/controller.jsonl)")
            p.add_argument("--interval", type=float, default=5, help="seconds between two samples")
            p.add_argument("--jitter", type=float, default=10, help="up to this much longer a baseline, in seconds")
        return p

    command("list", "the fault types and their layers")
    h = command("health", "check OSPF, BGP and all probes", lab=True)
    h.add_argument("--wait", type=float, default=0, metavar="SECONDS", help="give the lab this long to become healthy")

    r = command("record", "record a few incidents", lab=True, timing=True)
    r.add_argument("--types", nargs="+", default=FAULT_TYPES, choices=list(REGISTRY), metavar="FAULT",
                   help="fault types to draw from (default: all)")
    r.add_argument("--count", type=int, default=1)
    r.add_argument("--out", required=True, help="folder for the incident folders")
    r.add_argument("--seed", type=int, help="the same seed gives the same faults and places")
    r.add_argument("--transient", action="store_true", help="the fault clears by itself after 20 to 40 s")
    r.add_argument("--baseline", type=float, default=60, help="seconds before the fault")
    r.add_argument("--window", type=float, default=120, help="seconds with the fault")

    c = command("check", "does every recorded incident show its fault?")
    c.add_argument("folders", nargs="+", metavar="DIR")

    p = command("plan", "write the manifests of the full dataset", data=True)
    p.add_argument("--plan", default=plan.PLAN, help="plan file (default ops/plan-full.json)")

    q = command("queue", "record the planned incidents that are missing", lab=True, data=True, timing=True)
    q.add_argument("--splits", nargs="+", default=[], help="these splits only")
    q.add_argument("--skip-types", nargs="+", default=[], metavar="FAULT", help="leave these fault types for later")
    q.add_argument("--limit", type=int, default=0, help="stop after this many incidents")
    q.add_argument("--clear-crash-guard", action="store_true", help="start even after repeated crashes")
    q.add_argument("--redeploy-cmd", help="shell command that redeploys an unhealthy lab")
    q.add_argument("--max-gpu-mb", type=float, default=2000, help="wait while more GPU memory is in use (0: never)")
    q.add_argument("--max-load", type=float, default=0.75 * online_cpus(),
                   help="wait while the load is higher (default 0.75 per CPU; 0: never)")
    q.add_argument("--guard-poll", type=float, default=60, help="seconds between two looks at a busy machine")
    q.add_argument("--lock-dir", default=os.path.join(STATE, "locks"), help="shared by all labs on this machine")

    command("status", "how far the full dataset is", data=True)
    return ap.parse_args(argv)


def main(argv=None, lab_class=Lab):
    a = parse_args(argv)
    if getattr(a, "ctrl_log", "") is None:
        a.ctrl_log = os.path.join(STATE, a.topology, "controller.jsonl")
    if a.command == "list":
        for name, fault in REGISTRY.items():
            print(f"{name:24} {fault.root_layer:>5} -> {fault.symptom_layer:<4} fix: {fault.fix}")
    elif a.command == "health":
        healthy, problems, _ = wait_healthy(lab_class(a.topology, a.backend), timeout=a.wait)
        print("healthy" if healthy else "UNHEALTHY:\n  " + "\n  ".join(problems))
        return 0 if healthy else 1
    elif a.command == "record":
        labels = record_some(lab_class(a.topology, a.backend), a.types, a.count, a.out, a.seed, split="demo",
                             transient=a.transient, baseline=a.baseline, window=a.window, jitter=a.jitter,
                             interval=a.interval, ctrl_log=a.ctrl_log)
        return 1 if any(label["inject_errors"] or not label["healthy_after_revert"] for label in labels) else 0
    elif a.command == "check":
        check.report(a.folders)
    elif a.command == "plan":
        plan.write_manifests(a.data, a.plan)
    elif a.command == "queue":
        return Queue(lab_class(a.topology, a.backend), a).run()
    elif a.command == "status":
        status.report(a.data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
