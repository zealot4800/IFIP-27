"""Aggregated counters for the classic ML baseline.

One fixed-length vector per incident, computed straight from the raw
telemetry (not from the evidence records), each as a window value and a
change against the reference window. This is the non-LLM state of practice:
counters and keyword counts, no topology reasoning.
"""
import ipaddress
import re
from collections import Counter

import numpy as np

from ..evidence.compiler import lab_series

LOG_KEYWORDS = {
    "kw_mtu": r"MTU", "kw_mismatch": r"mismatch", "kw_hello": r"HelloInterval|RouterDead",
    "kw_area": r"Area ID", "kw_adjchg": r"AdjChg", "kw_full_down": r"Full -> (?!Full)",
    "kw_init": r"-> Init", "kw_exstart": r"ExStart|Exchange", "kw_no_if": r"no ospf_interface",
    "kw_bgp_adj": r"ADJCHANGE", "kw_bgp_notif": r"NOTIFICATION", "kw_bgp_open": r"bad OPEN",
    "kw_hold": r"Hold Timer", "kw_down": r"\bDown\b",
}
_KW = {k: re.compile(v) for k, v in LOG_KEYWORDS.items()}


def _mean(xs):
    return float(np.mean(xs)) if xs else 0.0


def _rate(series, key_fn):
    """Mean per-second increase of a scalar over consecutive snapshots."""
    out = []
    for (t1, a), (t2, b) in zip(series, series[1:]):
        try:
            out.append(max(0.0, key_fn(b) - key_fn(a)) / max(t2 - t1, 1e-3))
        except (TypeError, KeyError):
            pass
    return out


def _router_stats(d, ref_mtu=None):
    ospf = d.get("ospf") or []
    links = d.get("links") or {}
    routes = d.get("routes") or {}
    neigh = d.get("neigh") or []
    bgp = d.get("bgp") or {}
    return {
        "ospf_n": len(ospf),
        "ospf_bad": sum(1 for n in ospf if not (n.get("state") or "").startswith("Full")),
        "ospf_init": sum(1 for n in ospf if (n.get("state") or "").startswith("Init")),
        "ospf_exstart": sum(1 for n in ospf if (n.get("state") or "").startswith(("ExStart", "Exchange"))),
        "bgp_n": len(bgp), "bgp_bad": sum(1 for p in bgp.values() if p.get("state") != "Established"),
        "bgp_pfx": sum((p.get("pfx_rcvd") or 0) for p in bgp.values()),
        "routes_n": len(routes),
        "routes_static": sum(1 for e in routes.values() if e.get("proto") == "static"),
        "routes_blackhole": sum(1 for e in routes.values() if "blackhole" in (e.get("nh") or [])),
        "routes_connected": sum(1 for e in routes.values() if e.get("proto") == "connected"),
        "links_down": sum(1 for x in links.values() if not x.get("up")),
        "links_nocarrier": sum(1 for x in links.values() if x.get("up") and not x.get("lower_up")),
        "mtu_min": min([x.get("mtu") or 1500 for x in links.values()] or [1500]),
        "mtu_changed": sum(1 for i, x in links.items() if ref_mtu and ref_mtu.get(i) and x.get("mtu") != ref_mtu.get(i)),
        "arp_n": len(neigh),
        "arp_perm": sum(1 for n in neigh if "PERMANENT" in (n.get("state") or [])),
        "arp_failed": sum(1 for n in neigh if {"FAILED", "INCOMPLETE"} & set(n.get("state") or [])),
    }


FEATURE_NAMES = None


