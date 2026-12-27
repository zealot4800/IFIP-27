"""Graph heuristic for fault location (used by the baselines and to fill the
reasoner's top-3).

Two signals, combined per interface and per device:
  1. Probe tomography over the dependency graph: a component on many failing
     probe paths and few working ones is a likely culprit.
  2. Direct anomalies: counter, state and config evidence attached to an
     interface or device (no log text, no fault-specific rules).
"""
from collections import defaultdict

DIRECT_KINDS = {"state", "config_diff", "counter", "event", "topology", "route"}


def _comp_targets(c):
    """Map a graph component to (device, iface) candidates."""
    if c.startswith("if:"):
        _, dev, ifn = c.split(":", 2)
        return [(dev, ifn)]
    if c.startswith("dev:"):
        return [(c[4:], None)]
    if c.startswith("route:"):
        return [(c.split(":")[1], None)]
    if c.startswith(("ospf:", "bgp:")):
        a, b = c.split(":", 1)[1].split("-", 1)
        return [(a, None), (b, None)]
    return []


def probe_outcomes(inc):
    """{(host, target): (fails_in_window, snapshots_in_window, ref_fail_rate)}."""
    out = {}
    for h, series in inc.snapshots("probe").items():
        ref = [d for t, d in series if inc.is_ref(t) and d]
        win = [d for t, d in series if not inc.is_ref(t) and d]
        tg = set()
        for d in ref + win:
            tg |= set((d.get("ok") or {}).keys())
        for t in tg:
            rf = sum(1 for d in ref if (d.get("ok") or {}).get(t) is False) / max(1, len(ref))
            wf = sum(1 for d in win if (d.get("ok") or {}).get(t) is False)
            out[(h, t)] = (wf, len(win), rf)
    return out


def tomography(inc, graph):
    paths = graph.get("paths") or {}
    outcomes = probe_outcomes(inc)
    failing, ok = [], []
    for (h, t), (wf, n, rf) in outcomes.items():
        p = paths.get(f"{h}>{t}")
        if p is None or n == 0:
            continue
        if wf >= 2 and wf / n > rf + 0.05:
            failing.append(set(p))
        elif wf == 0:
            ok.append(set(p))
    scores = defaultdict(float)
    if not failing:
        return scores, 0
    comps = set().union(*failing)
    for c in comps:
        f = sum(1 for p in failing if c in p) / len(failing)
        g = sum(1 for p in ok if c in p) / max(1, len(ok))
        s = f - 0.7 * g
        if s > 0:
            for tgt in _comp_targets(c):
                scores[tgt] = max(scores[tgt], s)
    return scores, len(failing)


def rank_locations(inc, graph, evidence, extra=None, w_tomo=1.0, w_direct=1.0):
    """Return (devices, ifaces) ranked best first; ifaces as 'device:iface'."""
    tomo, n_fail = tomography(inc, graph)
    direct = defaultdict(float)
    for e in evidence:
        if e["kind"] not in DIRECT_KINDS or not e.get("device"):
            continue
        if e["signal"] in ("route_nexthop_changed", "route_withdrawn", "if_rate_spike",
                           "sw_port_rate_spike"):
            continue  # these show up everywhere a fault reroutes traffic
        direct[(e["device"], e.get("iface"))] += e["severity"]
    for k, v in (extra or {}).items():
        direct[k] += v
    iface_s, dev_s = defaultdict(float), defaultdict(float)
    for (d, i), s in list(tomo.items()):
        if i:
            iface_s[(d, i)] += w_tomo * s
        dev_s[d] = max(dev_s[d], w_tomo * s)
    for (d, i), s in direct.items():
        if i:
            iface_s[(d, i)] += w_direct * s
        dev_s[d] += w_direct * s * (0.5 if i else 1.0)
    for (d, i), s in iface_s.items():
        dev_s[d] = max(dev_s[d], s)
    # Hosts only get credit when evidence points at them; otherwise every
    # failing path's endpoints would dominate.
    devices = sorted(dev_s, key=lambda d: (-dev_s[d], d))
    ifaces = sorted(iface_s, key=lambda k: (-iface_s[k], k))
    return devices, [f"{d}:{i}" for d, i in ifaces]
