"""One sample of the model's state, written as the records the testbed records:
router, switch, probe, host and log lines, and the controller's stream."""
import ipaddress
from collections import defaultdict

from .network import DT, mac_of


def snapshot(lab, now, out_s, out_c, probe_targets):
    rts = lab.routes(now)
    lab._routes_now = rts
    rnd = lab.rng
    for r in lab.R:
        d = {"ospf": [], "routes": rts[r], "links": {}, "neigh": []}
        if not lab.N[r].get("external"):
            for i, x in lab.N[r]["ifaces"].items():
                if not x.get("ospf") or x.get("role") != "p2p":
                    continue
                st = lab.adj.get((r, i), ("Full", 0))[0]
                if st != "Missing":
                    p, pi = x["peer"], x["peer_if"]
                    d["ospf"].append({"rid": lab.N[p]["router_id"], "state": f"{st}/-", "iface": i,
                                      "addr": lab.ip_of(p, pi).split("/")[0]})
        if lab.N[r].get("bgp_peers"):
            d["bgp"] = {ip: {"state": lab.bgp_state.get((r, ip), "Established"),
                             "pfx_rcvd": (len(lab.N[lab.inv_owner(ip) or r].get("announce", [])) or 1)
                             if lab.bgp_state.get((r, ip), "Established") == "Established" else 0}
                        for ip in lab.bgp_nbr[r]}
        for i, x in lab.N[r]["ifaces"].items():
            up = lab.admin[(r, i)] and (r, i) not in lab.flap or (r, i) in lab.flap and lab.link_up(r, i, now)
            lower = lab.link_up(r, i, now)
            c = lab.ctr[(r, i)]
            if lower:
                rate = 20 + 5 * rnd.random()
                c["rxp"] += rate * DT * (0 if (r, i) in lab.ingress_drop else 1)
                c["txp"] += rate * DT
                c["rxb"] = c["rxp"] * 90
                c["txb"] = c["txp"] * 90
                if ("err", r, i) in lab.traffic:
                    c["rxe"] += lab.traffic[("err", r, i)] * DT * 0.2
            d["links"][i] = {"up": bool(up), "lower_up": bool(lower), "mtu": lab.mtu[(r, i)],
                             "rx": {"bytes": int(c["rxb"]), "packets": int(c["rxp"]), "errors": int(c["rxe"]),
                                    "dropped": 0, "over_errors": 0, "multicast": 0},
                             "tx": {"bytes": int(c["txb"]), "packets": int(c["txp"]), "errors": 0,
                                    "dropped": 0, "carrier_errors": 0, "collisions": 0}}
            # neighbours
            if lower:
                if x.get("role") in ("p2p", "ebgp"):
                    p, pi = x["peer"], x["peer_if"]
                    ip = lab.ip_of(p, pi).split("/")[0]
                    if (r, i) in lab.ingress_drop:
                        d["neigh"].append({"ip": ip, "mac": None, "dev": i, "state": ["FAILED"]})
                    else:
                        d["neigh"].append({"ip": ip, "mac": mac_of(p, pi), "dev": i, "state": ["REACHABLE"]})
                elif x.get("role") == "gw":
                    net = ipaddress.ip_interface(x["ip"]).network
                    for h in lab.H:
                        hip = lab.host_ip[h].split("/")[0]
                        cands = [h] + [o for o in lab.H if hip in lab.host_extra[o]]
                        if ipaddress.ip_address(hip) in net:
                            if (r, hip) in lab.arp_static:
                                d["neigh"].append({"ip": hip, "mac": lab.arp_static[(r, hip)], "dev": i, "state": ["PERMANENT"]})
                            else:
                                who = rnd.choice(cands)
                                d["neigh"].append({"ip": hip, "mac": mac_of(who, "eth1"), "dev": i,
                                                   "state": [rnd.choice(["REACHABLE", "STALE", "DELAY"])]})
        out_s.append({"t": round(now, 3), "src": "router", "node": r, "kind": "snapshot", "data": d})
    # switches: MAC tables
    for s in lab.S:
        fdb = []
        for p, x in lab.N[s]["ports"].items():
            if not lab.link_up(s, p, now):
                continue
            peer = x["peer"]
            if lab.N[peer]["kind"] == "host":
                v = lab.port_tag(s, p)
                fdb.append({"port": str(lab.ofport[s][p]), "vlan": str(v), "mac": mac_of(peer, "eth1"), "age": "0"})
            elif lab.N[peer]["kind"] == "router":
                fdb.append({"port": str(lab.ofport[s][p]), "vlan": str(lab.port_tag(s, p)),
                            "mac": mac_of(peer, x["peer_if"]), "age": "0"})
            elif x.get("role") == "trunk" and lab.forwarding(s, p):
                for h in lab.H:
                    if lab.N[h]["sw"] == peer and lab.host_vlan(h, now) in (lab.port_trunks(s, p) or []):
                        port = p
                        if lab.loop_active() and s in lab.rstp_off and rnd.random() < 0.5:
                            alt = [q for q, y in lab.N[s]["ports"].items() if y.get("peer") == peer and q != p]
                            port = alt[0] if alt else p
                        fdb.append({"port": str(lab.ofport[s][port]), "vlan": str(lab.host_vlan(h, now)),
                                    "mac": mac_of(h, "eth1"), "age": "1"})
        out_s.append({"t": round(now, 3), "src": "switch", "node": s, "kind": "snapshot", "data": {"fdb": fdb}})
    # probes
    for h in lab.H:
        ok = {}
        tr = None
        for dst in probe_targets.get(h, []):
            res, hops = lab.probe(h, dst, now)
            ok[dst] = bool(res)
            if not res and tr is None:
                tr = {"dst": dst, "hops": (hops + ["*"] * 8)[:8]}
        d = {"ok": ok}
        if tr:
            d["traceroute"] = tr
        out_s.append({"t": round(now, 3), "src": "probe", "node": h, "kind": "snapshot", "data": d})
    # host ARP tables (src "host", as the testbed records them from Dec 25)
    for h in lab.H:
        net = ipaddress.ip_interface(lab.host_ip[h]).network
        neigh = []
        for o in lab.H:
            oip = lab.host_ip[o].split("/")[0]
            if o == h or ipaddress.ip_address(oip) not in net:
                continue
            cands = [o] + [x for x in lab.H if oip in lab.host_extra[x] and x != h]
            neigh.append({"ip": oip, "mac": mac_of(rnd.choice(cands), "eth1"), "dev": "eth1",
                          "state": ["REACHABLE"]})
        for r in lab.R:
            for i, x in lab.N[r]["ifaces"].items():
                if x.get("role") == "gw" and x["ip"].split("/")[0] == lab.host_gw[h]:
                    neigh.append({"ip": lab.host_gw[h], "mac": mac_of(r, i), "dev": "eth1",
                                  "state": ["REACHABLE"]})
        out_s.append({"t": round(now, 3), "src": "host", "node": h, "kind": "snapshot",
                      "data": {"neigh": neigh}})
    # logs
    for r, lines in lab.logs.items():
        if lines:
            out_s.append({"t": round(now, 3), "src": "log", "node": r, "kind": "frr",
                          "data": [f"2026/12/25 00:00:00.000 {l}" for l in lines]})
    lab.logs = defaultdict(list)
    # controller
    for s in lab.S:
        dp = lab.dpid[s]
        ports = []
        for p, x in lab.N[s]["ports"].items():
            up = lab.link_up(s, p, now)
            prev = lab.port_up_prev.get((s, p), True)
            if up != prev:
                out_c.append({"t": round(now, 3), "src": "controller", "kind": "port_status",
                              "dpid": dp, "port": lab.ofport[s][p], "name": p, "reason": "modify",
                              "link_down": not up, "blocked": False,
                              "admin_down": not lab.admin[(s, p)] or ((s, p) in lab.flap and not up)})
                lab.port_up_prev[(s, p)] = up
            c = lab.ctr[(s, p)]
            if up:
                base = 3 + rnd.random()
                extra = lab.traffic.get(("pps", s, p), 0)
                storm = 3000 if (lab.loop_active() and x.get("role") == "trunk" and s in lab.rstp_off) else 0
                c["rxp"] += (base + extra + storm) * DT * (0 if (s, p) in lab.ingress_drop else 1)
                c["txp"] += (base + extra + storm) * DT
            ports.append({"port": lab.ofport[s][p], "name": p, "rx_pkts": int(c["rxp"]), "tx_pkts": int(c["txp"]),
                          "rx_bytes": int(c["rxp"] * 80), "tx_bytes": int(c["txp"] * 80), "rx_drop": 0,
                          "tx_drop": 0, "rx_err": 0, "tx_err": 0})
        out_c.append({"t": round(now + 0.01, 3), "src": "controller", "kind": "port_stats", "dpid": dp, "ports": ports})
        flows = [{"priority": 65000, "cookie": 0, "table": 0, "match": {"eth_type": 35020}, "packets": int(now) % 1000, "bytes": 0},
                 {"priority": 0, "cookie": 0, "table": 0, "match": {}, "packets": int(now), "bytes": 0}]
        for f in lab.flows[s].values():
            flows.append({"priority": f["priority"], "cookie": f["cookie"], "table": 0, "match": f["match"],
                          "packets": int(now) % 500, "bytes": 0})
        out_c.append({"t": round(now + 0.01, 3), "src": "controller", "kind": "flow_stats", "dpid": dp, "flows": flows})
        if lab.loop_active() and s in lab.rstp_off:
            lab.pkt_in[dp] += 800
    links = []
    for s in lab.S:
        for p, x in lab.N[s]["ports"].items():
            if x.get("role") != "trunk" or not lab.link_up(s, p, now) or not lab.forwarding(s, p):
                continue
            if (x["peer"], x["peer_if"]) in lab.ingress_drop:
                continue
            links.append({"src": [lab.dpid[s], lab.ofport[s][p]],
                          "dst": [lab.dpid[x["peer"]], lab.ofport[x["peer"]][x["peer_if"]]], "age": 5.0})
    out_c.append({"t": round(now + 0.02, 3), "src": "controller", "kind": "lldp", "links": links})
    if lab.pkt_in:
        out_c.append({"t": round(now + 0.02, 3), "src": "controller", "kind": "packet_in",
                      "counts": {str(k): int(v) for k, v in lab.pkt_in.items()}})
        lab.pkt_in = defaultdict(float)