def extract(inc):
    """Return an ordered dict of feature -> float."""
    f = {}
    inv = inc.inv
    # ---------------- routers
    agg = {"ref": Counter(), "win": Counter()}
    nsnap = {"ref": 0, "win": 0}
    route_churn = 0
    arp_mac_changes = 0
    err_r, err_w, drop_r, drop_w, pps_ratio = [], [], [], [], [0.0]
    for r, series in lab_series(inc, "router").items():
        ref = [(t, d) for t, d in series if inc.is_ref(t) and d]
        win = [(t, d) for t, d in series if not inc.is_ref(t) and d]
        if not ref:
            continue
        ref_mtu = {i: x.get("mtu") for i, x in (ref[-1][1].get("links") or {}).items()}
        for w, ss in (("ref", ref), ("win", win)):
            for t, d in ss:
                agg[w].update(_router_stats(d, ref_mtu))
                nsnap[w] += 1
        prev = ref[-1][1].get("routes")
        for t, d in win:
            if d.get("routes") != prev:
                route_churn += 1
            prev = d.get("routes")
        base_arp = {n["ip"]: n.get("mac") for t, d in ref for n in d.get("neigh") or []
                    if n.get("mac")}
        seen = set()
        for t, d in win:
            for n in d.get("neigh") or []:
                if n.get("mac") and n.get("ip") in base_arp and base_arp[n["ip"]] != n["mac"]:
                    seen.add(n["ip"])
        arp_mac_changes += len(seen)

        def ctr_sum(d, k):
            L = d.get("links") or {}
            return sum(x["rx"][k] + x["tx"][k] for x in L.values())

        def errs(d):
            L = d.get("links") or {}
            return sum(x["rx"].get("errors", 0) + x["tx"].get("errors", 0) for x in L.values())

        def pk(d):
            L = d.get("links") or {}
            return sum(x["rx"].get("packets", 0) for x in L.values())
        err_r += _rate(ref, errs)
        err_w += _rate([ref[-1]] + win, errs)
        drop_r += _rate(ref, lambda d: ctr_sum(d, "dropped"))
        drop_w += _rate([ref[-1]] + win, lambda d: ctr_sum(d, "dropped"))
        pr, pw = _rate(ref, pk), _rate([ref[-1]] + win, pk)
        if pr and pw:
            pps_ratio.append(max(pw) / (np.mean(pr) + 1.0))
    keys = ["ospf_n", "ospf_bad", "ospf_init", "ospf_exstart", "bgp_n", "bgp_bad", "bgp_pfx",
            "routes_n", "routes_static", "routes_blackhole", "routes_connected", "links_down",
            "links_nocarrier", "mtu_changed", "arp_n", "arp_perm", "arp_failed"]
    nr = max(1, len(inc.snapshots("router")))
    for k in keys:
        rv = agg["ref"][k] / max(1, nsnap["ref"]) * nr
        wv = agg["win"][k] / max(1, nsnap["win"]) * nr
        f[f"r_{k}"] = wv
        f[f"r_{k}_d"] = wv - rv
    f["r_route_churn"] = route_churn
    f["r_arp_mac_changes"] = arp_mac_changes
    f["r_err_rate_d"] = _mean(err_w) - _mean(err_r)
    f["r_drop_rate_d"] = _mean(drop_w) - _mean(drop_r)
    f["r_pps_ratio_max"] = max(pps_ratio)

    # ---------------- hosts (ARP tables; absent in older recordings)
    h_changes = 0
    for h, series in lab_series(inc, "host").items():
        base = {n["ip"]: n.get("mac") for t, d in series if inc.is_ref(t) and d
                for n in d.get("neigh") or [] if n.get("mac")}
        seen = set()
        for t, d in series:
            if inc.is_ref(t) or not d:
                continue
            for n in d.get("neigh") or []:
                if n.get("mac") and n.get("ip") in base and base[n["ip"]] != n["mac"]:
                    seen.add(n["ip"])
        h_changes += len(seen)
    f["h_arp_mac_changes"] = h_changes
    f["h_has_host_arp"] = 1.0 if inc.snapshots("host") else 0.0

    # ---------------- switches (MAC tables)
    moves = vlan_new = 0
    fdb_r, fdb_w = [], []
    for s, series in inc.snapshots("switch").items():
        last, vl = {}, {}
        for t, d in series:
            fdb = (d or {}).get("fdb") or []
            (fdb_r if inc.is_ref(t) else fdb_w).append(len(fdb))
            for e in fdb:
                k = (e["mac"], e["vlan"])
                if not inc.is_ref(t):
                    if k in last and last[k] != e["port"]:
                        moves += 1
                    if e["mac"] in vl and e["vlan"] not in vl[e["mac"]]:
                        vlan_new += 1
                last[k] = e["port"]
                if inc.is_ref(t):
                    vl.setdefault(e["mac"], set()).add(e["vlan"])
    f["s_mac_moves"] = moves
    f["s_mac_vlan_new"] = vlan_new
    f["s_fdb_d"] = _mean(fdb_w) - _mean(fdb_r)

    # ---------------- probes
    tot = fails = gw_f = on_f = off_f = ext_f = 0
    tr = loops = 0
    host_loss = Counter()
    target_loss = Counter()
    ref_fail = ref_tot = 0
    for h, series in inc.snapshots("probe").items():
        hn = inv.host_net(h) if inv.kind(h) == "host" else None
        gw = (inv.nodes.get(h) or {}).get("gw")
        for t, d in series:
            ok = (d or {}).get("ok") or {}
            if inc.is_ref(t):
                ref_tot += len(ok)
                ref_fail += sum(1 for v in ok.values() if not v)
                continue
            tot += len(ok)
            for tgt, v in ok.items():
                if v:
                    continue
                fails += 1
                host_loss[h] += 1
                target_loss[tgt] += 1
                o = inv.owner(tgt)
                if tgt == gw:
                    gw_f += 1
                elif hn is not None and ipaddress.ip_address(tgt) in hn:
                    on_f += 1
                elif o and inv.is_external(o[0]):
                    ext_f += 1
                else:
                    off_f += 1
            if d.get("traceroute"):
                tr += 1
                hops = [x for x in d["traceroute"].get("hops", []) if x and x != "*"]
                if len(hops) != len(set(hops)):
                    loops += 1
    f["p_loss"] = fails / max(1, tot)
    f["p_loss_d"] = f["p_loss"] - ref_fail / max(1, ref_tot)
    for k, v in (("gw", gw_f), ("on", on_f), ("off", off_f), ("ext", ext_f)):
        f[f"p_loss_{k}"] = v / max(1, tot)
    f["p_hosts_lossy"] = sum(1 for v in host_loss.values() if v >= 2)
    f["p_top_host_share"] = max(host_loss.values()) / fails if fails else 0.0
    f["p_top_target_share"] = max(target_loss.values()) / fails if fails else 0.0
    f["p_targets_lossy"] = sum(1 for v in target_loss.values() if v >= 2)
    f["p_traceroutes"] = tr
    f["p_tr_loops"] = loops

    # ---------------- logs
    kw = Counter()
    n_lines = n_ref = 0
    for t, node, lines in inc.logs():
        if inc.is_ref(t):
            n_ref += len(lines)
            continue
        n_lines += len(lines)
        for line in lines:
            for k, rx in _KW.items():
                if rx.search(line):
                    kw[k] += 1
    f["l_lines"] = n_lines
    f["l_lines_ref"] = n_ref
    for k in LOG_KEYWORDS:
        f[f"l_{k}"] = kw[k]

    # ---------------- controller
    ps = [r for r in inc.ctrl_kind("port_status") if not inc.is_ref(r["t"])]
    f["c_port_events"] = len(ps)
    f["c_port_down"] = sum(1 for r in ps if r.get("link_down"))
    f["c_port_admin_down"] = sum(1 for r in ps if r.get("admin_down"))
    f["c_port_max_per_port"] = max(Counter((r.get("dpid"), r.get("port")) for r in ps).values() or [0])
    ll = inc.ctrl_kind("lldp")
    lr = [len(r.get("links", [])) for r in ll if inc.is_ref(r["t"])]
    lw = [len(r.get("links", [])) for r in ll if not inc.is_ref(r["t"])]
    f["c_lldp_min_d"] = (min(lw) - _mean(lr)) if lw and lr else 0.0
    f["c_lldp_mean_d"] = _mean(lw) - _mean(lr)
    stats = {}
    for r in inc.ctrl_kind("port_stats"):
        for p in r.get("ports", []):
            stats.setdefault((r.get("dpid"), p.get("port")), []).append((r["t"], p))
    drop_d = err_d = 0.0
    spike = [0.0]
    for k, s in stats.items():
        ref = [x for x in s if inc.is_ref(x[0])]
        win = [x for x in s if not inc.is_ref(x[0])]
        if len(ref) < 2 or not win:
            continue
        seq = [ref[-1]] + win
        for key in ("rx_drop", "tx_drop"):
            drop_d += _mean(_rate(seq, lambda p: p[key])) - _mean(_rate(ref, lambda p: p[key]))
        for key in ("rx_err", "tx_err"):
            err_d += _mean(_rate(seq, lambda p: p[key])) - _mean(_rate(ref, lambda p: p[key]))
        rr = _mean(_rate(ref, lambda p: p["rx_pkts"]))
        rw = _rate(seq, lambda p: p["rx_pkts"])
        if rw:
            spike.append(max(rw) / (rr + 1.0))
    f["c_drop_rate_d"] = drop_d
    f["c_err_rate_d"] = err_d
    f["c_pps_ratio_max"] = max(spike)
    f["c_pps_ratio_n10"] = sum(1 for x in spike if x > 10)
    fr = [r for r in inc.ctrl_kind("flow_stats")]
    nref = Counter()
    nwin = Counter()
    maxprio_win = 0
    ref_keys = set()
    for r in fr:
        keys_ = {(r.get("dpid"), f_.get("priority"), str(sorted((f_.get("match") or {}).items())))
                 for f_ in r.get("flows", [])}
        if inc.is_ref(r["t"]):
            ref_keys |= keys_
            nref[r.get("dpid")] = max(nref[r.get("dpid")], len(keys_))
        else:
            nwin[r.get("dpid")] = max(nwin[r.get("dpid")], len(keys_))
            for k in keys_ - ref_keys:
                maxprio_win = max(maxprio_win, k[1] or 0)
    f["c_flows_d"] = sum(nwin.values()) - sum(nref.values())
    f["c_new_flow_maxprio"] = maxprio_win
    pin = inc.ctrl_kind("packet_in")
    pr = [sum((r.get("counts") or {}).values()) for r in pin if inc.is_ref(r["t"])]
    pw = [sum((r.get("counts") or {}).values()) for r in pin if not inc.is_ref(r["t"])]
    f["c_pktin_ratio"] = (max(pw) / (_mean(pr) + 1.0)) if pw else 0.0
    f["c_has_controller"] = 1.0 if inc.has_controller else 0.0
    return f


def matrix(feature_dicts):
    names = sorted(set().union(*[set(d) for d in feature_dicts])) if feature_dicts else []
    X = np.array([[float(d.get(n, 0.0)) for n in names] for d in feature_dicts], dtype=float)
    return X, names
