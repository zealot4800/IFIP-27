"""Run queue for the full dataset: a fixed plan, recorded one incident at a time,
resumable after a crash or reboot.

    python3 -m faultlab.queue plan   --plan ops/plan-full.json --data DATA
    python3 -m faultlab.queue run    --data DATA --topology t1-campus [options]
    python3 -m faultlab.queue status --data DATA

plan    turns the plan file into DATA/<topology>/manifest.jsonl: one line per
        planned incident (id, split, fault type, transient, composite partner,
        seed). Every seed is derived from the plan's base seed, so the same plan
        always gives the same manifest. Order is interleaved, so a run that stops
        early still has every split and fault type about equally far along.
run     records the manifest's unfinished incidents for one topology:
          - an incident is finished when DATA/<topology>/<id>/label.json exists
          - a folder without label.json (crash mid-incident) is moved to .attic/
            and recorded again; a fault left injected is reverted best-effort
          - test_seen incidents are placed on locations held out from dev
            (DATA/<topology>/locations.json, made on the first run)
          - before each incident: STOP file, GPU guard, load guard, health
          - l2_loop (and any --exclusive-types) runs alone across all labs that
            share --lock-dir, so a broadcast storm cannot disturb another lab
          - unhealthy lab: wait, then redeploy with --redeploy-cmd (at most
            --max-redeploys times per run), else stop with exit code 3
          - incidents whose injection failed go to .attic/ and are tried once more
          - two unclean stops (crash, reboot, kill) within 12 h: refuse to start
            (exit code 4) until someone runs with --clear-crash-guard
status  per topology and split: done, planned, failed, and an estimate of hours left.

Exit codes: 0 finished or stopped on request, 2 setup error, 3 lab unhealthy,
4 crash guard, 5 repeated failures. systemd should not restart on 2 to 5.
"""
import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import time

from .faults import FAULT_TYPES, REGISTRY
from .lab import Lab
from .record import check_health, wait_healthy
from .runner import NoTarget, run_incident

VERSION = "1.0"
SHORT = {"t1-campus": "t1", "t2-leafspine": "t2", "t3-enterprise": "t3"}
EXIT_OK, EXIT_SETUP, EXIT_UNHEALTHY, EXIT_CRASHGUARD, EXIT_FAILURES = 0, 2, 3, 4, 5


# ----------------------------------------------------------------- helpers
def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _seed(*parts):
    return int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def _read_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    return out


def _atomic_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _inv_path(testbed, topology):
    return os.path.join(testbed, "topologies", "build", topology, "inventory.json")


class StaticLab(Lab):
    """Inventory only, no network: answers every command with nothing. Used to
    decide which fault types a topology can hold when making the plan."""

    def sh(self, node, cmd, timeout=20, check=False, log=False):
        if "datapath_type" in cmd:
            return 0, "system\n", ""
        return 0, "", ""

    def vtysh(self, node, *cmds, **kw):
        return 0, "", ""


def usable(lab):
    keep = []
    for ft in FAULT_TYPES:
        if any(REGISTRY[ft].pick(lab, random.Random(s)) for s in range(20)):
            keep.append(ft)
    return keep


