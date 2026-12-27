"""Cross-layer dependency graph: physical links up to routes and probe paths.

Nodes (id prefix):
  dev:     a router, switch or host
  if:      an interface (router port, OVS port, host NIC): if:<device>:<iface>
  link:    a cable from the inventory: link:<Lid>
  vlan:    an L2 broadcast domain: vlan:<vid>
  ospf:    an OSPF adjacency: ospf:<a>-<b>
  bgp:     a BGP session: bgp:<a>-<b>
  subnet:  an L3 subnet behind a gateway: subnet:<prefix>
  route:   a selected route at a router in the reference window: route:<r>:<prefix>
Edges point from the thing that depends to what it depends on, with a layer
tag, so a reasoner can walk from an L3 symptom down to the L2 cause.

The graph also carries "paths": for every probe (host -> target) the list of
components it crosses in the reference state, from the hosts' attachment
through the VLAN, the gateway and the routers' next hops. A fault on a
component should only break the probes whose path contains it, which is what
the location heuristics use.
"""
import ipaddress
from collections import deque


def _edges_add(E, src, dst, rel, layer):
    E.append({"src": src, "dst": dst, "rel": rel, "layer": layer})


def _ref_routes(inc):
    out = {}
    for r, series in inc.snapshots("router").items():
        ref = [d for t, d in series if inc.is_ref(t) and d and d.get("routes")]
        if ref:
            out[r] = inc.inv.lab_routes(r, ref[-1]["routes"])
    return out


def build_graph(inc):
    inv = inc.inv
    N, E = {}, []

    def node(i, kind, layer, **kw):
        N.setdefault(i, {"id": i, "kind": kind, "layer": layer, **kw})

    for n, d in inv.nodes.items():
        node(f"dev:{n}", d["kind"], "-", device=n, external=bool(d.get("external")))
    for lid, l in inv.links.items():
        node(f"link:{lid}", "link", "L1", role=l["role"])
        for dev, ifn in (l["a"], l["b"]):
            node(f"if:{dev}:{ifn}", "iface", "L2", device=dev, iface=ifn)
            _edges_add(E, f"if:{dev}:{ifn}", f"link:{lid}", "attached", "L2")
            _edges_add(E, f"if:{dev}:{ifn}", f"dev:{dev}", "part_of", "L2")
        if l.get("vlan"):
            node(f"vlan:{l['vlan']}", "vlan", "L2", vlan=l["vlan"])
    for s in inv.switches():
        for p, x in inv.nodes[s].get("ports", {}).items():
            for v in ([x["tag"]] if x.get("tag") else []) + list(x.get("trunks") or []):
                node(f"vlan:{v}", "vlan", "L2", vlan=v)
                _edges_add(E, f"vlan:{v}", f"if:{s}:{p}", "carried_by", "L2")
    for r in inv.routers():
        for i, x in inv.nodes[r].get("ifaces", {}).items():
            if x.get("role") == "gw" and x.get("ip"):
                net = str(ipaddress.ip_interface(x["ip"]).network)
                node(f"subnet:{net}", "subnet", "L3", prefix=net, gateway=r)
                _edges_add(E, f"subnet:{net}", f"if:{r}:{i}", "gateway", "L3")
            if x.get("role") == "p2p" and x.get("ospf") and r < x["peer"]:
                a = f"ospf:{r}-{x['peer']}"
                node(a, "ospf_adj", "L3", a=r, b=x["peer"], link=x.get("link"))
                _edges_add(E, a, f"if:{r}:{i}", "runs_over", "L3->L2")
                _edges_add(E, a, f"if:{x['peer']}:{x['peer_if']}", "runs_over", "L3->L2")
            if x.get("role") == "ebgp" and r < x["peer"]:
                a = f"bgp:{r}-{x['peer']}"
                node(a, "bgp_session", "L3", a=r, b=x["peer"], link=x.get("link"))
                _edges_add(E, a, f"if:{r}:{i}", "runs_over", "L3->L2")
                _edges_add(E, a, f"if:{x['peer']}:{x['peer_if']}", "runs_over", "L3->L2")
    for h in inv.hosts():
        d = inv.nodes[h]
        net = str(inv.host_net(h))
        node(f"subnet:{net}", "subnet", "L3", prefix=net)
        _edges_add(E, f"dev:{h}", f"subnet:{net}", "member", "L3")
        _edges_add(E, f"dev:{h}", f"vlan:{d['vlan']}", "member", "L2")
        _edges_add(E, f"subnet:{net}", f"vlan:{d['vlan']}", "runs_over", "L3->L2")

    routes = _ref_routes(inc)
    for r, rt in routes.items():
        for pfx, e in rt.items():
            if e.get("proto") == "connected" or pfx.endswith("/32") and e.get("proto") == "connected":
                continue
            rid = f"route:{r}:{pfx}"
            node(rid, "route", "L3", device=r, prefix=pfx, proto=e.get("proto"))
            _edges_add(E, rid, f"dev:{r}", "installed_on", "L3")
            for nh in e.get("nh") or []:
                out = _out_iface(inv, r, nh)
                if out:
                    _edges_add(E, rid, f"if:{r}:{out}", "via", "L3->L2")
                o = inv.owner(nh)
                if o and o[0] != r:
                    for adj in (f"ospf:{min(r, o[0])}-{max(r, o[0])}",
                                f"bgp:{min(r, o[0])}-{max(r, o[0])}"):
                        if adj in N:
                            _edges_add(E, rid, adj, "learned_from", "L3")

    paths = {k: [c for c in v if c in N] for k, v in probe_paths(inc, routes).items()}
    return {"nodes": sorted(N.values(), key=lambda n: n["id"]), "edges": E, "paths": paths}


