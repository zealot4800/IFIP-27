"""The inject -> record -> revert loop from the research plan.

For each incident:
  1. check health (OSPF Full, BGP Established, 0% probe loss); stop if unhealthy
  2. record a baseline window (default 60 s)
  3. inject one fault (random type, location, severity, start jitter);
     transient faults clear by themselves after 20-40 s
  4. record the fault window (default 120 s)
  5. save the label: type, layers, device, interface, parameters, exact
     injection and revert commands, timestamps
  6. revert, then confirm health before the next incident
Output: <out>/<incident_id>/{label.json, samples.jsonl, controller.jsonl}
"""
import json
import os
import random
import time
import uuid

from .faults import FAULT_TYPES, REGISTRY
from .record import Recorder, check_health, wait_healthy


class NoTarget(RuntimeError):
    """The fault type has no valid target in this topology."""


def _slice_controller(src, dst, t0, t1):
    if not src or not os.path.exists(src):
        return 0
    n = 0
    with open(src) as fi, open(dst, "w") as fo:
        for line in fi:
            try:
                t = json.loads(line)["t"]
            except (ValueError, KeyError):
                continue
            if t0 <= t <= t1:
                fo.write(line)
                n += 1
    return n


def run_incident(lab, ftype, rng, out_root, baseline=60, window=120, transient=False,
                 jitter=10, interval=5, ctrl_log=None, split="dev", composite_with=None,
                 log=print, iid=None, targets=None):
    """iid and targets are optional: the run queue (faultlab/queue.py) passes a
    fixed incident id and targets it picked itself; otherwise both are drawn here."""
    iid = iid or (time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6])
    d = os.path.join(out_root, iid)
    os.makedirs(d)
    ok, problems = check_health(lab)
    if not ok:
        os.rmdir(d)
        raise RuntimeError("lab unhealthy before incident: " + "; ".join(problems))

    faults = [ftype] + ([composite_with] if composite_with else [])
    if targets is not None:
        if len(targets) != len(faults):
            os.rmdir(d)
            raise ValueError("targets must match the fault list")
        targets = list(targets)
    targets = targets or []
    for ft in (faults if not targets else []):
        tgt = REGISTRY[ft].pick(lab, rng)
        if tgt is None:
            os.rmdir(d)
            raise NoTarget(f"no valid target for {ft} in {lab.inv['name']}")
        targets.append(tgt)

    lab.cmdlog = []
    rec = Recorder(lab, os.path.join(d, "samples.jsonl"), interval)
    t_start = time.time()
    rec.start()
    log(f"[{iid}] baseline {baseline}s, then {' + '.join(faults)}"
        f"{' (transient)' if transient else ''} on "
        + ", ".join(f"{t['device']}:{t.get('interface')}" for t in targets))
    time.sleep(baseline + rng.uniform(0, jitter))

    states, inject_cmds, errors = [], [], []
    t_inject = time.time()
    for ft, tgt in zip(faults, targets):
        n0 = len(lab.cmdlog)
        try:
            states.append(REGISTRY[ft].inject(lab, tgt))
        except Exception as e:
            states.append(None)
            errors.append(f"{ft}: {e}")
        inject_cmds.append(lab.cmdlog[n0:])

    t_clear = None
    clear_after = rng.uniform(20, 40) if transient else None
    revert_cmds = [[] for _ in faults]

    def do_revert():
        for k, (ft, tgt, st) in enumerate(zip(faults, targets, states)):
            if st is None:
                continue
            n0 = len(lab.cmdlog)
            REGISTRY[ft].revert(lab, tgt, st)
            revert_cmds[k] = lab.cmdlog[n0:]

    if transient:
        time.sleep(clear_after)
        do_revert()
        t_clear = time.time()
        time.sleep(max(0, window - clear_after))
    else:
        time.sleep(window)
    t_window_end = time.time()
    rec.stop()
    if not transient:
        do_revert()
    t_revert = time.time()

    healthy, problems, heal_s = wait_healthy(lab)
    label = {
        "incident_id": iid, "topology": lab.inv["name"], "split": split,
        "composite": bool(composite_with), "transient": transient,
        "faults": [{**REGISTRY[ft].meta(), "device": tgt["device"],
                    "interface": tgt.get("interface"), "peer": tgt.get("peer"),
                    "link": tgt.get("link"), "params": tgt.get("params", {}),
                    "inject_commands": ic, "revert_commands": rc}
                   for ft, tgt, ic, rc in zip(faults, targets, inject_cmds, revert_cmds)],
        "time": {"record_start": t_start, "inject": t_inject, "cleared": t_clear,
                 "window_end": t_window_end, "reverted": t_revert,
                 "baseline_s": round(t_inject - t_start, 1)},
        "inject_errors": errors,
        "healthy_after_revert": healthy, "heal_seconds": heal_s,
        "health_problems": problems,
    }
    with open(os.path.join(d, "label.json"), "w") as f:
        json.dump(label, f, indent=1, default=str)
    n = _slice_controller(ctrl_log, os.path.join(d, "controller.jsonl"), t_start, t_window_end)
    log(f"[{iid}] done: {n} controller records, healthy after revert: {healthy} "
        f"({heal_s}s){'; inject errors: ' + '; '.join(errors) if errors else ''}")
    return label


def usable_types(lab, types, log=print):
    """Drop fault types that have no valid target in this topology (for example
    bgp_session_failure on T1, which has no BGP session). pick() only reads."""
    keep, dropped = [], []
    for ft in types:
        try:
            ok = REGISTRY[ft].pick(lab, random.Random(0)) is not None
        except Exception:
            ok = False
        (keep if ok else dropped).append(ft)
    if dropped:
        log(f"skipping fault types with no target in {lab.inv['name']}: {', '.join(dropped)}")
    return keep


def run_many(lab, count, out_root, seed=None, types=None, normal_frac=0.1,
             transient_frac=0.0, composite_frac=0.0, split="dev", log=print, **kw):
    rng = random.Random(seed)
    types = usable_types(lab, list(types or FAULT_TYPES), log)
    if not types and normal_frac <= 0:
        raise RuntimeError(f"no usable fault types in {lab.inv['name']}")
    os.makedirs(out_root, exist_ok=True)
    labels = []
    k = 0
    redraws = 0
    while k < count:
        if not types or rng.random() < normal_frac:
            ft, transient, other = "normal", False, None
        else:
            ft = rng.choice(types)
            transient = REGISTRY[ft].transient_ok and rng.random() < transient_frac
            other = None
            if rng.random() < composite_frac and len(types) > 1:
                other = rng.choice([t for t in types if t != ft])
        try:
            lab_label = run_incident(lab, ft, rng, out_root, transient=transient,
                                     composite_with=other, split=split, log=log, **kw)
        except NoTarget as e:
            # A target can vanish mid-run (e.g. RSTP moved); draw again.
            redraws += 1
            log(f"{e}; drawing another fault")
            if redraws > 20:
                raise
            continue
        k += 1
        labels.append(lab_label)
        # Index line per incident, so a run that stops early still has one.
        with open(os.path.join(out_root, "index.jsonl"), "a") as f:
            f.write(json.dumps({"id": lab_label["incident_id"],
                                "types": [x["type"] for x in lab_label["faults"]],
                                "split": lab_label["split"],
                                "healthy": lab_label["healthy_after_revert"]}) + "\n")
        if not lab_label["healthy_after_revert"]:
            log("Lab did not recover; stopping so it can be redeployed: "
                + "; ".join(lab_label["health_problems"]))
            break
    return labels
