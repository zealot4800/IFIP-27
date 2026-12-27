"""Evidence compiler: raw incident telemetry in, compact evidence records out.

Each record says what changed against the reference (known good) window:

  {"id": "E07", "layer": "L2", "protocol": "eth", "kind": "config_diff",
   "signal": "mtu", "device": "dist2", "iface": "eth2", "value": 1400,
   "baseline": 1500, "t_first": ..., "t_last": ..., "since_s": 42.0,
   "count": 9, "severity": 1.0, "node": "if:dist2:eth2", "detail": {...}}

Sources, all relative to the reference window (the first --ref-seconds of the
recording):
  router snapshots  OSPF neighbour state, BGP peer state, selected routes,
                    link state, MTU, error and drop counters, ARP table
  switch snapshots  MAC table (moves, VLAN changes)
  host snapshots    each host's ARP table (testbed recordings from Dec 25 on)
  probes            per-host loss, traceroute loops and where paths stop
  FRR logs          adjacency changes and the mismatch messages FRR prints
  controller        OpenFlow port events, LLDP links, port counters, flows,
                    packet-in counts

IDs are assigned after a deterministic sort, so the same incident always
compiles to the same IDs.
"""
import ipaddress
import re
from collections import Counter, defaultdict

from ..graph import build_graph

LAYER = {  # signal -> (layer, protocol)
    "ospf_neighbor_state": ("L3", "ospf"), "ospf_neighbor_new": ("L3", "ospf"),
    "bgp_peer_state": ("L3", "bgp"), "bgp_peer_config": ("L3", "bgp"),
    "bgp_prefixes_rcvd": ("L3", "bgp"),
    "route_withdrawn": ("L3", "ip"), "route_added": ("L3", "ip"),
    "route_nexthop_changed": ("L3", "ip"), "route_blackhole": ("L3", "ip"),
    "route_static_added": ("L3", "ip"), "route_connected_changed": ("L3", "ip"),
    "link_admin_down": ("L2", "eth"), "link_carrier_down": ("L2", "eth"),
    "link_flaps": ("L2", "eth"), "mtu": ("L2", "eth"),
    "if_errors": ("L2", "eth"), "if_drops": ("L2", "eth"),
    "if_rate_spike": ("L2", "eth"), "if_rx_stopped": ("L2", "eth"),
    "arp_mac_changed": ("L3", "arp"), "arp_static_entry": ("L3", "arp"),
    "arp_unresolved": ("L3", "arp"),
    "mac_move": ("L2", "eth"), "mac_vlan_changed": ("L2", "vlan"),
    "mac_missing": ("L2", "eth"),
    "probe_loss": ("L3", "icmp"), "path_loop": ("L3", "icmp"),
    "path_stops_at": ("L3", "icmp"),
    "log_ospf_adjchg": ("L3", "ospf"), "log_ospf_mtu_mismatch": ("L3", "ospf"),
    "log_ospf_hello_mismatch": ("L3", "ospf"), "log_ospf_dead_mismatch": ("L3", "ospf"),
    "log_ospf_netmask_mismatch": ("L3", "ospf"), "log_ospf_area_mismatch": ("L3", "ospf"),
    "log_ospf_no_interface": ("L3", "ospf"),
    "log_bgp_adjchange": ("L3", "bgp"), "log_bgp_notification": ("L3", "bgp"),
    "log_bgp_bad_open": ("L3", "bgp"), "log_other": ("L3", "frr"),
    "of_port_event": ("L2", "openflow"), "lldp_link_lost": ("L2", "lldp"),
    "lldp_unidirectional": ("L2", "lldp"), "sw_port_drops": ("L2", "openflow"),
    "sw_port_errors": ("L2", "openflow"), "sw_port_rate_spike": ("L2", "openflow"),
    "sw_port_rx_stopped": ("L2", "openflow"), "sw_port_rx_collapse": ("L2", "openflow"),
    "lldp_path_changed": ("L2", "lldp"),
    "flow_added": ("L2", "openflow"), "flow_removed": ("L2", "openflow"),
    "packet_in_spike": ("L2", "openflow"),
}


def _full(state):
    return (state or "").startswith("Full")


def _ifnode(dev, iface):
    return f"if:{dev}:{iface}" if iface else f"dev:{dev}"


def _gate(sev, unstable):
    """Something already changing inside the reference window is leftover churn
    (for example from the previous incident's revert), not this incident's
    fault: it stays as evidence but cannot open an incident on its own."""
    return min(sev, 0.4) if unstable else sev


class _Acc:
    """Collects records; assigns IDs at the end."""

    def __init__(self, inc):
        self.inc = inc
        self.recs = []

    def add(self, signal, kind, device, iface=None, value=None, baseline=None,
            t_first=None, t_last=None, count=1, severity=0.5, node=None, peer=None,
            **detail):
        layer, proto = LAYER[signal]
        r = {"layer": layer, "protocol": proto, "kind": kind, "signal": signal,
             "device": device, "iface": iface, "peer": peer, "value": value,
             "baseline": baseline, "t_first": round(t_first, 3) if t_first else None,
             "t_last": round(t_last, 3) if t_last else None,
             "since_s": round(t_first - self.inc.t0, 1) if t_first else None,
             "count": count, "severity": round(float(severity), 3),
             "node": node or _ifnode(device, iface)}
        detail = {k: v for k, v in detail.items() if v is not None}
        if detail:
            r["detail"] = detail
        self.recs.append(r)

    def finish(self):
        self.recs.sort(key=lambda r: (r["t_first"] or 0, r["layer"], r["device"] or "",
                                      r["iface"] or "", r["signal"], str(r["value"])))
        w = max(2, len(str(len(self.recs))))
        for k, r in enumerate(self.recs, 1):
            r["id"] = f"E{k:0{w}d}"
        return [{"id": r.pop("id"), **r} for r in self.recs]


def _split(series, inc):
    ref = [(t, d) for t, d in series if inc.is_ref(t) and d is not None]
    win = [(t, d) for t, d in series if not inc.is_ref(t) and d is not None]
    return ref, win


