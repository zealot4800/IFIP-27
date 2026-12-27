"""The fault catalogue: 18 L2/L3 fault types plus a normal class.

Each fault has
  pick(lab, rng)          -> target dict (device, interface, parameters), or None
  inject(lab, tgt)        -> state needed to revert
  revert(lab, tgt, state)
and fixed metadata (root layer, symptom layer, fix). Every command that changes
the lab goes through Lab.sh/config with log=True, so the label records the
exact injection and revert commands.

Faults that need tc netem (degraded_link) or the 8021q module are not tested on
kernels without them; pick() still works, inject() reports the error.
"""
import ipaddress
import threading
import time

REGISTRY = {}


def fault(name, root, symptom, fix, needs=()):
    def deco(cls):
        cls.name, cls.root_layer, cls.symptom_layer, cls.fix = name, root, symptom, fix
        cls.needs = needs
        REGISTRY[name] = cls()
        return cls
    return deco


def _choice(rng, seq):
    seq = list(seq)
    return rng.choice(seq) if seq else None


def _p2p(lab, rng):
    """A random router end of a router-router link."""
    c = _choice(rng, lab.ifaces("p2p"))
    if not c:
        return None
    r, i, d = c
    return {"device": r, "interface": i, "peer": d["peer"], "peer_if": d["peer_if"],
            "link": d["link"]}


def _forwarding(lab, sw, port):
    """False when RSTP has this port blocked (Alternate/Backup, Discarding).

    A fault on a blocked backup trunk carries no traffic and leaves almost no
    evidence, so L2 faults are only placed on trunks that are forwarding now.
    """
    rc, out, _ = lab.sh(sw, f"ovs-appctl rstp/show {sw}")
    for line in out.splitlines():
        f = line.split()
        if f and f[0] == port:
            return "Forwarding" in line
    return True


def _live_trunks(lab):
    return [(s, p, d) for s, p, d in lab.switch_ports("trunk")
            if _forwarding(lab, s, p) and _forwarding(lab, d["peer"], d["peer_if"])]


def _link_end(lab, rng):
    """A router p2p port or a forwarding OVS trunk port."""
    cands = [("router", r, i, d) for r, i, d in lab.ifaces("p2p")]
    cands += [("switch", s, p, d) for s, p, d in _live_trunks(lab)]
    c = _choice(rng, cands)
    if not c:
        return None
    _, dev, ifn, d = c
    return {"device": dev, "interface": ifn, "peer": d["peer"], "peer_if": d["peer_if"],
            "link": d["link"]}


class Fault:
    transient_ok = True

    def meta(self):
        return {"type": self.name, "root_layer": self.root_layer,
                "symptom_layer": self.symptom_layer, "fix": self.fix}


# ---------------------------------------------------------------- L2 roots
@fault("link_down", "L2", "L3", "restore link; confirm reroute")
class LinkDown(Fault):
    def pick(self, lab, rng):
        return _link_end(lab, rng)

    def inject(self, lab, t):
        lab.sh(t["device"], f"ip link set dev {t['interface']} down", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"ip link set dev {t['interface']} up", log=True)


@fault("link_flap", "L2", "L3", "shut or dampen port")
class LinkFlap(Fault):
    def pick(self, lab, rng):
        t = _link_end(lab, rng)
        if t:
            t["params"] = {"down_s": round(rng.uniform(1, 3), 1),
                           "up_s": round(rng.uniform(2, 6), 1)}
        return t

    def inject(self, lab, t):
        stop = threading.Event()
        p = t["params"]
        lab.cmdlog.append({"t": time.time(), "node": t["device"],
                           "cmd": f"loop: ip link set dev {t['interface']} down; sleep "
                                  f"{p['down_s']}; ip link set dev {t['interface']} up; "
                                  f"sleep {p['up_s']}"})

        def loop():
            while not stop.is_set():
                lab.sh(t["device"], f"ip link set dev {t['interface']} down")
                if stop.wait(p["down_s"]):
                    break
                lab.sh(t["device"], f"ip link set dev {t['interface']} up")
                stop.wait(p["up_s"])
        th = threading.Thread(target=loop, daemon=True)
        th.start()
        return {"stop": stop, "thread": th}

    def revert(self, lab, t, s):
        s["stop"].set()
        s["thread"].join(timeout=10)
        lab.sh(t["device"], f"ip link set dev {t['interface']} up", log=True)


