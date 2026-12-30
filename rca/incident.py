"""An incident folder and the topology it was recorded on.

The testbed (src/faultlab/runner.py) writes one folder per incident:
  label.json         the ground truth: fault type, location, commands, timestamps
  samples.jsonl      what every device reported, every 5 s
  controller.jsonl   the OpenFlow controller's stream
The topology comes from src/topologies/build/<topology>/inventory.json.

The compiler and the reasoner see telemetry only. The label is kept on the object for
scoring and for printing the truth next to an answer.
"""
import ipaddress
import json
import os
from collections import Counter
from functools import cached_property, lru_cache

from .paths import TOPOLOGIES

# Fault type -> (root layer, symptom layer). Mirrors src/faultlab/faults.py: change both together.
CATALOGUE = {
    "link_down": ("L2", "L3"),
    "link_flap": ("L2", "L3"),
    "degraded_link": ("L2", "L3"),
    "unidirectional_link": ("L2", "L3"),
    "mtu_mismatch": ("L2", "L3"),
    "vlan_mismatch": ("L2", "L3"),
    "l2_loop": ("L2", "L2"),
    "bad_flow_rule": ("L2/L3", "L3"),
    "ip_subnet_mismatch": ("L3", "L3"),
    "duplicate_ip": ("L3", "L3"),
    "wrong_arp_entry": ("L3", "L3"),
    "ospf_timer_mismatch": ("L3", "L3"),
    "ospf_area_mismatch": ("L3", "L3"),
    "bgp_session_failure": ("L3", "L3"),
    "static_route_blackhole": ("L3", "L3"),
    "routing_loop": ("L3", "L3"),
    "acl_drop": ("L3", "L3"),
    "wrong_default_gateway": ("L3", "L3"),
    "normal": ("-", "-"),
}

# The first seconds of a recording are the reference, the "known good" state that everything
# else is compared with. The testbed injects no fault before 60 s, so the reference never
# touches the fault, and it is fixed without looking at the label.
REF_SECONDS = 20.0


def root_layer(fault):
    return CATALOGUE.get(fault, ("?", "?"))[0]


# ---------------------------------------------------------------- topology
class Inventory:
    """inventory.json plus the lookups the compiler and the graph need."""

    def __init__(self, path):
        with open(path) as f:
            self.inv = json.load(f)
        self.name = self.inv["name"]
        self.nodes = self.inv["nodes"]
        self.links = {l["id"]: l for l in self.inv["links"]}
        self.dpid_to_sw = {d["dpid"]: n for n, d in self.nodes.items() if d["kind"] == "switch"}
        self.ip_owner = {}  # ip -> (device, iface)
        self.subnets = []   # (network, device, iface)
        for n, d in self.nodes.items():
            if d["kind"] == "router":
                self._add_router(n, d)
            elif d["kind"] == "host":
                self.ip_owner[str(ipaddress.ip_interface(d["ip"]).ip)] = (n, d["iface"])

    def _add_router(self, n, d):
        self.ip_owner[d["lo"]] = (n, "lo")
        for i, x in d["ifaces"].items():
            ifc = ipaddress.ip_interface(x["ip"])
            self.ip_owner[str(ifc.ip)] = (n, i)
            self.subnets.append((ifc.network, n, i))
        for prefix in d.get("announce", []):
            net = ipaddress.ip_network(prefix)
            self.ip_owner.setdefault(str(net.network_address + 1), (n, "lo"))

    def _of_kind(self, kind):
        return [n for n, d in self.nodes.items() if d["kind"] == kind]

    def routers(self):
        return self._of_kind("router")

    def switches(self):
        return self._of_kind("switch")

    def hosts(self):
        return self._of_kind("host")

    def kind(self, n):
        return self.nodes.get(n, {}).get("kind")

    def is_external(self, n):
        return bool(self.nodes.get(n, {}).get("external"))

    def owner(self, ip):
        """(device, interface) that holds an address, else the gateway of its subnet, else None."""
        if ip is None:
            return None
        ip = str(ip).split("/")[0]
        if ip in self.ip_owner:
            return self.ip_owner[ip]
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        return next(((n, i) for net, n, i in self.subnets if a in net and net.prefixlen < 31), None)

    def host_net(self, h):
        return ipaddress.ip_interface(self.nodes[h]["ip"]).network

    def iface_info(self, dev, iface):
        """What a port connects to: {"peer", "peer_if", "link", "role", ...}, or None."""
        d = self.nodes.get(dev, {})
        if d.get("kind") == "host" and iface == d["iface"]:
            return {"peer": d["sw"], "peer_if": d["sw_port"], "link": d["link"], "role": "host"}
        return (d.get("ifaces") or d.get("ports") or {}).get(iface)

    def peer_of(self, dev, iface):
        x = self.iface_info(dev, iface) or {}
        return x.get("peer"), x.get("peer_if")

    # Containerlab adds a management interface to every node. These two keep it, its
    # routes and its neighbours out of the evidence.
    def lab_ifaces(self, dev):
        d = self.nodes.get(dev, {})
        if d.get("kind") == "host":
            return {d["iface"]}
        return set(d.get("ifaces") or d.get("ports") or {})

    def lab_routes(self, dev, routes):
        """Selected routes, without kernel routes and routes out of the management network."""
        lab = self.lab_ifaces(dev) | {"lo"}
        out = {}
        for prefix, e in (routes or {}).items():
            nh = e.get("nh") or []
            if e.get("proto") == "kernel":
                continue
            if nh and e.get("proto") == "connected" and not lab & set(nh):
                continue
            if nh and all(self._outside_lab(n) for n in nh):
                continue
            out[prefix] = e
        return out

    def _outside_lab(self, nexthop):
        """True for an IP next hop in no lab subnet, such as the Docker gateway."""
        try:
            a = ipaddress.ip_address(nexthop)
        except ValueError:
            return False
        return nexthop not in self.ip_owner and not any(a in net for net, _, _ in self.subnets)


