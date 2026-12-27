#!/usr/bin/env python3
"""Build Containerlab files, FRR configs, OVS scripts and inventory.json.

    python3 topologies/build.py t1 t2 t3      # writes topologies/build/<name>/

Output per topology:
  <name>.clab.yml           Containerlab topology (deploy from that folder)
  configs/<router>/...      frr.conf, daemons, vtysh.conf, bind-mounted by clab
  ovs-pre.sh                create the OVS bridges + controller (run BEFORE deploy)
  ovs-post.sh               VLAN tags and trunks on the OVS ports (run AFTER deploy)
  inventory.json            everything the fault scripts need to know
"""
import ipaddress
import json
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from specs import SPECS, OSPF_DEAD, OSPF_HELLO  # noqa: E402

# Images: check these tags before the first deploy (docker pull <image>).
FRR_IMAGE = "quay.io/frrouting/frr:10.2.1"
HOST_IMAGE = "ghcr.io/hellt/network-multitool"
P2P_POOL = ipaddress.ip_network("10.0.0.0/16")
EBGP_POOL = ipaddress.ip_network("100.64.0.0/24")
CONTROLLER = "tcp:127.0.0.1:6653"


def _p2p_pairs(pool):
    for sub in pool.subnets(new_prefix=31):
        yield sub, sub[0], sub[1]


def build(spec):
    name = spec["name"]
    inv = {"name": name, "description": spec["description"],
           "ospf": {"hello": OSPF_HELLO, "dead": OSPF_DEAD},
           "nodes": {}, "links": [], "ospf_expected": {}, "bgp_expected": {},
           "probe_targets": {}}
    nodes = inv["nodes"]
    ifcount = {}

    def next_if(r):
        ifcount[r] = ifcount.get(r, 0) + 1
        return f"eth{ifcount[r]}"

    for r, d in spec["routers"].items():
        nodes[r] = {"kind": "router", "lo": d["lo"], "router_id": d["lo"],
                    "asn": d.get("asn"), "external": False, "ifaces": {}}
        inv["ospf_expected"][r] = []
    for r, d in spec["externals"].items():
        nodes[r] = {"kind": "router", "lo": d["lo"], "router_id": d["lo"],
                    "asn": d["asn"], "external": True, "announce": d["announce"],
                    "ifaces": {}}
    for s, d in spec["switches"].items():
        nodes[s] = {"kind": "switch", "dpid": d["dpid"], "ports": {}}

    def sw_port(sw, base):
        p, n = f"{sw}-{base}", 2
        while p in nodes[sw]["ports"]:
            p = f"{sw}-{base}{chr(ord('a') + n - 1)}"
            n += 1
        assert len(p) <= 15, p
        return p

    lid = 0

    def add_link(role, a, b, **kw):
        nonlocal lid
        lid += 1
        link = {"id": f"L{lid}", "role": role, "a": list(a), "b": list(b), **kw}
        inv["links"].append(link)
        return link["id"]

    # Router-router OSPF links
    pairs = _p2p_pairs(P2P_POOL)
    for a, b in spec["p2p"]:
        sub, ipa, ipb = next(pairs)
        ia, ib = next_if(a), next_if(b)
        l = add_link("p2p", (a, ia), (b, ib), subnet=str(sub))
        nodes[a]["ifaces"][ia] = {"ip": f"{ipa}/31", "peer": b, "peer_if": ib,
                                  "role": "p2p", "ospf": True, "link": l}
        nodes[b]["ifaces"][ib] = {"ip": f"{ipb}/31", "peer": a, "peer_if": ia,
                                  "role": "p2p", "ospf": True, "link": l}
        inv["ospf_expected"][a].append(nodes[b]["router_id"])
        inv["ospf_expected"][b].append(nodes[a]["router_id"])

    # Router gateway ports into OVS (access port with the VLAN tag)
    for r, sw, vlan, gw in spec["gateways"]:
        ir = next_if(r)
        p = sw_port(sw, f"{r}v{vlan}")
        l = add_link("gw", (r, ir), (sw, p), vlan=vlan,
                     subnet=str(ipaddress.ip_interface(gw).network))
        nodes[r]["ifaces"][ir] = {"ip": gw, "peer": sw, "peer_if": p, "role": "gw",
                                  "ospf": True, "passive": True, "vlan": vlan, "link": l}
        nodes[sw]["ports"][p] = {"peer": r, "peer_if": ir, "role": "gw",
                                 "tag": vlan, "link": l}

    # OVS-OVS trunks
    for a, b, vlans in spec["trunks"]:
        pa, pb = sw_port(a, b), sw_port(b, a)
        l = add_link("trunk", (a, pa), (b, pb), vlans=vlans)
        nodes[a]["ports"][pa] = {"peer": b, "peer_if": pb, "role": "trunk",
                                 "trunks": vlans, "link": l}
        nodes[b]["ports"][pb] = {"peer": a, "peer_if": pa, "role": "trunk",
                                 "trunks": vlans, "link": l}

    # Hosts
    for h, d in spec["hosts"].items():
        p = sw_port(d["sw"], h)
        l = add_link("access", (h, "eth1"), (d["sw"], p), vlan=d["vlan"])
        nodes[h] = {"kind": "host", "ip": d["ip"], "gw": d["gw"], "vlan": d["vlan"],
                    "sw": d["sw"], "sw_port": p, "iface": "eth1", "link": l}
        nodes[d["sw"]]["ports"][p] = {"peer": h, "peer_if": "eth1", "role": "access",
                                      "tag": d["vlan"], "link": l}

    # eBGP edge
    epairs = _p2p_pairs(EBGP_POOL)
    for r, ext in spec["ebgp"]:
        sub, ipa, ipb = next(epairs)
        ia, ib = next_if(r), next_if(ext)
        l = add_link("ebgp", (r, ia), (ext, ib), subnet=str(sub))
        nodes[r]["ifaces"][ia] = {"ip": f"{ipa}/31", "peer": ext, "peer_if": ib,
                                  "role": "ebgp", "ospf": False, "link": l}
        nodes[ext]["ifaces"][ib] = {"ip": f"{ipb}/31", "peer": r, "peer_if": ia,
                                    "role": "ebgp", "ospf": False, "link": l}
        nodes[r].setdefault("bgp_peers", []).append(
            {"ip": str(ipb), "asn": nodes[ext]["asn"], "name": ext})
        nodes[ext].setdefault("bgp_peers", []).append(
            {"ip": str(ipa), "asn": nodes[r]["asn"], "name": r})
        inv["bgp_expected"].setdefault(r, []).append(str(ipb))
        inv["bgp_expected"].setdefault(ext, []).append(str(ipa))

    # Probe targets: own gateway, every other host and the external loopbacks.
    # A full host mesh (132 pings per round on T1) runs in parallel well under
    # the 5 s interval, and it catches faults that touch a single host.
    hip = {h: d["ip"].split("/")[0] for h, d in nodes.items() if d["kind"] == "host"}
    ext_lo = [d["lo"] for d in nodes.values() if d["kind"] == "router" and d["external"]]
    for h, d in nodes.items():
        if d["kind"] == "host":
            inv["probe_targets"][h] = [d["gw"]] + [ip for o, ip in hip.items()
                                                   if o != h] + ext_lo
    return inv


