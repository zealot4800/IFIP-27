"""Topology specs for the IFIP L2/L3 fault testbed.

Each spec is a plain dict that build.py turns into a Containerlab file, FRR
configs, Open vSwitch setup scripts and an inventory.json that the fault
scripts read. Interface names and /31 link addresses are assigned by build.py,
so a spec only says what connects to what.

  routers   name -> {"lo": loopback, optional "asn"}
  switches  OVS bridges (access or rack switches), name -> {"dpid": int}
  p2p       router-router links, OSPF area 0, point-to-point /31
  gateways  (router, switch, vlan, "gw-ip/len"): router port into the switch,
            untagged on the router, access port with that VLAN on the switch
  trunks    (switch, switch, [vlans]): OVS-to-OVS trunks; list a pair twice
            for a redundant link that RSTP blocks
  hosts     name -> {"sw", "vlan", "ip", "gw"}
  ebgp      (router, ext_router): eBGP session; the ext router is outside OSPF
  externals ext routers: name -> {"lo", "asn", "announce": [prefixes]}

No 802.1Q subinterfaces are used on routers: each VLAN gets its own router
port. That keeps the lab independent of the 8021q kernel module.
"""

OSPF_HELLO = 2   # seconds; dead interval is 4x. Faster than the FRR default
OSPF_DEAD = 8    # (10/40) so faults show up well inside a 120 s window.


def t1_campus():
    hosts = {}
    layout = {  # switch -> [(host, vlan)]
        "acc1": [("h1", 10), ("h2", 10), ("h3", 20)],
        "acc2": [("h4", 10), ("h5", 20), ("h6", 20)],
        "acc3": [("h7", 30), ("h8", 30), ("h9", 40)],
        "acc4": [("h10", 30), ("h11", 40), ("h12", 40)],
    }
    subnet = {10: "10.10.10", 20: "10.10.20", 30: "10.20.30", 40: "10.20.40"}
    nxt = {v: 11 for v in subnet}
    for sw, hl in layout.items():
        for h, v in hl:
            hosts[h] = {"sw": sw, "vlan": v, "ip": f"{subnet[v]}.{nxt[v]}/24",
                        "gw": f"{subnet[v]}.1"}
            nxt[v] += 1
    return {
        "name": "t1-campus",
        "description": "Campus: 2 core + 2 distribution FRR routers, "
                       "4 OVS access switches with VLANs, 12 hosts",
        "routers": {
            "core1": {"lo": "10.255.0.1"}, "core2": {"lo": "10.255.0.2"},
            "dist1": {"lo": "10.255.0.11"}, "dist2": {"lo": "10.255.0.12"},
        },
        "switches": {"acc1": {"dpid": 0xA1}, "acc2": {"dpid": 0xA2},
                     "acc3": {"dpid": 0xA3}, "acc4": {"dpid": 0xA4}},
        "p2p": [("core1", "core2"), ("core1", "dist1"), ("core1", "dist2"),
                ("core2", "dist1"), ("core2", "dist2")],
        "gateways": [
            ("dist1", "acc1", 10, "10.10.10.1/24"),
            ("dist1", "acc1", 20, "10.10.20.1/24"),
            ("dist2", "acc3", 30, "10.20.30.1/24"),
            ("dist2", "acc3", 40, "10.20.40.1/24"),
        ],
        # acc2 and acc4 hang off acc1/acc3 over two trunks each; RSTP blocks one.
        "trunks": [("acc1", "acc2", [10, 20]), ("acc1", "acc2", [10, 20]),
                   ("acc3", "acc4", [30, 40]), ("acc3", "acc4", [30, 40])],
        "hosts": hosts,
        "ebgp": [], "externals": {},
    }


def t2_leafspine():
    hosts, gws = {}, []
    for i in (1, 2, 3):
        gws.append((f"leaf{i}", f"rack{i}", 100, f"10.3{i}.0.1/24"))
        for j in (1, 2):
            hosts[f"h{i}{j}"] = {"sw": f"rack{i}", "vlan": 100,
                                 "ip": f"10.3{i}.0.{10 + j}/24", "gw": f"10.3{i}.0.1"}
    return {
        "name": "t2-leafspine",
        "description": "Leaf-spine: 2 spines, 4 leaves (OSPF underlay), "
                       "3 OVS rack switches, 6 hosts, eBGP edge on leaf4",
        "routers": {
            "spine1": {"lo": "10.255.1.1"}, "spine2": {"lo": "10.255.1.2"},
            "leaf1": {"lo": "10.255.1.11"}, "leaf2": {"lo": "10.255.1.12"},
            "leaf3": {"lo": "10.255.1.13"},
            "leaf4": {"lo": "10.255.1.14", "asn": 65100},
        },
        "switches": {"rack1": {"dpid": 0xB1}, "rack2": {"dpid": 0xB2},
                     "rack3": {"dpid": 0xB3}},
        "p2p": [(s, l) for s in ("spine1", "spine2")
                for l in ("leaf1", "leaf2", "leaf3", "leaf4")],
        "gateways": gws,
        "trunks": [],
        "hosts": hosts,
        "ebgp": [("leaf4", "ext1")],
        "externals": {"ext1": {"lo": "198.51.100.1", "asn": 65200,
                               "announce": ["198.51.100.0/24", "203.0.113.0/24"]}},
    }


def t3_enterprise():
    """Held-out topology: a 10-router partial mesh. Used for testing only."""
    names = [f"r{i}" for i in range(1, 11)]
    mesh = [(1, 2), (1, 3), (2, 3), (2, 4), (3, 5), (4, 5), (4, 6), (5, 7),
            (6, 7), (6, 8), (7, 9), (8, 9), (8, 10), (9, 10), (1, 10)]
    hosts, gws, switches = {}, [], {}
    for k, r in enumerate((1, 4, 7, 10), start=1):
        sw = f"site{k}"
        switches[sw] = {"dpid": 0xC0 + k}
        gws.append((f"r{r}", sw, 200 + k, f"10.4{k}.0.1/24"))
        for j in (1, 2):
            hosts[f"s{k}h{j}"] = {"sw": sw, "vlan": 200 + k,
                                  "ip": f"10.4{k}.0.{10 + j}/24", "gw": f"10.4{k}.0.1"}
    return {
        "name": "t3-enterprise",
        "description": "Held-out: 10-router partial mesh, 4 OVS site switches, 8 hosts",
        "routers": {n: {"lo": f"10.255.3.{i}"} for i, n in enumerate(names, 1)},
        "switches": switches,
        "p2p": [(f"r{a}", f"r{b}") for a, b in mesh],
        "gateways": gws, "trunks": [], "hosts": hosts, "ebgp": [], "externals": {},
    }


SPECS = {"t1": t1_campus, "t2": t2_leafspine, "t3": t3_enterprise}
