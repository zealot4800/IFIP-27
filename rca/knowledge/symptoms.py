"""Symptom keys: what the evidence records add up to, in the terms of the cross-layer links.
The keys are the left side of kb/sources/xlinks.json, where stage 2 of retrieval starts."""
import ipaddress
from collections import Counter, defaultdict

# Evidence signals that are a symptom as they stand
SIGNAL_TO_SYMPTOM = {
    "route_nexthop_changed": "route_churn", "route_withdrawn": "route_churn",
    "route_static_added": "static_route", "route_blackhole": "static_route",
    "path_loop": "path_loop", "path_stops_at": "path_stops",
    "arp_unresolved": "arp_unresolved", "arp_static_entry": "arp_static",
    "mac_vlan_changed": "mac_vlan", "mac_missing": "mac_vlan", "mac_move": "mac_moves",
    "packet_in_spike": "l2_traffic_anomaly", "sw_port_rx_collapse": "l2_traffic_anomaly",
    "if_rx_stopped": "rx_stopped", "sw_port_rx_stopped": "rx_stopped",
    "lldp_unidirectional": "lldp_oneway", "lldp_link_lost": "lldp_lost",
    "if_errors": "if_errors", "if_drops": "if_errors", "sw_port_errors": "if_errors", "sw_port_drops": "if_errors",
    "link_admin_down": "link_down_event", "link_carrier_down": "link_down_event", "link_flaps": "link_flapping",
    "mtu": "mtu_changed", "flow_added": "flow_added",
    "if_rate_spike": "rate_spike", "sw_port_rate_spike": "rate_spike",
}
# FRR log messages: the symptom key is the signal itself
LOG_SYMPTOMS = ("log_ospf_mtu_mismatch", "log_ospf_hello_mismatch", "log_ospf_dead_mismatch",
                "log_ospf_area_mismatch", "log_ospf_netmask_mismatch", "log_ospf_no_interface",
                "log_bgp_notification", "log_bgp_bad_open", "log_bgp_adjchange")
# L2 anomalies that a forwarding loop produces on redundant trunks
LOOP_SIGNALS = {"sw_port_rx_collapse", "sw_port_rx_stopped", "sw_port_rate_spike", "lldp_unidirectional",
                "lldp_link_lost", "mac_move", "sw_port_drops", "if_rate_spike"}


def symptoms(evidence, inv):
    """{symptom key: [IDs of the records that show it]}"""
    by_signal = defaultdict(list)
    for e in evidence:
        by_signal[e["signal"]].append(e)
    link_down = _link_down_records(by_signal)
    touched = {e["device"] for e in link_down} | {e["peer"] for e in link_down if e.get("peer")}
    seen = {}
    for key, e in (*_ospf(by_signal, touched, bool(link_down)), *_direct(by_signal), *_ambiguous(by_signal, touched)):
        ids = seen.setdefault(key, [])
        if e["id"] not in ids:
            ids.append(e["id"])
    for _, _, hit in redundant_trunk_anomalies(evidence, inv):
        seen.setdefault("redundant_trunks_disturbed", []).extend(i for ids in hit.values() for i in ids)
    seen.update(_loss_pattern(by_signal["probe_loss"]))
    return seen


def symptom_layers(evidence):
    """Layers of the clear symptoms: where stage 1 of retrieval looks."""
    layers = {e["layer"] for e in evidence if e["severity"] >= 0.6 and e["signal"] != "log_other"}
    return sorted(layers) or ["L3"]


def _link_down_records(by_signal):
    def is_down(e):
        detail = e.get("detail") or {}
        return detail.get("link_down") or detail.get("admin_down")
    return (by_signal["link_admin_down"] + by_signal["link_carrier_down"] + by_signal["link_flaps"]
            + [e for e in by_signal["of_port_event"] if is_down(e)])