# ------------------------------------------------------------------ routers
def _lab_view(inc, dev, d):
    """Keep only topology interfaces: drops Containerlab's management eth0, its
    routes and neighbours, and IPv6 / link-local neighbour entries."""
    if not isinstance(d, dict):
        return d
    inv = inc.inv
    labif = inv.lab_ifaces(dev)
    if not labif:
        return d
    out = dict(d)
    if isinstance(d.get("links"), dict):
        out["links"] = {i: x for i, x in d["links"].items() if i in labif}
    if isinstance(d.get("neigh"), list):
        out["neigh"] = [n for n in d["neigh"] if n.get("dev") in labif and n.get("ip")
                        and ":" not in str(n["ip"]) and not str(n["ip"]).startswith("169.254.")]
    if isinstance(d.get("routes"), dict):
        out["routes"] = inv.lab_routes(dev, d["routes"])
    if isinstance(d.get("ospf"), list):
        out["ospf"] = [n for n in d["ospf"] if (n.get("iface") or "") in labif]
    return out


def lab_series(inc, src):
    return {n: [(t, _lab_view(inc, n, d)) for t, d in s]
            for n, s in inc.snapshots(src).items()}


def _end_of_ref(ref, k=2):
    """The reference state is the end of the reference window: its last k samples."""
    return ref[-k:]


def _routers(inc, acc, mac_owner):
    for r, series in lab_series(inc, "router").items():
        ref, win = _split(series, inc)
        if not ref or not win:
            continue
        _ospf(inc, acc, r, ref, win)
        _bgp(inc, acc, r, ref, win)
        _routes(inc, acc, r, ref, win)
        _links(inc, acc, r, ref, win)
        _arp(inc, acc, r, ref, win, mac_owner)


def _ospf(inc, acc, r, ref, win):
    base = {}
    for t, d in _end_of_ref(ref):
        for n in d.get("ospf") or []:
            if _full(n.get("state")):
                base[(n.get("iface"), n.get("rid"))] = n.get("addr")
    # neighbours that were not steadily Full through the reference window
    unsteady = set()
    for k in base:
        for t, d in ref:
            cur = {(n.get("iface"), n.get("rid")): n for n in d.get("ospf") or []}
            if k not in cur or not _full(cur[k].get("state")):
                unsteady.add(k)
    seen_new = defaultdict(list)
    hist = {k: [] for k in base}
    for t, d in win:
        cur = {(n.get("iface"), n.get("rid")): n for n in d.get("ospf") or []}
        for k in base:
            n = cur.get(k)
            hist[k].append((t, n.get("state") if n else "Missing"))
        for k, n in cur.items():
            if k not in base:
                seen_new[k].append((t, n.get("state")))
    for (iface, rid), h in hist.items():
        bad = [(t, s) for t, s in h if not _full(s)]
        if not bad:
            continue
        states = [s.split("/")[0] for _, s in bad]
        trans = sum(1 for a, b in zip(h, h[1:]) if _full(a[1]) != _full(b[1]))
        peer = inc.inv.owner(base[(iface, rid)])
        acc.add("ospf_neighbor_state", "state", r, iface,
                value=Counter(states).most_common(1)[0][0], baseline="Full",
                t_first=bad[0][0], t_last=bad[-1][0], count=len(bad),
                severity=_gate(1.0 if len(bad) >= 2 else 0.6, (iface, rid) in unsteady),
                unstable_in_reference=(iface, rid) in unsteady or None,
                node=f"ospf:{'-'.join(sorted([r, peer[0]]))}" if peer else None,
                peer=peer[0] if peer else None, neighbor_rid=rid,
                states=sorted(set(states)), transitions=trans,
                recovered=_full(h[-1][1]))
    for (iface, rid), h in seen_new.items():
        acc.add("ospf_neighbor_new", "state", r, iface, value=h[-1][1],
                t_first=h[0][0], t_last=h[-1][0], count=len(h), severity=0.6,
                neighbor_rid=rid)


def _bgp(inc, acc, r, ref, win):
    base = {}
    for t, d in _end_of_ref(ref):
        for ip, p in (d.get("bgp") or {}).items():
            if p.get("state") == "Established":
                base[ip] = p.get("pfx_rcvd")
    if not base and not any(d.get("bgp") for _, d in ref):
        return
    hist = {ip: [] for ip in base}
    new_peers = defaultdict(list)
    for t, d in win:
        cur = d.get("bgp") or {}
        for ip in base:
            p = cur.get(ip)
            hist[ip].append((t, p.get("state") if p else "Missing",
                             p.get("pfx_rcvd") if p else None))
        for ip, p in cur.items():
            if ip not in base and not any(ip in (dd.get("bgp") or {}) for _, dd in ref):
                new_peers[ip].append((t, p.get("state")))
    for ip, h in hist.items():
        bad = [x for x in h if x[1] != "Established"]
        peer = inc.inv.owner(ip)
        if bad:
            states = [s for _, s, _ in bad]
            acc.add("bgp_peer_state", "state", r, None,
                    value=Counter(states).most_common(1)[0][0], baseline="Established",
                    t_first=bad[0][0], t_last=bad[-1][0], count=len(bad),
                    severity=1.0 if len(bad) >= 2 else 0.6,
                    node=f"bgp:{'-'.join(sorted([r, peer[0]]))}" if peer else None,
                    peer=peer[0] if peer else None, neighbor_ip=ip,
                    states=sorted(set(states)), recovered=h[-1][1] == "Established")
        b = base[ip]
        lows = [(t, p) for t, s, p in h if s == "Established" and b and p is not None and p < b]
        if lows:
            acc.add("bgp_prefixes_rcvd", "counter", r, None, value=min(p for _, p in lows),
                    baseline=b, t_first=lows[0][0], t_last=lows[-1][0], count=len(lows),
                    severity=0.6, neighbor_ip=ip)
    for ip, h in new_peers.items():
        acc.add("bgp_peer_config", "config_diff", r, None, value=ip,
                baseline=sorted(base), t_first=h[0][0], t_last=h[-1][0], count=len(h),
                severity=1.0, states=sorted({s for _, s in h}))


