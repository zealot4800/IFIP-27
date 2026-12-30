"""Recording and health checks.

Recorder samples the whole lab every few seconds into samples.jsonl:
  router   OSPF neighbours, selected routes, BGP summary, link counters, ARP table
  switch   OVS MAC table (MAC moves show loops and duplicate IPs)
  probe    ping from every host to its probe targets; traceroute on loss
  host     each host's ARP table
  log      new FRR log lines per router
The controller writes its own stream (controller/fault_collector.py); the
runner cuts the matching time span out of it for each incident.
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


def _neighbours(lab, node):
    """The ARP table: IP address -> MAC address as the node sees its subnets."""
    _, out, _ = lab.sh(node, "ip -j neigh")
    try:
        return [{"ip": n.get("dst"), "mac": n.get("lladdr"), "dev": n.get("dev"), "state": n.get("state")}
                for n in json.loads(out)]
    except ValueError:
        return None


def _links(lab, router):
    _, out, _ = lab.sh(router, "ip -j -s link")
    try:
        return {l["ifname"]: {"up": "UP" in l.get("flags", []), "lower_up": "LOWER_UP" in l.get("flags", []),
                              "mtu": l.get("mtu"), "rx": l["stats64"]["rx"], "tx": l["stats64"]["tx"]}
                for l in json.loads(out) if l["ifname"] != "lo"}
    except (ValueError, KeyError):
        return None


def router_snapshot(lab, r):
    external, peers = lab.nodes[r]["external"], lab.nodes[r].get("bgp_peers")
    return {"ospf": [] if external else _ospf(lab.vtysh_json(r, "show ip ospf neighbor json")),
            "routes": _routes(lab.vtysh_json(r, "show ip route json")),
            **({"bgp": _bgp(lab.vtysh_json(r, "show bgp summary json"))} if peers else {}),
            "links": _links(lab, r), "neigh": _neighbours(lab, r)}


def host_snapshot(lab, h):
    return {"neigh": _neighbours(lab, h)}


def switch_snapshot(lab, s):
    _, out, _ = lab.sh(s, f"ovs-appctl fdb/show {s}")
    rows = [line.split() for line in out.splitlines()[1:]]
    return {"fdb": [dict(zip(("port", "vlan", "mac", "age"), row)) for row in rows if len(row) >= 4]}


def probe(lab, h, traceroute=True):
    """Ping every target of a host at once, and trace the path to the first one that is lost."""
    script = " ".join(f"(ping -c1 -W1 -q {t} >/dev/null 2>&1 && echo '{t} 1' || echo '{t} 0') &"
                      for t in lab.inv["probe_targets"][h]) + " wait"
    _, out, _ = lab.sh(h, script, timeout=10)
    answers = [line.split() for line in out.splitlines()]
    result = {"ok": {a[0]: a[1] == "1" for a in answers if len(a) == 2}}
    lost = [t for t, ok in result["ok"].items() if not ok]
    if traceroute and lost:
        _, out, _ = lab.sh(h, f"traceroute -n -w1 -q1 -m8 {lost[0]} 2>/dev/null", timeout=15)
        hops = [line.split() for line in out.splitlines()[1:]]
        result["traceroute"] = {"dst": lost[0], "hops": [hop[1] if len(hop) > 1 else "*" for hop in hops]}
    return result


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
    """(healthy, problems): OSPF adjacencies Full, BGP sessions Established, no probe lost."""
    problems = []
    for r, expected in lab.inv["ospf_expected"].items():
        full = {n["rid"] for n in _ospf(lab.vtysh_json(r, "show ip ospf neighbor json"))
                if (n["state"] or "").startswith("Full")}
        if set(expected) - full:
            problems.append(f"{r}: OSPF not Full with {sorted(set(expected) - full)}")
    for r, expected in lab.inv["bgp_expected"].items():
        peers = _bgp(lab.vtysh_json(r, "show bgp summary json"))
        problems += [f"{r}: BGP {ip} not Established" for ip in expected
                     if (peers.get(ip) or {}).get("state") != "Established"]
    lost = _lost_probes(lab)
    for _ in range(tries - 1):
        if lost:
            time.sleep(2)
            lost = _lost_probes(lab)
    if lost:
        problems.append(f"probe loss: {', '.join(lost[:8])}{' ...' if len(lost) > 8 else ''}")
    return not problems, problems


def _lost_probes(lab):
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = zip(lab.hosts(), pool.map(lambda h: probe(lab, h, traceroute=False), lab.hosts()))
    return [f"{h}->{target}" for h, result in results for target, ok in result["ok"].items() if not ok]


def wait_healthy(lab, timeout=120, poll=5):
    """(healthy, problems, seconds waited)"""
    started = time.time()
    while True:
        healthy, problems = check_health(lab)
        waited = time.time() - started
        if healthy or waited > timeout:
            return healthy, problems, round(waited, 1)
        time.sleep(poll)
