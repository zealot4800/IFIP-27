"""One incident: record the healthy lab, inject a fault, record what it does, label it, revert it.

run_incident() writes one folder:
  samples.jsonl      what every device reported, every few seconds (record.py)
  controller.jsonl   the OpenFlow controller's stream over the same time
  label.json         the ground truth: fault types, layers, places, parameters, timestamps
                     and the exact commands that injected and reverted each fault
"""
import functools
import json
import os
import random
import time

from .faults import REGISTRY
from .record import Recorder, check_health, wait_healthy

TRANSIENT_S = (20, 40)  # a transient fault clears by itself after this long


class Unhealthy(RuntimeError):
    """The lab was not healthy to begin with, so nothing was injected."""


class Injection:
    """One fault at one place, with the commands it ran."""

    def __init__(self, lab, fault, target):
        self.lab, self.fault, self.target = lab, REGISTRY[fault], target
        self.state = self.error = None
        self.inject_commands, self.revert_commands = [], []

    def inject(self):
        start = len(self.lab.cmdlog)
        try:
            self.state = self.fault.inject(self.lab, self.target)
        except Exception as e:  # the label says so, and the incident does not count
            self.error = f"{self.fault.name}: {e}"
        self.inject_commands = self.lab.cmdlog[start:]

    def revert(self):
        if self.state is not None:
            start = len(self.lab.cmdlog)
            self.fault.revert(self.lab, self.target, self.state)
            self.revert_commands = self.lab.cmdlog[start:]

    def label(self):
        t = self.target
        return {**self.fault.meta(), "device": t["device"], "interface": t.get("interface"), "peer": t.get("peer"),
                "link": t.get("link"), "params": t.get("params", {}),
                "inject_commands": self.inject_commands, "revert_commands": self.revert_commands}


def run_incident(lab, faults, targets, folder, rng, split="dev", transient=False, baseline=60, window=120,
                 jitter=10, interval=5, ctrl_log=None, log=print):
    """Record one incident into a new folder, named after it, and return its label. The baseline
    takes up to `jitter` seconds more, so that faults do not all start at the same moment."""
    incident = os.path.basename(folder)
    ok, problems = check_health(lab)
    if not ok:
        raise Unhealthy("lab unhealthy before incident: " + "; ".join(problems))
    os.makedirs(folder)
    lab.cmdlog = []
    injections = [Injection(lab, fault, target) for fault, target in zip(faults, targets)]
    log_start = os.path.getsize(ctrl_log) if ctrl_log and os.path.exists(ctrl_log) else 0
    recorder = Recorder(lab, os.path.join(folder, "samples.jsonl"), interval)

    t_start = time.time()
    recorder.start()
    log(f"[{incident}] baseline {baseline}s, then {' + '.join(faults)}{' (transient)' if transient else ''} on "
        + ", ".join(f"{t['device']}:{t.get('interface')}" for t in targets))
    time.sleep(baseline + rng.uniform(0, jitter))

    t_inject, t_clear = time.time(), None
    for i in injections:
        i.inject()
    if transient:
        lasts = rng.uniform(*TRANSIENT_S)
        time.sleep(lasts)
        for i in injections:
            i.revert()
        t_clear = time.time()
        time.sleep(max(0, window - lasts))
    else:
        time.sleep(window)
    t_end = time.time()
    recorder.stop()
    if not transient:
        for i in injections:
            i.revert()
    t_reverted = time.time()

    healthy, problems, heal_s = wait_healthy(lab)
    errors = [i.error for i in injections if i.error]
    label = {
        "incident_id": incident, "topology": lab.name, "split": split,
        "composite": len(faults) > 1, "transient": transient,
        "faults": [i.label() for i in injections],
        "time": {"record_start": t_start, "inject": t_inject, "cleared": t_clear, "window_end": t_end,
                 "reverted": t_reverted, "baseline_s": round(t_inject - t_start, 1)},
        "inject_errors": errors, "healthy_after_revert": healthy, "heal_seconds": heal_s, "health_problems": problems}
    with open(os.path.join(folder, "label.json"), "w") as f:
        json.dump(label, f, indent=1, default=str)
    n = _cut_controller_log(ctrl_log, log_start, os.path.join(folder, "controller.jsonl"), t_start, t_end)
    log(f"[{incident}] done: {n} controller records, healthy after revert: {healthy} ({heal_s}s)"
        + (f"; inject errors: {'; '.join(errors)}" if errors else ""))
    return label


def _cut_controller_log(source, start, target, t_from, t_to):
    """Copy the controller's records of this time span. start: size of the log when the recording began."""
    if not source or not os.path.exists(source):
        return 0
    n = 0
    with open(source) as log, open(target, "w") as out:
        if start <= os.path.getsize(source):  # else the log was started anew
            log.seek(start)
        for line in log:
            try:
                t = json.loads(line)["t"]
            except (ValueError, KeyError):
                continue
            if t_from <= t <= t_to:
                out.write(line)
                n += 1
    return n


def record_some(lab, types, count, out, seed=None, **options):
    """Record a few incidents with faults drawn from `types`, outside the plan of the dataset."""
    rng, log = random.Random(seed), functools.partial(print, flush=True)
    labels = []
    for k in range(count):
        fault = rng.choice(types)
        target = REGISTRY[fault].pick(lab, rng)
        if target is None:
            raise SystemExit(f"{lab.name} has no place for {fault}")
        folder = os.path.join(out, f"{time.strftime('%Y%m%dT%H%M%S')}-{lab.name.split('-')[0]}-{fault}")
        labels.append(run_incident(lab, [fault], [target], folder, rng, log=log, **options))
        if not labels[-1]["healthy_after_revert"]:
            log("the lab did not recover, so it needs a redeploy: " + "; ".join(labels[-1]["health_problems"]))
            break
    return labels
