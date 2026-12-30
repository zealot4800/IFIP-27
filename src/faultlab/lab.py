"""Lab access: run commands on nodes, whatever runs the lab.

Two backends share one interface:
  clab   Containerlab. Network commands (ip, tc, nft, iptables, ping) run with
         the host's tools inside the node's netns, which Containerlab exposes as
         /var/run/netns/clab-<lab>-<node>. vtysh runs via `docker exec`, so the
         FRR image needs nothing extra.
  netns  The cut-down local lab from localtest/netns_lab.py: plain network
         namespaces, FRR started per namespace, OVS bridges in the root netns.

OVS bridges live in the root namespace for both, so switch commands run there.
"""
import ipaddress
import json
import os
import shlex
import subprocess
import time

TESTBED = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOPOLOGIES = os.path.join(TESTBED, "topologies", "build")
STATE = "/var/tmp/faultlab"  # controller logs and locks; survives a reboot, unlike /tmp


class Lab:
    def __init__(self, topology, backend="clab"):
        with open(os.path.join(TOPOLOGIES, topology, "inventory.json")) as f:
            self.inv = json.load(f)
        self.name, self.nodes, self.backend = self.inv["name"], self.inv["nodes"], backend
        self.cmdlog = []  # every command that changed state, for the label

    # ---- naming -----------------------------------------------------------
    def netns(self, node):
        return f"clab-{self.name}-{node}" if self.backend == "clab" else node

    def kind(self, node):
        return self.nodes[node]["kind"]

    # ---- execution ----------------------------------------------------------
    @staticmethod
    def _run(argv, timeout=20, check=False):
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        if check and p.returncode != 0:
            raise RuntimeError(f"{' '.join(argv)} -> {p.returncode}: {p.stderr.strip()}")
        return p.returncode, p.stdout, p.stderr

    def sh(self, node, cmd, timeout=20, check=False, log=False):
        """Run a shell command in the node's network context."""
        if node is None or self.kind(node) == "switch":
            argv = ["sh", "-c", cmd]
        else:
            argv = ["ip", "netns", "exec", self.netns(node), "sh", "-c", cmd]
        if log:
            self.cmdlog.append({"t": time.time(), "node": node, "cmd": cmd})
        return self._run(argv, timeout, check)

    def vtysh(self, node, *cmds, timeout=20, check=False, log=False):
        args = []
        for c in cmds:
            args += ["-c", c]
        if self.backend == "clab":
            argv = ["docker", "exec", f"clab-{self.name}-{node}", "vtysh"] + args
        else:
            argv = ["vtysh", "-N", node] + args
        if log:
            self.cmdlog.append({"t": time.time(), "node": node,
                                "cmd": "vtysh " + " ".join(shlex.quote(a) for a in args)})
        return self._run(argv, timeout, check)

    def vtysh_json(self, node, cmd):
        rc, out, _ = self.vtysh(node, cmd)
        if rc != 0 or not out.strip():
            return None
        try:
            return json.loads(out)
        except ValueError:
            return None

    def config(self, node, *lines, log=True):
        """Apply FRR configuration lines (inside 'configure terminal')."""
        return self.vtysh(node, "configure terminal", *lines, "end", log=log)

    def frr_log(self, node, offset):
        """Return (new_text, new_offset) of the node's FRR log file."""
        if self.backend == "clab":
            argv = ["docker", "exec", f"clab-{self.name}-{node}",
                    "sh", "-c", f"tail -c +{offset + 1} /tmp/frr.log 2>/dev/null"]
            rc, out, _ = self._run(argv)
            return out, offset + len(out.encode())
        path = f"{STATE}/{node}/frr.log"
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read()
        except OSError:
            return "", offset
        return data.decode(errors="replace"), offset + len(data)

    # ---- inventory helpers ----------------------------------------------------
    def routers(self, external=None):
        return [n for n, d in self.nodes.items() if d["kind"] == "router"
                and (external is None or d["external"] == external)]

    def switches(self):
        return [n for n, d in self.nodes.items() if d["kind"] == "switch"]

    def hosts(self):
        return [n for n, d in self.nodes.items() if d["kind"] == "host"]

    def ifaces(self, role=None, internal_only=True):
        """(router, iface, data) for router interfaces with the given role."""
        out = []
        for r in self.routers(external=False if internal_only else None):
            for i, d in self.nodes[r]["ifaces"].items():
                if role is None or d["role"] == role:
                    out.append((r, i, d))
        return out

    def switch_ports(self, role=None):
        out = []
        for s in self.switches():
            for p, d in self.nodes[s]["ports"].items():
                if role is None or d["role"] == role:
                    out.append((s, p, d))
        return out

    def host_ip(self, h):
        return self.nodes[h]["ip"].split("/")[0]

    def subnets(self):
        """Destination prefixes worth breaking: host subnets and external announcements."""
        nets = sorted({l["subnet"] for l in self.inv["links"] if l["role"] == "gw"})
        for r in self.routers(external=True):
            nets += self.nodes[r].get("announce", [])
        return nets

    def owner_of(self, prefix):
        """Routers directly attached to a prefix (so a static there is pointless)."""
        net = ipaddress.ip_network(prefix)
        return {r for r, _, d in self.ifaces("gw") if ipaddress.ip_interface(d["ip"]).network == net}