def _route_view(rt):
    return {p: _route_key(e) for p, e in rt.items()}


def _route_key(e):
    return (e.get("proto"), tuple(sorted(e.get("nh") or [])))


def _routes(inc, acc, r, ref, win):
    base = ref[-1][1].get("routes") or {}
    # a table still changing inside the reference window is settling, not faulty
    rts = [d.get("routes") or {} for t, d in ref]
    unsteady = any(_route_view(a) != _route_view(b) for a, b in zip(rts, rts[1:]))
    withdrawn, nh_changed = {}, {}
    per_pfx = defaultdict(list)
    for t, d in win:
        cur = d.get("routes") or {}
        for pfx in set(base) | set(cur):
            b, c = base.get(pfx), cur.get(pfx)
            if b is not None and c is not None and _route_key(b) == _route_key(c):
                continue
            per_pfx[pfx].append((t, c))
    for pfx, changes in per_pfx.items():
        b = base.get(pfx)
        cs = [c for _, c in changes]
        t1, t2 = changes[0][0], changes[-1][0]
        protos = {c.get("proto") for c in cs if c}
        nhs = {n for c in cs if c for n in c.get("nh") or []}
        if "blackhole" in nhs:
            acc.add("route_blackhole", "route", r, None, value=pfx, baseline=b,
                    t_first=t1, t_last=t2, count=len(changes), severity=1.0,
                    node=f"route:{r}:{pfx}", prefix=pfx)
        elif "static" in protos and (not b or b.get("proto") != "static"):
            c = next(c for c in cs if c and c.get("proto") == "static")
            nh_dev = [inc.inv.owner(n)[0] for n in c.get("nh") or [] if inc.inv.owner(n)]
            acc.add("route_static_added", "route", r, None, value=pfx, baseline=b,
                    t_first=t1, t_last=t2, count=len(changes), severity=1.0,
                    node=f"route:{r}:{pfx}", prefix=pfx, nexthop=c.get("nh"),
                    nexthop_device=nh_dev)
        elif "connected" in protos or (b and b.get("proto") == "connected"):
            acc.add("route_connected_changed", "route", r, None, value=pfx,
                    baseline=b, t_first=t1, t_last=t2, count=len(changes), severity=1.0,
                    node=f"route:{r}:{pfx}", prefix=pfx,
                    now=cs[-1], added=b is None,
                    out_iface=(cs[-1] or b or {}).get("nh", [None])[0])
        elif any(c is None for c in cs) and b is not None:
            withdrawn[pfx] = (t1, t2, len(changes))
        else:
            nh_changed[pfx] = (t1, t2, len(changes))
    if withdrawn:
        ts = [v[0] for v in withdrawn.values()]
        acc.add("route_withdrawn", "route", r, None, value=len(withdrawn),
                t_first=min(ts), t_last=max(v[1] for v in withdrawn.values()),
                count=sum(v[2] for v in withdrawn.values()), severity=_gate(0.5, unsteady),
                prefixes=sorted(withdrawn), unstable_in_reference=unsteady or None)
    if nh_changed:
        ts = [v[0] for v in nh_changed.values()]
        acc.add("route_nexthop_changed", "route", r, None, value=len(nh_changed),
                t_first=min(ts), t_last=max(v[1] for v in nh_changed.values()),
                count=sum(v[2] for v in nh_changed.values()), severity=_gate(0.5, unsteady),
                prefixes=sorted(nh_changed), unstable_in_reference=unsteady or None)


def _counter_delta(series, path):
    """Per-second increase of a nested counter between consecutive snapshots."""
    out = []
    for (t1, a), (t2, b) in zip(series, series[1:]):
        try:
            va, vb = a, b
            for k in path:
                va, vb = va[k], vb[k]
            dt = max(t2 - t1, 1e-3)
            out.append((t2, max(0, vb - va), (vb - va) / dt))
        except (KeyError, TypeError):
            continue
    return out


def _links(inc, acc, r, ref, win):
    ref_links = [(t, d.get("links")) for t, d in ref if d.get("links")]
    win_links = [(t, d.get("links")) for t, d in win if d.get("links")]
    if not ref_links or not win_links:
        return
    base = ref_links[-1][1]
    for iface, b in base.items():
        h = [(t, L.get(iface)) for t, L in win_links if L.get(iface)]
        if not h:
            continue
        peer = inc.inv.peer_of(r, iface)[0]
        mtus = [(t, x["mtu"]) for t, x in h if x.get("mtu") != b.get("mtu")]
        if mtus:
            acc.add("mtu", "config_diff", r, iface, value=mtus[0][1], baseline=b.get("mtu"),
                    t_first=mtus[0][0], t_last=mtus[-1][0], count=len(mtus), severity=1.0,
                    peer=peer)
        adm = [t for t, x in h if not x.get("up")]
        car = [t for t, x in h if x.get("up") and not x.get("lower_up")]
        if adm and b.get("up"):
            acc.add("link_admin_down", "state", r, iface, value="down", baseline="up",
                    t_first=adm[0], t_last=adm[-1], count=len(adm), severity=1.0, peer=peer)
        if car and b.get("lower_up"):
            acc.add("link_carrier_down", "state", r, iface, value="no-carrier",
                    baseline="up", t_first=car[0], t_last=car[-1], count=len(car),
                    severity=0.9, peer=peer)
        # compare from the last reference sample, and time the record at the first
        # flip (not at the start of the window, which made link_flap look early)
        seq = ([(ref_links[-1][0], base[iface])] if iface in base else []) + h
        states = [bool(x.get("up") and x.get("lower_up")) for _, x in seq]
        flip_t = [seq[k + 1][0] for k in range(len(states) - 1) if states[k] != states[k + 1]]
        if len(flip_t) >= 3:
            acc.add("link_flaps", "event", r, iface, value=len(flip_t), baseline=0,
                    t_first=flip_t[0], t_last=flip_t[-1], count=len(flip_t), severity=1.0, peer=peer)
        seq_ref = [(t, L[iface]) for t, L in ref_links if L.get(iface)]
        seq_win = [(t, L[iface]) for t, L in [ref_links[-1]] + win_links if L.get(iface)]
        for sig, paths in (("if_errors", (("rx", "errors"), ("tx", "errors"),
                                          ("rx", "over_errors"), ("tx", "carrier_errors"))),
                           ("if_drops", (("rx", "dropped"), ("tx", "dropped")))):
            for path in paths:
                dw = _counter_delta(seq_win, path)
                dr = _counter_delta(seq_ref, path)
                tot_w = sum(x[1] for x in dw)
                rate_r = sum(x[1] for x in dr) / max(1, len(dr))
                rate_w = tot_w / max(1, len(dw))
                if tot_w >= 5 and rate_w > 3 * rate_r + 1:
                    hits = [x for x in dw if x[1] > 0]
                    acc.add(sig, "counter", r, iface, value=tot_w, baseline=round(rate_r, 2),
                            t_first=hits[0][0], t_last=hits[-1][0], count=len(hits),
                            severity=0.7, peer=peer, counter="_".join(path))
        pr = _counter_delta(seq_ref, ("rx", "packets"))
        pw = _counter_delta(seq_win, ("rx", "packets"))
        if pr and pw:
            rr = sum(x[2] for x in pr) / len(pr)
            mx = max(pw, key=lambda x: x[2])
            if mx[2] > 5 * rr + 50:
                acc.add("if_rate_spike", "counter", r, iface, value=round(mx[2], 1),
                        baseline=round(rr, 1), t_first=mx[0], t_last=mx[0],
                        count=sum(1 for x in pw if x[2] > 5 * rr + 50), severity=0.3,
                        peer=peer, counter="rx_pps")
            stopped = [x for x in pw if x[1] == 0]
            if rr > 0.5 and len(stopped) >= 2 and not adm and not car:
                acc.add("if_rx_stopped", "counter", r, iface, value=0, baseline=round(rr, 2),
                        t_first=stopped[0][0], t_last=stopped[-1][0], count=len(stopped),
                        severity=0.7, peer=peer, counter="rx_pps")


