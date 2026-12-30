#!/usr/bin/env python3
"""Can the labs of ops/labs.conf run side by side on this machine?

    ops/labctl.sh preflight

Looks for the tools and kernel modules, for names, switch IDs and ports that two labs share,
and for disk space. Exit code 1 if something is missing; notes do not count.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys

TESTBED = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = ["docker", "containerlab", "ovs-vsctl", "ovs-ofctl", "ovs-appctl", "ip", "tc", "nft", "iptables", "ping",
         "traceroute", "arping"]
MODULES = {"openvswitch": "the switches need it", "sch_netem": "degraded_link needs it"}
OPTIONAL = {"iperf3": "normal incidents send pings instead", "nvidia-smi": "the queue cannot see whether the GPU is busy"}
MIN_FREE_GB = 5


def labs():
    """{topology: controller port} from labs.conf"""
    with open(os.path.join(TESTBED, "ops", "labs.conf")) as f:
        conf = f.read()
    ports = dict(re.findall(r"PORT_(\w+)=(\d+)", conf))
    return {topology: int(ports[short]) for short, topology in re.findall(r"LAB_(\w+)=([\w-]+)", conf)}


def missing_tools():
    for tool in TOOLS:
        if not shutil.which(tool):
            yield f"{tool} is not installed"
    for module, why in MODULES.items():
        loaded = os.path.isdir(f"/sys/module/{module}")
        if not loaded and subprocess.run(["modinfo", module], capture_output=True).returncode:
            yield f"kernel module {module} is not available ({why})"


def clashes(topologies):
    """Names, switch IDs and ports that must be unique on the machine."""
    taken = {}
    for topology, port in topologies.items():
        with open(os.path.join(TESTBED, "topologies", "build", topology, "inventory.json")) as f:
            nodes = json.load(f)["nodes"]
        switches = {name: node for name, node in nodes.items() if node["kind"] == "switch"}
        mine = [("controller port", port), *(("switch", name) for name in switches),
                *(("switch ID", hex(node["dpid"])) for node in switches.values()),
                *(("interface", name) for node in switches.values() for name in node["ports"])]
        for thing in mine:
            other = taken.setdefault(thing, topology)
            if other != topology:
                yield f"{' '.join(map(str, thing))} is used by both {other} and {topology}"
            if thing[0] == "interface" and len(thing[1]) > 15:
                yield f"{topology}: interface name {thing[1]} is longer than the 15 characters Linux allows"


def notes(topologies):
    for tool, instead in OPTIONAL.items():
        if not shutil.which(tool):
            yield f"{tool} is not installed: {instead}"
    for topology, port in topologies.items():
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                yield f"port {port} is in use: fine if that is the controller of {topology}"
    yield f"{len(os.sched_getaffinity(0))} CPUs online, load {os.getloadavg()[0]:.1f}"


def main():
    topologies = labs()
    problems = [*missing_tools(), *clashes(topologies)]
    free = shutil.disk_usage(TESTBED).free / 1e9
    if free < MIN_FREE_GB:
        problems.append(f"only {free:.1f} GB of disk space left")
    for note in notes(topologies):
        print("note:", note)
    for problem in problems:
        print("MISSING:", problem)
    print("preflight", "FAILED" if problems else "ok", f"for {', '.join(topologies)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
