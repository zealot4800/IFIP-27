"""The plan of the full dataset: which incidents are recorded in which lab, and in what order.

ops/plan-full.json says how many incidents each split needs. write_manifests() turns that into
DATA/<topology>/manifest.jsonl: a header line, then one line per incident with its id, split,
fault type, whether it is transient, its second fault if it is composite, and its seed. Every
seed comes from the plan's base seed, so the same plan always gives the same manifests. The
order is interleaved: a recording that stops early has every split and fault type about
equally far along.
"""
import hashlib
import json
import os
import random
from collections import Counter

from .faults import FAULT_TYPES, REGISTRY
from .lab import TESTBED, Lab

PLAN = os.path.join(TESTBED, "ops", "plan-full.json")
VERSION = "1.0"


def seed_from(*parts):
    return int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def short_name(topology):
    """'t1' for 't1-campus'."""
    return topology.split("-")[0]


# ---------------------------------------------------------------- the plan
class PaperLab(Lab):
    """A lab that exists only as an inventory: every command succeeds and returns nothing.
    Enough to find out which fault types a topology has a place for."""

    def sh(self, node, cmd, **_):
        return 0, "system\n" if "datapath_type" in cmd else "", ""

    def vtysh(self, node, *cmds, **_):
        return 0, "", ""


def usable_types(topology):
    lab = PaperLab(topology)
    return [fault for fault in FAULT_TYPES if any(REGISTRY[fault].pick(lab, random.Random(s)) for s in range(20))]


def make_plan(plan):
    """({topology: its incidents in order}, {topology: the fault types it can hold})"""
    base, types = plan["base_seed"], {t: usable_types(t) for t in plan["topologies"]}
    groups = {t: [] for t in plan["topologies"]}  # alike incidents, to be spread over the whole recording
    for split, spec in plan["splits"].items():
        for topology, group in (*_faults(split, spec, types), *_normals(split, spec), *_stress(split, spec, types, base)):
            groups[topology].append(group)
    return {t: _in_order(t, groups[t], base) for t in groups}, types


def _entry(split, fault, transient=False, composite_with=None, partition=None):
    return {"split": split, "type": fault, "transient": transient, "composite_with": composite_with,
            "partition": partition}


def _faults(split, spec, types):
    """per_type incidents of every fault type, shared out over the topologies that can hold it."""
    for fault in FAULT_TYPES if spec.get("per_type") else ():
        able = [t for t in spec["topologies"] if fault in types[t]]
        for k, topology in enumerate(able):
            n = spec["per_type"] // len(able) + (k < spec["per_type"] % len(able))
            yield topology, [_entry(split, fault, partition=spec.get("location_partition")) for _ in range(n)]


def _normals(split, spec):
    for topology, n in spec.get("normal", {}).items():
        yield topology, [_entry(split, "normal") for _ in range(n)]


def _stress(split, spec, types, base):
    """Transient or composite incidents, with the fault types spread evenly."""
    transient, composite = bool(spec.get("transient")), bool(spec.get("composite"))
    for topology, n in spec.get("per_topology", {}).items():
        rng = random.Random(seed_from(base, topology, split, "draw"))
        pool = [fault for fault in types[topology] if not transient or REGISTRY[fault].transient_ok]
        order = []
        while len(order) < n:
            order += _shuffled(pool, rng)
        yield topology, [_entry(split, fault, transient, rng.choice([x for x in pool if x != fault]) if composite else None)
                         for fault in order[:n]]


def _shuffled(items, rng):
    items = list(items)
    rng.shuffle(items)
    return items


def _in_order(topology, groups, base):
    """Spread every group evenly over the recording, then number the incidents within each split."""
    rng = random.Random(seed_from(base, topology, "order"))
    placed = [((k + rng.random()) / len(group), entry) for group in groups for k, entry in enumerate(group)]
    placed.sort(key=lambda x: x[0])
    numbers, entries = Counter(), []
    for _, entry in placed:
        numbers[entry["split"]] += 1
        incident = f"{short_name(topology)}-{entry['split']}-{numbers[entry['split']]:04d}"
        entries.append({"id": incident, "topology": topology, **entry, "seed": seed_from(base, topology, incident)})
    return entries


# ---------------------------------------------------------------- manifests
def _manifest_path(data, topology):
    return os.path.join(data, topology, "manifest.jsonl")


def write_manifests(data, plan_path=PLAN):
    """Write the manifests, but never replace one that differs: its incidents may be recorded already."""
    with open(plan_path) as f:
        plan = json.load(f)
    incidents, types = make_plan(plan)
    for topology, entries in incidents.items():
        header = {"manifest": VERSION, "plan": os.path.basename(plan_path), "topology": topology,
                  "base_seed": plan["base_seed"], "baseline": plan["baseline"], "window": plan["window"],
                  "usable_types": types[topology], "count": len(entries)}
        text = "".join(json.dumps(line) + "\n" for line in (header, *entries))
        path = _manifest_path(data, topology)
        if os.path.exists(path):
            with open(path) as f:
                if f.read() != text:
                    raise SystemExit(f"{path} belongs to another plan; delete it only if nothing was recorded from it")
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        per_split = Counter(e["split"] for e in entries)
        print(f"{topology}: {len(entries)} incidents of {len(types[topology])} fault types: "
              + ", ".join(f"{split} {n}" for split, n in per_split.items()))


def load_manifest(data, topology):
    """(header, incidents)"""
    path = _manifest_path(data, topology)
    if not os.path.exists(path):
        raise SystemExit(f"no plan for {topology} under {data}: run `labctl.sh plan` first")
    with open(path) as f:
        header, *entries = map(json.loads, f)
    return header, entries