@fault("degraded_link", "L2", "L3", "raise OSPF cost; replace link", needs=("netem",))
class Degraded(Fault):
    def pick(self, lab, rng):
        t = _link_end(lab, rng)
        if t:
            mode = rng.choice(["loss", "corrupt"])
            t["params"] = {"mode": mode, "percent": rng.choice([2, 5, 10, 20, 30])}
        return t

    def inject(self, lab, t):
        p = t["params"]
        lab.sh(t["device"], f"tc qdisc replace dev {t['interface']} root netem "
                            f"{p['mode']} {p['percent']}%", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"tc qdisc del dev {t['interface']} root", log=True)


@fault("unidirectional_link", "L2", "L3", "disable link; raise cost")
class Unidirectional(Fault):
    """Drop everything arriving on one end, so traffic flows one way only.

    On an OVS port this works only with the kernel datapath: the userspace
    (netdev) datapath reads frames with AF_PACKET before any ingress hook, so
    the drop would never apply. pick() keeps to router ports in that case.
    """

    def pick(self, lab, rng):
        sw = lab.switches()
        if sw and lab.sh(sw[0], f"ovs-vsctl get bridge {sw[0]} datapath_type")[1] \
                .strip().strip('"') == "netdev":
            return _p2p(lab, rng)
        return _link_end(lab, rng)

    def inject(self, lab, t):
        ifn, tbl = t["interface"], "faultlab_uni"
        # Prefer tc matchall; fall back to an nftables netdev ingress hook.
        rc, _, _ = lab.sh(t["device"], f"tc qdisc add dev {ifn} ingress && "
                                       f"tc filter add dev {ifn} ingress matchall action drop",
                          log=True)
        if rc == 0:
            return {"how": "tc"}
        lab.sh(t["device"], f"tc qdisc del dev {ifn} ingress 2>/dev/null; true")
        lab.sh(t["device"], f"nft add table netdev {tbl} && nft add chain netdev {tbl} in "
                            f"'{{ type filter hook ingress device {ifn} priority 0; policy drop; }}'",
               log=True, check=True)
        return {"how": "nft", "table": tbl}

    def revert(self, lab, t, s):
        if s["how"] == "tc":
            lab.sh(t["device"], f"tc qdisc del dev {t['interface']} ingress", log=True)
        else:
            lab.sh(t["device"], f"nft delete table netdev {s['table']}", log=True)


@fault("mtu_mismatch", "L2", "L3", "align MTU")
class MtuMismatch(Fault):
    def pick(self, lab, rng):
        t = _p2p(lab, rng)
        if t:
            t["params"] = {"mtu": rng.choice([1400, 1450, 1476, 1492])}
        return t

    def inject(self, lab, t):
        rc, out, _ = lab.sh(t["device"], f"cat /sys/class/net/{t['interface']}/mtu")
        orig = int(out.strip() or 1500)
        lab.sh(t["device"], f"ip link set dev {t['interface']} mtu {t['params']['mtu']}",
               log=True, check=True)
        # An MTU change alone leaves a Full adjacency up until it next resets.
        # Reset it, as a reload or link bounce would, so the DBD MTU check runs.
        lab.vtysh(t["device"], f"clear ip ospf interface {t['interface']}", log=True)
        return {"orig": orig}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"ip link set dev {t['interface']} mtu {s['orig']}", log=True)
        lab.vtysh(t["device"], f"clear ip ospf interface {t['interface']}", log=True)