# -------------------------------------------------------------------- plan
def make_plan(plan, testbed):
    """{topology: [entries]} from the plan file."""
    base = plan["base_seed"]
    types = {t: usable(StaticLab(_inv_path(testbed, t))) for t in plan["topologies"]}
    cells = {t: [] for t in plan["topologies"]}  # topology -> list of (split, [entries])

    def add(topo, split, items):
        cells[topo].append((split, items))

    for split, spec in plan["splits"].items():
        part = spec.get("location_partition")
        topos = spec.get("topologies", [])
        # Fault incidents: per_type across the topologies that hold the type.
        if spec.get("per_type"):
            for ft in FAULT_TYPES:
                hold = [t for t in topos if ft in types[t]]
                if not hold:
                    continue
                n = spec["per_type"]
                for k, t in enumerate(hold):
                    m = n // len(hold) + (1 if k < n % len(hold) else 0)
                    add(t, (split, ft), [{"split": split, "type": ft, "transient": False,
                                          "composite_with": None, "partition": part}
                                         for _ in range(m)])
        # Normal incidents per topology.
        for t, m in (spec.get("normal") or {}).items():
            add(t, (split, "normal"), [{"split": split, "type": "normal", "transient": False,
                                        "composite_with": None, "partition": None}
                                       for _ in range(m)])
        # Stress: transient or composite, types spread evenly per topology.
        for t, m in (spec.get("per_topology") or {}).items():
            rng = random.Random(_seed(base, t, split, "draw"))
            pool = [ft for ft in types[t] if not spec.get("transient") or REGISTRY[ft].transient_ok]
            order = []
            while len(order) < m:
                chunk = pool[:]
                rng.shuffle(chunk)
                order += chunk
            items = []
            for ft in order[:m]:
                other = None
                if spec.get("composite"):
                    other = rng.choice([x for x in pool if x != ft])
                items.append({"split": split, "type": ft, "transient": bool(spec.get("transient")),
                              "composite_with": other, "partition": None})
            add(t, (split, "stress"), items)

    out = {}
    for t, lst in cells.items():
        rng = random.Random(_seed(base, t, "order"))
        keyed = []
        counters = {}
        for (cell, items) in lst:
            n = len(items)
            for k, e in enumerate(items):
                keyed.append(((k + rng.random()) / n, e))
        keyed.sort(key=lambda x: x[0])
        entries = []
        for _, e in keyed:
            counters[e["split"]] = counters.get(e["split"], 0) + 1
            eid = f"{SHORT.get(t, t)}-{e['split']}-{counters[e['split']]:04d}"
            entries.append({"id": eid, "topology": t, **e, "seed": _seed(base, t, eid)})
        out[t] = entries
    return out, types


def cmd_plan(a):
    plan = json.load(open(a.plan))
    entries, types = make_plan(plan, a.testbed)
    total = 0
    for t, lst in entries.items():
        d = os.path.join(a.data, t)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "manifest.jsonl")
        header = {"manifest": VERSION, "plan": os.path.basename(a.plan), "topology": t,
                  "base_seed": plan["base_seed"], "baseline": plan.get("baseline", 60),
                  "window": plan.get("window", 120), "usable_types": types[t],
                  "count": len(lst)}
        lines = [json.dumps(header)] + [json.dumps(e) for e in lst]
        new = "\n".join(lines) + "\n"
        if os.path.exists(path) and open(path).read() != new and not a.force:
            print(f"{path} exists and differs from this plan; not overwritten "
                  f"(use --force only before recording starts)", file=sys.stderr)
            return EXIT_SETUP
        open(path, "w").write(new)
        by = {}
        for e in lst:
            by[e["split"]] = by.get(e["split"], 0) + 1
        total += len(lst)
        print(f"{t}: {len(lst)} incidents {by}; types {len(types[t])}")
    print(f"total {total}")
    return EXIT_OK


def load_manifest(data, topology):
    rows = _read_jsonl(os.path.join(data, topology, "manifest.jsonl"))
    if not rows or "manifest" not in rows[0]:
        raise SystemExit(f"no manifest for {topology} under {data}; run `plan` first")
    return rows[0], rows[1:]


# ----------------------------------------------------- location hold-out
def loc_key(t):
    return f"{t.get('device')}|{t.get('interface')}|{t.get('peer')}"


class _ReadCache:
    """Memoise read-only commands while enumerating targets (rstp/show etc.)."""

    def __init__(self, lab):
        self.lab, self.cache, self.orig = lab, {}, lab.sh

    def __enter__(self):
        def sh(node, cmd, timeout=20, check=False, log=False):
            if log:
                return self.orig(node, cmd, timeout=timeout, check=check, log=log)
            k = (node, cmd)
            if k not in self.cache:
                self.cache[k] = self.orig(node, cmd, timeout=timeout, check=check, log=log)
            return self.cache[k]
        self.lab.sh = sh
        return self

    def __exit__(self, *exc):
        self.lab.sh = self.orig


def build_locations(lab, types, samples=300):
    """Per fault type: every location pick() can return, split about 2:1 into
    dev and test. Types with a single location (eBGP on T2) cannot be held out."""
    out = {}
    with _ReadCache(lab):
        for ft in types:
            keys = set()
            for s in range(samples):
                t = REGISTRY[ft].pick(lab, random.Random(s))
                if t:
                    keys.add(loc_key(t))
            keys = sorted(keys)
            if len(keys) < 2:
                out[ft] = {k: "shared" for k in keys}
            else:
                out[ft] = {k: ("test" if i % 3 == 1 else "dev") for i, k in enumerate(keys)}
    return out