def frr_conf(r, n, logfile="/tmp/frr.log"):
    out = ["frr defaults traditional", f"hostname {r}",
           f"log file {logfile} informational", "log timestamp precision 3",
           "service integrated-vtysh-config", "ip forwarding", "!",
           "interface lo", f" ip address {n['lo']}/32"]
    if not n["external"]:
        out.append(" ip ospf area 0")
    out.append("!")
    for i, d in sorted(n["ifaces"].items(), key=lambda kv: int(kv[0][3:])):
        out += [f"interface {i}", f" description {d['role']} to {d['peer']}",
                f" ip address {d['ip']}"]
        if d.get("ospf"):
            out.append(" ip ospf area 0")
            if d.get("passive"):
                out.append(" ip ospf passive")
            if d["role"] == "p2p":
                out += [" ip ospf network point-to-point",
                        f" ip ospf hello-interval {OSPF_HELLO}",
                        f" ip ospf dead-interval {OSPF_DEAD}"]
        out.append("!")
    if not n["external"]:
        out += ["router ospf", f" ospf router-id {n['router_id']}",
                " log-adjacency-changes detail"]
        if n.get("bgp_peers"):
            out.append(" redistribute bgp")
        out.append("!")
    if n.get("bgp_peers"):
        if n["external"]:
            out += [f"ip route {p} blackhole" for p in n["announce"]]
        else:
            out.append("ip route 10.0.0.0/8 blackhole")
        out += [f"router bgp {n['asn']}", f" bgp router-id {n['router_id']}",
                " no bgp ebgp-requires-policy", " bgp log-neighbor-changes"]
        out += [f" neighbor {p['ip']} remote-as {p['asn']}" for p in n["bgp_peers"]]
        out += [f" neighbor {p['ip']} timers 3 9" for p in n["bgp_peers"]]
        out.append(" address-family ipv4 unicast")
        nets = n["announce"] if n["external"] else ["10.0.0.0/8"]
        out += [f"  network {p}" for p in nets]
        out += [" exit-address-family", "!"]
    out.append("end")
    return "\n".join(out) + "\n"