@fault("vlan_mismatch", "L2", "L3", "correct VLAN tag")
class VlanMismatch(Fault):
    def pick(self, lab, rng):
        cands = lab.switch_ports("access") + lab.switch_ports("gw") + _live_trunks(lab)
        c = _choice(rng, cands)
        if not c:
            return None
        s, p, d = c
        t = {"device": s, "interface": p, "peer": d["peer"], "link": d["link"]}
        if "tag" in d:
            vlans = sorted({x.get("tag") for _, _, x in lab.switch_ports() if x.get("tag")})
            others = [v for v in vlans if v != d["tag"]]
            t["params"] = {"field": "tag", "orig": d["tag"],
                           "wrong": rng.choice(others) if others else 999}
        else:
            drop = rng.choice(d["trunks"])
            t["params"] = {"field": "trunks", "orig": d["trunks"],
                           "wrong": [v for v in d["trunks"] if v != drop], "removed": drop}
        return t

    def _set(self, lab, t, val):
        if t["params"]["field"] == "tag":
            cmd = f"ovs-vsctl set port {t['interface']} tag={val}"
        else:
            cmd = f"ovs-vsctl set port {t['interface']} trunks={','.join(map(str, val))}"
        lab.sh(t["device"], cmd, log=True, check=True)

    def inject(self, lab, t):
        self._set(lab, t, t["params"]["wrong"])
        return {}

    def revert(self, lab, t, s):
        self._set(lab, t, t["params"]["orig"])


