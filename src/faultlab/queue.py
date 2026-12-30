"""Records the planned incidents of one lab, one at a time, and goes on after a stop or a crash.

  - An incident is finished when its folder has a label.json. A folder without one, from a crash
    in mid-incident, moves to .attic/ and the incident is recorded again. A fault that was left
    injected is reverted as far as that works without its saved state.
  - test_seen incidents go to places that no dev incident uses (locations.py).
  - Before each incident: no STOP or PAUSE file, GPU and CPU not busy, lab healthy.
  - An unhealthy lab gets time to recover and is then redeployed, MAX_REDEPLOYS times at most.
  - An incident whose injection failed moves to .attic/ and is tried once more, elsewhere.

Exit codes: 0 finished or stopped on request, 2 setup error, 3 lab unhealthy, 4 repeated
crashes, 5 repeated failures.
"""
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import time
from collections import Counter

from .faults import REGISTRY
from .guards import FAILURES, SETUP, STORMS, UNHEALTHY, Refused, busy, gpu_used_mb, lab_slot, only_instance, write_json
from .locations import divide, pick_target
from .plan import load_manifest, short_name
from .record import wait_healthy
from .runner import run_incident

VERSION = "1.0"
MAX_ATTEMPTS = 2        # per incident, when its injection fails
MAX_FAILURES = 6        # in a row, then the queue stops
MAX_TYPE_FAILURES = 3   # of one fault type in a row, then the type is left for the next start
MAX_REDEPLOYS = 3       # per start
HEAL_S = 120            # for the lab to recover by itself
REDEPLOY_S = 1800       # for the redeploy command
SETTLE_S = 30           # after a redeploy, before the first health check
HEAL_REDEPLOYED_S = 300


