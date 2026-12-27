"""The fault catalogue in the model: the same 18 types and target choices as
testbed/faultlab/faults.py, applied to simulation.network.Lab instead of a lab."""
import ipaddress
from collections import defaultdict


def pick(lab, ftype, rng):
    N = lab.N
    p2p = [(r, i, x) for r in lab.R for i, x in N[r]["ifaces"].items()
           if x.get("role") == "p2p" and not N[r].get("external")]
    trunks = [(s, p, x) for s in lab.S for p, x in N[s]["ports"].items()
              if x.get("role") == "trunk" and lab.forwarding(s, p)]

    def link_end():
        c = rng.choice([("r",) + a for a in p2p] + [("s",) + a for a in trunks])
        _, d, i, x = c
        return {"device": d, "interface": i, "peer": x["peer"], "peer_if": x["peer_if"], "link": x.get("link")}

    def p2p_t():
        r, i, x = rng.choice(p2p)
        return {"device": r, "interface": i, "peer": x["peer"], "peer_if": x["peer_if"], "link": x.get("link")}
    if ftype in ("link_down", "degraded_link"):
        t = link_end()
        if ftype == "degraded_link":
            t["params"] = {"mode": rng.choice(["loss", "corrupt"]), "percent": rng.choice([5, 10, 20, 30])}
        return t
    if ftype == "link_flap":
        t = link_end()
        t["params"] = {"down_s": round(rng.uniform(1, 3), 1), "up_s": round(rng.uniform(2, 6), 1)}
        return t
    if ftype == "unidirectional_link":
        return link_end()
    if ftype == "mtu_mismatch":
        t = p2p_t()
        t["params"] = {"mtu": rng.choice([1400, 1450, 1476, 1492])}
        return t
    if ftype == "vlan_mismatch":
        cands = [(s, p, x) for s in lab.S for p, x in N[s]["ports"].items()
                 if x.get("role") in ("access", "gw")] + trunks
        s, p, x = rng.choice(cands)
        t = {"device": s, "interface": p, "peer": x["peer"], "link": x.get("link")}
        if "tag" in x:
            vlans = sorted({y.get("tag") for ss in lab.S for y in N[ss]["ports"].values() if y.get("tag")})
            t["params"] = {"field": "tag", "orig": x["tag"], "wrong": rng.choice([v for v in vlans if v != x["tag"]] or [999])}
        else:
            drop = rng.choice(x["trunks"])
            t["params"] = {"field": "trunks", "orig": x["trunks"], "wrong": [v for v in x["trunks"] if v != drop]}
        return t
    if ftype == "l2_loop":
        pairs = defaultdict(int)
        for s in lab.S:
            for p, x in N[s]["ports"].items():
                if x.get("role") == "trunk":
                    pairs[tuple(sorted((s, x["peer"])))] += 1
        loops = [k for k, n in pairs.items() if n >= 4]
        if not loops:
            return None
        k = rng.choice(loops)
        return {"device": k[0], "interface": None, "peer": k[1]}
    if ftype == "bad_flow_rule":
        h = rng.choice(lab.H)
        return {"device": N[h]["sw"], "interface": N[h]["sw_port"],
                "params": {"dst": lab.host_ip[h].split("/")[0], "victim": h}}
    if ftype == "ip_subnet_mismatch":
        if rng.random() < 0.5:
            t = p2p_t()
            t["params"] = {"orig": N[t["device"]]["ifaces"][t["interface"]]["ip"],
                           "wrong": f"10.0.250.{rng.randrange(0, 254, 2)}/31", "where": "router"}
            return t
        h = rng.choice(lab.H)
        ip = ipaddress.ip_interface(lab.host_ip[h])
        return {"device": h, "interface": "eth1",
                "params": {"orig": str(ip), "wrong": f"{ipaddress.ip_address(int(ip.ip) + 256)}/24", "where": "host"}}
    if ftype == "duplicate_ip":
        by = defaultdict(list)
        for h in lab.H:
            by[str(ipaddress.ip_interface(lab.host_ip[h]).network)].append(h)
        nets = [v for v in by.values() if len(v) >= 2]
        if not nets:
            return None
        a, b = rng.sample(rng.choice(nets), 2)
        return {"device": b, "interface": "eth1", "params": {"stolen_ip": lab.host_ip[a], "victim": a}}
    if ftype == "wrong_arp_entry":
        h = rng.choice(lab.H)
        for r in lab.R:
            for i, x in N[r]["ifaces"].items():
                if x.get("role") == "gw" and x["ip"].split("/")[0] == lab.host_gw[h]:
                    return {"device": r, "interface": i, "params": {"ip": lab.host_ip[h].split("/")[0], "victim": h,
                                                                    "mac": "02:00:de:ad:be:%02x" % rng.randrange(256)}}
        return None
    if ftype == "ospf_timer_mismatch":
        t = p2p_t()
        hh = rng.choice([1, 5, 10])
        t["params"] = {"hello": hh, "dead": 4 * hh}
        return t
    if ftype == "ospf_area_mismatch":
        t = p2p_t()
        t["params"] = {"area": rng.choice(["0.0.0.1", "0.0.0.2", "0.0.0.10"])}
        return t
    if ftype == "bgp_session_failure":
        rs = [r for r in lab.R if not N[r].get("external") and N[r].get("bgp_peers")]
        if not rs:
            return None
        r = rng.choice(rs)
        peer = rng.choice(N[r]["bgp_peers"])
        return {"device": r, "interface": None, "peer": peer["name"],
                "params": {"mode": rng.choice(["wrong_asn", "wrong_neighbor_ip"]), "neighbor": peer["ip"],
                           "asn": peer["asn"], "wrong_asn": peer["asn"] + 99,
                           "wrong_ip": str(ipaddress.ip_address(peer["ip"]) + 2)}}
    subnets = sorted({str(ipaddress.ip_interface(lab.host_ip[h]).network) for h in lab.H})

    def remote(rs):
        own = set()
        for r in rs:
            for i, x in N[r]["ifaces"].items():
                if x.get("role") == "gw":
                    own.add(str(ipaddress.ip_interface(x["ip"]).network))
        c = [s for s in subnets if s not in own]
        return rng.choice(c) if c else None
    if ftype == "static_route_blackhole":
        r = rng.choice([r for r in lab.R if not N[r].get("external")])
        return {"device": r, "interface": None, "params": {"prefix": remote([r])}}
    if ftype == "routing_loop":
        t = p2p_t()
        pfx = remote([t["device"], t["peer"]])
        t["params"] = {"prefix": pfx,
                       "a_nexthop": N[t["peer"]]["ifaces"][t["peer_if"]]["ip"].split("/")[0],
                       "b_nexthop": N[t["device"]]["ifaces"][t["interface"]]["ip"].split("/")[0]}
        return t
    if ftype == "acl_drop":
        t = p2p_t()
        modes = ["forward_subnet", "block_ospf"] + (["block_bgp"] if N[t["device"]].get("bgp_peers") else [])
        # in T2 pick() can land on leaf4 with bgp; make that likelier so the mode is exercised
        bgp_r = [r for r in lab.R if N[r].get("bgp_peers") and not N[r].get("external")]
        if bgp_r and rng.random() < 0.3:
            r = bgp_r[0]
            i, x = next((i, x) for i, x in N[r]["ifaces"].items() if x.get("role") == "p2p")
            t = {"device": r, "interface": i, "peer": x["peer"], "peer_if": x["peer_if"], "link": x.get("link")}
            modes = ["block_bgp"]
        mode = rng.choice(modes)
        t["params"] = {"mode": mode, "prefix": remote([t["device"]]) if mode == "forward_subnet" else None}
        return t
    if ftype == "wrong_default_gateway":
        h = rng.choice(lab.H)
        net = ipaddress.ip_interface(lab.host_ip[h]).network
        return {"device": h, "interface": "eth1",
                "params": {"orig": lab.host_gw[h], "wrong": str(net.network_address + rng.choice([2, 3, 250, 254]))}}
    if ftype == "normal":
        a, b = rng.sample(lab.H, 2)
        return {"device": a, "interface": None,
                "params": {"mode": rng.choice(["quiet", "traffic_spike", "counter_noise"]),
                           "dst": lab.host_ip[b].split("/")[0], "seconds": rng.randint(15, 40)}}
    raise ValueError(ftype)