def partition_of(locs, ft, key):
    m = locs.get(ft, {})
    if key in m:
        return m[key]
    if len(m) < 2:
        return "shared"
    return "test" if _seed("loc", ft, key) % 3 == 1 else "dev"


def pick_target(lab, ft, rng, partition, locs, tries=60):
    """(target, how): how is the partition the location belongs to, 'shared'
    when the type has one location, 'fallback' when no draw matched."""
    t = None
    for _ in range(tries if partition else 1):
        t = REGISTRY[ft].pick(lab, rng)
        if t is None:
            return None, None
        if not partition:
            return t, None
        p = partition_of(locs, ft, loc_key(t))
        if p in (partition, "shared"):
            return t, p
    return t, "fallback"


# -------------------------------------------------------------------- locks
@contextlib.contextmanager
def lab_slot(lock_dir, exclusive):
    """Shared slot for ordinary incidents, an exclusive one for storms.

    A turnstile lock stops new shared holders from starving an exclusive
    waiter: everyone passes the turnstile, and an exclusive waiter keeps it
    until all shared holders have finished their current incident."""
    if not lock_dir:
        yield "none"
        return
    os.makedirs(lock_dir, exist_ok=True)
    ts = open(os.path.join(lock_dir, "turnstile.lock"), "a+")
    ex = open(os.path.join(lock_dir, "exclusive.lock"), "a+")
    try:
        fcntl.flock(ts, fcntl.LOCK_EX)
        try:
            fcntl.flock(ex, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        finally:
            fcntl.flock(ts, fcntl.LOCK_UN)
        yield "exclusive" if exclusive else "shared"
    finally:
        fcntl.flock(ex, fcntl.LOCK_UN)
        ts.close()
        ex.close()


# ------------------------------------------------------------------ guards
def gpu_used_mb():
    try:
        p = subprocess.run(["nvidia-smi", "--query-gpu=memory.used",
                            "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    try:
        return sum(float(x) for x in p.stdout.split())
    except ValueError:
        return None


def _online_cpus():
    """CPUs this process may use; offline CPUs (for example a core taken out
    with echo 0 > /sys/devices/system/cpu/cpuN/online) are not counted."""
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 8


def _boot_id():
    try:
        return open("/proc/sys/kernel/random/boot_id").read().strip()
    except OSError:
        return "unknown"


# --------------------------------------------------------------------- run
class Queue:
    def __init__(self, a, lab=None):
        self.a = a
        self.topo = a.topology
        self.root = os.path.join(a.data, self.topo)
        self.attic = os.path.join(self.root, ".attic")
        self.header, self.entries = load_manifest(a.data, self.topo)
        self.lab = lab or Lab(_inv_path(a.testbed, self.topo), backend=a.backend)
        self.stop_requested = False
        self.redeploys = 0
        self.consecutive_fail = 0
        self.type_fail_streak = {}
        self.auto_skip = set()
        self.baseline = a.baseline if a.baseline is not None else self.header["baseline"]
        self.window = a.window if a.window is not None else self.header["window"]
        self.progress = open(os.path.join(self.root, "progress.log"), "a", buffering=1)

    # -- logging
    def log(self, msg):
        line = f"{_now()} [{SHORT.get(self.topo, self.topo)}] {msg}"
        print(line, flush=True)
        self.progress.write(line + "\n")

    # -- bookkeeping
    def done(self, e):
        return os.path.exists(os.path.join(self.root, e["id"], "label.json"))

    def attempts(self, e):
        if not os.path.isdir(self.attic):
            return 0
        return sum(1 for n in os.listdir(self.attic) if n.startswith(e["id"] + "-failed-"))

    def to_attic(self, eid, why):
        src = os.path.join(self.root, eid)
        if not os.path.exists(src):
            return None
        os.makedirs(self.attic, exist_ok=True)
        dst = os.path.join(self.attic, f"{eid}-{why}-{time.strftime('%Y%m%dT%H%M%S')}")
        shutil.move(src, dst)
        lbl = os.path.join(dst, "label.json")
        if os.path.exists(lbl):  # keep it out of `os.walk` dataset loaders
            os.rename(lbl, os.path.join(dst, "label.attic.json"))
        return dst

    def selected(self, e):
        a = self.a
        if a.splits and e["split"] not in a.splits:
            return False
        types = {e["type"]} | ({e["composite_with"]} if e["composite_with"] else set())
        if a.only_types and not types <= set(a.only_types):
            return False
        if types & (set(a.skip_types or []) | self.auto_skip):
            return False
        return True

    # -- stop requests
    def stop_file(self):
        for p in (os.path.join(self.a.data, "STOP"), os.path.join(self.root, "STOP")):
            if os.path.exists(p):
                return p
        return None

    def should_stop(self):
        if self.stop_requested:
            return "signal"
        p = self.stop_file()
        return f"stop file {p}" if p else None

    def sleep(self, s):
        end = time.time() + s
        while time.time() < end and not self.should_stop():
            time.sleep(min(5, max(0, end - time.time())))

    # -- guards before each incident
    def wait_guards(self):
        last = 0
        while not self.should_stop():
            why = None
            if self.a.gpu_guard_mb > 0:
                used = gpu_used_mb()
                if used is not None and used > self.a.gpu_guard_mb:
                    why = f"GPU busy ({used:.0f} MB used > {self.a.gpu_guard_mb} MB)"
            if not why and self.a.max_load > 0:
                l1 = os.getloadavg()[0]
                if l1 > self.a.max_load:
                    why = f"load {l1:.1f} > {self.a.max_load}"
            pause = os.path.join(self.a.data, "PAUSE")
            if not why and (os.path.exists(pause) or os.path.exists(os.path.join(self.root, "PAUSE"))):
                why = "PAUSE file present"
            if not why:
                return True
            if time.time() - last > 600:
                self.log(f"waiting: {why}")
                last = time.time()
            self.sleep(self.a.guard_poll)
        return False

    # -- health and recovery
    def redeploy(self):
        if not self.a.redeploy_cmd or self.redeploys >= self.a.max_redeploys:
            return False
        self.redeploys += 1
        self.log(f"redeploying the lab ({self.redeploys}/{self.a.max_redeploys}): {self.a.redeploy_cmd}")
        try:
            p = subprocess.run(self.a.redeploy_cmd, shell=True, timeout=self.a.redeploy_timeout,
                               capture_output=True, text=True)
            tail = (p.stdout + p.stderr).strip().splitlines()[-5:]
            self.log(f"redeploy exit {p.returncode}: {' | '.join(tail)}")
        except subprocess.TimeoutExpired:
            self.log("redeploy timed out")
            return False
        return True

    def ensure_healthy(self, timeout=None):
        ok, problems, secs = wait_healthy(self.lab, timeout=timeout or self.a.heal_timeout)
        if ok:
            return True
        self.log("unhealthy: " + "; ".join(problems))
        while self.redeploy():
            self.sleep(self.a.settle)
            ok, problems, secs = wait_healthy(self.lab, timeout=self.a.redeploy_heal_timeout)
            if ok:
                self.log(f"healthy after redeploy ({secs}s)")
                return True
            self.log("still unhealthy after redeploy: " + "; ".join(problems))
        return False

    def recover_inflight(self):
        path = os.path.join(self.root, "inflight.json")
        if not os.path.exists(path):
            return
        try:
            inf = json.load(open(path))
        except ValueError:
            inf = {}
        self.log(f"unfinished incident {inf.get('id')} from an earlier run; reverting best-effort")
        for ft, tgt in zip(inf.get("faults", []), inf.get("targets", [])):
            try:
                REGISTRY[ft].revert(self.lab, tgt, {})
            except Exception as e:  # state was lost with the process
                self.log(f"  revert {ft} without state failed ({e!r})")
                if tgt.get("interface") and tgt.get("device") in self.lab.nodes and \
                        self.lab.kind(tgt["device"]) in ("router", "switch"):
                    self.lab.sh(tgt["device"], f"ip link set dev {tgt['interface']} up")
        if inf.get("id"):
            moved = self.to_attic(inf["id"], "partial")
            if moved:
                self.log(f"  moved partial folder to {moved}")
        os.remove(path)

    # -- single instance and crash guard
    def acquire_instance(self):
        self.ilock = open(os.path.join(self.root, ".queue.lock"), "a+")
        try:
            fcntl.flock(self.ilock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EACCES):
                self.log("another queue is already running for this topology")
                return EXIT_SETUP
            raise
        marker = os.path.join(self.root, ".running")
        ulog = os.path.join(self.root, "unclean.jsonl")
        if self.a.clear_crash_guard and os.path.exists(ulog):
            os.rename(ulog, ulog + f".cleared-{int(time.time())}")
        if os.path.exists(marker):
            try:
                old = json.load(open(marker))
            except ValueError:
                old = {}
            why = "reboot" if old.get("boot_id") != _boot_id() else "process ended"
            with open(ulog, "a") as f:
                f.write(json.dumps({"t": time.time(), "why": why, "old": old}) + "\n")
            os.remove(marker)  # counted once, even if this start is refused
            self.log(f"previous run did not stop cleanly ({why})")
        recent = [u for u in _read_jsonl(ulog)
                  if time.time() - u["t"] < self.a.unclean_window_h * 3600]
        if len(recent) >= self.a.max_unclean:
            self.log(f"{len(recent)} unclean stops in {self.a.unclean_window_h} h; refusing to "
                     f"start. Check the machine, then run once with --clear-crash-guard")
            return EXIT_CRASHGUARD
        _atomic_json(marker, {"pid": os.getpid(), "boot_id": _boot_id(), "start": time.time(),
                              "host": socket.gethostname()})
        return None

    def release_instance(self):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(self.root, ".running"))

    def check_controller(self):
        """Warn when the controller log carries switches of another lab."""
        p = self.a.ctrl_log
        if not p or not os.path.exists(p):
            self.log(f"controller log {p} not found; controller.jsonl will be empty")
            return
        mine = {self.lab.nodes[s]["dpid"] for s in self.lab.switches()}
        seen = set()
        with open(p, "rb") as f:
            f.seek(0, 2)
            start = max(0, f.tell() - 400_000)
            f.seek(start)
            lines = f.read().decode(errors="replace").splitlines()
            for line in lines[1:] if start else lines:
                with contextlib.suppress(ValueError, AttributeError):
                    r = json.loads(line)
                    for k in ("dpid", "src_dpid", "dst_dpid"):
                        if isinstance(r.get(k), int):
                            seen.add(r[k])
        other = seen - mine
        if other:
            self.log(f"controller log {p} also has switches {sorted(hex(x) for x in other)} "
                     f"from another lab; give each lab its own controller port and log")
            if not self.a.allow_shared_controller:
                raise SystemExit(EXIT_SETUP)

    # -- main loop
    def run(self):
        os.makedirs(self.root, exist_ok=True)
        rc = self.acquire_instance()
        if rc is not None:
            return rc
        try:
            return self._run()
        finally:
            self.release_instance()

    def _run(self):
        a = self.a
        todo = [e for e in self.entries if not self.done(e) and self.selected(e)]
        self.log(f"queue {VERSION} start: {len(self.entries)} planned, "
                 f"{sum(self.done(e) for e in self.entries)} done, {len(todo)} to record "
                 f"(baseline {self.baseline}s, window {self.window}s)")
        self.check_controller()
        self.recover_inflight()
        locp = os.path.join(self.root, "locations.json")
        if os.path.exists(locp):
            locs = json.load(open(locp))
        else:
            if not self.ensure_healthy():
                return EXIT_UNHEALTHY
            locs = build_locations(self.lab, self.header["usable_types"])
            _atomic_json(locp, locs)
            self.log(f"wrote {locp}")
        n_done = 0
        t_first = time.time()
        for e in todo:
            if a.limit and n_done >= a.limit:
                self.log(f"limit {a.limit} reached")
                break
            if self.done(e) or not self.selected(e):
                continue
            if self.attempts(e) >= a.max_attempts:
                continue
            if not self.wait_guards():
                break
            why = self.should_stop()
            if why:
                self.log(f"stopping before {e['id']}: {why}")
                break
            if not self.ensure_healthy():
                self.log("lab stays unhealthy; stopping so it can be looked at")
                return EXIT_UNHEALTHY
            res = self.one(e, locs)
            if res in ("done", "done_unhealthy"):
                n_done += 1
                rate = n_done / max(1e-6, (time.time() - t_first) / 3600)
                self.log(f"{e['id']} done ({n_done} this run, {rate:.1f}/h)")
            if res in ("unhealthy", "done_unhealthy"):
                if not self.ensure_healthy():
                    self.log("lab did not recover after revert; stopping")
                    return EXIT_UNHEALTHY
            if self.consecutive_fail >= a.max_consecutive_failures:
                self.log(f"{self.consecutive_fail} failures in a row; stopping")
                return EXIT_FAILURES
        why = self.should_stop()
        left = [e for e in self.entries if not self.done(e) and self.selected(e)
                and self.attempts(e) < a.max_attempts]
        self.log(f"queue end: {n_done} recorded this run, {len(left)} left"
                 + (f" (stopped: {why})" if why else ""))
        return EXIT_OK

    def one(self, e, locs):
        a = self.a
        eid = e["id"]
        if os.path.exists(os.path.join(self.root, eid)):
            self.to_attic(eid, "partial")
        attempt = self.attempts(e)
        rng = random.Random(e["seed"] + attempt)  # a retry gets a fresh location
        faults = [e["type"]] + ([e["composite_with"]] if e["composite_with"] else [])
        targets, hows = [], []
        for k, ft in enumerate(faults):
            part = e["partition"] if k == 0 else None
            t, how = pick_target(self.lab, ft, rng, part, locs)
            if t is None:
                self.log(f"{eid}: no target for {ft} now; will retry later")
                self.consecutive_fail += 1
                return "notarget"
            targets.append(t)
            hows.append(how)
        exclusive = bool(set(faults) & set(a.exclusive_types))
        _atomic_json(os.path.join(self.root, "inflight.json"),
                     {"id": eid, "faults": faults, "targets": targets, "t": time.time()})
        meta = {"queue": VERSION, "entry": e, "attempt": attempt, "location_partition": hows,
                "host": socket.gethostname(), "load_start": os.getloadavg(),
                "gpu_mb_start": gpu_used_mb() if a.gpu_guard_mb > 0 else None}
        t_wait = time.time()
        with lab_slot(a.lock_dir, exclusive) as mode:
            meta["lock"] = mode
            meta["lock_wait_s"] = round(time.time() - t_wait, 1)
            try:
                label = run_incident(self.lab, e["type"], rng, self.root,
                                     baseline=self.baseline, window=self.window,
                                     transient=e["transient"], interval=a.interval,
                                     jitter=a.jitter,
                                     ctrl_log=a.ctrl_log, split=e["split"],
                                     composite_with=e["composite_with"], log=self.log,
                                     iid=eid, targets=targets)
            except RuntimeError as ex:  # unhealthy just before injecting
                self.log(f"{eid}: {ex}")
                os.remove(os.path.join(self.root, "inflight.json"))
                return "unhealthy"
            except NoTarget as ex:
                self.log(f"{eid}: {ex}")
                os.remove(os.path.join(self.root, "inflight.json"))
                return "notarget"
        meta["load_end"] = os.getloadavg()
        _atomic_json(os.path.join(self.root, eid, "run_meta.json"), meta)
        os.remove(os.path.join(self.root, "inflight.json"))
        with open(os.path.join(self.root, "index.jsonl"), "a") as f:
            f.write(json.dumps({"id": eid, "split": e["split"],
                                "types": [x["type"] for x in label["faults"]],
                                "healthy": label["healthy_after_revert"],
                                "inject_errors": label["inject_errors"]}) + "\n")
        if label["inject_errors"]:
            moved = self.to_attic(eid, "failed")
            self.log(f"{eid}: injection failed ({'; '.join(label['inject_errors'])}); "
                     f"kept in {moved}, will retry")
            self.consecutive_fail += 1
            streak = self.type_fail_streak.get(e["type"], 0) + 1
            self.type_fail_streak[e["type"]] = streak
            if streak >= 3:
                self.auto_skip.add(e["type"])
                self.log(f"{e['type']} failed to inject 3 times in a row; skipping it for "
                         f"this run (see .attic/ for the error)")
            return "unhealthy" if not label["healthy_after_revert"] else "failed"
        self.consecutive_fail = 0
        self.type_fail_streak[e["type"]] = 0
        return "done" if label["healthy_after_revert"] else "done_unhealthy"


def cmd_run(a):
    q = Queue(a)

    def on_term(signum, frame):
        if q.stop_requested:
            return
        q.stop_requested = True
        q.log(f"signal {signum}: finishing the current incident, then stopping")
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    return q.run()


# ------------------------------------------------------------------- status
def cmd_status(a):
    tops = sorted(d for d in os.listdir(a.data)
                  if os.path.exists(os.path.join(a.data, d, "manifest.jsonl")))
    grand_done = grand_all = 0
    for t in tops:
        header, entries = load_manifest(a.data, t)
        root = os.path.join(a.data, t)
        by = {}
        types_done = {}
        for e in entries:
            s = by.setdefault(e["split"], [0, 0])
            s[1] += 1
            if os.path.exists(os.path.join(root, e["id"], "label.json")):
                s[0] += 1
                types_done[e["type"]] = types_done.get(e["type"], 0) + 1
        attic = os.path.join(root, ".attic")
        failed = len([n for n in os.listdir(attic) if "-failed-" in n]) if os.path.isdir(attic) else 0
        partial = len([n for n in os.listdir(attic) if "-partial-" in n]) if os.path.isdir(attic) else 0
        done = sum(v[0] for v in by.values())
        grand_done += done
        grand_all += len(entries)
        state = "running" if os.path.exists(os.path.join(root, ".running")) else "stopped"
        rate = _recent_rate(os.path.join(root, "progress.log"))
        eta = f", about {(len(entries) - done) / rate:.1f} h left at {rate:.1f}/h" if rate else ""
        print(f"{t} ({state}): {done}/{len(entries)} done, {failed} failed injections, "
              f"{partial} interrupted{eta}")
        for s, (d, n) in by.items():
            print(f"  {s:18} {d:4}/{n}")
        if a.types:
            print("  per type: " + ", ".join(f"{k} {v}" for k, v in sorted(types_done.items())))
        last = _read_tail(os.path.join(root, "progress.log"), 1)
        if last:
            print(f"  last: {last[0]}")
    print(f"total {grand_done}/{grand_all}")
    return EXIT_OK


def _read_tail(path, n):
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 20000))
        return [l for l in f.read().decode(errors="replace").splitlines() if l][-n:]


