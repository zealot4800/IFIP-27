"""Synthetic incidents in the testbed's exact file format.

  python -m simulation --topology t1-campus --count 60 --seed 1 --out data/sim/t1 \\
      [--split dev] [--transient-frac 0.1] [--composite-frac 0.05] [--normal-frac 0.1]

Each incident runs the network model (simulation.network) for a baseline and a
fault window, applies one of the 18 fault types, and writes label.json,
samples.jsonl and controller.jsonl like the testbed's runner does. The same seed
always gives the same incidents.

THESE INCIDENTS ARE FOR TESTING THE PIPELINE ONLY. The model is written by
the same author as the rules, so scores on it say nothing about real data.
"""
import argparse
import json
import os
import random
import uuid

from rca.incident import CATALOGUE, FAULT_TYPES, find_inventory
from rca.paths import default_testbed

from .faults import apply, pick
from .network import DT, Lab
from .telemetry import snapshot


def make_incident(inv, ftype, rng, out, split, baseline=60, window=120, transient=False, other=None,
                  t_start=1798100000.0):
    lab = Lab(inv, rng)
    faults = [ftype] + ([other] if other else [])
    tgts = []
    for f in faults:
        t = pick(lab, f, rng)
        if t is None:
            return None
        tgts.append(t)
    iid = f"syn{int(t_start)}-{uuid.UUID(int=rng.getrandbits(128)).hex[:6]}"
    d = os.path.join(out, iid)
    os.makedirs(d)
    S, C = [], []
    t_inj = t_start + baseline + rng.uniform(0, 10)
    t_end = t_inj + window
    clear = t_inj + rng.uniform(20, 40) if transient else None
    targets = inv.get("probe_targets", {})
    now = t_start + 0.2
    injected = cleared = False
    lab._routes_now = lab.routes(now)
    while now <= t_end:
        if not injected and now >= t_inj:
            for f, t in zip(faults, tgts):
                apply(lab, f, t, True, now)
            injected = True
        if transient and injected and not cleared and now >= clear:
            for f, t in zip(faults, tgts):
                apply(lab, f, t, False, now)
            cleared = True
        lab.ospf_tick(now)
        lab.bgp_tick(now)
        snapshot(lab, now, S, C, targets)
        now += DT
    label = {
        "incident_id": iid, "topology": inv["name"], "split": split, "composite": bool(other),
        "transient": transient, "synthetic": True,
        "faults": [{"type": f, "root_layer": CATALOGUE[f][0], "symptom_layer": CATALOGUE[f][1],
                    "fix": "", "device": t["device"], "interface": t.get("interface"), "peer": t.get("peer"),
                    "link": t.get("link"), "params": t.get("params", {}), "inject_commands": [],
                    "revert_commands": []} for f, t in zip(faults, tgts)],
        "time": {"record_start": t_start, "inject": t_inj, "cleared": clear, "window_end": t_end,
                 "reverted": t_end + 0.1, "baseline_s": round(t_inj - t_start, 1)},
        "inject_errors": [], "healthy_after_revert": True, "heal_seconds": 0.2, "health_problems": [],
    }
    with open(os.path.join(d, "label.json"), "w") as f:
        json.dump(label, f, indent=1)
    with open(os.path.join(d, "samples.jsonl"), "w") as f:
        for r in sorted(S, key=lambda r: r["t"]):
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    with open(os.path.join(d, "controller.jsonl"), "w") as f:
        for r in sorted(C, key=lambda r: r["t"]):
            f.write(json.dumps(r, separators=(",", ":")) + "\n")
    return label


def main(argv=None):
    ap = argparse.ArgumentParser(prog="simulation", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--testbed", default=default_testbed()[0],
                    help="testbed folder, for the topology inventories (default: this repository's)")
    ap.add_argument("--topology", default="t1-campus")
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default="dev")
    ap.add_argument("--baseline", type=float, default=60)
    ap.add_argument("--window", type=float, default=120)
    ap.add_argument("--normal-frac", type=float, default=0.1)
    ap.add_argument("--transient-frac", type=float, default=0.0)
    ap.add_argument("--composite-frac", type=float, default=0.0)
    ap.add_argument("--types", default="all")
    a = ap.parse_args(argv)
    with open(find_inventory(a.topology, [a.testbed])) as f:
        inv = json.load(f)
    rng = random.Random(a.seed)
    types = FAULT_TYPES if a.types == "all" else a.types.split(",")
    os.makedirs(a.out, exist_ok=True)
    n = 0
    t0 = 1798100000.0 + a.seed * 1e6
    while n < a.count:
        if a.types == "all" and rng.random() < a.normal_frac:
            ft, tr, other = "normal", False, None
        else:
            ft = rng.choice(types)
            tr = ft not in ("normal",) and rng.random() < a.transient_frac
            other = rng.choice([t for t in types if t != ft]) if rng.random() < a.composite_frac else None
        lab = make_incident(inv, ft, rng, a.out, a.split, a.baseline, a.window, tr, other, t_start=t0 + n * 400)
        if lab is None:
            continue
        n += 1
    print(f"wrote {n} synthetic incidents to {a.out}")
    return 0