# Each rule below yields (symptom key, record) pairs.
def _ospf(by_signal, touched, link_is_down):
    """touched: the devices at either end of a link that went down."""
    for e in by_signal["ospf_neighbor_state"]:
        state = str(e.get("value") or "")
        if state.startswith("Init"):
            yield "ospf_init", e
        elif state.startswith(("ExStart", "Exchange", "Loading")):
            yield "ospf_exstart", e
        elif not state.startswith("Full"):
            yield ("ospf_lost_link_down" if {e["device"], e.get("peer")} & touched else "ospf_lost_link_up"), e
        if (e.get("detail") or {}).get("transitions", 0) >= 3:
            yield "ospf_churn", e
    for e in by_signal["log_ospf_adjchg"]:
        if e["count"] >= 8:
            yield "ospf_churn", e
        elif not link_is_down and e["severity"] >= 0.6:
            yield "ospf_lost_link_up", e


def _direct(by_signal):
    for signal in LOG_SYMPTOMS:
        for e in by_signal[signal]:
            yield signal, e
    for e in by_signal["bgp_peer_state"]:
        yield ("bgp_active" if str(e.get("value") or "").startswith(("Active", "Connect")) else "bgp_idle"), e
    for signal, key in SIGNAL_TO_SYMPTOM.items():
        for e in by_signal[signal]:
            yield key, e


def _ambiguous(by_signal, touched):
    for e in by_signal["route_connected_changed"]:
        # a connected prefix that vanished because its link went down is not re-addressing
        if (e.get("detail") or {}).get("added") or e["device"] not in touched:
            yield "connected_changed", e
    for e in by_signal["arp_mac_changed"]:
        yield ("arp_static" if (e.get("detail") or {}).get("permanent") else "arp_mac_changed"), e
    for e in by_signal["of_port_event"]:
        yield ("link_flapping" if e["count"] >= 4 else "link_down_event"), e


# ---------------------------------------------------------------- probe loss
def _loss_pattern(records):
    """{key: IDs}: is the loss about one source, one destination, one prefix or everything?"""
    lost = {}  # source host -> the addresses it clearly lost
    for e in records:
        counts = (e.get("detail") or {}).get("lost") or {}
        if e["severity"] >= 0.6 and counts:
            clearly = {ip for ip, n in counts.items() if n >= max(3, 0.5 * max(counts.values()))}
            if clearly:
                lost[e["device"]] = clearly
    votes = Counter(ip for ips in lost.values() for ip in ips)
    key = None
    if len(lost) == 1 and len(votes) >= 2:
        key = "loss_single_source"
    elif len(lost) >= 2:
        top = votes.most_common(1)[0][1]
        if top >= 0.8 * len(lost) and sum(votes.values()) <= 1.5 * top and top >= 2:
            key = "loss_single_dest"
        elif len({ipaddress.ip_network(f"{ip}/24", strict=False) for ip in votes}) == 1 and len(votes) >= 2:
            key = "loss_one_prefix"
        elif len(lost) >= 3 and len(votes) >= 3:
            key = "loss_widespread"
    ids = [e["id"] for e in records if e["severity"] >= 0.6 and e["device"] in lost]
    return {key: ids[:12]} if key else {}


# ---------------------------------------------------------------- redundant trunks
def redundant_trunks(inv):
    """{(switch, switch): [link IDs]} for switches joined by two or more trunks: where spanning
    tree must block a port to avoid a loop."""
    pairs = defaultdict(list)
    for lid, l in inv.links.items():
        if l["role"] == "trunk":
            pairs[tuple(sorted((l["a"][0], l["b"][0])))].append(lid)
    return {pair: sorted(links) for pair, links in pairs.items() if len(links) >= 2}


def redundant_trunk_anomalies(evidence, inv):
    """[(switch pair, its links, {link: [record IDs]})] where two or more of the redundant trunks
    show L2 anomalies. A one-way or failed link disturbs one of them, a loop disturbs them all."""
    out = []
    for pair, links in sorted(redundant_trunks(inv).items()):
        hit = defaultdict(list)
        for e in evidence:
            if e["signal"] in LOOP_SIGNALS and e["severity"] >= 0.3 and e.get("iface"):
                link = (inv.iface_info(e["device"], e["iface"]) or {}).get("link")
                if link in links:
                    hit[link].append(e["id"])
        if len(hit) >= 2:
            out.append((pair, links, hit))
    return out
