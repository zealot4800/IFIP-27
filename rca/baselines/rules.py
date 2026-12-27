"""Rule-based expert system baseline: a decision tree over evidence records.

The rules encode an operator runbook, most specific evidence first:
config diffs and protocol mismatch messages, then link state, then routing
protocol state, then routes and ARP, then L2 symptoms, then probe patterns.
Each rule names the location from the record that fired it; the graph
heuristic fills the rest of the top-3.

Output per incident:
  {"type", "layer", "devices": [...], "ifaces": ["dev:if", ...],
   "rule": name, "evidence": [ids], "detected": bool, "t_detect": t}
"""
from collections import Counter, defaultdict

from ..evidence import describe, detection
from ..graph import rank_locations
from ..incident import root_layer


class _Ev:
    def __init__(self, evidence):
        self.all = evidence
        self.by = defaultdict(list)
        for e in evidence:
            self.by[e["signal"]].append(e)

    def get(self, *signals, min_sev=0.0):
        out = []
        for s in signals:
            out += [e for e in self.by.get(s, []) if e["severity"] >= min_sev]
        return out


def _out_iface(inv, dev, nh):
    """The router interface whose subnet holds the next hop."""
    import ipaddress
    try:
        a = ipaddress.ip_address(nh)
    except (TypeError, ValueError):
        return None
    for i, x in ((inv.nodes.get(dev) or {}).get("ifaces") or {}).items():
        if x.get("ip") and a in ipaddress.ip_interface(x["ip"]).network:
            return i
    return None


def _peer_end(inv, dev, iface):
    p, pi = inv.peer_of(dev, iface)
    return (p, pi) if p else (None, None)


