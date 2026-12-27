"""Load an incident folder and its topology inventory.

An incident folder holds label.json, samples.jsonl and controller.jsonl. Both
environments write the same one: the testbed (testbed/faultlab/runner.py) and
the software simulation (simulation/generate.py). The inventory comes from
testbed/topologies/build/<topology>/inventory.json.

Nothing in here reads the label's fault fields: the compiler and the baselines
only see telemetry. The label is kept on the object for scoring.
"""
import ipaddress
import json
import os

# Fault catalogue metadata. Mirrors testbed/faultlab/faults.py: change both together.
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
FAULT_TYPES = [t for t in CATALOGUE if t != "normal"]
ALL_CLASSES = list(CATALOGUE)
L2_ROOT_TYPES = [t for t, (r, s) in CATALOGUE.items() if r == "L2" and s == "L3"]


def root_layer(ftype):
    return CATALOGUE.get(ftype, ("?", "?"))[0]


def _read_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # a truncated last line from an interrupted run
    out.sort(key=lambda r: r.get("t", 0))
    return out


def find_incidents(roots):
    """All incident folders (those with label.json) under the given roots."""
    found = []
    for root in roots:
        if os.path.isfile(os.path.join(root, "label.json")):
            found.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            if "label.json" in filenames:
                found.append(dirpath)
                dirnames[:] = []
    return sorted(found)


class Inventory:
    """inventory.json plus lookups used by the compiler and the graph."""

    def __init__(self, path):
        self.path = path
        with open(path) as f:
            self.inv = json.load(f)
        self.name = self.inv["name"]
        self.nodes = self.inv["nodes"]
        self.links = {l["id"]: l for l in self.inv["links"]}
        self.dpid_to_sw = {d["dpid"]: n for n, d in self.nodes.items()
                           if d["kind"] == "switch" and "dpid" in d}
        self.ip_owner = {}     # ip -> (device, iface)
        self.subnets = []      # (network, device, iface)
        for n, d in self.nodes.items():
            if d["kind"] == "router":
                if d.get("lo"):
                    self.ip_owner[d["lo"]] = (n, "lo")
                for i, x in d.get("ifaces", {}).items():
                    if x.get("ip"):
                        ifc = ipaddress.ip_interface(x["ip"])
                        self.ip_owner[str(ifc.ip)] = (n, i)
                        self.subnets.append((ifc.network, n, i))
                for pfx in d.get("announce", []) or []:
                    try:
                        net = ipaddress.ip_network(pfx, strict=False)
                        self.ip_owner.setdefault(str(net.network_address + 1), (n, "lo"))
                    except ValueError:
                        pass
            elif d["kind"] == "host":
                ifc = ipaddress.ip_interface(d["ip"])
                self.ip_owner[str(ifc.ip)] = (n, d.get("iface", "eth1"))

    def kind(self, n):
        return (self.nodes.get(n) or {}).get("kind")

    def routers(self):
        return [n for n, d in self.nodes.items() if d["kind"] == "router"]

    def switches(self):
        return [n for n, d in self.nodes.items() if d["kind"] == "switch"]

    def hosts(self):
        return [n for n, d in self.nodes.items() if d["kind"] == "host"]

    def is_external(self, n):
        return bool((self.nodes.get(n) or {}).get("external"))

    def owner(self, ip):
        if ip is None:
            return None
        ip = str(ip).split("/")[0]
        if ip in self.ip_owner:
            return self.ip_owner[ip]
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        for net, n, i in self.subnets:
            if a in net and net.prefixlen < 31:
                return (n, i)
        return None

    def host_net(self, h):
        return ipaddress.ip_interface(self.nodes[h]["ip"]).network

    def iface_info(self, dev, iface):
        d = self.nodes.get(dev) or {}
        if d.get("kind") == "router":
            return (d.get("ifaces") or {}).get(iface)
        if d.get("kind") == "switch":
            return (d.get("ports") or {}).get(iface)
        if d.get("kind") == "host" and iface == d.get("iface", "eth1"):
            return {"peer": d["sw"], "peer_if": d["sw_port"], "link": d.get("link"),
                    "role": "host"}
        return None

    def lab_ifaces(self, dev):
        """Interfaces that belong to the topology. Anything else on a node, such as
        Containerlab's management eth0, is ignored by the compiler."""
        d = self.nodes.get(dev) or {}
        if d.get("kind") == "router":
            return set((d.get("ifaces") or {}).keys())
        if d.get("kind") == "host":
            return {d.get("iface", "eth1")}
        if d.get("kind") == "switch":
            return set((d.get("ports") or {}).keys())
        return set()

    def lab_routes(self, dev, routes):
        """Selected routes without kernel routes and routes out of non-lab
        interfaces (Containerlab's management network)."""
        labif = self.lab_ifaces(dev) | {"lo"}
        out = {}
        for pfx, e in (routes or {}).items():
            if e.get("proto") == "kernel":
                continue
            nh = e.get("nh") or []
            if e.get("proto") == "connected" and nh and not any(n in labif for n in nh):
                continue
            if nh and all(_mgmt_nh(n, self) for n in nh):
                continue
            out[pfx] = e
        return out

    def peer_of(self, dev, iface):
        x = self.iface_info(dev, iface)
        if not x:
            return None, None
        return x.get("peer"), x.get("peer_if")


