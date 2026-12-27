"""Symptom keys: evidence records mapped to the left side of the cross-layer
links (kb/sources/xlinks.json), which is where stage 2 of retrieval starts.
"""
import ipaddress
from collections import Counter

LOSS_MIN = 3


def _heavy(lost):
    if not lost:
        return set()
    mx = max(lost.values())
    return {t for t, n in lost.items() if n >= max(LOSS_MIN, 0.5 * mx)}


# L2 anomalies that a forwarding loop produces on redundant trunks
LOOP_SIGNALS = ("sw_port_rx_collapse", "sw_port_rx_stopped", "sw_port_rate_spike", "lldp_unidirectional",
                "lldp_link_lost", "mac_move", "sw_port_drops", "if_rate_spike")


def redundant_trunks(inv):
    """{(switch_a, switch_b): [link ids]} for switch pairs joined by two or more links:
    the places where spanning tree must block one port to avoid a loop."""
    groups = {}
    for lid, l in inv.links.items():
        a, b = l["a"][0], l["b"][0]
        if inv.kind(a) == "switch" and inv.kind(b) == "switch":
            groups.setdefault(tuple(sorted((a, b))), []).append(lid)
    return {k: sorted(v) for k, v in groups.items() if len(v) >= 2}


def _link_of(inv, dev, iface):
    x = inv.iface_info(dev, iface) if dev and iface else None
    return (x or {}).get("link")


def redundant_trunk_anomalies(evidence, inv):
    """[(pair, links, {link: [ids]})] where L2 anomalies touch two or more of the
    redundant trunks between one switch pair. A one-way or failed link disturbs
    one link; a loop (spanning tree off) disturbs the redundant set together."""
    if inv is None:
        return []
    out = []
    for pair, links in sorted(redundant_trunks(inv).items()):
        hit = {}
        for e in evidence:
            if e["signal"] not in LOOP_SIGNALS or e["severity"] < 0.3:
                continue
            lk = _link_of(inv, e.get("device"), e.get("iface"))
            if lk in links:
                hit.setdefault(lk, []).append(e["id"])
        if len(hit) >= 2:
            out.append((pair, links, hit))
    return out