def _arp(inc, acc, r, ref, win, mac_owner):
    base, seen_macs = {}, defaultdict(set)
    for t, d in ref:
        for n in d.get("neigh") or []:
            if n.get("mac") and n.get("ip"):
                base[n["ip"]] = (n["mac"], n.get("dev"))
                seen_macs[n["ip"]].add(n["mac"])
    unsteady = {ip for ip, m in seen_macs.items() if len(m) > 1}
    changed, static, unres = defaultdict(list), defaultdict(list), defaultdict(list)
    for t, d in win:
        for n in d.get("neigh") or []:
            ip, mac, st = n.get("ip"), n.get("mac"), n.get("state") or []
            if not ip:
                continue
            if "PERMANENT" in st:
                static[(ip, n.get("dev"))].append((t, mac))
            if mac and ip in base and mac != base[ip][0]:
                changed[(ip, n.get("dev"))].append((t, mac, "PERMANENT" in st))
            if not mac and ip in base and ({"FAILED", "INCOMPLETE"} & set(st)):
                unres[(ip, n.get("dev"))].append(t)
    for (ip, dev), h in changed.items():
        owner = inc.inv.owner(ip)
        acc.add("arp_mac_changed", "state", r, dev, value=h[-1][1], baseline=base[ip][0],
                t_first=h[0][0], t_last=h[-1][0], count=len(h),
                severity=_gate(1.0 if len(h) >= 2 else 0.6, ip in unsteady), ip=ip,
                unstable_in_reference=ip in unsteady or None,
                ip_owner=owner[0] if owner else None, permanent=any(x[2] for x in h),
                macs=sorted({x[1] for x in h}), new_mac_owner=mac_owner.get(h[-1][1]))
    for (ip, dev), h in static.items():
        if (ip, dev) in changed:
            continue
        acc.add("arp_static_entry", "config_diff", r, dev, value=h[-1][1], t_first=h[0][0],
                t_last=h[-1][0], count=len(h), severity=0.8, ip=ip)
    for (ip, dev), ts in unres.items():
        if len(ts) < 2:
            continue
        owner = inc.inv.owner(ip)
        acc.add("arp_unresolved", "state", r, dev, value="FAILED", baseline=base[ip][0],
                t_first=ts[0], t_last=ts[-1], count=len(ts), severity=0.7, ip=ip,
                ip_owner=owner[0] if owner else None)


# ------------------------------------------------------------------ hosts
def _hosts(inc, acc, mac_owner):
    """Host ARP tables (src "host"); absent in recordings made before Dec 25."""
    for h, series in lab_series(inc, "host").items():
        ref, win = _split(series, inc)
        if ref and win:
            _arp(inc, acc, h, ref, win, mac_owner)