# ------------------------------------------------------------------ paths
def _out_iface(inv, r, nh):
    try:
        a = ipaddress.ip_address(nh)
    except ValueError:
        return nh if nh in (inv.nodes[r].get("ifaces") or {}) else None
    for i, x in (inv.nodes[r].get("ifaces") or {}).items():
        if x.get("ip") and a in ipaddress.ip_interface(x["ip"]).network:
            return i
    return None


def _lpm(rt, ip):
    a = ipaddress.ip_address(ip)
    best, bl = None, -1
    for pfx, e in rt.items():
        try:
            net = ipaddress.ip_network(pfx, strict=False)
        except ValueError:
            continue
        if a in net and net.prefixlen > bl:
            best, bl = e, net.prefixlen
    if best is None and "0.0.0.0/0" in rt:
        best = rt["0.0.0.0/0"]
    return best


def _trunk_adj(inv, vlan):
    adj = {}
    for s in inv.switches():
        for p, x in inv.nodes[s].get("ports", {}).items():
            if x.get("role") == "trunk" and vlan in (x.get("trunks") or []):
                adj.setdefault(s, []).append((x["peer"], p, x["peer_if"], x.get("link")))
    return adj


def l2_path(inv, sa, sb, vlan):
    """Components between two switches in one VLAN (all shortest paths)."""
    if sa == sb:
        return [f"dev:{sa}"]
    adj = _trunk_adj(inv, vlan)
    dist = {sa: 0}
    q = deque([sa])
    while q:
        u = q.popleft()
        for v, *_ in adj.get(u, []):
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)
    if sb not in dist:
        return [f"dev:{sa}", f"dev:{sb}"]
    comps, frontier = {f"dev:{sb}"}, {sb}
    while frontier:
        nxt = set()
        for v in frontier:
            for u, lst in adj.items():
                for w, p, pi, lid in lst:
                    if w == v and dist.get(u) == dist[v] - 1:
                        comps |= {f"dev:{u}", f"if:{u}:{p}", f"if:{v}:{pi}", f"link:{lid}"}
                        nxt.add(u)
        frontier = nxt
    return sorted(comps)


def _gw_port(inv, vlan):
    for lid, l in inv.links.items():
        if l["role"] == "gw" and l.get("vlan") == vlan:
            (r, ri), (s, sp) = l["a"], l["b"]
            if inv.kind(r) != "router":
                (r, ri), (s, sp) = (s, sp), (r, ri)
            return r, ri, s, sp, lid
    return None