def _recent_rate(path, hours=3):
    """Incidents per hour over the last few hours of progress.log."""
    times = []
    for line in _read_tail(path, 400):
        if " done (" in line:
            with contextlib.suppress(ValueError):
                times.append(time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")))
    times = [x for x in times if x > time.time() - hours * 3600]
    if len(times) < 3:
        return None
    return (len(times) - 1) / max(1e-6, (times[-1] - times[0]) / 3600)


# --------------------------------------------------------------------- main
def main(argv=None):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(prog="faultlab.queue")
    ap.add_argument("--testbed", default=here, help="testbed folder (default: this one)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--plan", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--force", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--data", required=True)
    r.add_argument("--topology", required=True)
    r.add_argument("--backend", default="clab", choices=["clab", "netns"])
    r.add_argument("--ctrl-log", default=None)
    r.add_argument("--baseline", type=float, default=None, help="override the manifest (smoke tests only)")
    r.add_argument("--window", type=float, default=None, help="override the manifest (smoke tests only)")
    r.add_argument("--interval", type=float, default=5)
    r.add_argument("--jitter", type=float, default=10, help="max random start delay, s")
    r.add_argument("--splits", nargs="*", default=None)
    r.add_argument("--only-types", nargs="*", default=None)
    r.add_argument("--skip-types", nargs="*", default=None, help="fallback cut: leave these pending")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--lock-dir", default="/var/tmp/faultlab/locks")
    r.add_argument("--exclusive-types", nargs="*", default=["l2_loop"])
    r.add_argument("--gpu-guard-mb", type=float, default=2000)
    r.add_argument("--max-load", type=float, default=0.75 * _online_cpus(),
                   help="wait while the 1-minute load is above this (default 0.75 x online CPUs)")
    r.add_argument("--guard-poll", type=float, default=60)
    r.add_argument("--heal-timeout", type=float, default=120)
    r.add_argument("--redeploy-cmd", default=None)
    r.add_argument("--redeploy-timeout", type=float, default=1800)
    r.add_argument("--max-redeploys", type=int, default=3)
    r.add_argument("--settle", type=float, default=30)
    r.add_argument("--redeploy-heal-timeout", type=float, default=300)
    r.add_argument("--max-attempts", type=int, default=2)
    r.add_argument("--max-consecutive-failures", type=int, default=6)
    r.add_argument("--max-unclean", type=int, default=2)
    r.add_argument("--unclean-window-h", type=float, default=12)
    r.add_argument("--clear-crash-guard", action="store_true")
    r.add_argument("--allow-shared-controller", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--data", required=True)
    s.add_argument("--types", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        return cmd_plan(a)
    if a.cmd == "run":
        if a.ctrl_log is None:
            a.ctrl_log = f"/var/tmp/faultlab/{a.topology}/controller.jsonl"
        return cmd_run(a)
    return cmd_status(a)


if __name__ == "__main__":
    sys.exit(main())