# ------------------------------------------------------------------ switches
def _switches(inc, acc, mac_owner):
    names = inc.port_names()
    for s, series in inc.snapshots("switch").items():
        ref, win = _split(series, inc)
        if not ref or not win:
            continue
        base = {}
        for t, d in ref:
            for e in d.get("fdb") or []:
                base[(e["mac"], e["vlan"])] = e["port"]
        base_vlans = defaultdict(set)
        for (m, v) in base:
            base_vlans[m].add(v)
        moves, vlan_chg = defaultdict(list), defaultdict(list)
        last = dict(base)
        present = defaultdict(int)
        for t, d in win:
            for e in d.get("fdb") or []:
                k = (e["mac"], e["vlan"])
                present[e["mac"]] += 1
                if k in last and last[k] != e["port"]:
                    moves[e["mac"]].append((t, last[k], e["port"]))
                last[k] = e["port"]
                if e["mac"] in base_vlans and e["vlan"] not in base_vlans[e["mac"]]:
                    vlan_chg[e["mac"]].append((t, e["vlan"], e["port"]))
        ref_moves = 0
        prev = {}
        for t, d in ref:
            for e in d.get("fdb") or []:
                k = (e["mac"], e["vlan"])
                if k in prev and prev[k] != e["port"]:
                    ref_moves += 1
                prev[k] = e["port"]
        if moves:
            ts = [x[0] for h in moves.values() for x in h]
            ports = Counter(names.get((s, str(p)), f"port{p}") for h in moves.values()
                            for _, a, b in h for p in (a, b))
            n = sum(len(h) for h in moves.values())
            acc.add("mac_move", "event", s, None, value=n, baseline=ref_moves, t_first=min(ts),
                    t_last=max(ts), count=n, severity=_gate(1.0 if n >= 6 else 0.5, ref_moves > 0),
                    unstable_in_reference=ref_moves > 0 or None,
                    macs=len(moves), ports=dict(ports.most_common(4)),
                    owners=sorted({mac_owner.get(m) for m in moves if mac_owner.get(m)}))
        for m, h in vlan_chg.items():
            port = names.get((s, str(h[-1][2])), f"port{h[-1][2]}")
            acc.add("mac_vlan_changed", "state", s, port, value=h[-1][1],
                    baseline=sorted(base_vlans[m]), t_first=h[0][0], t_last=h[-1][0],
                    count=len(h), severity=0.9 if len(h) >= 2 else 0.5,
                    mac=m, mac_owner=mac_owner.get(m))
        # MACs learned on an access port in the reference that vanish from the table.
        for (m, v), p in base.items():
            if present[m] == 0 and len(win) >= 3 and mac_owner.get(m) in inc.inv.hosts():
                port = names.get((s, str(p)), f"port{p}")
                info = inc.inv.iface_info(s, port) or {}
                if info.get("role") == "access":
                    # a MAC ageing out is a symptom at most: below the detection threshold
                    acc.add("mac_missing", "state", s, port, value=None, baseline=m,
                            t_first=win[0][0], t_last=win[-1][0], count=len(win),
                            severity=0.5, mac_owner=mac_owner.get(m), vlan=v)


def _mac_owners(inc):
    """MAC -> node, learnt from the routers' reference ARP tables and the inventory."""
    owners = {}
    for r, series in list(lab_series(inc, "router").items()) + list(lab_series(inc, "host").items()):
        for t, d in series:
            if not inc.is_ref(t):
                break
            for n in d.get("neigh") or []:
                o = inc.inv.owner(n.get("ip"))
                if o and n.get("mac"):
                    owners.setdefault(n["mac"], o[0])
    return owners


# ------------------------------------------------------------------ probes
def _probes(inc, acc):
    inv = inc.inv
    loops, stops = {}, defaultdict(list)
    for h, series in inc.snapshots("probe").items():
        ref, win = _split(series, inc)
        if not win:
            continue
        ref_fail = Counter(tgt for _, d in ref for tgt, ok in (d.get("ok") or {}).items()
                           if not ok)
        fails = defaultdict(list)
        n_snap = len(win)
        targets = set()
        for t, d in win:
            for tgt, ok in (d.get("ok") or {}).items():
                targets.add(tgt)
                if not ok:
                    fails[tgt].append(t)
        lost = {tgt: ts for tgt, ts in fails.items()
                if len(ts) > (ref_fail[tgt] / max(1, len(ref))) * n_snap + 0.5}
        if lost:
            hn = inv.host_net(h) if inv.kind(h) == "host" else None
            gw = (inv.nodes.get(h) or {}).get("gw")
            cats = Counter()
            for tgt in lost:
                try:
                    a = ipaddress.ip_address(tgt)
                except ValueError:
                    continue
                if tgt == gw:
                    cats["gateway"] += 1
                elif hn is not None and a in hn:
                    cats["on_subnet"] += 1
                elif inv.owner(tgt) and inv.is_external(inv.owner(tgt)[0]):
                    cats["external"] += 1
                else:
                    cats["off_subnet"] += 1
            ts = sorted(t for v in lost.values() for t in v)
            n_fail = sum(len(v) for v in lost.values())
            polls = len(set(ts))
            frac = n_fail / max(1, n_snap * max(1, len(targets)))
            # loss must show in at least two polls to count; one bad poll is noise
            sev = 1.0 if (n_fail >= 3 and polls >= 2) else 0.4
            acc.add("probe_loss", "probe", h, (inv.nodes.get(h) or {}).get("iface"),
                    value=round(frac, 3), baseline=0.0, t_first=ts[0], t_last=ts[-1],
                    count=n_fail, severity=sev, node=f"dev:{h}",
                    lost={tgt: len(v) for tgt, v in sorted(lost.items())},
                    lost_owner=sorted({inv.owner(t)[0] for t in lost if inv.owner(t)}),
                    categories=dict(cats), targets=len(targets), snapshots=n_snap, polls=polls)
        # traceroutes on loss
        for t, d in win:
            tr = d.get("traceroute")
            if not tr:
                continue
            hops = [x for x in tr.get("hops", [])]
            real = [x for x in hops if x and x != "*"]
            if len(real) != len(set(real)) and len(real) >= 3:
                rep = [x for x, c in Counter(real).items() if c > 1]
                loops.setdefault(tr["dst"], (t, h, rep, hops))
            elif real:
                o = inv.owner(real[-1])
                if o and o[0] != (inv.owner(tr["dst"]) or (None,))[0]:
                    stops[o].append((t, h, tr["dst"]))
    for dst, (t, h, rep, hops) in loops.items():
        devs = sorted({inv.owner(x)[0] for x in rep if inv.owner(x)})
        acc.add("path_loop", "probe", h, None, value=dst, t_first=t, t_last=t,
                severity=1.0, node=f"dev:{h}", repeated_hops=rep, hop_devices=devs,
                hops=hops)
    for (dev, iface), hs in stops.items():
        if len(hs) < 2:
            continue
        ts = [x[0] for x in hs]
        acc.add("path_stops_at", "probe", dev, iface, value=len(hs), t_first=min(ts),
                t_last=max(ts), count=len(hs), severity=0.6,
                src_hosts=sorted({x[1] for x in hs}),
                dsts=sorted({x[2] for x in hs})[:6])