def apply(lab, ftype, t, on, now):
    """Inject (on=True) or revert (on=False) one fault."""
    d, i, p = t["device"], t.get("interface"), t.get("params", {})
    if ftype == "link_down":
        lab.admin[(d, i)] = not on
    elif ftype == "link_flap":
        if on:
            lab.flap[(d, i)] = (p["down_s"], p["up_s"], now)
        else:
            lab.flap.pop((d, i), None)
    elif ftype == "degraded_link":
        if on:
            lab.loss[t["link"]] = p["percent"] / 100.0
            if p["mode"] == "corrupt":
                lab.traffic[("err", d, i)] = p["percent"]
        else:
            lab.loss.pop(t["link"], None)
            lab.traffic.pop(("err", d, i), None)
    elif ftype == "unidirectional_link":
        (lab.ingress_drop.add if on else lab.ingress_drop.discard)((d, i))
    elif ftype == "mtu_mismatch":
        lab.mtu[(d, i)] = p["mtu"] if on else 1500
        if on:
            lab.adj[(d, i)] = ("Init", now)
    elif ftype == "vlan_mismatch":
        tgt = lab.tag if p["field"] == "tag" else lab.trunks
        if on:
            tgt[(d, i)] = p["wrong"]
        else:
            tgt.pop((d, i), None)
    elif ftype == "l2_loop":
        for s in (d, t["peer"]):
            (lab.rstp_off.add if on else lab.rstp_off.discard)(s)
    elif ftype == "bad_flow_rule":
        if on:
            lab.flows[d]["bad"] = {"priority": 60000, "cookie": 0xfa17, "match": {"eth_type": 2048, "ipv4_dst": p["dst"]},
                                   "drop_dst": p["dst"]}
        else:
            lab.flows[d].pop("bad", None)
    elif ftype == "ip_subnet_mismatch":
        if p["where"] == "router":
            if on:
                lab.ifip[(d, i)] = p["wrong"]
            else:
                lab.ifip.pop((d, i), None)
        else:
            lab.host_ip[d] = p["wrong"] if on else p["orig"]
    elif ftype == "duplicate_ip":
        v = p["stolen_ip"].split("/")[0]
        if on:
            lab.host_extra[d].append(v)
        else:
            lab.host_extra[d] = [x for x in lab.host_extra[d] if x != v]
    elif ftype == "wrong_arp_entry":
        if on:
            lab.arp_static[(d, p["ip"])] = p["mac"]
        else:
            lab.arp_static.pop((d, p["ip"]), None)
    elif ftype == "ospf_timer_mismatch":
        if on:
            lab.hello[(d, i)] = (p["hello"], p["dead"])
        else:
            lab.hello.pop((d, i), None)
    elif ftype == "ospf_area_mismatch":
        if on:
            lab.area[(d, i)] = p["area"]
        else:
            lab.area.pop((d, i), None)
    elif ftype == "bgp_session_failure":
        if p["mode"] == "wrong_asn":
            lab.bgp_nbr[d][p["neighbor"]] = p["wrong_asn"] if on else p["asn"]
        else:
            if on:
                lab.bgp_nbr[d].pop(p["neighbor"], None)
                lab.bgp_nbr[d][p["wrong_ip"]] = p["asn"]
            else:
                lab.bgp_nbr[d].pop(p["wrong_ip"], None)
                lab.bgp_nbr[d][p["neighbor"]] = p["asn"]
    elif ftype == "static_route_blackhole":
        if on:
            lab.static[d][p["prefix"]] = "blackhole"
        else:
            lab.static[d].pop(p["prefix"], None)
    elif ftype == "routing_loop":
        if on:
            lab.static[d][p["prefix"]] = p["a_nexthop"]
            lab.static[t["peer"]][p["prefix"]] = p["b_nexthop"]
        else:
            lab.static[d].pop(p["prefix"], None)
            lab.static[t["peer"]].pop(p["prefix"], None)
    elif ftype == "acl_drop":
        if p["mode"] == "forward_subnet":
            (lab.fwd_acl[d].add if on else lab.fwd_acl[d].discard)(p["prefix"])
        elif p["mode"] == "block_ospf":
            (lab.ospf_block.add if on else lab.ospf_block.discard)((d, i))
        else:
            (lab.bgp_block.add if on else lab.bgp_block.discard)(d)
    elif ftype == "wrong_default_gateway":
        lab.host_gw[d] = p["wrong"] if on else p["orig"]
    elif ftype == "normal":
        if p["mode"] != "quiet":
            src_sw, src_p = lab.host_attach(d)
            rate = 400 if p["mode"] == "traffic_spike" else 20
            if on:
                lab.traffic[("pps", src_sw, src_p)] = rate
            else:
                lab.traffic.pop(("pps", src_sw, src_p), None)