@fault("l2_loop", "L2", "L2", "enable STP/RSTP or block port")
class L2Loop(Fault):
    """Turn RSTP off on a pair of switches joined by redundant trunks."""

    def pick(self, lab, rng):
        pairs = {}
        for s, p, d in lab.switch_ports("trunk"):
            key = tuple(sorted((s, d["peer"])))
            pairs[key] = pairs.get(key, 0) + 1
        loops = [k for k, n in pairs.items() if n >= 4]  # >=2 links, counted from both ends
        k = _choice(rng, loops)
        return {"device": k[0], "interface": None, "peer": k[1]} if k else None

    def inject(self, lab, t):
        for sw in (t["device"], t["peer"]):
            lab.sh(sw, f"ovs-vsctl set bridge {sw} rstp_enable=false", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        for sw in (t["device"], t["peer"]):
            lab.sh(sw, f"ovs-vsctl set bridge {sw} rstp_enable=true", log=True)


@fault("bad_flow_rule", "L2/L3", "L3", "remove rule")
class BadFlow(Fault):
    COOKIE = "0xfa17"

    def pick(self, lab, rng):
        h = _choice(rng, lab.hosts())
        if not h:
            return None
        sw = lab.nodes[h]["sw"]
        return {"device": sw, "interface": lab.nodes[h]["sw_port"],
                "params": {"dst": lab.host_ip(h), "victim": h}}

    def inject(self, lab, t):
        lab.sh(t["device"], f"ovs-ofctl -O OpenFlow13 add-flow {t['device']} "
                            f"'cookie={self.COOKIE},priority=60000,ip,nw_dst={t['params']['dst']},"
                            f"actions=drop'", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"ovs-ofctl -O OpenFlow13 del-flows {t['device']} "
                            f"'cookie={self.COOKIE}/-1'", log=True)


# ---------------------------------------------------------------- L3 roots
@fault("ip_subnet_mismatch", "L3", "L3", "fix addressing")
class SubnetMismatch(Fault):
    def pick(self, lab, rng):
        if rng.random() < 0.5:
            t = _p2p(lab, rng)
            if not t:
                return None
            ip = lab.nodes[t["device"]]["ifaces"][t["interface"]]["ip"]
            t["params"] = {"orig": ip, "wrong": f"10.0.250.{rng.randrange(0, 254, 2)}/31",
                           "where": "router"}
            return t
        h = _choice(rng, lab.hosts())
        ip = lab.nodes[h]["ip"]
        iface = ipaddress.ip_interface(ip)
        wrong = rng.choice([f"{iface.ip}/28", f"{iface.ip}/30",
                            f"{ipaddress.ip_address(int(iface.ip) + 256)}/24"])
        if ipaddress.ip_interface(wrong).network.overlaps(
                ipaddress.ip_network(lab.nodes[h]["gw"] + "/32")):
            wrong = f"{ipaddress.ip_address(int(iface.ip) + 256)}/24"
        return {"device": h, "interface": "eth1",
                "params": {"orig": ip, "wrong": wrong, "where": "host",
                           "gw": lab.nodes[h]["gw"]}}

    def inject(self, lab, t):
        p = t["params"]
        lab.sh(t["device"], f"ip addr del {p['orig']} dev {t['interface']} && "
                            f"ip addr add {p['wrong']} dev {t['interface']}", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        p = t["params"]
        cmd = (f"ip addr del {p['wrong']} dev {t['interface']}; "
               f"ip addr add {p['orig']} dev {t['interface']}")
        if p["where"] == "host":
            cmd += f"; ip route replace default via {p['gw']}"
        lab.sh(t["device"], cmd, log=True)


@fault("duplicate_ip", "L3", "L3", "reassign address")
class DuplicateIp(Fault):
    def pick(self, lab, rng):
        by_net = {}
        for h in lab.hosts():
            by_net.setdefault(str(ipaddress.ip_interface(lab.nodes[h]["ip"]).network),
                              []).append(h)
        nets = [hs for hs in by_net.values() if len(hs) >= 2]
        if not nets:
            return None
        a, b = rng.sample(_choice(rng, nets), 2)
        return {"device": b, "interface": "eth1",
                "params": {"stolen_ip": lab.nodes[a]["ip"], "owner": a}}

    def inject(self, lab, t):
        ip = t["params"]["stolen_ip"]
        a = ip.split("/")[0]
        lab.sh(t["device"], f"ip addr add {ip} dev eth1", log=True, check=True)
        # Announce the stolen address with a gratuitous ARP whose sender IP is
        # that address, so neighbours' caches flip to the impostor. Linux only
        # overrides an existing entry for a gratuitous ARP; a plain request or
        # ping from the address leaves a REACHABLE entry alone. Two syntaxes:
        # Thomas Habets' arping (-S source IP) and iputils/busybox (-s source IP).
        lab.sh(t["device"], f"arping -U -S {a} -c 2 -I eth1 {a} >/dev/null 2>&1; "
                            f"arping -U -s {a} -c 2 -I eth1 {a} >/dev/null 2>&1; "
                            f"ping -c 2 -W 1 -I {a} {lab.nodes[t['device']]['gw']} >/dev/null 2>&1; true",
               log=True)
        return {}

    def revert(self, lab, t, s):
        ip = t["params"]["stolen_ip"]
        a = ip.split("/")[0]
        lab.sh(t["device"], f"ip addr del {ip} dev eth1", log=True)
        # The rightful owner re-announces, as an operator would after removing
        # the duplicate, so caches point back at it straight away.
        owner = t["params"].get("owner")
        if owner:
            lab.sh(owner, f"arping -U -S {a} -c 2 -I eth1 {a} >/dev/null 2>&1; "
                          f"arping -U -s {a} -c 2 -I eth1 {a} >/dev/null 2>&1; true", log=True)


@fault("wrong_arp_entry", "L3", "L3", "flush entry")
class WrongArp(Fault):
    def pick(self, lab, rng):
        h = _choice(rng, lab.hosts())
        gw = lab.nodes[h]["gw"]
        for r, i, d in lab.ifaces("gw"):
            if d["ip"].split("/")[0] == gw:
                return {"device": r, "interface": i,
                        "params": {"ip": lab.host_ip(h), "victim": h,
                                   "mac": "02:00:de:ad:be:%02x" % rng.randrange(256)}}
        return None

    def inject(self, lab, t):
        p = t["params"]
        lab.sh(t["device"], f"ip neigh replace {p['ip']} lladdr {p['mac']} "
                            f"dev {t['interface']} nud permanent", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"ip neigh del {t['params']['ip']} dev {t['interface']}", log=True)


@fault("ospf_timer_mismatch", "L3", "L3", "align timers")
class OspfTimers(Fault):
    def pick(self, lab, rng):
        t = _p2p(lab, rng)
        if t:
            h = rng.choice([1, 5, 10])
            t["params"] = {"hello": h, "dead": 4 * h, "orig_hello": lab.inv["ospf"]["hello"],
                           "orig_dead": lab.inv["ospf"]["dead"]}
        return t

    def inject(self, lab, t):
        p = t["params"]
        lab.config(t["device"], f"interface {t['interface']}",
                   f"ip ospf hello-interval {p['hello']}", f"ip ospf dead-interval {p['dead']}")
        return {}

    def revert(self, lab, t, s):
        p = t["params"]
        lab.config(t["device"], f"interface {t['interface']}",
                   f"ip ospf hello-interval {p['orig_hello']}",
                   f"ip ospf dead-interval {p['orig_dead']}")


@fault("ospf_area_mismatch", "L3", "L3", "align area")
class OspfArea(Fault):
    def pick(self, lab, rng):
        t = _p2p(lab, rng)
        if t:
            t["params"] = {"area": rng.choice(["0.0.0.1", "0.0.0.2", "0.0.0.10"])}
        return t

    def inject(self, lab, t):
        lab.config(t["device"], f"interface {t['interface']}", "no ip ospf area",
                   f"ip ospf area {t['params']['area']}")
        return {}

    def revert(self, lab, t, s):
        lab.config(t["device"], f"interface {t['interface']}", "no ip ospf area",
                   "ip ospf area 0")


@fault("bgp_session_failure", "L3", "L3", "fix peer config")
class BgpFail(Fault):
    def pick(self, lab, rng):
        rs = [r for r in lab.routers(external=False) if lab.nodes[r].get("bgp_peers")]
        r = _choice(rng, rs)
        if not r:
            return None
        peer = rng.choice(lab.nodes[r]["bgp_peers"])
        mode = rng.choice(["wrong_asn", "wrong_neighbor_ip"])
        return {"device": r, "interface": None, "peer": peer["name"],
                "params": {"mode": mode, "neighbor": peer["ip"], "asn": peer["asn"],
                           "local_asn": lab.nodes[r]["asn"],
                           "wrong_asn": peer["asn"] + 99,
                           "wrong_ip": str(ipaddress.ip_address(peer["ip"]) + 2)}}

    def _nbr(self, p, ip, asn):
        return [f"router bgp {p['local_asn']}", f"neighbor {ip} remote-as {asn}",
                f"neighbor {ip} timers 3 9", "address-family ipv4 unicast",
                f"neighbor {ip} activate", "exit-address-family"]

    def inject(self, lab, t):
        p = t["params"]
        if p["mode"] == "wrong_asn":
            lab.config(t["device"], f"router bgp {p['local_asn']}",
                       f"neighbor {p['neighbor']} remote-as {p['wrong_asn']}")
        else:
            lab.config(t["device"], f"router bgp {p['local_asn']}",
                       f"no neighbor {p['neighbor']}",
                       *self._nbr(p, p["wrong_ip"], p["asn"])[1:])
        return {}

    def revert(self, lab, t, s):
        p = t["params"]
        if p["mode"] == "wrong_asn":
            lab.config(t["device"], f"router bgp {p['local_asn']}",
                       f"neighbor {p['neighbor']} remote-as {p['asn']}")
        else:
            lab.config(t["device"], f"router bgp {p['local_asn']}",
                       f"no neighbor {p['wrong_ip']}", *self._nbr(p, p["neighbor"], p["asn"])[1:])


def _remote_prefix(lab, rng, routers):
    nets = [n for n in lab.subnets() if not (lab.owner_of(n) & set(routers))]
    return _choice(rng, nets)


@fault("static_route_blackhole", "L3", "L3", "remove route")
class StaticBlackhole(Fault):
    def pick(self, lab, rng):
        r = _choice(rng, lab.routers(external=False))
        pfx = _remote_prefix(lab, rng, [r])
        return {"device": r, "interface": None, "params": {"prefix": pfx}} if pfx else None

    def inject(self, lab, t):
        lab.config(t["device"], f"ip route {t['params']['prefix']} blackhole")
        return {}

    def revert(self, lab, t, s):
        lab.config(t["device"], f"no ip route {t['params']['prefix']} blackhole")


@fault("routing_loop", "L3", "L3", "remove one route")
class RoutingLoop(Fault):
    def pick(self, lab, rng):
        t = _p2p(lab, rng)
        if not t:
            return None
        a, b = t["device"], t["peer"]
        pfx = _remote_prefix(lab, rng, [a, b])
        if not pfx:
            return None
        ip_a = lab.nodes[a]["ifaces"][t["interface"]]["ip"].split("/")[0]
        ip_b = lab.nodes[b]["ifaces"][t["peer_if"]]["ip"].split("/")[0]
        t["params"] = {"prefix": pfx, "a_nexthop": ip_b, "b_nexthop": ip_a}
        return t

    def inject(self, lab, t):
        p = t["params"]
        lab.config(t["device"], f"ip route {p['prefix']} {p['a_nexthop']}")
        lab.config(t["peer"], f"ip route {p['prefix']} {p['b_nexthop']}")
        return {}

    def revert(self, lab, t, s):
        p = t["params"]
        lab.config(t["device"], f"no ip route {p['prefix']} {p['a_nexthop']}")
        lab.config(t["peer"], f"no ip route {p['prefix']} {p['b_nexthop']}")


@fault("acl_drop", "L3", "L3", "remove rule")
class AclDrop(Fault):
    TAG = "-m comment --comment faultlab"

    def pick(self, lab, rng):
        t = _p2p(lab, rng)
        if not t:
            return None
        modes = ["forward_subnet", "block_ospf"]
        if lab.nodes[t["device"]].get("bgp_peers"):
            modes.append("block_bgp")
        mode = rng.choice(modes)
        if mode == "forward_subnet":
            pfx = _remote_prefix(lab, rng, [t["device"]])
            rule = f"FORWARD -d {pfx} {self.TAG} -j DROP"
        elif mode == "block_ospf":
            rule = f"INPUT -i {t['interface']} -p 89 {self.TAG} -j DROP"
        else:
            rule = f"INPUT -p tcp --dport 179 {self.TAG} -j DROP"
        t["params"] = {"mode": mode, "rule": rule}
        return t

    def inject(self, lab, t):
        lab.sh(t["device"], f"iptables -I {t['params']['rule']}", log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"iptables -D {t['params']['rule']}", log=True)


@fault("wrong_default_gateway", "L3", "L3", "fix gateway")
class WrongGateway(Fault):
    def pick(self, lab, rng):
        h = _choice(rng, lab.hosts())
        net = ipaddress.ip_interface(lab.nodes[h]["ip"]).network
        wrong = str(net.network_address + rng.choice([2, 3, 250, 254]))
        return {"device": h, "interface": "eth1",
                "params": {"orig": lab.nodes[h]["gw"], "wrong": wrong}}

    def inject(self, lab, t):
        lab.sh(t["device"], f"ip route replace default via {t['params']['wrong']}",
               log=True, check=True)
        return {}

    def revert(self, lab, t, s):
        lab.sh(t["device"], f"ip route replace default via {t['params']['orig']}", log=True)


# ---------------------------------------------------------------- normal class
@fault("normal", "-", "-", "no action")
class Normal(Fault):
    """Benign events that must not raise an incident."""
    transient_ok = False

    def pick(self, lab, rng):
        mode = rng.choice(["quiet", "traffic_spike", "counter_noise"])
        hs = lab.hosts()
        a, b = rng.sample(hs, 2)
        return {"device": a, "interface": None,
                "params": {"mode": mode, "dst": lab.host_ip(b), "seconds": rng.randint(15, 40)}}

    def inject(self, lab, t):
        p = t["params"]
        if p["mode"] == "quiet":
            return {}
        if p["mode"] == "traffic_spike":  # iperf3 when present, else a ping burst
            dst = [h for h in lab.hosts() if lab.host_ip(h) == p["dst"]][0]
            lab.sh(dst, "iperf3 -s -1 -D >/dev/null 2>&1", log=True)
            cmd = (f"iperf3 -c {p['dst']} -t {p['seconds']} >/dev/null 2>&1 || "
                   f"ping -i 0.002 -c {p['seconds'] * 400} -q {p['dst']} >/dev/null 2>&1")
        else:
            cmd = f"ping -i 0.05 -c {p['seconds'] * 20} -s 1000 -q {p['dst']} >/dev/null 2>&1"
        th = threading.Thread(target=lab.sh, args=(t["device"], cmd),
                              kwargs={"timeout": p["seconds"] + 30, "log": True}, daemon=True)
        th.start()
        return {"thread": th}

    def revert(self, lab, t, s):
        pass


FAULT_TYPES = [n for n in REGISTRY if n != "normal"]