def classify(inc, compiled, threshold=0.6):
    ev = _Ev(compiled["evidence"])
    inv = inc.inv
    detected, t_det, opener = detection(compiled["evidence"], threshold, with_record=True)
    res = {"type": "normal", "devices": [], "ifaces": [], "rule": "quiet",
           "evidence": [], "detected": detected, "t_detect": t_det,
           "detect_by": describe(opener)}
    if not detected:
        res["layer"] = "-"
        return res

    picks = []  # (device, iface) best first, from the rule that fired

    def done(ftype, rule, recs, locs):
        res.update(type=ftype, rule=rule, evidence=[e["id"] for e in recs][:8])
        for d, i in locs:
            if d and (d, i) not in picks:
                picks.append((d, i))
        return True

    def fire():
        # 1. SDN: a new high-priority flow on a switch
        fl = [e for e in ev.get("flow_added") if (e["value"] or {}).get("priority", 0) > 1000]
        if fl:
            return done("bad_flow_rule", "new high-priority flow", fl,
                        [(e["device"], e["iface"]) for e in fl])
        # 2. MTU: a changed MTU, or FRR's DBD MTU message (printed by the smaller end)
        mtu = [e for e in ev.get("mtu") if inv.kind(e["device"]) == "router"]
        mlog = ev.get("log_ospf_mtu_mismatch")
        if mtu or mlog:
            return done("mtu_mismatch", "MTU differs", mtu + mlog,
                        [(e["device"], e["iface"]) for e in mtu + mlog])
        # 3. OSPF hello/dead mismatch: the end whose own setting is off-default
        tl = ev.get("log_ospf_hello_mismatch", "log_ospf_dead_mismatch")
        if tl:
            dflt = {"log_ospf_hello_mismatch": inv.inv.get("ospf", {}).get("hello"),
                    "log_ospf_dead_mismatch": inv.inv.get("ospf", {}).get("dead")}
            locs = []
            for e in tl:
                d = e.get("detail") or {}
                exp, rcv = d.get("expected"), d.get("received")
                me = (e["device"], e["iface"])
                other = _peer_end(inv, *me)
                if exp is not None and exp != dflt[e["signal"]]:
                    locs.insert(0, me)
                elif rcv is not None and rcv != dflt[e["signal"]]:
                    locs.insert(0, other)
                else:
                    locs += [other, me]
            return done("ospf_timer_mismatch", "hello/dead mismatch", tl, locs)
        # 4. OSPF area mismatch: the end that receives backbone packets is off-area
        al = ev.get("log_ospf_area_mismatch")
        if al:
            locs = []
            for e in al:
                me = (e["device"], e["iface"])
                if str(e["value"]) in ("0.0.0.0", "0"):
                    locs.insert(0, me)
                else:
                    locs.append(_peer_end(inv, *me))
            return done("ospf_area_mismatch", "area mismatch", al, locs)
        # 5. Addressing on a router link
        cc = [e for e in ev.get("route_connected_changed") if (e.get("detail") or {}).get("added")]
        nl = ev.get("log_ospf_no_interface", "log_ospf_netmask_mismatch")
        if cc or nl:
            locs = [(e["device"], (e.get("detail") or {}).get("out_iface")) for e in cc]
            locs += [_peer_end(inv, e["device"], e["iface"]) for e in nl]
            return done("ip_subnet_mismatch", "new connected subnet / no ospf_interface",
                        cc + nl, locs)
        # 6. Link flapping
        fl = ev.get("link_flaps")
        pe = [e for e in ev.get("of_port_event") if e["count"] >= 4]
        adj = [e for e in ev.get("ospf_neighbor_state")
               if (e.get("detail") or {}).get("transitions", 0) >= 3]
        alog = [e for e in ev.get("log_ospf_adjchg") if e["count"] >= 8]
        if fl or pe or adj or alog:
            adm = ev.get("link_admin_down")
            locs = [(e["device"], e["iface"]) for e in adm + fl]
            locs += [(e["device"], e["iface"]) for e in sorted(
                pe, key=lambda e: (-(e.get("detail") or {}).get("admin_down", 0), -e["count"]))]
            locs += [(e["device"], e["iface"]) for e in adj + alog]
            return done("link_flap", "repeated link/adjacency transitions",
                        fl + pe + adj + alog, locs)
        # 7. Link down
        adm = ev.get("link_admin_down")
        pd = [e for e in ev.get("of_port_event") if (e.get("detail") or {}).get("link_down")
              or (e.get("detail") or {}).get("admin_down")]
        car = ev.get("link_carrier_down")
        if adm or pd or car:
            locs = [(e["device"], e["iface"]) for e in adm]
            locs += [(e["device"], e["iface"]) for e in sorted(
                pd, key=lambda e: -(e.get("detail") or {}).get("admin_down", 0))]
            locs += [_peer_end(inv, e["device"], e["iface"]) for e in car]
            locs += [(e["device"], e["iface"]) for e in car]
            return done("link_down", "link down", adm + pd + car, locs)
        # 8. Unidirectional: LLDP one way, or OSPF Init on one side only
        ul = ev.get("lldp_unidirectional")
        if ul:
            return done("unidirectional_link", "LLDP seen one way", ul,
                        [(e["device"], e["iface"]) for e in ul])
        init = [e for e in ev.get("ospf_neighbor_state", min_sev=0.6)
                if "Init" in (e.get("detail") or {}).get("states", [])]
        if init:
            locs, unres = [], ev.get("arp_unresolved")
            for e in init:
                locs.append(_peer_end(inv, e["device"], e["iface"]))
            lossy = ev.get("probe_loss", min_sev=1.0) or unres or ev.get("if_rx_stopped")
            if lossy:
                return done("unidirectional_link", "OSPF Init one side + traffic loss",
                            init + unres, locs)
            return done("acl_drop", "OSPF Init one side, traffic fine (OSPF filtered)",
                        init, locs)
        # 9. BGP
        bc = ev.get("bgp_peer_config")
        bo = ev.get("log_bgp_bad_open")
        bn = ev.get("log_bgp_notification")
        bs = ev.get("bgp_peer_state", min_sev=0.6)
        if bc or bo or bn:
            sent = [e for e in bn if "sent" in (e.get("detail") or {}).get("directions", [])]
            locs = [(e["device"], None) for e in bc + bo + sent]
            locs += [(e["peer"], None) for e in bn if e not in sent and e.get("peer")]
            locs += [(e["device"], None) for e in bs if not inv.is_external(e["device"])]
            return done("bgp_session_failure", "BGP config/OPEN error", bc + bo + bn, locs)
        if bs:
            locs = [(e["device"], None) for e in sorted(
                bs, key=lambda e: inv.is_external(e["device"]))]
            return done("acl_drop", "BGP down without OPEN error (session filtered)", bs, locs)
        # 10. Routes
        bh = ev.get("route_blackhole")
        if bh:
            return done("static_route_blackhole", "blackhole route", bh,
                        [(e["device"], None) for e in bh])
        st = ev.get("route_static_added")
        lp = ev.get("path_loop")
        if lp or len(st) >= 2:
            locs = []
            for e in sorted(st, key=lambda e: (e["t_first"], e["device"])):
                nh = ((e.get("detail") or {}).get("nexthop") or [None])[0]
                locs.append((e["device"], _out_iface(inv, e["device"], nh)))
            locs += [(d, None) for e in lp for d in (e.get("detail") or {}).get("hop_devices", [])]
            return done("routing_loop", "looping traceroute / mutual static routes", st + lp, locs)
        # 11. ARP
        wa = [e for e in ev.get("arp_mac_changed") if (e.get("detail") or {}).get("permanent")]
        wa += ev.get("arp_static_entry")
        if wa:
            return done("wrong_arp_entry", "static ARP entry with a new MAC", wa,
                        [(e["device"], e["iface"]) for e in wa])
        dup = [e for e in ev.get("arp_mac_changed")
               if (e.get("detail") or {}).get("new_mac_owner")]
        if dup:
            locs = [((e.get("detail") or {}).get("new_mac_owner"), "eth1") for e in dup]
            return done("duplicate_ip", "IP answered by another host's MAC (router or host ARP)",
                        dup, locs)
        if ev.get("arp_mac_changed"):
            e = ev.get("arp_mac_changed")
            return done("wrong_arp_entry", "ARP MAC changed", e,
                        [(x["device"], x["iface"]) for x in e])
        # 12. L2 loop: MAC moves, packet-in or rate storms on several ports
        mm = ev.get("mac_move", min_sev=1.0)
        storm = ev.get("packet_in_spike") + ev.get("sw_port_rate_spike")
        # Trunk traffic collapsing on two parallel links of one switch pair: RSTP
        # is off (its BPDUs stop on the backup trunk too). On OVS's userspace
        # datapath a loop shows up this way rather than as a storm.
        col = [e for e in ev.get("sw_port_rx_collapse", "sw_port_rx_stopped")
               if (inv.iface_info(e["device"], e["iface"]) or {}).get("role") == "trunk"]
        links_by_pair = defaultdict(set)
        for e in col:
            info = inv.iface_info(e["device"], e["iface"]) or {}
            links_by_pair[tuple(sorted((e["device"], e.get("peer") or "")))].add(info.get("link"))
        pair = next((k for k, v in links_by_pair.items() if len(v) >= 2), None)
        if pair and ev.get("probe_loss", min_sev=1.0):
            return done("l2_loop", "traffic collapse on parallel trunks", col,
                        [(d, None) for d in pair])
        if mm or (len({e["device"] for e in storm}) >= 2 and ev.get("probe_loss", min_sev=1.0)):
            cnt = Counter()
            for e in mm:
                cnt[e["device"]] += e["count"]
            for e in storm:
                cnt[e["device"]] += 1
            return done("l2_loop", "MAC moves / broadcast storm", mm + storm,
                        [(d, None) for d, _ in cnt.most_common()])
        # 13. VLAN: a MAC learnt on a new VLAN
        vc = ev.get("mac_vlan_changed")
        if vc:
            return done("vlan_mismatch", "MAC on a new VLAN", vc,
                        [(e["device"], e["iface"]) for e in vc])
        # 14. Probe patterns
        pl = ev.get("probe_loss", min_sev=1.0)
        if pl:
            return _probe_rules(inc, ev, pl, done)
        # 15. Counters only
        cn = ev.get("if_errors", "if_drops", "sw_port_drops", "sw_port_errors")
        if cn:
            return done("degraded_link", "error/drop counters", cn,
                        [(e["device"], e["iface"]) for e in cn])
        ospf = ev.get("ospf_neighbor_state", min_sev=0.6)
        if ospf:
            return done("link_down", "adjacency lost (fallback)", ospf,
                        [(e["device"], e["iface"]) for e in ospf])
        return False

    if not fire():
        res.update(type="normal", rule="detected but no rule fired")
    res["layer"] = root_layer(res["type"])
    devices, ifaces = rank_locations(inc, compiled["graph"], compiled["evidence"])
    dl = [d for d, _ in picks] + devices
    il = [f"{d}:{i}" for d, i in picks if i] + ifaces
    res["devices"] = list(dict.fromkeys(d for d in dl if d))[:5]
    res["ifaces"] = list(dict.fromkeys(il))[:5]
    return res


