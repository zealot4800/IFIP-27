"""Recording and health checks.

Recorder samples the whole lab every `interval` seconds into samples.jsonl:
  router   OSPF neighbours, selected routes, BGP summary, link counters, ARP table
  switch   OVS MAC table (MAC moves show loops and duplicate IPs)
  probe    ping from every host to its probe targets; traceroute on loss
  host     each host's ARP (neighbour) table
  log      new FRR log lines per router
The controller writes its own stream (controller/fault_collector.py); the
runner cuts the matching time window out of it for each incident.
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor


def _routes(raw):
    out = {}
    for pfx, entries in (raw or {}).items():
        for e in entries:
            if e.get("selected"):
                out[pfx] = {"proto": e.get("protocol"), "nh": [
                    n.get("ip") or n.get("interfaceName") or ("blackhole" if n.get("blackhole") else "?")
                    for n in e.get("nexthops", []) if n.get("active", True)]}
    return out


def _ospf(raw):
    out = []
    for rid, lst in ((raw or {}).get("neighbors") or {}).items():
        for n in lst:
            out.append({"rid": rid, "state": n.get("nbrState") or n.get("state"),
                        "iface": (n.get("ifaceName") or "").split(":")[0],
                        "addr": n.get("ifaceAddress") or n.get("address")})
    return out


def _bgp(raw):
    peers = ((raw or {}).get("ipv4Unicast") or {}).get("peers") or {}
    return {ip: {"state": p.get("state"), "pfx_rcvd": p.get("pfxRcd")} for ip, p in peers.items()}


def router_snapshot(lab, r):
    d = {"ospf": _ospf(lab.vtysh_json(r, "show ip ospf neighbor json"))
         if not lab.nodes[r]["external"] else [],
         "routes": _routes(lab.vtysh_json(r, "show ip route json"))}
    if lab.nodes[r].get("bgp_peers"):
        d["bgp"] = _bgp(lab.vtysh_json(r, "show bgp summary json"))
    rc, out, _ = lab.sh(r, "ip -j -s link")
    try:
        d["links"] = {l["ifname"]: {
            "up": "UP" in l.get("flags", []), "lower_up": "LOWER_UP" in l.get("flags", []),
            "mtu": l.get("mtu"), "rx": l["stats64"]["rx"], "tx": l["stats64"]["tx"]}
            for l in json.loads(out) if l["ifname"] != "lo"}
    except (ValueError, KeyError):
        d["links"] = None
    rc, out, _ = lab.sh(r, "ip -j neigh")
    try:
        d["neigh"] = [{"ip": n.get("dst"), "mac": n.get("lladdr"), "dev": n.get("dev"),
                       "state": n.get("state")} for n in json.loads(out)]
    except ValueError:
        d["neigh"] = None
    return d


def host_snapshot(lab, h):
    """A host's ARP table: IP -> MAC as the host sees its subnet."""
    rc, out, _ = lab.sh(h, "ip -j neigh")
    try:
        neigh = [{"ip": n.get("dst"), "mac": n.get("lladdr"), "dev": n.get("dev"),
                  "state": n.get("state")} for n in json.loads(out or "[]")]
    except ValueError:
        neigh = None
    return {"neigh": neigh}


def switch_snapshot(lab, s):
    rc, out, _ = lab.sh(s, f"ovs-appctl fdb/show {s}")
    fdb = []
    for line in out.splitlines()[1:]:
        f = line.split()
        if len(f) >= 4:
            fdb.append({"port": f[0], "vlan": f[1], "mac": f[2], "age": f[3]})
    return {"fdb": fdb}


