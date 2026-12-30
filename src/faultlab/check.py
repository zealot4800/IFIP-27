"""Does every recorded incident show its fault?

Counts, for each incident, the OSPF adjacencies that are not Full, lost probes, route changes,
controller port events and FRR log lines during the baseline and during the fault. A fault whose
window looks like its baseline left no trace: a weak incident, or a normal one.
"""
import json
import os
from collections import Counter

SIGNS = ("ospf_bad", "probe_fail", "route_chg", "port_ev", "logs")


def report(roots):
    for root in roots:
        for folder in sorted(d for d, _, files in os.walk(root) if "label.json" in files):
            print(_line(folder))


def _line(folder):
    with open(os.path.join(folder, "label.json")) as f:
        label = json.load(f)
    before, during = _signs(folder, label["time"])
    fault = label["faults"][0]
    seen = any(during[sign] > before[sign] for sign in SIGNS)
    return (f"{label['incident_id']:26} {'+'.join(x['type'] for x in label['faults']):24} "
            f"{fault['device']}:{fault['interface'] or '-':12} {'shows' if seen else 'quiet':5}  "
            + " ".join(f"{sign} {before[sign]}->{during[sign]}" for sign in SIGNS)
            + ("" if label["healthy_after_revert"] else "  LAB DID NOT RECOVER")
            + (f"  ERRORS {label['inject_errors']}" if label["inject_errors"] else ""))


def _signs(folder, time):
    """(counts during the baseline, counts during the fault)"""
    before, during, routes = Counter(), Counter(), {}
    for r in _records(os.path.join(folder, "samples.jsonl")):
        if r["t"] > time["window_end"] or r["kind"] == "error":
            continue
        count, data = before if r["t"] < time["inject"] else during, r["data"]
        if r["src"] == "router":
            count["ospf_bad"] += sum(not (n["state"] or "").startswith("Full") for n in data["ospf"])
            count["route_chg"] += routes.get(r["node"], data["routes"]) != data["routes"]
            routes[r["node"]] = data["routes"]
        elif r["src"] == "probe":
            count["probe_fail"] += sum(not ok for ok in data["ok"].values())
        elif r["src"] == "log":
            count["logs"] += len(data)
    for r in _records(os.path.join(folder, "controller.jsonl")):
        if r["kind"] == "port_status":
            (before if r["t"] < time["inject"] else during)["port_ev"] += 1
    return before, during


def _records(path):
    if os.path.exists(path):
        with open(path) as f:
            yield from map(json.loads, f)
