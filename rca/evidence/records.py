"""The evidence record: its layers and signals, the collector that numbers records,
and the helpers every source shares for comparing the incident window with the
reference window."""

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


def is_full(state):
    return (state or "").startswith("Full")


def graph_node(dev, iface):
    return f"if:{dev}:{iface}" if iface else f"dev:{dev}"


def gate(sev, unstable):
    """Something already changing inside the reference window is leftover churn
    (for example from the previous incident's revert), not this incident's
    fault: it stays as evidence but cannot open an incident on its own."""
    return min(sev, 0.4) if unstable else sev


class Records:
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
             "node": node or graph_node(device, iface)}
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


def split_series(series, inc):
    ref = [(t, d) for t, d in series if inc.is_ref(t) and d is not None]
    win = [(t, d) for t, d in series if not inc.is_ref(t) and d is not None]
    return ref, win


def end_of_ref(ref, k=2):
    """The reference state is the end of the reference window: its last k samples."""
    return ref[-k:]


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


def counter_delta(series, path):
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


def counter_rise(ref, win, path):
    """Record fields when an error or drop counter grows well beyond its reference rate, else None."""
    before, after = counter_delta(ref, path), counter_delta(win, path)
    total = sum(x[1] for x in after)
    rate = sum(x[1] for x in before) / max(1, len(before))
    if total < 5 or total / max(1, len(after)) <= 3 * rate + 1:
        return None
    hits = [x for x in after if x[1] > 0]
    return {"value": total, "baseline": round(rate, 2), "t_first": hits[0][0], "t_last": hits[-1][0],
            "count": len(hits)}


def rate_spike(ref, win, path, factor, floor):
    """Record fields when a packet rate peaks above factor * reference + floor, else None."""
    before, after = counter_delta(ref, path), counter_delta(win, path)
    if not before or not after:
        return None
    rate = sum(x[2] for x in before) / len(before)
    limit = factor * rate + floor
    peak = max(after, key=lambda x: x[2])
    if peak[2] <= limit:
        return None
    return {"value": round(peak[2], 1), "baseline": round(rate, 1), "t_first": peak[0], "t_last": peak[0],
            "count": sum(1 for x in after if x[2] > limit)}


def rx_stopped(ref, win, path):
    """Record fields when a port that used to receive goes silent, else None."""
    before, after = counter_delta(ref, path), counter_delta(win, path)
    rate = sum(x[2] for x in before) / max(1, len(before))
    silent = [x for x in after if x[1] == 0]
    if rate <= 0.5 or len(silent) < 2:
        return None
    return {"value": 0, "baseline": round(rate, 2), "t_first": silent[0][0], "t_last": silent[-1][0],
            "count": len(silent)}