def daemons(n, extra=""):
    bgp = "yes" if n.get("bgp_peers") else "no"
    ospf = "no" if n["external"] else "yes"
    return f"""zebra=yes
ospfd={ospf}
bgpd={bgp}
staticd=yes
vtysh_enable=yes
zebra_options="  -A 127.0.0.1 -s 90000000"
ospfd_options="  -A 127.0.0.1"
bgpd_options="   -A 127.0.0.1"
staticd_options="-A 127.0.0.1"
{extra}"""


def write(inv, outdir):
    os.makedirs(outdir, exist_ok=True)
    name, nodes = inv["name"], inv["nodes"]
    clab = {"name": name, "topology": {"nodes": {}, "links": []}}
    for nname, n in nodes.items():
        if n["kind"] == "router":
            cdir = os.path.join(outdir, "configs", nname)
            os.makedirs(cdir, exist_ok=True)
            open(os.path.join(cdir, "frr.conf"), "w").write(frr_conf(nname, n))
            open(os.path.join(cdir, "daemons"), "w").write(daemons(n))
            open(os.path.join(cdir, "vtysh.conf"), "w").write(
                "service integrated-vtysh-config\n")
            clab["topology"]["nodes"][nname] = {
                "kind": "linux", "image": FRR_IMAGE,
                "binds": [f"configs/{nname}/{f}:/etc/frr/{f}"
                          for f in ("daemons", "frr.conf", "vtysh.conf")]}
        elif n["kind"] == "switch":
            clab["topology"]["nodes"][nname] = {"kind": "ovs-bridge"}
        else:
            clab["topology"]["nodes"][nname] = {
                "kind": "linux", "image": HOST_IMAGE,
                "exec": [f"ip addr add {n['ip']} dev eth1",
                         f"ip route replace default via {n['gw']} dev eth1"]}
    for l in inv["links"]:
        clab["topology"]["links"].append(
            {"endpoints": [f"{l['a'][0]}:{l['a'][1]}", f"{l['b'][0]}:{l['b'][1]}"]})
    with open(os.path.join(outdir, f"{name}.clab.yml"), "w") as f:
        f.write(f"# Generated by topologies/build.py. {inv['description']}\n")
        f.write("# Run ./ovs-pre.sh first, deploy, then ./ovs-post.sh\n")
        yaml.safe_dump(clab, f, sort_keys=False)

    pre = ["#!/bin/sh", "# Create OVS bridges before 'containerlab deploy'.",
           "# OVS_DPTYPE=netdev uses the userspace datapath (no openvswitch kernel module).",
           "set -e", 'DPTYPE="${OVS_DPTYPE:-system}"',
           f'CTRL="${{CONTROLLER:-{CONTROLLER}}}"']
    post = ["#!/bin/sh", "# VLAN tags and trunks on OVS ports, after deploy.", "set -e"]
    for sname, s in nodes.items():
        if s["kind"] != "switch":
            continue
        pre.append(f'ovs-vsctl --may-exist add-br {sname} -- set bridge {sname} '
                   f'datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure '
                   f'rstp_enable=true other-config:datapath-id={s["dpid"]:016x}')
        pre.append(f'ovs-vsctl set-controller {sname} "$CTRL"')
        for p, d in s["ports"].items():
            if "tag" in d:
                post.append(f"ovs-vsctl set port {p} tag={d['tag']}")
            else:
                post.append(f"ovs-vsctl set port {p} trunks={','.join(map(str, d['trunks']))}")
    for fname, lines in (("ovs-pre.sh", pre), ("ovs-post.sh", post)):
        path = os.path.join(outdir, fname)
        open(path, "w").write("\n".join(lines) + "\n")
        os.chmod(path, 0o755)
    with open(os.path.join(outdir, "inventory.json"), "w") as f:
        json.dump(inv, f, indent=1)


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    for key in sys.argv[1:] or ["t1", "t2", "t3"]:
        inv = build(SPECS[key]())
        out = os.path.join(here, "build", inv["name"])
        write(inv, out)
        n = inv["nodes"]
        print(f"{inv['name']}: {sum(d['kind'] == 'router' for d in n.values())} routers, "
              f"{sum(d['kind'] == 'switch' for d in n.values())} switches, "
              f"{sum(d['kind'] == 'host' for d in n.values())} hosts, "
              f"{len(inv['links'])} links -> {out}")