# ------------------------------------------------------------------ FRR logs
RE_ADJ = re.compile(r"AdjChg: Nbr (\S+), NbrIP (\S+) .* on (\w[\w.-]*)(?::\S+)?: (\S+) -> (\S+)")
RE_MTU = re.compile(r"Neighbor (\S+) MTU (\d+) is larger than \[([\w.-]+)(?::[^\]]*)?\]'s MTU (\d+)")
RE_HELLO = re.compile(r"Packet (\S+) \[Hello:RECV\]: (HelloInterval|RouterDeadInterval|NetworkMask) "
                      r"mismatch(?: on ([\w.-]+)(?::\S*)?)?(?:.*?\((?:expected|configured prefix length is) "
                      r"(\d+)(?:,| but)?.*? (?:received|indicates) (\d+))?")
RE_AREA = re.compile(r"interface ([\w.-]+)(?::\S+)?: ospf_read invalid Area ID (\S+)")
RE_NOIF = re.compile(r"Packet from \[(\S+)\] received on link (\S+) but no ospf_interface")
RE_BGP_ADJ = re.compile(r"%ADJCHANGE: neighbor (\S+?)(?:\(\S*\))?(?: \([^)]*\))? in vrf \S+ (Up|Down)\s*(.*)")
RE_BGP_NOTIF = re.compile(r"%NOTIFICATION(?:\(\w+\))?: (sent to|received from) neighbor (\S+?)(?:\(\S*\))? "
                          r"(\d+)/(\d+) \(([^)]*)\)")
RE_BAD_OPEN = re.compile(r"(\S+) bad OPEN, remote AS is (\d+), expected (\d+)")


def _logs(inc, acc):
    inv = inc.inv
    groups = defaultdict(list)  # (signal, device, iface, key) -> [(t, detail)]
    for t, node, lines in inc.logs():
        if inc.is_ref(t):
            continue
        for line in lines:
            m = RE_MTU.search(line)
            if m:
                groups[("log_ospf_mtu_mismatch", node, m.group(3), m.group(1))].append(
                    (t, {"local_mtu": int(m.group(4)), "neighbor_mtu": int(m.group(2)),
                         "neighbor_rid": m.group(1)}))
                continue
            m = RE_HELLO.search(line)
            if m:
                sig = {"HelloInterval": "log_ospf_hello_mismatch",
                       "RouterDeadInterval": "log_ospf_dead_mismatch",
                       "NetworkMask": "log_ospf_netmask_mismatch"}[m.group(2)]
                det = {"neighbor_rid": m.group(1)}
                if m.group(4):
                    det.update(expected=int(m.group(4)), received=int(m.group(5)))
                groups[(sig, node, m.group(3), m.group(1))].append((t, det))
                continue
            m = RE_AREA.search(line)
            if m:
                groups[("log_ospf_area_mismatch", node, m.group(1), m.group(2))].append(
                    (t, {"area_in_packet": m.group(2)}))
                continue
            m = RE_NOIF.search(line)
            if m:
                groups[("log_ospf_no_interface", node, m.group(2).split(":")[0], m.group(1))].append(
                    (t, {"src_ip": m.group(1)}))
                continue
            m = RE_ADJ.search(line)
            if m:
                groups[("log_ospf_adjchg", node, m.group(3), m.group(1))].append(
                    (t, {"from": m.group(4), "to": m.group(5), "neighbor_rid": m.group(1)}))
                continue
            m = RE_BAD_OPEN.search(line)
            if m:
                groups[("log_bgp_bad_open", node, None, m.group(1))].append(
                    (t, {"neighbor_ip": m.group(1), "remote_as": int(m.group(2)),
                         "expected_as": int(m.group(3))}))
                continue
            m = RE_BGP_NOTIF.search(line)
            if m:
                groups[("log_bgp_notification", node, None, m.group(2))].append(
                    (t, {"direction": "sent" if m.group(1) == "sent to" else "received",
                         "neighbor_ip": m.group(2), "code": f"{m.group(3)}/{m.group(4)}",
                         "reason": m.group(5)}))
                continue
            m = RE_BGP_ADJ.search(line)
            if m:
                groups[("log_bgp_adjchange", node, None, m.group(1))].append(
                    (t, {"neighbor_ip": m.group(1), "to": m.group(2),
                         "reason": m.group(3).strip()}))
                continue
            groups[("log_other", node, None, None)].append((t, {}))
    sev = {"log_ospf_mtu_mismatch": 1.0, "log_ospf_hello_mismatch": 1.0,
           "log_ospf_dead_mismatch": 1.0, "log_ospf_netmask_mismatch": 1.0,
           "log_ospf_area_mismatch": 1.0, "log_ospf_no_interface": 0.9,
           "log_ospf_adjchg": 0.6, "log_bgp_adjchange": 0.8, "log_bgp_notification": 0.9,
           "log_bgp_bad_open": 1.0, "log_other": 0.1}
    for (sig, node, iface, key), h in groups.items():
        ts = [t for t, _ in h]
        det = {}
        if sig == "log_ospf_adjchg":
            det["to_states"] = dict(Counter(d["to"] for _, d in h))
            det["neighbor_rid"] = key
            peer = inv.owner(key)
        elif sig == "log_other":
            peer = None
        else:
            det = dict(h[-1][1])
            if sig.startswith("log_bgp"):
                det["directions"] = sorted({d.get("direction") for _, d in h if d.get("direction")})
                det["reasons"] = sorted({d.get("reason") for _, d in h if d.get("reason")})[:4]
            peer = inv.owner(key) if key else None
        value = {"log_ospf_mtu_mismatch": det.get("local_mtu"),
                 "log_ospf_area_mismatch": det.get("area_in_packet")}.get(sig, len(h))
        acc.add(sig, "log", node, iface, value=value, t_first=min(ts), t_last=max(ts),
                count=len(h), severity=sev[sig] if (sig != "log_ospf_adjchg" or len(h) >= 1) else 0.3,
                peer=peer[0] if peer else None, **det)


# ------------------------------------------------------------------ controller
def _parallel_seen(link, rev, win, miss, sw_pair):
    """True if another link between the same two switches is seen whenever this one is missing."""
    seen_any = set().union(*[s for _, s in win]) if win else set()
    for other in seen_any:
        if sw_pair(other) != sw_pair(link) or other in (link, rev):
            continue
        if all(other in s for t, s in win if t in miss):
            return True
    return False


