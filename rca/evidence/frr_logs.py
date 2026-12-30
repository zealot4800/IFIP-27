"""Evidence from FRR's own log lines: adjacency changes and mismatch messages."""
import re
from collections import Counter, defaultdict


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

HELLO_SIGNAL = {"HelloInterval": "log_ospf_hello_mismatch", "RouterDeadInterval": "log_ospf_dead_mismatch",
                "NetworkMask": "log_ospf_netmask_mismatch"}
SEVERITY = {"log_ospf_mtu_mismatch": 1.0, "log_ospf_hello_mismatch": 1.0, "log_ospf_dead_mismatch": 1.0,
            "log_ospf_netmask_mismatch": 1.0, "log_ospf_area_mismatch": 1.0, "log_ospf_no_interface": 0.9,
            "log_ospf_adjchg": 0.6, "log_bgp_adjchange": 0.8, "log_bgp_notification": 0.9,
            "log_bgp_bad_open": 1.0, "log_other": 0.1}


# Each parser turns a match into (signal, interface, peer address or ID, detail).
def _mtu(m):
    return "log_ospf_mtu_mismatch", m[3], m[1], {
        "local_mtu": int(m[4]), "neighbor_mtu": int(m[2]), "neighbor_rid": m[1]}


def _hello(m):
    detail = {"neighbor_rid": m[1]}
    if m[4]:
        detail.update(expected=int(m[4]), received=int(m[5]))
    return HELLO_SIGNAL[m[2]], m[3], m[1], detail


def _area(m):
    return "log_ospf_area_mismatch", m[1], m[2], {"area_in_packet": m[2]}


def _no_interface(m):
    return "log_ospf_no_interface", m[2].split(":")[0], m[1], {"src_ip": m[1]}


def _ospf_adjacency(m):
    return "log_ospf_adjchg", m[3], m[1], {"from": m[4], "to": m[5], "neighbor_rid": m[1]}


def _bad_open(m):
    return "log_bgp_bad_open", None, m[1], {
        "neighbor_ip": m[1], "remote_as": int(m[2]), "expected_as": int(m[3])}


def _bgp_notification(m):
    return "log_bgp_notification", None, m[2], {
        "direction": "sent" if m[1] == "sent to" else "received", "neighbor_ip": m[2],
        "code": f"{m[3]}/{m[4]}", "reason": m[5]}


def _bgp_adjacency(m):
    return "log_bgp_adjchange", None, m[1], {"neighbor_ip": m[1], "to": m[2], "reason": m[3].strip()}


PARSERS = ((RE_MTU, _mtu), (RE_HELLO, _hello), (RE_AREA, _area), (RE_NOIF, _no_interface),
           (RE_ADJ, _ospf_adjacency), (RE_BAD_OPEN, _bad_open), (RE_BGP_NOTIF, _bgp_notification),
           (RE_BGP_ADJ, _bgp_adjacency))


def parse_line(line):
    """The first pattern that matches decides; anything else is log_other."""
    for pattern, parser in PARSERS:
        m = pattern.search(line)
        if m:
            return parser(m)
    return "log_other", None, None, {}


def frr_logs(inc, acc):
    groups = defaultdict(list)  # (signal, device, iface, peer key) -> [(t, detail)]
    for t, node, lines in inc.logs():
        if inc.is_ref(t):
            continue
        for line in lines:
            sig, iface, key, detail = parse_line(line)
            groups[(sig, node, iface, key)].append((t, detail))
    for (sig, node, iface, key), h in groups.items():
        ts = [t for t, _ in h]
        if sig == "log_ospf_adjchg":
            det = {"to_states": dict(Counter(d["to"] for _, d in h)), "neighbor_rid": key}
        else:
            det = dict(h[-1][1])
        if sig.startswith("log_bgp"):
            det["directions"] = sorted({d.get("direction") for _, d in h if d.get("direction")})
            det["reasons"] = sorted({d.get("reason") for _, d in h if d.get("reason")})[:4]
        peer = inc.inv.owner(key) if key else None
        value = {"log_ospf_mtu_mismatch": det.get("local_mtu"),
                 "log_ospf_area_mismatch": det.get("area_in_packet")}.get(sig, len(h))
        acc.add(sig, "log", node, iface, value=value, t_first=min(ts), t_last=max(ts),
                count=len(h), severity=SEVERITY[sig], peer=peer[0] if peer else None, **det)
