"""Evidence from router and host snapshots: OSPF and BGP neighbours, routes, links, ARP."""
from collections import Counter, defaultdict

from .records import (counter_rise, end_of_ref, gate, is_full, lab_series, rate_spike, rx_stopped,
                      split_series)


def routers(inc, acc, mac_owner):
    for r, series in lab_series(inc, "router").items():
        ref, win = split_series(series, inc)
        if not ref or not win:
            continue
        _ospf(inc, acc, r, ref, win)
        _bgp(inc, acc, r, ref, win)
        _routes(inc, acc, r, ref, win)
        _links(inc, acc, r, ref, win)
        _arp(inc, acc, r, ref, win, mac_owner)


def hosts(inc, acc, mac_owner):
    """Host ARP tables (src "host"); absent in recordings made before Dec 25."""
    for h, series in lab_series(inc, "host").items():
        ref, win = split_series(series, inc)
        if ref and win:
            _arp(inc, acc, h, ref, win, mac_owner)


def mac_owners(inc):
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


def _ospf(inc, acc, r, ref, win):
    base = {}
    for t, d in end_of_ref(ref):
        for n in d.get("ospf") or []:
            if is_full(n.get("state")):
                base[(n.get("iface"), n.get("rid"))] = n.get("addr")
    # neighbours that were not steadily Full through the reference window
    unsteady = set()
    for k in base:
        for t, d in ref:
            cur = {(n.get("iface"), n.get("rid")): n for n in d.get("ospf") or []}
            if k not in cur or not is_full(cur[k].get("state")):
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
        bad = [(t, s) for t, s in h if not is_full(s)]
        if not bad:
            continue
        states = [s.split("/")[0] for _, s in bad]
        trans = sum(1 for a, b in zip(h, h[1:]) if is_full(a[1]) != is_full(b[1]))
        peer = inc.inv.owner(base[(iface, rid)])
        acc.add("ospf_neighbor_state", "state", r, iface,
                value=Counter(states).most_common(1)[0][0], baseline="Full",
                t_first=bad[0][0], t_last=bad[-1][0], count=len(bad),
                severity=gate(1.0 if len(bad) >= 2 else 0.6, (iface, rid) in unsteady),
                unstable_in_reference=(iface, rid) in unsteady or None,
                node=f"ospf:{'-'.join(sorted([r, peer[0]]))}" if peer else None,
                peer=peer[0] if peer else None, neighbor_rid=rid,
                states=sorted(set(states)), transitions=trans,
                recovered=is_full(h[-1][1]))
    for (iface, rid), h in seen_new.items():
        acc.add("ospf_neighbor_new", "state", r, iface, value=h[-1][1],
                t_first=h[0][0], t_last=h[-1][0], count=len(h), severity=0.6,
                neighbor_rid=rid)


def _bgp(inc, acc, r, ref, win):
    base = {}
    for t, d in end_of_ref(ref):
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
                count=sum(v[2] for v in withdrawn.values()), severity=gate(0.5, unsteady),
                prefixes=sorted(withdrawn), unstable_in_reference=unsteady or None)
    if nh_changed:
        ts = [v[0] for v in nh_changed.values()]
        acc.add("route_nexthop_changed", "route", r, None, value=len(nh_changed),
                t_first=min(ts), t_last=max(v[1] for v in nh_changed.values()),
                count=sum(v[2] for v in nh_changed.values()), severity=gate(0.5, unsteady),
                prefixes=sorted(nh_changed), unstable_in_reference=unsteady or None)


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
        seq = [(ref_links[-1][0], b)] + h
        states = [bool(x.get("up") and x.get("lower_up")) for _, x in seq]
        flip_t = [seq[k + 1][0] for k in range(len(states) - 1) if states[k] != states[k + 1]]
        if len(flip_t) >= 3:
            acc.add("link_flaps", "event", r, iface, value=len(flip_t), baseline=0,
                    t_first=flip_t[0], t_last=flip_t[-1], count=len(flip_t), severity=1.0, peer=peer)
        _link_counters(acc, r, iface, ref_links, win_links, peer, down=bool(adm or car))


def _link_counters(acc, r, iface, ref_links, win_links, peer, down):
    ref = [(t, L[iface]) for t, L in ref_links if L.get(iface)]
    win = [(t, L[iface]) for t, L in [ref_links[-1]] + win_links if L.get(iface)]
    for sig, paths in (("if_errors", (("rx", "errors"), ("tx", "errors"),
                                      ("rx", "over_errors"), ("tx", "carrier_errors"))),
                       ("if_drops", (("rx", "dropped"), ("tx", "dropped")))):
        for path in paths:
            rise = counter_rise(ref, win, path)
            if rise:
                acc.add(sig, "counter", r, iface, **rise, severity=0.7, peer=peer, counter="_".join(path))
    spike = rate_spike(ref, win, ("rx", "packets"), factor=5, floor=50)
    if spike:
        acc.add("if_rate_spike", "counter", r, iface, **spike, severity=0.3, peer=peer, counter="rx_pps")
    stopped = rx_stopped(ref, win, ("rx", "packets"))
    if stopped and not down:
        acc.add("if_rx_stopped", "counter", r, iface, **stopped, severity=0.7, peer=peer, counter="rx_pps")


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
                severity=gate(1.0 if len(h) >= 2 else 0.6, ip in unsteady), ip=ip,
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