def _controller(inc, acc):
    inv = inc.inv
    names = inc.port_names()

    def pname(sw, port):
        return names.get((sw, str(port)), f"port{port}")

    ev = defaultdict(list)
    ref_ev = Counter()
    for r in inc.ctrl_kind("port_status"):
        if inc.is_ref(r["t"]):
            sw = inv.dpid_to_sw.get(r.get("dpid"))
            if sw:
                ref_ev[(sw, r.get("name") or pname(sw, r.get("port")))] += 1
            continue
        sw = inv.dpid_to_sw.get(r.get("dpid"))
        if sw:
            ev[(sw, r.get("name") or pname(sw, r.get("port")))].append(r)
    for (sw, port), h in ev.items():
        downs = sum(1 for x in h if x.get("link_down"))
        adm = sum(1 for x in h if x.get("admin_down"))
        peer = inv.peer_of(sw, port)[0]
        acc.add("of_port_event", "event", sw, port, value=len(h), baseline=ref_ev[(sw, port)],
                t_first=h[0]["t"], t_last=h[-1]["t"], count=len(h),
                severity=_gate(1.0 if downs or adm else 0.5, ref_ev[(sw, port)] > 0),
                unstable_in_reference=ref_ev[(sw, port)] > 0 or None, peer=peer, link_down=downs,
                admin_down=adm, blocked=sum(1 for x in h if x.get("blocked")),
                reasons=dict(Counter(x.get("reason") for x in h)))

    # LLDP: links seen in the reference that go missing, or stay one-way.
    lldp = [(r["t"], {(tuple(l["src"]), tuple(l["dst"])) for l in r.get("links", [])})
            for r in inc.ctrl_kind("lldp")]
    ref_polls = [s for t, s in lldp if inc.is_ref(t)]
    ref_links = set().union(*ref_polls[-2:]) if ref_polls else set()
    win = [(t, s) for t, s in lldp if not inc.is_ref(t)]

    def sw_pair(link):
        return tuple(sorted((link[0][0], link[1][0])))
    done = set()
    for link in sorted(ref_links):
        miss = [t for t, s in win if link not in s]
        if len(miss) < 2:
            continue
        rev = (link[1], link[0])
        rev_miss = [t for t, s in win if rev not in s]
        (sd, sp), (dd, dp) = link
        a = (inv.dpid_to_sw.get(sd), pname(inv.dpid_to_sw.get(sd), sp))
        b = (inv.dpid_to_sw.get(dd), pname(inv.dpid_to_sw.get(dd), dp))
        key = tuple(sorted([a, b]))
        if rev in ref_links and len(rev_miss) < 2:
            # a->b missing while b->a still seen: frames from a no longer arrive at b
            acc.add("lldp_unidirectional", "topology", b[0], b[1], value=f"{a[0]}->{b[0]} lost",
                    t_first=miss[0], t_last=miss[-1], count=len(miss), severity=1.0,
                    peer=a[0], lost_from=list(a), still_seen=f"{b[0]}->{a[0]}")
        elif key not in done and _parallel_seen(link, rev, win, miss, sw_pair):
            # another trunk between the same switches took over: RSTP moved, not a cut
            done.add(key)
            acc.add("lldp_path_changed", "topology", a[0], a[1], value=f"{a[0]}<->{b[0]}",
                    t_first=miss[0], t_last=miss[-1], count=len(miss), severity=0.3,
                    peer=b[0], peer_port=b[1], node=f"if:{a[0]}:{a[1]}")
        elif key not in done:
            done.add(key)
            acc.add("lldp_link_lost", "topology", a[0], a[1], value=f"{a[0]}<->{b[0]}",
                    t_first=miss[0], t_last=miss[-1], count=len(miss), severity=0.8,
                    peer=b[0], peer_port=b[1], node=f"if:{a[0]}:{a[1]}")

    # Port counters.
    series = defaultdict(list)
    for r in inc.ctrl_kind("port_stats"):
        sw = inv.dpid_to_sw.get(r.get("dpid"))
        if not sw:
            continue
        for p in r.get("ports", []):
            series[(sw, p.get("name") or pname(sw, p["port"]))].append((r["t"], p))
    for (sw, port), s in series.items():
        ref = [(t, p) for t, p in s if inc.is_ref(t)]
        win = [(t, p) for t, p in s if not inc.is_ref(t)]
        if len(ref) < 2 or len(win) < 2:
            continue
        seq_w = [ref[-1]] + win
        peer = inv.peer_of(sw, port)[0]
        for sig, keys in (("sw_port_drops", ("rx_drop", "tx_drop")),
                          ("sw_port_errors", ("rx_err", "tx_err"))):
            for k in keys:
                dr = _counter_delta(ref, (k,))
                dw = _counter_delta(seq_w, (k,))
                tot = sum(x[1] for x in dw)
                rate_r = sum(x[1] for x in dr) / max(1, len(dr))
                if tot >= 5 and tot / max(1, len(dw)) > 3 * rate_r + 1:
                    hits = [x for x in dw if x[1] > 0]
                    acc.add(sig, "counter", sw, port, value=tot, baseline=round(rate_r, 2),
                            t_first=hits[0][0], t_last=hits[-1][0], count=len(hits),
                            severity=0.7, peer=peer, counter=k)
        for k in ("rx_pkts", "tx_pkts"):
            dr = _counter_delta(ref, (k,))
            dw = _counter_delta(seq_w, (k,))
            rr = sum(x[2] for x in dr) / max(1, len(dr))
            mx = max(dw, key=lambda x: x[2])
            if mx[2] > 10 * rr + 100:
                acc.add("sw_port_rate_spike", "counter", sw, port, value=round(mx[2], 1),
                        baseline=round(rr, 1), t_first=mx[0], t_last=mx[0],
                        count=sum(1 for x in dw if x[2] > 10 * rr + 100), severity=0.4,
                        peer=peer, counter=k)
        dr = _counter_delta(ref, ("rx_pkts",))
        dw = _counter_delta(seq_w, ("rx_pkts",))
        rr = sum(x[2] for x in dr) / max(1, len(dr))
        stopped = [x for x in dw if x[1] == 0]
        low = [x for x in dw if x[2] < 0.3 * rr]
        if rr > 0.5 and len(stopped) >= 2 and (sw, port) not in ev:
            acc.add("sw_port_rx_stopped", "counter", sw, port, value=0, baseline=round(rr, 2),
                    t_first=stopped[0][0], t_last=stopped[-1][0], count=len(stopped),
                    severity=0.6, peer=peer, counter="rx_pkts")
        elif rr > 0.3 and len(low) >= 3 and (sw, port) not in ev:
            acc.add("sw_port_rx_collapse", "counter", sw, port,
                    value=round(sum(x[2] for x in low) / len(low), 2), baseline=round(rr, 2),
                    t_first=low[0][0], t_last=low[-1][0], count=len(low), severity=0.5,
                    peer=peer, counter="rx_pkts")

    # Flows added or removed against the reference.
    def fkey(f):
        return (f.get("table"), f.get("priority"), f.get("cookie"),
                tuple(sorted((k, str(v)) for k, v in (f.get("match") or {}).items())))
    fl = defaultdict(list)
    for r in inc.ctrl_kind("flow_stats"):
        sw = inv.dpid_to_sw.get(r.get("dpid"))
        if sw:
            fl[sw].append((r["t"], {fkey(f): f for f in r.get("flows", [])}))
    for sw, s in fl.items():
        ref = [x for x in s if inc.is_ref(x[0])]
        win = [x for x in s if not inc.is_ref(x[0])]
        if not ref or not win:
            continue
        base = set().union(*[set(d) for _, d in ref])
        added = defaultdict(list)
        for t, d in win:
            for k, f in d.items():
                if k not in base:
                    added[k].append((t, f))
        for k, h in added.items():
            f = h[-1][1]
            match = f.get("match") or {}
            dst = match.get("ipv4_dst") or match.get("nw_dst")
            victim = inc.inv.owner(dst) if dst else None
            port = (inc.inv.nodes.get(victim[0]) or {}).get("sw_port") if victim else None
            pk = [x[1].get("packets", 0) for x in h]
            acc.add("flow_added", "config_diff", sw, port if port and
                    (inc.inv.nodes.get(victim[0]) or {}).get("sw") == sw else None,
                    value={"priority": f.get("priority"), "match": match},
                    t_first=h[0][0], t_last=h[-1][0], count=len(h),
                    severity=1.0 if (f.get("priority") or 0) > 1000 else 0.6,
                    packets=max(pk) - min(pk) if pk else 0, cookie=f.get("cookie"),
                    victim=victim[0] if victim else None)
        removed = base - set().union(*[set(d) for _, d in win])
        for k in removed:
            acc.add("flow_removed", "config_diff", sw, None, value={"priority": k[1]},
                    t_first=win[0][0], t_last=win[-1][0], count=len(win), severity=0.5)

    # Packet-in rate.
    pin = defaultdict(list)
    for r in inc.ctrl_kind("packet_in"):
        for dpid, n in (r.get("counts") or {}).items():
            sw = inv.dpid_to_sw.get(int(dpid))
            if sw:
                pin[sw].append((r["t"], n))
    for sw, s in pin.items():
        ref = [n for t, n in s if inc.is_ref(t)]
        win = [(t, n) for t, n in s if not inc.is_ref(t)]
        rr = sum(ref) / max(1, len(ref))
        big = [(t, n) for t, n in win if n > 10 * rr + 50]
        if big:
            acc.add("packet_in_spike", "counter", sw, None, value=max(n for _, n in big),
                    baseline=round(rr, 1), t_first=big[0][0], t_last=big[-1][0],
                    count=len(big), severity=0.7)


