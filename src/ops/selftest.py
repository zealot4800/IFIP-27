#!/usr/bin/env python3
"""Tests the recording queue on a fake lab: no root, Docker, OVS or FRR needed. Takes about 20 s.

    python3 ops/selftest.py

Plans a dataset, records a few incidents of a second each, and checks what happens after a kill,
a failed injection, an unhealthy lab, a STOP file and repeated crashes.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

TESTBED = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTBED)
from faultlab import plan, queue, runner  # noqa: E402
from faultlab.__main__ import main  # noqa: E402
from faultlab.faults import FAULT_TYPES  # noqa: E402
from faultlab.lab import Lab  # noqa: E402

queue.HEAL_S = queue.SETTLE_S = queue.HEAL_REDEPLOYED_S = 0
runner.TRANSIENT_S = (0.1, 0.2)
FAKE = os.environ.get("FAKE_LAB") or tempfile.mkdtemp(prefix="faultlab-selftest.")


def switched_on(name):
    """Files that make the fake lab misbehave: "broken" is an unhealthy lab, "no-netem" a kernel without netem."""
    return os.path.exists(os.path.join(FAKE, name))


class FakeLab(Lab):
    """Answers like a healthy lab, unless it is told to misbehave."""

    def sh(self, node, cmd, timeout=20, check=False, log=False):
        if log:
            self.cmdlog.append({"t": time.time(), "node": node, "cmd": cmd})
        if "netem" in cmd and check and switched_on("no-netem"):
            raise RuntimeError("Specified qdisc kind is unknown")
        if "ping -c1" in cmd:
            answer = 0 if switched_on("broken") else 1
            return 0, "\n".join(f"{t} {answer}" for t in re.findall(r"ping -c1 -W1 -q (\S+)", cmd)), ""
        return 0, "system\n" if "datapath_type" in cmd else "[]" if cmd.startswith("ip -j") else "", ""

    def vtysh(self, node, *cmds, timeout=20, check=False, log=False):
        if log:
            self.cmdlog.append({"t": time.time(), "node": node, "cmd": "vtysh " + " ".join(cmds)})
        return 0, "", ""

    def vtysh_json(self, node, cmd):
        if "ospf neighbor" in cmd:
            return {"neighbors": {r: [{"nbrState": "Full/-", "ifaceName": "eth1:x"}] for r in self.inv["ospf_expected"][node]}}
        if "bgp summary" in cmd:
            return {"ipv4Unicast": {"peers": {ip: {"state": "Established"} for ip in self.inv["bgp_expected"][node]}}}
        return {}

    def frr_log(self, node, offset):
        return "", offset


DATA = os.path.join(FAKE, "data")
ROOT = os.path.join(DATA, "t2-leafspine")
QUEUE = ["queue", "t2-leafspine", "--data", DATA, "--lock-dir", os.path.join(FAKE, "locks"), "--interval", "0.3",
         "--jitter", "0", "--max-gpu-mb", "0", "--max-load", "0", "--ctrl-log", os.path.join(FAKE, "controller.jsonl")]


def run(*options):
    """(exit code, incidents recorded, what the queue said)"""
    before, log = len(labels()), os.path.join(ROOT, "progress.log")
    start = os.path.getsize(log) if os.path.exists(log) else 0
    code = main([*QUEUE, *options], lab_class=FakeLab)
    with open(log) as f:
        f.seek(start)
        return code, len(labels()) - before, f.read()


def labels():
    return glob.glob(os.path.join(ROOT, "*", "label.json"))


def switch(name, on):
    path = os.path.join(FAKE, name)
    open(path, "w").close() if on else os.remove(path)


def expect(what, ok, said=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {what}", flush=True)
    if not ok:
        raise SystemExit(f"{said}\nself-test failed; its files are in {FAKE}")


def test():
    quick = {**json.load(open(plan.PLAN)), "baseline": 0.3, "window": 1}
    with open(os.path.join(FAKE, "plan.json"), "w") as f:
        json.dump(quick, f)
    with open(os.path.join(FAKE, "controller.jsonl"), "w") as f:
        f.write(json.dumps({"t": time.time(), "kind": "port_stats", "dpid": 0xB1}) + "\n")
    main(["plan", "--data", DATA, "--plan", os.path.join(FAKE, "plan.json")])

    code, n, said = run("--limit", "2")
    expect("records incidents", (code, n) == (0, 2), said)

    child = subprocess.Popen([sys.executable, os.path.abspath(__file__), *QUEUE], stdout=subprocess.DEVNULL,
                             env={**os.environ, "FAKE_LAB": FAKE})
    while not os.path.exists(os.path.join(ROOT, "inflight.json")):
        time.sleep(0.05)
    time.sleep(0.5)
    child.kill()
    child.wait()
    code, n, said = run("--limit", "1")
    expect("goes on after a kill in mid-incident",
           (code, n) == (0, 1) and "unfinished incident" in said and "did not stop cleanly" in said, said)

    switch("no-netem", True)
    others = [f for f in FAULT_TYPES if f != "degraded_link"]
    code, n, said = run("--skip-types", *others, "normal")
    failed = [name.split("-failed-")[0] for name in os.listdir(os.path.join(ROOT, ".attic")) if "-failed-" in name]
    expect("gives up a fault type that cannot be injected", (code, n, len(failed)) == (0, 0, 3), said)
    switch("no-netem", False)
    code, n, said = run("--skip-types", *others, "normal", "--limit", "1")
    expect("tries a failed incident again", (code, n) == (0, 1) and any(f"{name} done" in said for name in failed), said)

    switch("broken", True)
    code, n, said = run("--limit", "1")
    expect("stops when the lab stays unhealthy", (code, n) == (3, 0), said)
    code, n, said = run("--limit", "1", "--redeploy-cmd", f"rm '{FAKE}/broken'")
    expect("redeploys an unhealthy lab", (code, n) == (0, 1) and "healthy after redeploy" in said, said)

    stop = os.path.join(DATA, "STOP")
    open(stop, "w").close()
    code, n, said = run()
    os.remove(stop)
    expect("obeys a STOP file", (code, n) == (0, 0) and "stop file" in said, said)

    with open(os.path.join(ROOT, ".running"), "w") as f:
        f.write("{}")
    code, n, said = run("--limit", "1")
    expect("does not start after two crashes", (code, n) == (4, 0), said)
    code, n, said = run("--limit", "1", "--clear-crash-guard")
    expect("starts again once told to", (code, n) == (0, 1), said)
    main(["status", "--data", DATA])
    main(["check", ROOT])
    shutil.rmtree(FAKE)
    print("self-test passed")


if __name__ == "__main__":
    if sys.argv[1:]:  # the child process that gets killed
        sys.exit(main(sys.argv[1:], lab_class=FakeLab))
    test()
