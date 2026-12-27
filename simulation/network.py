"""A small discrete-time model of the lab, with no network underneath.

It holds the state a fault can touch and works out what the network would do with
it: OSPF adjacencies, shortest-path routes with ECMP, BGP sessions, ARP, VLANs,
RSTP, the OVS port and flow tables, and whether a probe gets through. It also
writes the FRR log lines those changes would cause.
"""
import hashlib
import heapq
import ipaddress
from collections import defaultdict

DT = 5.0     # seconds between samples, as in the testbed's recorder
DEAD = 8.0   # OSPF dead interval of the lab


def mac_of(*parts):
    h = hashlib.md5(":".join(parts).encode()).hexdigest()
    return "%s:%s:%s:%s:%s:%s" % ("aa", h[0:2], h[2:4], h[4:6], h[6:8], h[8:10])


class Lab:
    def __init__(self, inv, rng):
        self.inv = inv
        self.rng = rng
        self.N = inv["nodes"]
        self.links = {l["id"]: l for l in inv["links"]}
        self.R = [n for n, d in self.N.items() if d["kind"] == "router"]
        self.S = [n for n, d in self.N.items() if d["kind"] == "switch"]
        self.H = [n for n, d in self.N.items() if d["kind"] == "host"]
        self.ospf = inv.get("ospf", {"hello": 2, "dead": 8})
        # mutable state
        self.admin = defaultdict(lambda: True)       # (dev, if) -> admin up
        self.mtu = defaultdict(lambda: 1500)
        self.ingress_drop = set()                    # (dev, if): drop all arriving
        self.ospf_block = set()                      # (dev, if): drop OSPF arriving
        self.bgp_block = set()                       # dev: drop tcp/179
        self.fwd_acl = defaultdict(set)              # dev -> prefixes dropped in FORWARD
        self.hello = {}                              # (dev, if) -> (hello, dead)
        self.area = {}                               # (dev, if) -> area
        self.ifip = {}                               # (dev, if) -> ip/len override
        self.static = defaultdict(dict)              # dev -> prefix -> nh ip | 'blackhole'
        self.arp_static = {}                         # (router, ip) -> mac
        self.tag = {}                                # (sw, port) -> tag override
        self.trunks = {}                             # (sw, port) -> trunks override
        self.rstp_off = set()
        self.flows = defaultdict(dict)               # sw -> key -> flow
        self.host_ip = {h: self.N[h]["ip"] for h in self.H}
        self.host_gw = {h: self.N[h]["gw"] for h in self.H}
        self.host_extra = defaultdict(list)          # duplicate IPs
        self.loss = {}                               # link -> p
        self.bgp_nbr = {}                            # (dev) -> {peer ip: asn}
        for r in self.R:
            self.bgp_nbr[r] = {p["ip"]: p["asn"] for p in self.N[r].get("bgp_peers", [])}
        self.flap = {}                               # (dev, if) -> (down_s, up_s, t0)
        self.traffic = defaultdict(float)            # extra pps per (dev, if)
        # counters
        self.ctr = defaultdict(lambda: defaultdict(float))
        self.pkt_in = defaultdict(float)
        # protocol memory
        self.adj = {}                                # (r, if) -> (state, since)
        self.last_heard = {}                         # (r, if) -> t
        self.bgp_state = {}
        self.logs = defaultdict(list)
        self.events = []                             # controller port_status
        self.port_up_prev = {}
        self.blocked = set()                         # RSTP blocked (sw, port)
        self._rstp_init()
        self.ofport = {s: {p: k + 1 for k, p in enumerate(self.N[s]["ports"])} for s in self.S}
        self.dpid = {s: self.N[s]["dpid"] for s in self.S}

    # ------------------------------------------------------------ topology helpers
    def iface(self, dev, i):
        d = self.N[dev]
        if d["kind"] == "router":
            return d["ifaces"][i]
        if d["kind"] == "switch":
            return d["ports"][i]
        return {"peer": d["sw"], "peer_if": d["sw_port"], "link": d["link"]}

    def ip_of(self, dev, i):
        return self.ifip.get((dev, i), self.N[dev]["ifaces"][i].get("ip"))

    def link_up(self, dev, i, t):
        p = self.iface(dev, i)
        for a in ((dev, i), (p["peer"], p["peer_if"])):
            if not self.admin[a]:
                return False
            if a in self.flap:
                down, up, t0 = self.flap[a]
                if ((t - t0) % (down + up)) < down:
                    return False
        return True

    def _rstp_init(self):
        # one of each pair of parallel trunks is blocked (the "b" one)
        for s in self.S:
            for p, x in self.N[s]["ports"].items():
                if x.get("role") == "trunk" and (p.endswith("b") or x["peer_if"].endswith("b")):
                    self.blocked.add((s, p))

    def port_tag(self, s, p):
        return self.tag.get((s, p), self.N[s]["ports"][p].get("tag"))

    def port_trunks(self, s, p):
        return self.trunks.get((s, p), self.N[s]["ports"][p].get("trunks"))

    def forwarding(self, s, p):
        if s in self.rstp_off:
            return True
        x = self.N[s]["ports"][p]
        peer = x["peer"]
        if peer in self.rstp_off and self.N.get(peer, {}).get("kind") == "switch":
            return True
        return (s, p) not in self.blocked

    def loop_active(self):
        return bool(self.rstp_off)

    # ------------------------------------------------------------ L2
    def l2_reach(self, s0, vlan, t, want):
        """BFS over switches in a VLAN; want(sw, port, x) -> endpoint id or None."""
        seen, q, found = {s0}, [s0], []
        while q:
            s = q.pop()
            for p, x in self.N[s]["ports"].items():
                if not self.link_up(s, p, t):
                    continue
                role = x.get("role")
                if role == "trunk":
                    if vlan not in (self.port_trunks(s, p) or []) or not self.forwarding(s, p):
                        continue
                    if vlan not in (self.port_trunks(x["peer"], x["peer_if"]) or []):
                        continue
                    if (x["peer"], x["peer_if"]) in self.ingress_drop:
                        continue
                    if x["peer"] not in seen:
                        seen.add(x["peer"])
                        q.append(x["peer"])
                elif self.port_tag(s, p) == vlan:
                    e = want(s, p, x)
                    if e:
                        found.append(e)
        return found

    def host_attach(self, h):
        return self.N[h]["sw"], self.N[h]["sw_port"]

    def host_vlan(self, h, t):
        s, p = self.host_attach(h)
        if not self.link_up(s, p, t):
            return None
        return self.port_tag(s, p)

    def flow_drop(self, s, ip):
        return any(f.get("drop_dst") == ip for f in self.flows[s].values())

    def l2_lossy(self):
        return 0.55 if self.loop_active() else 0.0

    # ------------------------------------------------------------ OSPF / routes
    def ospf_tick(self, t):
        hello, dead = self.ospf["hello"], self.ospf["dead"]
        for r in self.R:
            for i, x in self.N[r]["ifaces"].items():
                if not x.get("ospf") or x.get("role") != "p2p":
                    continue
                p, pi = x["peer"], x["peer_if"]
                ok_link = self.link_up(r, i, t)
                same = (self.hello.get((r, i), (hello, dead)) == self.hello.get((p, pi), (hello, dead))
                        and self.area.get((r, i), "0") == self.area.get((p, pi), "0"))
                net_r = ipaddress.ip_interface(self.ip_of(r, i)).network
                net_p = ipaddress.ip_interface(self.ip_of(p, pi)).network
                same = same and net_r == net_p
                hears = ok_link and same and (r, i) not in self.ingress_drop and (r, i) not in self.ospf_block
                heard_by_peer = ok_link and same and (p, pi) not in self.ingress_drop and (p, pi) not in self.ospf_block
                if hears:
                    self.last_heard[(r, i)] = t
                old = self.adj.get((r, i), ("Full", 0))[0]
                lh = self.last_heard.get((r, i), t)
                if not ok_link:
                    new = "Missing"
                elif not hears and t - lh >= DEAD:
                    new = "Missing"
                elif not hears:
                    new = old if old != "Missing" else "Missing"
                elif not heard_by_peer:
                    new = "Init"
                elif self.mtu[(r, i)] != self.mtu[(p, pi)]:
                    new = "ExStart" if self.mtu[(r, i)] > self.mtu[(p, pi)] else "Exchange"
                else:
                    new = "Full"
                if new != old:
                    rid = self.N[p]["router_id"]
                    self.logs[r].append(
                        f"OSPF: [Y05P2-YJVXY] AdjChg: Nbr {rid}, NbrIP {self.ip_of(p, pi).split('/')[0]} "
                        f"(default) on {i}:{self.ip_of(r, i).split('/')[0]}: {old if old != 'Missing' else 'Down'} -> "
                        f"{new if new != 'Missing' else 'Deleted'} (event)")
                    self.adj[(r, i)] = (new, t)
                # mismatch messages
                if ok_link and hears is False and (p, pi) not in self.ingress_drop:
                    hr, hp = self.hello.get((r, i), (hello, dead)), self.hello.get((p, pi), (hello, dead))
                    if hr != hp and (r, i) not in self.ingress_drop:
                        rid = self.N[p]["router_id"]
                        if hr[1] != hp[1]:
                            self.logs[r].append(
                                f"OSPF: [ABCDE-FGHIJ][EC 134217741] Packet {rid} [Hello:RECV]: RouterDeadInterval "
                                f"mismatch on {i}:{self.ip_of(r, i).split('/')[0]} (expected {hr[1]}, but received {hp[1]}).")
                    ar, ap = self.area.get((r, i), "0"), self.area.get((p, pi), "0")
                    if ar != ap:
                        a = ap if ap != "0" else "0.0.0.0"
                        self.logs[r].append(
                            f"OSPF: [KLMNO-PQRST] interface {i}:{self.ip_of(r, i).split('/')[0]}: "
                            f"ospf_read invalid Area ID {a}")
                    if net_r != net_p:
                        self.logs[r].append(
                            f"OSPF: [UVWXY-Z0123] Packet from [{self.ip_of(p, pi).split('/')[0]}] "
                            f"received on link {i} but no ospf_interface")
                if ok_link and new in ("ExStart", "Exchange") and self.mtu[(r, i)] < self.mtu[(p, pi)]:
                    self.logs[r].append(
                        f"OSPF: [XZZ9Y-NNTMQ][EC 134217741] Packet[DD]: Neighbor {self.N[p]['router_id']} MTU "
                        f"{self.mtu[(p, pi)]} is larger than [{i}:{self.ip_of(r, i).split('/')[0]}]'s MTU {self.mtu[(r, i)]}")

    def full(self, r, i):
        return self.adj.get((r, i), ("Full", 0))[0] == "Full" and \
            self.adj.get(tuple(self.iface(r, i)[k] for k in ("peer", "peer_if")), ("Full", 0))[0] == "Full"

    def bgp_tick(self, t):
        for r in self.R:
            for ip, asn in self.bgp_nbr[r].items():
                peer = next((p for p in self.N[r].get("bgp_peers", []) if p["ip"] == ip), None)
                key = (r, ip)
                old = self.bgp_state.get(key, "Established")
                if peer is None:
                    new = "Active"
                else:
                    pn = peer["name"]
                    i = next(i for i, x in self.N[r]["ifaces"].items() if x["peer"] == pn)
                    pi = self.N[r]["ifaces"][i]["peer_if"]
                    back_ok = self.bgp_nbr[pn].get(self.ip_of(r, i).split("/")[0]) == self.N[r]["asn"]
                    cfg_ok = asn == self.N[pn]["asn"] and back_ok
                    up = self.link_up(r, i, t) and r not in self.bgp_block and pn not in self.bgp_block \
                        and (r, i) not in self.ingress_drop and (pn, pi) not in self.ingress_drop
                    new = "Established" if (cfg_ok and up) else ("OpenSent" if up else "Active")
                    if up and not cfg_ok and self.rng.random() < 0.5:
                        if asn != self.N[pn]["asn"]:
                            self.logs[r].append(f"BGP: [HMKTX-PQRST] %NOTIFICATION: sent to neighbor {ip} 2/2 "
                                                f"(OPEN Message Error/Bad Peer AS) 2 bytes 00 00")
                        elif not back_ok:
                            self.logs[r].append(f"BGP: [HMKTX-PQRST] %NOTIFICATION: received from neighbor {ip} 2/2 "
                                                f"(OPEN Message Error/Bad Peer AS) 2 bytes")
                if new != old:
                    if old == "Established":
                        reason = "Hold Timer Expired" if new == "Active" else "BGP Notification send"
                        self.logs[r].append(f"BGP: [M59KS-A3ZXZ] %ADJCHANGE: neighbor {ip}({peer['name'] if peer else ip}) "
                                            f"in vrf default Down {reason}")
                    elif new == "Established":
                        self.logs[r].append(f"BGP: [M59KS-A3ZXZ] %ADJCHANGE: neighbor {ip} in vrf default Up")
                self.bgp_state[key] = new

    def routes(self, t):
        """Selected routes per router: {r: {prefix: {proto, nh}}}."""
        # graph over Full adjacencies
        G = defaultdict(list)
        for r in self.R:
            for i, x in self.N[r]["ifaces"].items():
                if x.get("ospf") and x.get("role") == "p2p" and self.link_up(r, i, t) and self.full(r, i):
                    G[r].append((x["peer"], i, self.ip_of(x["peer"], x["peer_if"]).split("/")[0]))
        owned = defaultdict(set)   # router -> prefixes it originates into OSPF
        conn = defaultdict(dict)
        for r in self.R:
            if self.N[r].get("external"):
                continue
            if self.N[r].get("lo"):
                owned[r].add(self.N[r]["lo"] + "/32")
            for i, x in self.N[r]["ifaces"].items():
                if self.link_up(r, i, t) and x.get("ip"):
                    net = str(ipaddress.ip_interface(self.ip_of(r, i)).network)
                    conn[r][net] = i
                    if x.get("ospf") or x.get("role") == "gw":
                        owned[r].add(net)
        ext_up = {}
        for r in self.R:
            for ip in self.bgp_nbr[r]:
                if self.bgp_state.get((r, ip)) == "Established":
                    pn = self.inv_owner(ip)
                    if pn and self.N[pn].get("external"):
                        ext_up[r] = (ip, pn)
                        for pfx in self.N[pn].get("announce", []):
                            owned[r].add(pfx)
        out = {}
        for r in self.R:
            rt = {}
            if self.N[r].get("external"):
                if self.N[r].get("lo"):
                    rt[self.N[r]["lo"] + "/32"] = {"proto": "connected", "nh": ["lo"]}
                for pfx in self.N[r].get("announce", []):
                    rt[pfx] = {"proto": "static", "nh": ["blackhole"]}
                for i, x in self.N[r]["ifaces"].items():
                    if self.link_up(r, i, t):
                        rt[str(ipaddress.ip_interface(self.ip_of(r, i)).network)] = {"proto": "connected", "nh": [i]}
                for ip in self.bgp_nbr[r]:
                    if self.bgp_state.get((r, ip)) == "Established":
                        rt["10.0.0.0/8"] = {"proto": "bgp", "nh": [ip]}
                out[r] = rt
                continue
            # Dijkstra with ECMP first hops
            dist, first = {r: 0}, {r: set()}
            pq = [(0, r)]
            while pq:
                d, u = heapq.heappop(pq)
                if d > dist[u]:
                    continue
                for v, i, nh in G[u]:
                    nd = d + 1
                    fh = {(i, nh)} if u == r else first[u]
                    if v not in dist or nd < dist[v]:
                        dist[v], first[v] = nd, set(fh)
                        heapq.heappush(pq, (nd, v))
                    elif nd == dist[v]:
                        first[v] |= fh
            for v in dist:
                for pfx in sorted(owned[v]):  # sorted: same bytes for the same seed
                    if v == r:
                        continue
                    if pfx in conn[r]:
                        continue
                    cur = rt.get(pfx)
                    if cur is None or cur["_d"] > dist[v]:
                        rt[pfx] = {"proto": "ospf", "nh": sorted(n for _, n in first[v]), "_d": dist[v]}
                    elif cur["_d"] == dist[v]:
                        cur["nh"] = sorted(set(cur["nh"]) | {n for _, n in first[v]})
            for pfx, i in conn[r].items():
                rt[pfx] = {"proto": "connected", "nh": [i]}
            if self.N[r].get("lo"):
                rt[self.N[r]["lo"] + "/32"] = {"proto": "connected", "nh": ["lo"]}
            if r in ext_up:
                for pfx in self.N[ext_up[r][1]].get("announce", []):
                    rt[pfx] = {"proto": "bgp", "nh": [ext_up[r][0]]}
            for pfx, nh in self.static[r].items():
                rt[pfx] = {"proto": "static", "nh": [nh]}
            for v in rt.values():
                v.pop("_d", None)
            out[r] = rt
        return out

    def inv_owner(self, ip):
        ip = ip.split("/")[0]
        for n, d in self.N.items():
            if d["kind"] == "router":
                if d.get("lo") == ip:
                    return n
                for i in d["ifaces"]:
                    if self.ip_of(n, i).split("/")[0] == ip:
                        return n
            elif d["kind"] == "host" and self.host_ip[n].split("/")[0] == ip:
                return n
        return None

    # ------------------------------------------------------------ forwarding
    def _lpm(self, rt, ip):
        a = ipaddress.ip_address(ip)
        best, bl = None, -1
        for pfx, e in rt.items():
            n = ipaddress.ip_network(pfx, strict=False)
            if a in n and n.prefixlen > bl:
                best, bl = (pfx, e), n.prefixlen
        return best

    def deliver_l2_from_router(self, r, i, ip, t):
        """Router r on gw iface i sends to host ip in its subnet."""
        x = self.N[r]["ifaces"][i]
        s, p = x["peer"], x["peer_if"]
        if not self.link_up(r, i, t):
            return False
        vlan = self.port_tag(s, p)
        if (r, ip) in self.arp_static:
            return False
        owners = [h for h in self.H if self.host_ip[h].split("/")[0] == ip] + \
                 [h for h in self.H if ip in self.host_extra[h]]
        if not owners:
            return False
        h = owners[0] if len(owners) == 1 else self.rng.choice(owners)
        if h != owners[0]:
            return False  # ARP points at the impostor
        hs, hp = self.host_attach(h)
        found = self.l2_reach(s, vlan, t, lambda sw, port, xx: (sw, port) if (sw, port) == (hs, hp) else None)
        if not found or self.flow_drop(hs, ip):
            return False
        return self.rng.random() >= self.l2_lossy()

    def route_from(self, r, dst, t, hops, ttl=12, in_if=None):
        """Forward from router r toward dst; returns ok. Appends hop IPs."""
        if ttl <= 0:
            return False
        if in_if and (r, in_if) in self.ingress_drop:
            return False
        if in_if:
            hops.append(self.ip_of(r, in_if).split("/")[0])
        if dst == self.N[r].get("lo") or any(self.ip_of(r, i).split("/")[0] == dst for i in self.N[r]["ifaces"]):
            return True
        rts = self._routes_now[r]
        m = self._lpm(rts, dst)
        if m is None:
            return False
        pfx, e = m
        if any(ipaddress.ip_address(dst) in ipaddress.ip_network(a) for a in self.fwd_acl[r]):
            return False
        if e["nh"] == ["blackhole"]:
            return False
        if e["proto"] == "connected":
            i = e["nh"][0]
            x = self.N[r]["ifaces"].get(i, {})
            if x.get("role") == "gw":
                return self.deliver_l2_from_router(r, i, dst, t)
            return False
        nh = self.rng.choice(e["nh"])
        for i, x in self.N[r]["ifaces"].items():
            if x.get("ip") and ipaddress.ip_address(nh) in ipaddress.ip_interface(self.ip_of(r, i)).network:
                if not self.link_up(r, i, t):
                    return False
                lk = x.get("link")
                if lk in self.loss and self.rng.random() < self.loss[lk]:
                    return False
                return self.route_from(x["peer"], dst, t, hops, ttl - 1, in_if=x["peer_if"])
        return False

    def host_send(self, h, dst, t, hops, reply=False):
        hip = ipaddress.ip_interface(self.host_ip[h])
        v = self.host_vlan(h, t)
        if v is None:
            return False
        s, p = self.host_attach(h)
        if (s, p) in self.ingress_drop:
            return False
        if self.rng.random() < self.l2_lossy():
            return False
        a = ipaddress.ip_address(dst)
        if a in hip.network:
            # on-link: another host or the gateway
            def want(sw, port, x):
                peer = x.get("peer")
                if self.N.get(peer, {}).get("kind") == "host" and self.host_ip[peer].split("/")[0] == dst:
                    return peer
                if self.N.get(peer, {}).get("kind") == "router" and self.ip_of(peer, x["peer_if"]).split("/")[0] == dst:
                    return peer
                return None
            found = self.l2_reach(s, v, t, want)
            if not found:
                return False
            tgt = found[0]
            if self.N[tgt]["kind"] == "host":
                ts, tp = self.host_attach(tgt)
                if self.flow_drop(ts, dst) or self.flow_drop(s, self.host_ip[h].split("/")[0]):
                    return False
                return True
            # gateway answers if it can reach us back
            return self.router_reply(tgt, h, t)
        gw = self.host_gw[h]
        if ipaddress.ip_address(gw) not in hip.network:
            return False
        def want_gw(sw, port, x):
            peer = x.get("peer")
            if self.N.get(peer, {}).get("kind") == "router" and self.ip_of(peer, x["peer_if"]).split("/")[0] == gw:
                return (peer, x["peer_if"])
            return None
        found = self.l2_reach(s, v, t, want_gw)
        if not found:
            return False
        r, i = found[0]
        hops.append(gw)
        ok = self.route_from(r, dst, t, hops, in_if=None)
        if not ok:
            return False
        return True if reply else self.reply_to_host(dst, h, t)

    def router_reply(self, r, h, t):
        ip = self.host_ip[h].split("/")[0]
        rt = self._routes_now[r]
        m = self._lpm(rt, ip)
        if not m or m[1]["proto"] != "connected":
            return False
        return self.deliver_l2_from_router(r, m[1]["nh"][0], ip, t)

    def reply_to_host(self, dst, h, t):
        o = self.inv_owner(dst)
        ip = self.host_ip[h].split("/")[0]
        if o is None:
            return False
        if self.N[o]["kind"] == "router":
            hops = []
            return self.route_from(o, ip, t, hops)
        hops = []
        return self.host_send(o, ip, t, hops, reply=True)

    _in_reply = False

    def probe(self, h, dst, t):
        hops = []
        ok = self.host_send(h, dst, t, hops)
        return ok, hops