# ------------------------------------------------------------------ entry point
def compile_incident(inc):
    """Return {"incident_id", "topology", "window", "evidence", "graph", "stats"}."""
    acc = _Acc(inc)
    mac_owner = _mac_owners(inc)
    _routers(inc, acc, mac_owner)
    _hosts(inc, acc, mac_owner)
    _switches(inc, acc, mac_owner)
    _probes(inc, acc)
    _logs(inc, acc)
    _controller(inc, acc)
    evidence = acc.finish()
    graph = build_graph(inc)
    nodes = {n["id"] for n in graph["nodes"]}
    for e in evidence:
        if e["node"] not in nodes:
            # keep the reference but say it is not in the static graph
            e["node_in_graph"] = False
    raw_records = len(inc.samples) + len(inc.ctrl)
    return {
        "incident_id": inc.id,
        "topology": inc.topology,
        "window": {"record_start": inc.t0, "ref_end": inc.ref_end, "end": inc.t_end},
        "evidence": evidence,
        "graph": graph,
        "stats": {"raw_records": raw_records, "evidence_records": len(evidence),
                  "controller_records": len(inc.ctrl)},
    }


PERSIST_EXEMPT_KINDS = {"config_diff", "log", "route"}


def detection(evidence, threshold=0.6, min_records=1, with_record=False):
    """(detected, t_detect): an incident opens at the first record that crosses
    the threshold and persists (seen in at least two samples), except config
    diffs, routes and protocol log messages, which count at once. Records
    marked unstable_in_reference never cross the threshold (see _gate)."""
    hits = [e for e in evidence if e["severity"] >= threshold and e["signal"] != "log_other"
            and (e.get("count", 1) >= 2 or e["kind"] in PERSIST_EXEMPT_KINDS)]
    if len(hits) < min_records:
        return (False, None, None) if with_record else (False, None)
    first = min(hits, key=lambda e: (e["t_first"], e["id"]))
    if with_record:
        return True, first["t_first"], first
    return True, first["t_first"]


def describe(e):
    """'E07 ospf_neighbor_state core1:eth2', the record that opened the incident."""
    if not e:
        return ""
    where = e.get("device") or ""
    if e.get("iface"):
        where += f":{e['iface']}"
    return f"{e['id']} {e['signal']} {where}".strip()