def _probe_rules(inc, ev, pl, done):
    inv = inc.inv
    hosts = [e for e in pl if inv.kind(e["device"]) == "host"]
    by_host = {e["device"]: e for e in hosts}
    # A single host cut off: it is the source of most loss, and others lose it.
    lost_as_target = Counter()
    for e in hosts:
        for o in (e.get("detail") or {}).get("lost_owner", []):
            lost_as_target[o] += 1
    for h, e in sorted(by_host.items(), key=lambda kv: -kv[1]["count"]):
        cats = (e.get("detail") or {}).get("categories", {})
        others = [x for x in hosts if x["device"] != h]
        if cats.get("off_subnet", 0) + cats.get("external", 0) > 0 and \
                not cats.get("gateway") and not cats.get("on_subnet") and \
                all(set((x.get("detail") or {}).get("lost_owner", [])) <= {h} for x in others):
            return done("wrong_default_gateway", "one host loses only off-subnet targets", [e],
                        [(h, "eth1")])
        if cats.get("gateway") and lost_as_target[h] >= max(1, len(others) // 2) and \
                all(set((x.get("detail") or {}).get("lost_owner", [])) <= {h} for x in others):
            return done("ip_subnet_mismatch", "one host unreachable and cut off", [e],
                        [(h, "eth1")])
    # Several hosts lose their gateway: an L2 problem in their VLAN.
    gw_loss = [e for e in hosts if (e.get("detail") or {}).get("categories", {}).get("gateway")]
    if gw_loss:
        return done("vlan_mismatch", "hosts lose their gateway", gw_loss, [])
    # Loss to one destination subnet from many hosts: something drops it in transit.
    dst = Counter()
    for e in hosts:
        for o in (e.get("detail") or {}).get("lost_owner", []):
            dst[o] += 1
    stops = ev.get("path_stops_at")
    locs = [(e["device"], None) for e in sorted(stops, key=lambda e: -e["count"])
            if inv.kind(e["device"]) == "router"]
    # Degraded links lose probes now and then; a filter loses the same
    # targets in nearly every poll.
    ratios = []
    for e in hosts:
        d = e.get("detail") or {}
        n = max(1, d.get("snapshots", 1))
        ratios += [v / n for v in (d.get("lost") or {}).values()]
    ratios.sort()
    persistent = ratios[len(ratios) // 2] if ratios else 1.0
    if hosts and persistent < 0.6 and len({o for o in dst}) >= 3:
        return done("degraded_link", "low, spread-out loss", hosts, locs)
    return done("acl_drop", "loss in transit, no routing change", hosts + stops, locs)
