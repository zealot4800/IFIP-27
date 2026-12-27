"""Fake lab for testing the run queue without Docker, FRR or OVS.
Env: FAKE_DIR (state files). broken -> health fails; failnetem -> tc netem raises."""
import json, os, re, sys, time
sys.path.insert(0, sys.argv[1]); del sys.argv[1]
import faultlab.queue as q
from faultlab.lab import Lab

D = os.environ.get("FAKE_DIR", "/tmp/fake")
os.makedirs(D, exist_ok=True)

class FakeLab(Lab):
    def broken(self):
        return os.path.exists(os.path.join(D, "broken"))
    def sh(self, node, cmd, timeout=20, check=False, log=False):
        if log:
            self.cmdlog.append({"t": time.time(), "node": node, "cmd": cmd})
            with open(os.path.join(D, "cmds.log"), "a") as f:
                f.write(f"{self.inv['name']} {node} {cmd}\n")
        if "netem" in cmd and os.path.exists(os.path.join(D, "failnetem")):
            if check: raise RuntimeError("Specified qdisc kind is unknown")
            return 2, "", "Specified qdisc kind is unknown"
        if "ping -c1" in cmd:
            ts = re.findall(r"ping -c1 -W1 -q (\S+)", cmd)
            v = "0" if self.broken() else "1"
            return 0, "\n".join(f"{t} {v}" for t in ts), ""
        if "datapath_type" in cmd: return 0, "system\n", ""
        if cmd.startswith("ip -j"): return 0, "[]", ""
        return 0, "", ""
    def vtysh(self, node, *cmds, timeout=20, check=False, log=False):
        if log: self.cmdlog.append({"t": time.time(), "node": node, "cmd": "vtysh " + " ".join(cmds)})
        return 0, "", ""
    def vtysh_json(self, node, cmd):
        if "ospf neighbor" in cmd:
            if self.broken(): return {"neighbors": {}}
            return {"neighbors": {rid: [{"nbrState": "Full/-", "ifaceName": "eth1:x"}]
                                  for rid in self.inv["ospf_expected"].get(node, [])}}
        if "bgp summary" in cmd:
            return {"ipv4Unicast": {"peers": {ip: {"state": "Established", "pfxRcd": 2}
                                              for ip in self.inv["bgp_expected"].get(node, [])}}}
        return {}
    def frr_log(self, node, offset):
        return "", offset

q.Lab = FakeLab
sys.exit(q.main(sys.argv[1:]))