def _host_to_gw(inv, h):
    d = inv.nodes[h]
    comps = [f"dev:{h}", f"if:{h}:{d.get('iface', 'eth1')}", f"link:{d['link']}",
             f"if:{d['sw']}:{d['sw_port']}", f"vlan:{d['vlan']}"]
    g = _gw_port(inv, d["vlan"])
    if not g:
        return comps, None, None
    r, ri, s, sp, lid = g
    comps += l2_path(inv, d["sw"], s, d["vlan"])
    comps += [f"if:{s}:{sp}", f"link:{lid}", f"if:{r}:{ri}", f"dev:{r}"]
    return comps, r, ri


def _l3(inv, routes, r, dst, depth=0, seen=None):
    """Components from router r to the router that delivers dst."""
    seen = seen or set()
    if depth > 12 or r in seen:
        return set(), set()
    seen = seen | {r}
    rt = routes.get(r) or {}
    e = _lpm(rt, dst)
    if e is None:
        return {f"dev:{r}"}, set()
    comps, ends = {f"dev:{r}", f"route:{r}:{_pfx_of(rt, dst)}"}, set()
    if e.get("proto") == "connected" or not e.get("nh"):
        ends.add((r, (e.get("nh") or [None])[0]))
        return comps, ends
    for nh in e["nh"]:
        out = _out_iface(inv, r, nh)
        o = inv.owner(nh)
        if out:
            comps.add(f"if:{r}:{out}")
            lid = (inv.iface_info(r, out) or {}).get("link")
            if lid:
                comps.add(f"link:{lid}")
        if o and inv.kind(o[0]) == "router":
            comps.add(f"if:{o[0]}:{o[1]}")
            a, b = sorted([r, o[0]])
            comps |= {f"ospf:{a}-{b}", f"bgp:{a}-{b}"}
            c2, e2 = _l3(inv, routes, o[0], dst, depth + 1, seen)
            comps |= c2
            ends |= e2
    return comps, ends


def _pfx_of(rt, ip):
    a = ipaddress.ip_address(ip)
    best, bl = None, -1
    for pfx in rt:
        try:
            net = ipaddress.ip_network(pfx, strict=False)
        except ValueError:
            continue
        if a in net and net.prefixlen > bl:
            best, bl = pfx, net.prefixlen
    return best


def probe_paths(inc, routes=None):
    inv = inc.inv
    routes = routes if routes is not None else _ref_routes(inc)
    targets = {h: set(t) for h, t in (inv.inv.get("probe_targets") or {}).items()}
    for h, series in inc.snapshots("probe").items():
        for t, d in series:
            targets.setdefault(h, set()).update((d or {}).get("ok", {}).keys())
    paths = {}
    for h, tg in targets.items():
        if inv.kind(h) != "host":
            continue
        up, gw_r, gw_if = _host_to_gw(inv, h)
        hn = inv.host_net(h)
        for dst in sorted(tg):
            comps = set(up)
            o = inv.owner(dst)
            try:
                on_subnet = ipaddress.ip_address(dst) in hn
            except ValueError:
                continue
            if on_subnet and o and inv.kind(o[0]) == "host":
                comps = {f"dev:{h}", f"if:{h}:{inv.nodes[h].get('iface', 'eth1')}",
                         f"link:{inv.nodes[h]['link']}",
                         f"if:{inv.nodes[h]['sw']}:{inv.nodes[h]['sw_port']}",
                         f"vlan:{inv.nodes[h]['vlan']}"}
                comps |= set(l2_path(inv, inv.nodes[h]["sw"], inv.nodes[o[0]]["sw"],
                                     inv.nodes[h]["vlan"]))
                comps |= set(_host_to_gw(inv, o[0])[0][:5])
            elif gw_r and not (o and o[0] == gw_r and dst == inv.nodes[h]["gw"]):
                c3, ends = _l3(inv, routes, gw_r, dst)
                comps |= c3
                if o and inv.kind(o[0]) == "host":
                    comps |= set(_host_to_gw(inv, o[0])[0])
                elif o:
                    comps.add(f"dev:{o[0]}")
            paths[f"{h}>{dst}"] = sorted(comps)
    return paths