def _mgmt_nh(n, inv):
    """A next hop that is an IP outside every lab subnet (e.g. the Docker gateway)."""
    try:
        a = ipaddress.ip_address(n)
    except ValueError:
        return False
    if n in inv.ip_owner:
        return False
    return not any(a in net for net, _, _ in inv.subnets)


def find_inventory(topology, inv_roots):
    for root in inv_roots:
        for cand in (os.path.join(root, topology, "inventory.json"),
                     os.path.join(root, "topologies", "build", topology, "inventory.json"),
                     os.path.join(root, "build", topology, "inventory.json")):
            if os.path.isfile(cand):
                return cand
    raise FileNotFoundError(
        f"inventory.json for topology {topology!r} not found under {inv_roots}; "
        "pass --testbed PATH_TO/testbed")


_INV_CACHE = {}


def load_inventory(topology, inv_roots):
    p = find_inventory(topology, inv_roots)
    if p not in _INV_CACHE:
        _INV_CACHE[p] = Inventory(p)
    return _INV_CACHE[p]


class Incident:
    def __init__(self, path, inv_roots, ref_seconds=20.0):
        self.path = path
        with open(os.path.join(path, "label.json")) as f:
            self.label = json.load(f)
        self.id = self.label["incident_id"]
        self.topology = self.label["topology"]
        self.split = self.label.get("split")
        self.inv = load_inventory(self.topology, inv_roots)
        self.samples = _read_jsonl(os.path.join(path, "samples.jsonl"))
        self.ctrl = _read_jsonl(os.path.join(path, "controller.jsonl"))
        tm = self.label["time"]
        self.t0 = tm["record_start"]
        self.t_end = tm["window_end"]
        # The reference ("known good") window is the first ref_seconds of the
        # recording. It never uses the injection time, which the label alone
        # knows. With the default 60 s baseline it is well clear of the fault.
        self.ref_end = self.t0 + ref_seconds
        self.has_controller = bool(self.ctrl)

    # ---- ground truth (scoring only) ------------------------------------------
    @property
    def truth(self):
        fs = self.label["faults"]
        return {
            "types": [f["type"] for f in fs],
            "type": fs[0]["type"],
            "root_layer": fs[0]["root_layer"],
            "devices": [f["device"] for f in fs],
            "device": fs[0]["device"],
            "interface": fs[0].get("interface"),
            "peer": fs[0].get("peer"),
            "faults": fs,
            "t_inject": self.label["time"]["inject"],
            "transient": bool(self.label.get("transient")),
            "composite": bool(self.label.get("composite")),
            "inject_errors": self.label.get("inject_errors") or [],
        }

    # ---- telemetry views -------------------------------------------------------
    def snapshots(self, src):
        """{node: [(t, data), ...]} for snapshot records of one source."""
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

    def is_ref(self, t):
        return t <= self.ref_end

    def port_names(self):
        """(switch, port_no) -> port name, from the controller's port_stats."""
        names = {}
        for r in self.ctrl:
            if r.get("kind") in ("port_stats", "port_status"):
                sw = self.inv.dpid_to_sw.get(r.get("dpid"))
                if sw is None:
                    continue
                if r["kind"] == "port_stats":
                    for p in r.get("ports", []):
                        if p.get("name"):
                            names[(sw, str(p["port"]))] = p["name"]
                elif r.get("name"):
                    names[(sw, str(r["port"]))] = r["name"]
        return names