def symptoms(evidence, inv=None):
    """Symptom keys (the left side of the cross-layer links) with evidence IDs."""
    S = {}

    def add(k, e):
        S.setdefault(k, [])
        if e["id"] not in S[k]:
            S[k].append(e["id"])

    by = {}
    for e in evidence:
        by.setdefault(e["signal"], []).append(e)
    link_ev = by.get("link_admin_down", []) + by.get("link_carrier_down", []) + by.get("link_flaps", [])
    link_ev += [e for e in by.get("of_port_event", []) if (e.get("detail") or {}).get("link_down")
                or (e.get("detail") or {}).get("admin_down")]
    link_devs = {e["device"] for e in link_ev} | {e.get("peer") for e in link_ev if e.get("peer")}
    for e in by.get("ospf_neighbor_state", []):
        v = str(e.get("value") or "")
        d = e.get("detail") or {}
        if v.startswith("Init"):
            add("ospf_init", e)
        elif v.startswith(("ExStart", "Exchange", "Loading")):
            add("ospf_exstart", e)
        elif not v.startswith("Full"):
            add("ospf_lost_link_down" if (e["device"] in link_devs or e.get("peer") in link_devs)
                else "ospf_lost_link_up", e)
        if d.get("transitions", 0) >= 3:
            add("ospf_churn", e)
    for e in by.get("log_ospf_adjchg", []):
        if e["count"] >= 8:
            add("ospf_churn", e)
        elif not link_ev and e["severity"] >= 0.6:
            add("ospf_lost_link_up", e)
    for s in ("log_ospf_mtu_mismatch", "log_ospf_hello_mismatch", "log_ospf_dead_mismatch",
              "log_ospf_area_mismatch", "log_ospf_netmask_mismatch", "log_ospf_no_interface",
              "log_bgp_notification", "log_bgp_bad_open", "log_bgp_adjchange"):
        for e in by.get(s, []):
            add(s, e)
    for e in by.get("bgp_peer_state", []):
        v = str(e.get("value") or "")
        add("bgp_active" if v.startswith(("Active", "Connect")) else "bgp_idle", e)
    for s, k in (("route_nexthop_changed", "route_churn"), ("route_withdrawn", "route_churn"),
                 ("route_static_added", "static_route"), ("route_blackhole", "static_route"),
                 ("path_loop", "path_loop"),
                 ("path_stops_at", "path_stops"), ("arp_unresolved", "arp_unresolved"),
                 ("arp_static_entry", "arp_static"), ("mac_vlan_changed", "mac_vlan"),
                 ("mac_missing", "mac_vlan"), ("mac_move", "mac_moves"),
                 ("packet_in_spike", "l2_traffic_anomaly"), ("sw_port_rx_collapse", "l2_traffic_anomaly"),
                 ("if_rx_stopped", "rx_stopped"), ("sw_port_rx_stopped", "rx_stopped"),
                 ("lldp_unidirectional", "lldp_oneway"), ("lldp_link_lost", "lldp_lost"),
                 ("if_errors", "if_errors"), ("if_drops", "if_errors"), ("sw_port_errors", "if_errors"),
                 ("sw_port_drops", "if_errors"), ("link_admin_down", "link_down_event"),
                 ("link_carrier_down", "link_down_event"), ("link_flaps", "link_flapping"),
                 ("mtu", "mtu_changed"), ("flow_added", "flow_added"),
                 ("if_rate_spike", "rate_spike"), ("sw_port_rate_spike", "rate_spike")):
        for e in by.get(s, []):
            add(k, e)
    for e in by.get("route_connected_changed", []):
        d = e.get("detail") or {}
        # a connected prefix that vanished because its link went down is not re-addressing
        if d.get("added") or not ({e["device"]} & link_devs):
            add("connected_changed", e)
    for e in by.get("arp_mac_changed", []):
        add("arp_static" if (e.get("detail") or {}).get("permanent") else "arp_mac_changed", e)
    for e in by.get("of_port_event", []):
        add("link_flapping" if e["count"] >= 4 else "link_down_event", e)
    # anomalies on two or more redundant trunks of one switch pair: a loop, not a one-way link
    for pair, links, hit in redundant_trunk_anomalies(evidence, inv):
        S.setdefault("redundant_trunks_disturbed", [])
        S["redundant_trunks_disturbed"] += [i for ids in hit.values() for i in ids]
    # probe patterns
    loss = [e for e in by.get("probe_loss", []) if e["severity"] >= 0.6]
    if loss:
        heavy = {e["device"]: _heavy((e.get("detail") or {}).get("lost") or {}) for e in loss}
        heavy = {s: t for s, t in heavy.items() if t}
        dests = Counter(t for ts in heavy.values() for t in ts)
        ids = [e["id"] for e in loss if e["device"] in heavy]
        key = None
        if len(heavy) == 1 and len(dests) >= 2:
            key = "loss_single_source"
        elif dests and len(heavy) >= 2:
            top, n = dests.most_common(1)[0]
            if n >= 2 and n >= 0.8 * len(heavy) and sum(dests.values()) <= 1.5 * n:
                key = "loss_single_dest"
            else:
                nets = {str(ipaddress_net(t)) for t in dests}
                if len(nets) == 1 and len(dests) >= 2:
                    key = "loss_one_prefix"
                elif len(heavy) >= 3 and len(dests) >= 3:
                    key = "loss_widespread"
        if key:
            S[key] = ids[:12]
    return S


def ipaddress_net(ip):
    try:
        return ipaddress.ip_network(f"{ip}/24", strict=False)
    except ValueError:
        return ip


def symptom_layers(evidence, min_sev=0.6):
    """Layers of the observed symptoms: where stage 1 starts."""
    ls = {e["layer"] for e in evidence if e["severity"] >= min_sev and e["signal"] != "log_other"}
    return sorted(ls) or ["L3"]