class Queue:
    def __init__(self, lab, options):
        self.lab, self.options = lab, options
        self.root = os.path.join(options.data, lab.name)
        self.attic = os.path.join(self.root, ".attic")
        self.inflight = os.path.join(self.root, "inflight.json")
        self.header, self.entries = load_manifest(options.data, lab.name)
        self.recorded = self.failures = self.redeploys = 0
        self.type_failures, self.left_out = Counter(), set(options.skip_types)
        self.signalled = False
        self.progress = open(os.path.join(self.root, "progress.log"), "a", buffering=1)

    def log(self, message):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{short_name(self.lab.name)}] {message}"
        print(line, flush=True)
        self.progress.write(line + "\n")

    # ---------------------------------------------------------------- the main loop
    def run(self):
        """Record what is missing. Returns the exit code."""
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self._on_signal)
        try:
            with only_instance(self.root, self.log, self.options.clear_crash_guard):
                self._record_all()
        except Refused as e:
            self.log(str(e))
            return e.code
        return 0

    def _record_all(self):
        baseline, window = self.header["baseline"], self.header["window"]
        self.log(f"queue {VERSION} start: {len(self.entries)} planned, {sum(map(self.is_done, self.entries))} done, "
                 f"{len(self.pending())} to record (baseline {baseline}s, window {window}s)")
        self.check_controller_log()
        self.clean_up_after_crash()
        places, started, state = self.places(), time.time(), None
        while not self.should_stop() and state != self._state():  # again, for what failed or had no place
            state = self._state()
            for entry in self.pending():
                if not self.is_wanted(entry):  # its type has just been given up
                    continue
                if not self.wait_for_turn():
                    break
                self.make_healthy()
                before = self.recorded
                self.record(entry, places)
                if self.recorded > before:
                    rate = self.recorded / max(1e-6, (time.time() - started) / 3600)
                    self.log(f"{entry['id']} done ({self.recorded} this run, {rate:.1f}/h)")
                if self.failures >= MAX_FAILURES:
                    raise Refused(FAILURES, f"{self.failures} failures in a row; stopping")
        why = self.should_stop()
        self.log(f"queue end: {self.recorded} recorded this run, {len(self.pending())} left"
                 + (f" (stopped: {why})" if why else ""))

    # ---------------------------------------------------------------- what is left to do
    def is_done(self, entry):
        return os.path.exists(os.path.join(self.root, entry["id"], "label.json"))

    def attempts(self, entry):
        """How often its injection has failed."""
        if not os.path.isdir(self.attic):
            return 0
        return sum(name.startswith(entry["id"] + "-failed-") for name in os.listdir(self.attic))

    def is_wanted(self, entry):
        splits = self.options.splits
        return (not splits or entry["split"] in splits) and not self.left_out & {entry["type"], entry["composite_with"]}

    def pending(self):
        return [e for e in self.entries
                if self.is_wanted(e) and not self.is_done(e) and self.attempts(e) < MAX_ATTEMPTS]

    def _state(self):
        return [(e["id"], self.attempts(e)) for e in self.pending()]

    def to_attic(self, incident, why):
        """Move an incident folder out of the dataset. Returns its new place, or None if there is none."""
        folder = os.path.join(self.root, incident)
        if not os.path.exists(folder):
            return None
        os.makedirs(self.attic, exist_ok=True)
        kept = os.path.join(self.attic, f"{incident}-{why}-{time.strftime('%Y%m%dT%H%M%S')}")
        shutil.move(folder, kept)
        label = os.path.join(kept, "label.json")
        if os.path.exists(label):  # by any other name it is not found as part of the dataset
            os.rename(label, os.path.join(kept, "label.attic.json"))
        return kept

    # ---------------------------------------------------------------- stopping and waiting
    def _on_signal(self, number, frame):
        if not self.signalled:
            self.signalled = True
            self.log(f"signal {number}: finishing the current incident, then stopping")

    def _flag(self, name):
        """The STOP or PAUSE file for all labs or for this one, if there is one."""
        paths = [os.path.join(folder, name) for folder in (self.options.data, self.root)]
        return next((path for path in paths if os.path.exists(path)), None)

    def should_stop(self):
        """Why no further incident should start, or None."""
        limit, stop = self.options.limit, self._flag("STOP")
        if self.signalled:
            return "signal"
        if limit and self.recorded >= limit:
            return f"limit {limit} reached"
        return f"stop file {stop}" if stop else None

    def sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.should_stop():
            time.sleep(min(5, max(0, end - time.time())))

    def wait_for_turn(self):
        """Wait while the machine is busy or recording is paused. False when the queue should stop."""
        told = 0
        while not self.should_stop():
            why = busy(self.options.max_gpu_mb, self.options.max_load) or self._flag("PAUSE")
            if not why:
                return True
            if time.time() - told > 600:
                self.log(f"waiting: {why}")
                told = time.time()
            self.sleep(self.options.guard_poll)
        return False

    # ---------------------------------------------------------------- the lab
    def make_healthy(self):
        """Wait until the lab is healthy, and redeploy it if it does not recover."""
        healthy, problems, _ = wait_healthy(self.lab, timeout=HEAL_S)
        while not healthy:
            self.log("unhealthy: " + "; ".join(problems))
            if not self.redeploy():
                raise Refused(UNHEALTHY, "lab stays unhealthy; stopping so it can be looked at")
            self.sleep(SETTLE_S)
            healthy, problems, seconds = wait_healthy(self.lab, timeout=HEAL_REDEPLOYED_S)
            if healthy:
                self.log(f"healthy after redeploy ({seconds}s)")

    def redeploy(self):
        """False when it cannot be done, or not again."""
        command = self.options.redeploy_cmd
        if not command or self.redeploys >= MAX_REDEPLOYS:
            return False
        self.redeploys += 1
        self.log(f"redeploying the lab ({self.redeploys}/{MAX_REDEPLOYS}): {command}")
        try:
            p = subprocess.run(command, shell=True, timeout=REDEPLOY_S, capture_output=True, text=True)
        except subprocess.TimeoutExpired:
            self.log("redeploy timed out")
            return False
        self.log(f"redeploy exit {p.returncode}: " + " | ".join((p.stdout + p.stderr).strip().splitlines()[-5:]))
        return True

    def check_controller_log(self):
        """Its last lines must come from this lab: two labs on one controller would mix their telemetry."""
        path = self.options.ctrl_log
        if not path or not os.path.exists(path):
            self.log(f"controller log {path} not found; controller.jsonl will be empty")
            return
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 400_000))
            lines = f.read().decode(errors="replace").splitlines()
        seen = set()
        for line in lines:
            try:
                seen.add(json.loads(line).get("dpid"))
            except (ValueError, AttributeError):
                continue  # the first line may be cut
        others = seen - {self.lab.nodes[s]["dpid"] for s in self.lab.switches()} - {None}
        if others:
            raise Refused(SETUP, f"controller log {path} also has switches {sorted(map(hex, others))} from another lab; "
                                 "give each lab its own controller port and log")

    def places(self):
        """The places kept for dev and for test incidents, worked out once per dataset."""
        path = os.path.join(self.root, "locations.json")
        if not os.path.exists(path):
            self.make_healthy()
            write_json(path, divide(self.lab, self.header["usable_types"]))
            self.log(f"wrote {path}")
        with open(path) as f:
            return json.load(f)

    def clean_up_after_crash(self):
        """Take back what an interrupted incident left injected, and set its folder aside."""
        if not os.path.exists(self.inflight):
            return
        try:
            with open(self.inflight) as f:
                left = json.load(f)
        except ValueError:
            left = {}
        self.log(f"unfinished incident {left.get('id')} from an earlier run; reverting best-effort")
        for fault, target in zip(left.get("faults", []), left.get("targets", [])):
            try:
                REGISTRY[fault].revert(self.lab, target, {})
            except Exception as e:  # the saved state was lost with the process
                self.log(f"  revert {fault} without state failed ({e!r})")
                if target.get("interface") and self.lab.kind(target["device"]) in ("router", "switch"):
                    self.lab.sh(target["device"], f"ip link set dev {target['interface']} up")
        if left.get("id"):
            kept = self.to_attic(left["id"], "partial")
            if kept:
                self.log(f"  moved partial folder to {kept}")
        os.remove(self.inflight)

    # ---------------------------------------------------------------- one incident
    def record(self, entry, places):
        """Record one planned incident. It counts as recorded only if its fault was injected."""
        incident, options, attempt = entry["id"], self.options, self.attempts(entry)
        faults = [entry["type"]] + ([entry["composite_with"]] if entry["composite_with"] else [])
        self.to_attic(incident, "partial")
        rng = random.Random(entry["seed"] + attempt)  # a second attempt goes elsewhere
        targets, parts = [], []
        for k, fault in enumerate(faults):
            target, part = pick_target(self.lab, fault, rng, entry["partition"] if k == 0 else None, places)
            if target is None:
                self.log(f"{incident}: no target for {fault} now; will retry later")
                self.failures += 1
                return
            targets.append(target)
            parts.append(part)

        write_json(self.inflight, {"id": incident, "faults": faults, "targets": targets, "t": time.time()})
        meta = {"queue": VERSION, "entry": entry, "attempt": attempt, "location_partition": parts,
                "host": socket.gethostname(), "load_start": os.getloadavg(),
                "gpu_mb_start": gpu_used_mb() if options.max_gpu_mb else None}
        asked = time.time()
        with lab_slot(options.lock_dir, alone=bool(STORMS & set(faults))) as slot:
            meta.update(lock=slot, lock_wait_s=round(time.time() - asked, 1))
            try:
                label = run_incident(
                    self.lab, faults, targets, os.path.join(self.root, incident), rng, split=entry["split"],
                    transient=entry["transient"], baseline=self.header["baseline"], window=self.header["window"],
                    jitter=options.jitter, interval=options.interval, ctrl_log=options.ctrl_log, log=self.log)
            except RuntimeError as e:  # unhealthy just before the injection, or the revert failed
                self.log(f"{incident}: {e}")
                os.remove(self.inflight)
                return
        meta["load_end"] = os.getloadavg()
        write_json(os.path.join(self.root, incident, "run_meta.json"), meta)
        os.remove(self.inflight)
        with open(os.path.join(self.root, "index.jsonl"), "a") as f:
            f.write(json.dumps({"id": incident, "split": entry["split"], "types": faults,
                                "healthy": label["healthy_after_revert"], "inject_errors": label["inject_errors"]}) + "\n")
        self._count(entry, label["inject_errors"])

    def _count(self, entry, errors):
        fault = entry["type"]
        if not errors:
            self.recorded += 1
            self.failures = self.type_failures[fault] = 0
            return
        kept = self.to_attic(entry["id"], "failed")
        self.log(f"{entry['id']}: injection failed ({'; '.join(errors)}); kept in {kept}, will retry")
        self.failures += 1
        self.type_failures[fault] += 1
        if self.type_failures[fault] >= MAX_TYPE_FAILURES:
            self.left_out.add(fault)
            self.log(f"{fault} failed to inject {MAX_TYPE_FAILURES} times in a row; skipping it for this run "
                     "(see .attic/ for the error)")
