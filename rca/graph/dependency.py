"""Cross-layer dependency graph: from routes and sessions down to interfaces and cables.

Nodes (ID prefix):
  dev:     a router, switch or host
  if:      an interface (router port, OVS port, host NIC): if:<device>:<iface>
  link:    a cable: link:<ID in the inventory>
  vlan:    an L2 broadcast domain: vlan:<VLAN ID>
  ospf:    an OSPF adjacency: ospf:<a>-<b>
  bgp:     a BGP session: bgp:<a>-<b>
  subnet:  an L3 subnet behind a gateway: subnet:<prefix>
  route:   a route selected in the reference window: route:<router>:<prefix>
Edges point from the thing that depends to what it depends on, with a layer tag, so a
reasoner can walk from an L3 symptom down to an L2 cause.

The graph also carries "paths": for every probe ("<host>><target>") the components it
crosses in the reference state, from the host's cable through the VLAN, the gateway and
the routers' next hops. A fault on a component can only break probes whose path holds it;
the location heuristic (localize.py) and the grounding checker rely on that.
"""
import ipaddress
from collections import deque
from functools import lru_cache

network = lru_cache(maxsize=None)(ipaddress.ip_network)


class _Graph:
    def __init__(self):
        self.nodes, self.edges = {}, []

    def node(self, node_id, kind, layer, **attributes):
        self.nodes.setdefault(node_id, {"id": node_id, "kind": kind, "layer": layer, **attributes})

    def edge(self, src, dst, rel, layer):
        self.edges.append({"src": src, "dst": dst, "rel": rel, "layer": layer})


def build_graph(inc):
    g, inv = _Graph(), inc.inv
    routes = _reference_routes(inc)
    for n, d in inv.nodes.items():
        g.node(f"dev:{n}", d["kind"], "-", device=n, external=bool(d.get("external")))
    _cables(g, inv)
    _vlans(g, inv)
    _router_ports(g, inv)
    _hosts(g, inv)
    _routes(g, inv, routes)
    paths = {probe: [c for c in path if c in g.nodes] for probe, path in _probe_paths(inc, routes).items()}
    return {"nodes": sorted(g.nodes.values(), key=lambda n: n["id"]), "edges": g.edges, "paths": paths}


# ---------------------------------------------------------------- nodes and edges
def _cables(g, inv):
    for lid, l in inv.links.items():
        g.node(f"link:{lid}", "link", "L1", role=l["role"])
        for dev, iface in (l["a"], l["b"]):
            g.node(f"if:{dev}:{iface}", "iface", "L2", device=dev, iface=iface)
            g.edge(f"if:{dev}:{iface}", f"link:{lid}", "attached", "L2")
            g.edge(f"if:{dev}:{iface}", f"dev:{dev}", "part_of", "L2")
        if l.get("vlan"):
            g.node(f"vlan:{l['vlan']}", "vlan", "L2", vlan=l["vlan"])


def _vlans(g, inv):
    for s in inv.switches():
        for port, x in inv.nodes[s]["ports"].items():
            for vlan in [x["tag"]] if x.get("tag") else x["trunks"]:
                g.node(f"vlan:{vlan}", "vlan", "L2", vlan=vlan)
                g.edge(f"vlan:{vlan}", f"if:{s}:{port}", "carried_by", "L2")


def _router_ports(g, inv):
    """What runs over each router port: a gateway's subnet, an OSPF adjacency or a BGP session."""
    for r in inv.routers():
        for iface, x in inv.nodes[r]["ifaces"].items():
            if x["role"] == "gw":
                net = str(ipaddress.ip_interface(x["ip"]).network)
                g.node(f"subnet:{net}", "subnet", "L3", prefix=net, gateway=r)
                g.edge(f"subnet:{net}", f"if:{r}:{iface}", "gateway", "L3")
            elif r < x["peer"]:  # each adjacency once, from its first end
                protocol, kind = ("ospf", "ospf_adj") if x["role"] == "p2p" else ("bgp", "bgp_session")
                session = f"{protocol}:{r}-{x['peer']}"
                g.node(session, kind, "L3", a=r, b=x["peer"], link=x["link"])
                g.edge(session, f"if:{r}:{iface}", "runs_over", "L3->L2")
                g.edge(session, f"if:{x['peer']}:{x['peer_if']}", "runs_over", "L3->L2")


def _hosts(g, inv):
    for h in inv.hosts():
        net, vlan = str(inv.host_net(h)), inv.nodes[h]["vlan"]
        g.node(f"subnet:{net}", "subnet", "L3", prefix=net)
        g.edge(f"dev:{h}", f"subnet:{net}", "member", "L3")
        g.edge(f"dev:{h}", f"vlan:{vlan}", "member", "L2")
        g.edge(f"subnet:{net}", f"vlan:{vlan}", "runs_over", "L3->L2")


def _routes(g, inv, routes):
    for r, table in routes.items():
        for prefix, e in table.items():
            if e.get("proto") == "connected":
                continue
            route = f"route:{r}:{prefix}"
            g.node(route, "route", "L3", device=r, prefix=prefix, proto=e.get("proto"))
            g.edge(route, f"dev:{r}", "installed_on", "L3")
            for nexthop in e.get("nh") or []:
                out = _out_iface(inv, r, nexthop)
                if out:
                    g.edge(route, f"if:{r}:{out}", "via", "L3->L2")
                owner = inv.owner(nexthop)
                if owner and owner[0] != r:
                    for session in _sessions(r, owner[0]):
                        if session in g.nodes:
                            g.edge(route, session, "learned_from", "L3")


