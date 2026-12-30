"""Where is the fault? A heuristic over the dependency graph that fills the reasoner's top 3.

Two signals, added up per interface and per device:
  1. Probe tomography: a component on many failing probe paths and few working ones is a
     likely culprit.
  2. Direct anomalies: state, counter and config evidence attached to an interface or a
     device (no log text, no fault-specific rules).
"""
from collections import defaultdict

DIRECT_KINDS = {"state", "config_diff", "counter", "event", "topology", "route"}
# these show up everywhere a fault reroutes traffic, so they say little about where it is
SIDE_EFFECTS = {"route_nexthop_changed", "route_withdrawn", "if_rate_spike", "sw_port_rate_spike"}


def _places(component):
    """The (device, interface or None) candidates behind a graph component."""
    kind, _, name = component.partition(":")
    if kind == "if":
        return [tuple(name.split(":", 1))]
    if kind == "dev":
        return [(name, None)]
    if kind == "route":
        return [(name.split(":")[0], None)]
    if kind in ("ospf", "bgp"):
        return [(device, None) for device in name.split("-", 1)]
    return []


def _probe_paths(inc, graph):
    """(paths of the probes that fail, paths of those that never do), as sets of components.
    A probe fails when it is lost at least twice and more often than in the reference window."""
    failing, working = [], []
    for h, series in inc.snapshots("probe").items():
        ref = [d.get("ok") or {} for t, d in series if inc.is_ref(t) and d]
        win = [d.get("ok") or {} for t, d in series if not inc.is_ref(t) and d]
        for target in {target for ok in ref + win for target in ok}:
            path = graph["paths"].get(f"{h}>{target}")
            if path is None or not win:
                continue
            lost_before = sum(ok.get(target) is False for ok in ref) / max(1, len(ref))
            lost = sum(ok.get(target) is False for ok in win)
            if lost >= 2 and lost / len(win) > lost_before + 0.05:
                failing.append(set(path))
            elif lost == 0:
                working.append(set(path))
    return failing, working


def tomography(inc, graph):
    """({(device, interface or None): score from 0 to 1}, number of failing probes)."""
    failing, working = _probe_paths(inc, graph)
    scores = defaultdict(float)
    for c in set().union(*failing):
        on_failing = sum(c in p for p in failing) / len(failing)
        on_working = sum(c in p for p in working) / max(1, len(working))
        score = on_failing - 0.7 * on_working
        if score > 0:
            for place in _places(c):
                scores[place] = max(scores[place], score)
    return scores, len(failing)


def rank_locations(inc, graph, evidence):
    """(devices, interfaces as "device:iface"), most suspicious first."""
    direct = defaultdict(float)
    for e in evidence:
        if e["kind"] in DIRECT_KINDS and e.get("device") and e["signal"] not in SIDE_EFFECTS:
            direct[(e["device"], e.get("iface"))] += e["severity"]
    ifaces, devices = defaultdict(float), defaultdict(float)
    for (device, iface), score in tomography(inc, graph)[0].items():
        if iface:
            ifaces[(device, iface)] += score
        devices[device] = max(devices[device], score)
    for (device, iface), score in direct.items():
        if iface:
            ifaces[(device, iface)] += score
        devices[device] += score * (0.5 if iface else 1.0)
    for (device, _), score in ifaces.items():
        devices[device] = max(devices[device], score)
    return (sorted(devices, key=lambda d: (-devices[d], d)),
            [f"{d}:{i}" for d, i in sorted(ifaces, key=lambda k: (-ifaces[k], k))])
