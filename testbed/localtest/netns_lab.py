#!/usr/bin/env python3
"""Run a generated topology without Docker or Containerlab.

Every router and host becomes a Linux network namespace, links become veth
pairs, FRR runs one instance per namespace (FRR's pathspace + --netns), and the
OVS bridges run in the root namespace. It reads the same inventory.json and
frr.conf files that Containerlab uses, so the fault scripts see the same lab.

    sudo python3 localtest/netns_lab.py up   topologies/build/t1-campus
    sudo python3 localtest/netns_lab.py down topologies/build/t1-campus

Set OVS_DPTYPE=netdev where the openvswitch kernel module is missing (it uses
OVS's userspace datapath, slower but fine for a functional test).
"""
import json
import os
import shutil
import subprocess
import sys

LOGDIR = "/var/tmp/faultlab"


def run(cmd, check=True):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"FAILED: {cmd}\n{p.stderr}")
    return p


def up(builddir):
    inv = json.load(open(os.path.join(builddir, "inventory.json")))
    nodes = inv["nodes"]
    ns_nodes = [n for n, d in nodes.items() if d["kind"] in ("router", "host")]
    for n in ns_nodes:
        run(f"ip netns add {n}")
        run(f"ip -n {n} link set lo up")
    env = os.environ.copy()
    env.setdefault("OVS_DPTYPE", "netdev")
    subprocess.run(["sh", os.path.join(builddir, "ovs-pre.sh")], check=True, env=env)
    for k, l in enumerate(inv["links"]):
        ta, tb = f"fl{k}a", f"fl{k}b"
        run(f"ip link add {ta} type veth peer name {tb}")
        for tmp, (node, ifname) in ((ta, l["a"]), (tb, l["b"])):
            if nodes[node]["kind"] == "switch":
                run(f"ip link set {tmp} name {ifname}")
                run(f"ip link set {ifname} up")
                run(f"ovs-vsctl add-port {node} {ifname}")
            else:
                run(f"ip link set {tmp} netns {node}")
                run(f"ip -n {node} link set {tmp} name {ifname}")
                run(f"ip -n {node} link set {ifname} up")
    subprocess.run(["sh", os.path.join(builddir, "ovs-post.sh")], check=True)
    for n, d in nodes.items():
        if d["kind"] == "host":
            run(f"ip -n {n} addr add {d['ip']} dev eth1")
            run(f"ip -n {n} route add default via {d['gw']}")
    frr_user = run("id -u frr", check=False).returncode == 0
    for n, d in nodes.items():
        if d["kind"] != "router":
            continue
        cfg = f"/etc/frr/{n}"
        os.makedirs(cfg, exist_ok=True)
        os.makedirs(f"{LOGDIR}/{n}", exist_ok=True)
        src = os.path.join(builddir, "configs", n)
        conf = open(os.path.join(src, "frr.conf")).read().replace(
            "log file /tmp/frr.log", f"log file {LOGDIR}/{n}/frr.log")
        open(f"{cfg}/frr.conf", "w").write(conf)
        daemons = open(os.path.join(src, "daemons")).read()
        open(f"{cfg}/daemons", "w").write(daemons + 'watchfrr_options="--netns"\n')
        shutil.copy(os.path.join(src, "vtysh.conf"), f"{cfg}/vtysh.conf")
        if frr_user:
            run(f"chown -R frr:frr {cfg} {LOGDIR}/{n}")
        run(f"ip netns exec {n} sysctl -qw net.ipv4.ip_forward=1")
        run(f"/usr/lib/frr/frrinit.sh start {n}")
    print(f"{inv['name']} is up: {len(ns_nodes)} namespaces, {len(inv['links'])} links")


def down(builddir):
    inv = json.load(open(os.path.join(builddir, "inventory.json")))
    for n, d in inv["nodes"].items():
        if d["kind"] == "router":
            run(f"/usr/lib/frr/frrinit.sh stop {n}", check=False)
    for n, d in inv["nodes"].items():
        if d["kind"] == "switch":
            run(f"ovs-vsctl --if-exists del-br {n}", check=False)
            for p in d["ports"]:
                run(f"ip link del {p}", check=False)
        else:
            run(f"ip netns del {n}", check=False)
    print(f"{inv['name']} is down")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("up", "down"):
        raise SystemExit(__doc__)
    {"up": up, "down": down}[sys.argv[1]](sys.argv[2])