def _reference_routes(inc):
    """{router: {prefix: route}} at the end of the reference window."""
    out = {}
    for r, series in inc.snapshots("router").items():
        tables = [d["routes"] for t, d in series if inc.is_ref(t) and d and d.get("routes")]
        if tables:
            out[r] = inc.inv.lab_routes(r, tables[-1])
    return out


def _sessions(a, b):
    """The IDs an OSPF adjacency or a BGP session between two routers would have."""
    pair = "-".join(sorted((a, b)))
    return f"ospf:{pair}", f"bgp:{pair}"


def _out_iface(inv, r, nexthop):
    """The interface a router uses for a next hop, given as an address or an interface name."""
    ifaces = inv.nodes[r]["ifaces"]
    try:
        a = ipaddress.ip_address(nexthop)
    except ValueError:
        return nexthop if nexthop in ifaces else None
    return next((i for i, x in ifaces.items() if a in ipaddress.ip_interface(x["ip"]).network), None)


# ---------------------------------------------------------------- probe paths
def _probe_paths(inc, routes):
    """{"<host>><target>": components the probe crosses in the reference state}."""
    inv = inc.inv
    targets = {h: set(t) for h, t in inv.inv["probe_targets"].items()}
    for h, series in inc.snapshots("probe").items():
        for _, d in series:
            targets.setdefault(h, set()).update((d or {}).get("ok", {}))
    paths = {}
    for h, addresses in targets.items():
        subnet, (uplink, gateway) = inv.host_net(h), _uplink(inv, h)
        for dst in sorted(addresses):
            owner = (inv.owner(dst) or (None,))[0]
            to_host = inv.kind(owner) == "host"
            if to_host and ipaddress.ip_address(dst) in subnet:
                a, b = inv.nodes[h], inv.nodes[owner]
                path = _attachment(inv, h) | _switched(inv, a["sw"], b["sw"], a["vlan"]) | _attachment(inv, owner)
            elif dst == inv.nodes[h]["gw"]:
                path = uplink
            else:
                path = uplink | _routed(inv, routes, gateway, dst)
                if to_host:
                    path |= _uplink(inv, owner)[0]
                elif owner:
                    path |= {f"dev:{owner}"}
            paths[f"{h}>{dst}"] = sorted(path)
    return paths


def _attachment(inv, h):
    """A host, its cable, its switch port and its VLAN."""
    d = inv.nodes[h]
    return {f"dev:{h}", f"if:{h}:{d['iface']}", f"link:{d['link']}", f"if:{d['sw']}:{d['sw_port']}", f"vlan:{d['vlan']}"}


def _uplink(inv, h):
    """(components from a host to its gateway, the gateway router). The gateway is found by its
    address: VLAN IDs repeat (every T2 rack uses VLAN 100)."""
    d = inv.nodes[h]
    router, iface = inv.owner(d["gw"])
    port = inv.iface_info(router, iface)
    return (_attachment(inv, h) | _switched(inv, d["sw"], port["peer"], d["vlan"])
            | {f"if:{port['peer']}:{port['peer_if']}", f"link:{port['link']}", f"if:{router}:{iface}", f"dev:{router}"}), router


def _switched(inv, a, b, vlan):
    """Components on every shortest trunk path between two switches in one VLAN."""
    trunks = {}  # switch -> [(neighbour, own port, neighbour's port, link)]
    for s in inv.switches():
        for port, x in inv.nodes[s]["ports"].items():
            if x["role"] == "trunk" and vlan in x["trunks"]:
                trunks.setdefault(s, []).append((x["peer"], port, x["peer_if"], x["link"]))
    distance, queue = {a: 0}, deque([a])
    while queue:
        s = queue.popleft()
        for peer, *_ in trunks.get(s, []):
            if peer not in distance:
                distance[peer] = distance[s] + 1
                queue.append(peer)
    path = {f"dev:{a}", f"dev:{b}"}
    frontier = {b} if b in distance else set()
    while frontier:  # walk back from b, always one step closer to a
        closer = set()
        for s in frontier:
            for peer, port, peer_port, lid in trunks.get(s, []):
                if distance[peer] == distance[s] - 1:
                    path |= {f"dev:{peer}", f"if:{s}:{port}", f"if:{peer}:{peer_port}", f"link:{lid}"}
                    closer.add(peer)
        frontier = closer
    return path


def _longest_match(table, ip):
    """The prefix a router uses for an address, or None."""
    a = ipaddress.ip_address(ip)
    return max((p for p in table if a in network(p)), key=lambda p: network(p).prefixlen, default=None)


def _routed(inv, routes, r, dst, seen=frozenset()):
    """Components from router r to the router that delivers dst, over every equal-cost next hop."""
    if r in seen:
        return set()
    table = routes.get(r, {})
    prefix = _longest_match(table, dst)
    if prefix is None:
        return {f"dev:{r}"}
    path = {f"dev:{r}", f"route:{r}:{prefix}"}
    if table[prefix].get("proto") == "connected":
        return path
    for nexthop in table[prefix].get("nh") or []:
        out, owner = _out_iface(inv, r, nexthop), inv.owner(nexthop)
        if out:
            path |= {f"if:{r}:{out}", f"link:{inv.iface_info(r, out)['link']}"}
        if owner and inv.kind(owner[0]) == "router":
            path |= {f"if:{owner[0]}:{owner[1]}", *_sessions(r, owner[0])}
            path |= _routed(inv, routes, owner[0], dst, seen | {r})
    return path
