"""Evidence from the OpenFlow controller: port events, LLDP links, port counters,
flow tables and packet-in rates."""
from collections import Counter, defaultdict

from .records import counter_delta, counter_rise, gate, rate_spike, rx_stopped


def controller(inc, acc):
    names = inc.port_names()

    def pname(sw, port):
        return names.get((sw, str(port)), f"port{port}")

    changed = _port_events(inc, acc, pname)
    _lldp_links(inc, acc, pname)
    _port_counters(inc, acc, pname, changed)
    _flows(inc, acc)
    _packet_ins(inc, acc)


def _port_events(inc, acc, pname):
    inv = inc.inv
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
                severity=gate(1.0 if downs or adm else 0.5, ref_ev[(sw, port)] > 0),
                unstable_in_reference=ref_ev[(sw, port)] > 0 or None, peer=peer, link_down=downs,
                admin_down=adm, blocked=sum(1 for x in h if x.get("blocked")),
                reasons=dict(Counter(x.get("reason") for x in h)))
    return set(ev)


def _switch_pair(link):
    return tuple(sorted((link[0][0], link[1][0])))


def _parallel_seen(link, rev, win, miss):
    """True if another link between the same two switches is seen whenever this one is missing."""
    seen_any = set().union(*[s for _, s in win]) if win else set()
    for other in seen_any:
        if _switch_pair(other) != _switch_pair(link) or other in (link, rev):
            continue
        if all(other in s for t, s in win if t in miss):
            return True
    return False


def _lldp_links(inc, acc, pname):
    """Links seen in the reference that go missing, or stay one-way. Switches that are not in
    the topology (Open vSwitch announces a random ID until ours is set) are ignored."""
    inv = inc.inv
    lldp = [(r["t"], {(tuple(l["src"]), tuple(l["dst"])) for l in r.get("links", [])
                       if l["src"][0] in inv.dpid_to_sw and l["dst"][0] in inv.dpid_to_sw})
            for r in inc.ctrl_kind("lldp")]
    ref_polls = [s for t, s in lldp if inc.is_ref(t)]
    ref_links = set().union(*ref_polls[-2:]) if ref_polls else set()
    win = [(t, s) for t, s in lldp if not inc.is_ref(t)]
    done = set()
    for link in sorted(ref_links):
        miss = [t for t, s in win if link not in s]
        if len(miss) < 2:
            continue
        rev = (link[1], link[0])
        rev_miss = [t for t, s in win if rev not in s]
        (sd, sp), (dd, dp) = link
        a = (inv.dpid_to_sw[sd], pname(inv.dpid_to_sw[sd], sp))
        b = (inv.dpid_to_sw[dd], pname(inv.dpid_to_sw[dd], dp))
        key = tuple(sorted([a, b]))
        if rev in ref_links and len(rev_miss) < 2:
            # a->b missing while b->a still seen: frames from a no longer arrive at b
            acc.add("lldp_unidirectional", "topology", b[0], b[1], value=f"{a[0]}->{b[0]} lost",
                    t_first=miss[0], t_last=miss[-1], count=len(miss), severity=1.0,
                    peer=a[0], lost_from=list(a), still_seen=f"{b[0]}->{a[0]}")
        elif key not in done and _parallel_seen(link, rev, win, miss):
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


def _port_counters(inc, acc, pname, changed):
    """changed: ports with OpenFlow port events, whose silence needs no record of its own."""
    inv = inc.inv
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
        win = [ref[-1]] + win
        peer = inv.peer_of(sw, port)[0]
        for sig, counters in (("sw_port_drops", ("rx_drop", "tx_drop")),
                              ("sw_port_errors", ("rx_err", "tx_err"))):
            for k in counters:
                rise = counter_rise(ref, win, (k,))
                if rise:
                    acc.add(sig, "counter", sw, port, **rise, severity=0.7, peer=peer, counter=k)
        for k in ("rx_pkts", "tx_pkts"):
            spike = rate_spike(ref, win, (k,), factor=10, floor=100)
            if spike:
                acc.add("sw_port_rate_spike", "counter", sw, port, **spike, severity=0.4, peer=peer, counter=k)
        if (sw, port) in changed:
            continue
        stopped = rx_stopped(ref, win, ("rx_pkts",))
        if stopped:
            acc.add("sw_port_rx_stopped", "counter", sw, port, **stopped, severity=0.6, peer=peer,
                    counter="rx_pkts")
            continue
        before, after = counter_delta(ref, ("rx_pkts",)), counter_delta(win, ("rx_pkts",))
        rate = sum(x[2] for x in before) / max(1, len(before))
        low = [x for x in after if x[2] < 0.3 * rate]
        if rate > 0.3 and len(low) >= 3:
            acc.add("sw_port_rx_collapse", "counter", sw, port,
                    value=round(sum(x[2] for x in low) / len(low), 2), baseline=round(rate, 2),
                    t_first=low[0][0], t_last=low[-1][0], count=len(low), severity=0.5,
                    peer=peer, counter="rx_pkts")


def _flow_key(f):
    return (f.get("table"), f.get("priority"), f.get("cookie"),
            tuple(sorted((k, str(v)) for k, v in (f.get("match") or {}).items())))


def _flows(inc, acc):
    """Flows added or removed against the reference."""
    inv = inc.inv
    fl = defaultdict(list)
    for r in inc.ctrl_kind("flow_stats"):
        sw = inv.dpid_to_sw.get(r.get("dpid"))
        if sw:
            fl[sw].append((r["t"], {_flow_key(f): f for f in r.get("flows", [])}))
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
            victim = inv.owner(dst) if dst else None
            port = (inv.nodes.get(victim[0]) or {}).get("sw_port") if victim else None
            pk = [x[1].get("packets", 0) for x in h]
            acc.add("flow_added", "config_diff", sw, port if port and
                    (inv.nodes.get(victim[0]) or {}).get("sw") == sw else None,
                    value={"priority": f.get("priority"), "match": match},
                    t_first=h[0][0], t_last=h[-1][0], count=len(h),
                    severity=1.0 if (f.get("priority") or 0) > 1000 else 0.6,
                    packets=max(pk) - min(pk) if pk else 0, cookie=f.get("cookie"),
                    victim=victim[0] if victim else None)
        removed = base - set().union(*[set(d) for _, d in win])
        for k in removed:
            acc.add("flow_removed", "config_diff", sw, None, value={"priority": k[1]},
                    t_first=win[0][0], t_last=win[-1][0], count=len(win), severity=0.5)


def _packet_ins(inc, acc):
    inv = inc.inv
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
