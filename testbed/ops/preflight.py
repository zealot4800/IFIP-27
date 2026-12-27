#!/usr/bin/env python3
"""Checks before the full run: host tools, kernel modules, and that the labs in
ops/labs.conf can run side by side (no shared names, ports or switch ids).

    sudo python3 ops/preflight.py <testbed>     (or: ops/labctl.sh preflight)
Exit code 1 if anything blocks the run; warnings do not."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys

tb = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
conf = open(os.path.join(tb, "ops", "labs.conf")).read()
labs = dict(re.findall(r"LAB_(\w+)=([\w-]+)", conf))
ports = {k: int(v) for k, v in re.findall(r"PORT_(\w+)=(\d+)", conf)}
bad, warn = [], []

for tool in ["docker", "containerlab", "ovs-vsctl", "ovs-ofctl", "ovs-appctl", "ip", "tc",
             "nft", "iptables", "ping", "traceroute", "arping", "iperf3"]:
    if not shutil.which(tool):
        (warn if tool == "iperf3" else bad).append(f"missing tool on the host: {tool}")
def have_module(mod):
    if os.path.isdir(f"/sys/module/{mod}"):
        return True
    try:
        return subprocess.run(["modinfo", mod], capture_output=True).returncode == 0
    except OSError:
        return False


for mod in ["openvswitch", "sch_netem"]:
    if not have_module(mod):
        bad.append(f"kernel module {mod} not available" + (" (degraded_link needs it)" if mod == "sch_netem" else ""))
if not shutil.which("nvidia-smi"):
    warn.append("nvidia-smi not found: the queue's GPU guard is off")

names = {}
def claim(kind, name, lab):
    k = (kind, name)
    if k in names and names[k] != lab:
        bad.append(f"{kind} {name} used by both {names[k]} and {lab}")
    names[k] = lab

for short, topo in labs.items():
    p = os.path.join(tb, "topologies", "build", topo, "inventory.json")
    if not os.path.exists(p):
        bad.append(f"{topo}: no inventory (run topologies/build.py)")
        continue
    inv = json.load(open(p))
    for n, d in inv["nodes"].items():
        if d["kind"] == "switch":
            claim("OVS bridge", n, topo)
            claim("datapath id", hex(d["dpid"]), topo)
            for port in d["ports"]:
                claim("host interface", port, topo)
                if len(port) > 15:
                    bad.append(f"{topo}: interface name {port} longer than 15 characters")
        else:
            claim("container", f"clab-{topo}-{n}", topo)
    claim("controller port", ports.get(short), topo)
    claim("controller log", f"/var/tmp/faultlab/{topo}/controller.jsonl", topo)

for short, port in ports.items():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        free = True
    except OSError:
        free = False
    finally:
        s.close()
    if not free:
        warn.append(f"port {port} ({labs.get(short)}) is in use: fine if it is this lab's "
                    f"controller, otherwise pick another port in labs.conf")

if os.path.exists("/proc/loadavg"):
    online = len(os.sched_getaffinity(0))
    warn.append(f"info: {online} CPUs online, 1-min load {os.getloadavg()[0]:.1f}")
st = shutil.disk_usage(tb)
if st.free < 5e9:
    bad.append(f"only {st.free / 1e9:.1f} GB free under {tb}")

for w in warn:
    print("warn:", w)
for b in bad:
    print("FAIL:", b)
print("preflight", "FAILED" if bad else "ok", f"({len(labs)} labs: {', '.join(labs.values())})")
sys.exit(1 if bad else 0)