def probe(lab, h, traceroute=True):
    targets = lab.inv["probe_targets"][h]
    script = " ".join(f"(ping -c1 -W1 -q {t} >/dev/null 2>&1 && echo '{t} 1' || echo '{t} 0') &"
                      for t in targets) + " wait"
    rc, out, _ = lab.sh(h, script, timeout=10)
    res = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            res[parts[0]] = parts[1] == "1"
    d = {"ok": res}
    lost = [t for t, ok in res.items() if not ok]
    if traceroute and lost:
        rc, tr, _ = lab.sh(h, f"traceroute -n -w1 -q1 -m8 {lost[0]} 2>/dev/null", timeout=15)
        d["traceroute"] = {"dst": lost[0], "hops": [l.split()[1] if len(l.split()) > 1 else "*"
                                                    for l in tr.splitlines()[1:]]}
    return d


class Recorder:
    def __init__(self, lab, path, interval=5.0):
        self.lab, self.path, self.interval = lab, path, interval
        self._stop = threading.Event()
        self._thread = None
        self._log_off = {}
        self._pool = ThreadPoolExecutor(max_workers=16)

    def _emit(self, f, src, node, kind, data):
        f.write(json.dumps({"t": round(time.time(), 3), "src": src, "node": node,
                            "kind": kind, "data": data}, separators=(",", ":")) + "\n")

    def start(self):
        # Skip FRR log history: start reading from the current end of each file.
        for r in self.lab.routers():
            _, self._log_off[r] = self.lab.frr_log(r, 0)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=60)
        self._pool.shutdown(wait=False)

    def _tick(self, f):
        lab = self.lab
        jobs = {("router", r): self._pool.submit(router_snapshot, lab, r) for r in lab.routers()}
        jobs.update({("switch", s): self._pool.submit(switch_snapshot, lab, s)
                     for s in lab.switches()})
        jobs.update({("probe", h): self._pool.submit(probe, lab, h) for h in lab.hosts()})
        jobs.update({("host", h): self._pool.submit(host_snapshot, lab, h) for h in lab.hosts()})
        for (src, node), fut in jobs.items():
            try:
                self._emit(f, src, node, "snapshot", fut.result(timeout=30))
            except Exception as e:
                self._emit(f, src, node, "error", {"error": str(e)})
        for r in lab.routers():
            text, self._log_off[r] = lab.frr_log(r, self._log_off[r])
            lines = [l for l in text.splitlines() if l.strip()]
            if lines:
                self._emit(f, "log", r, "frr", lines)

    def _loop(self):
        with open(self.path, "a", buffering=1) as f:
            while not self._stop.is_set():
                t0 = time.time()
                self._tick(f)
                self._stop.wait(max(0.0, self.interval - (time.time() - t0)))


def check_health(lab, tries=2):
    """(ok, problems): OSPF adjacencies Full, BGP Established, probes at 0% loss."""
    problems = []
    for r, want in lab.inv["ospf_expected"].items():
        got = {n["rid"] for n in _ospf(lab.vtysh_json(r, "show ip ospf neighbor json"))
               if (n["state"] or "").startswith("Full")}
        missing = set(want) - got
        if missing:
            problems.append(f"{r}: OSPF not Full with {sorted(missing)}")
    for r, want in lab.inv["bgp_expected"].items():
        peers = _bgp(lab.vtysh_json(r, "show bgp summary json"))
        for ip in want:
            if (peers.get(ip) or {}).get("state") != "Established":
                problems.append(f"{r}: BGP {ip} not Established")
    for attempt in range(tries):
        lost = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            res = dict(zip(lab.hosts(), pool.map(lambda h: probe(lab, h, False), lab.hosts())))
        for h, d in res.items():
            lost += [f"{h}->{t}" for t, ok in d["ok"].items() if not ok]
        if not lost:
            break
        time.sleep(2)
    if lost:
        problems.append(f"probe loss: {', '.join(lost[:8])}{' ...' if len(lost) > 8 else ''}")
    return not problems, problems


def wait_healthy(lab, timeout=120, poll=5):
    t0 = time.time()
    while True:
        ok, problems = check_health(lab)
        if ok or time.time() - t0 > timeout:
            return ok, problems, round(time.time() - t0, 1)
        time.sleep(poll)