@lru_cache(maxsize=None)
def load_inventory(topology):
    return Inventory(os.path.join(TOPOLOGIES, topology, "inventory.json"))


# ---------------------------------------------------------------- incident
def _read_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # blank, or a last line cut short by an interrupted recording
    out.sort(key=lambda r: r.get("t", 0))
    return out


class Incident:
    """One recorded incident. Telemetry is read from disk on first use."""

    def __init__(self, path):
        self.path = path
        with open(os.path.join(path, "label.json")) as f:
            self.label = json.load(f)
        self.id = self.label["incident_id"]
        self.topology = self.label["topology"]
        self.split = self.label.get("split")
        self.inv = load_inventory(self.topology)
        self.t0 = self.label["time"]["record_start"]
        self.t_end = self.label["time"]["window_end"]
        self.ref_end = self.t0 + REF_SECONDS

    @property
    def truth(self):
        """Ground truth, for scoring and printing only."""
        faults, first = self.label["faults"], self.label["faults"][0]
        return {
            "types": [f["type"] for f in faults],
            "type": first["type"],
            "root_layer": first["root_layer"],
            "device": first["device"],
            "interface": first.get("interface"),
            "faults": faults,
            "t_inject": self.label["time"]["inject"],
            "transient": bool(self.label.get("transient")),
            "composite": bool(self.label.get("composite")),
        }

    # ---- telemetry ----------------------------------------------------------
    @cached_property
    def samples(self):
        return _read_jsonl(os.path.join(self.path, "samples.jsonl"))

    @cached_property
    def ctrl(self):
        return _read_jsonl(os.path.join(self.path, "controller.jsonl"))

    def unload(self):
        """Drop the telemetry from memory (about 7 MB per incident); it is read again when needed."""
        self.__dict__.pop("samples", None)
        self.__dict__.pop("ctrl", None)

    def is_ref(self, t):
        return t <= self.ref_end

    def snapshots(self, src):
        """{node: [(t, data), ...]} for the snapshots of one source."""
        out = {}
        for r in self.samples:
            if r.get("src") == src and r.get("kind") == "snapshot":
                out.setdefault(r["node"], []).append((r["t"], r["data"]))
        return out

    def logs(self):
        return [(r["t"], r["node"], r["data"]) for r in self.samples
                if r.get("src") == "log" and isinstance(r.get("data"), list)]

    def ctrl_kind(self, kind):
        return [r for r in self.ctrl if r.get("kind") == kind]

    def port_names(self):
        """(switch, port number) -> port name, as the controller reports it."""
        names = {}
        for r in self.ctrl:
            sw = self.inv.dpid_to_sw.get(r.get("dpid"))
            if sw is None:
                continue
            if r.get("kind") == "port_stats":
                names.update({(sw, str(p["port"])): p["name"] for p in r.get("ports", []) if p.get("name")})
            elif r.get("kind") == "port_status" and r.get("name"):
                names[(sw, str(r["port"]))] = r["name"]
        return names


def find_incidents(roots):
    """Every incident folder (one with a label.json) under the given folders."""
    found = []
    for root in roots:
        for folder, subfolders, files in os.walk(root, followlinks=True):
            subfolders.sort()
            if "label.json" in files:
                found.append(folder)
                subfolders[:] = []
    return sorted(found)


def load_incidents(roots, splits=None):
    """(incidents, why others were left out). splits=None takes every split."""
    incidents, skipped = [], Counter()
    for folder in find_incidents(roots):
        try:
            inc = Incident(folder)
        except (OSError, ValueError, KeyError) as e:
            skipped[f"unreadable: {type(e).__name__}"] += 1
            continue
        if splits is not None and inc.split not in splits:
            skipped[f"split {inc.split}"] += 1
        elif inc.label.get("inject_errors"):
            skipped["injection failed"] += 1
        elif not os.path.getsize(os.path.join(folder, "samples.jsonl")):
            skipped["no samples"] += 1
        else:
            incidents.append(inc)
    return incidents, skipped
