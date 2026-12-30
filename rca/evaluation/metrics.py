"""The scores of an evaluation.

detection   precision, recall and F1 (a fault incident is a positive), the false-alarm rate on
            normal incidents, and the seconds from injection to detection
diagnosis   accuracy and macro-F1 of the fault type, accuracy of the root layer, and the type
            accuracy on cross-layer faults alone (root at L2, symptoms at L3)
location    accuracy of the device and of the interface, for the first place named (top1) and
            the first three (top3). "exact" needs the end where the fault was injected; "link"
            also accepts the other end of the link, or the other device of a two-device fault
grounding   share of causal-chain steps that their cited evidence supports, and share of answers
            that invent an ID, a device or a value; at first and after the checker's correction
retrieval   share of faults for which the retrieved knowledge, or a past case, has the true cause
cost        model calls, tokens and seconds per incident that reached the model

Where two faults were injected (stress_composite), naming either one is right.
Everything is a share from 0 to 1 unless it says otherwise, and None when it does not apply.
"""
import statistics
from collections import Counter, defaultdict

from ..incident import CATALOGUE

CROSS_LAYER = {fault for fault, layers in CATALOGUE.items() if layers == ("L2", "L3")}


def share(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def score(results, causes_of):
    """results: [(incident, prediction, record)]. causes_of: {knowledge entry ID: its causes}."""
    faults = [r for r in results if r[0].truth["type"] != "normal"]
    return {"n": len(results), "n_faults": len(faults), "n_normal": len(results) - len(faults),
            "detection": _detection(results, faults), "diagnosis": _diagnosis(results, faults),
            "location": {"exact": _location(faults, either_end=False), "link": _location(faults, either_end=True)},
            "grounding": _grounding(results), "retrieval": _retrieval(faults, causes_of), "cost": _cost(results)}


# ---------------------------------------------------------------- detection and diagnosis
def _f1(precision, recall):
    return 2 * precision * recall / (precision + recall) if precision and recall else 0.0


def _detection(results, faults):
    hits = [(inc, p) for inc, p, _ in faults if p["detected"]]
    alarms = sum(p["detected"] for _, p, _ in results)
    precision, recall = share([1] * len(hits) + [0] * (alarms - len(hits))), share([p["detected"] for _, p, _ in faults])
    delays = [p["t_detect"] - inc.truth["t_inject"] for inc, p in hits]
    return {"precision": precision, "recall": recall, "f1": _f1(precision, recall) if faults else None,
            "false_alarm_rate": share([p["detected"] for inc, p, _ in results if inc.truth["type"] == "normal"]),
            "median_delay_s": statistics.median(delays) if delays else None,
            "before_injection": sum(d < 0 for d in delays)}


def _labels(results):
    """(true type, predicted type) pairs; either type of a composite incident counts as the true one."""
    pairs = []
    for inc, p, _ in results:
        types = inc.truth["types"]
        pairs.append((p["type"] if p["type"] in types else types[0], p["type"]))
    return pairs


def _macro_f1(pairs):
    """Mean F1 over the classes that occur in the ground truth."""
    true, predicted = Counter(t for t, _ in pairs), Counter(p for _, p in pairs)
    right = Counter(t for t, p in pairs if t == p)
    return share([_f1(right[c] / predicted[c] if predicted[c] else 0.0, right[c] / true[c]) for c in sorted(true)])


def _diagnosis(results, faults):
    pairs, by_type = _labels(results), defaultdict(list)
    for (inc, _, _), (true, predicted) in zip(results, pairs):
        by_type[inc.truth["type"]].append(true == predicted)
    return {"type_accuracy": share([t == p for t, p in pairs]), "macro_f1": _macro_f1(pairs),
            "layer_accuracy": share([p["layer"] == inc.truth["root_layer"] for inc, p, _ in faults]),
            "cross_layer_accuracy": share([ok for fault in CROSS_LAYER for ok in by_type.get(fault, [])]),
            "per_type": {t: {"accuracy": share(ok), "n": len(ok)} for t, ok in sorted(by_type.items())},
            "confusions": dict(Counter(f"{t} -> {p}" for t, p in pairs if t != p).most_common())}


# ---------------------------------------------------------------- location
def _true_places(inc, either_end):
    devices, ifaces = set(), set()
    for f in inc.truth["faults"]:
        device, iface = f["device"], f.get("interface")
        devices.add(device)
        if iface:
            ifaces.add(f"{device}:{iface}")
        if either_end:
            devices.add(f.get("peer") or device)
            peer, peer_iface = inc.inv.peer_of(device, iface)
            if peer:
                devices.add(peer)
                ifaces.add(f"{peer}:{peer_iface}")
    return devices, ifaces


def _location(faults, either_end):
    """Interface accuracy leaves out faults that belong to no interface, such as a static route."""
    hits = defaultdict(list)
    for inc, p, _ in faults:
        devices, ifaces = _true_places(inc, either_end)
        for k in (1, 3):
            hits[f"device_top{k}"].append(any(d in devices for d in p["devices"][:k]))
            if ifaces:
                hits[f"interface_top{k}"].append(any(i in ifaces for i in p["ifaces"][:k]))
    return {what: share(hits[what]) for what in ("device_top1", "device_top3", "interface_top1", "interface_top3")}


# ---------------------------------------------------------------- answers
def _grounding(results):
    out = {}
    for when, key in (("first", "grounding_first"), ("final", "grounding")):
        verdicts = [rec[key] for _, _, rec in results if rec.get(key)]
        steps = sum(v["n_steps"] for v in verdicts)
        out[when] = {"grounded_steps": sum(v["grounded_steps"] for v in verdicts) / steps if steps else None,
                     "hallucinated": share([v["hallucinated"] for v in verdicts]),
                     "passed": share([v["ok"] for v in verdicts])}
    return out


def _retrieval(faults, causes_of):
    knowledge, cases = [], []
    for inc, _, rec in faults:
        if "retrieval" in rec:
            found = [i for i, _ in rec["retrieval"]["hits"] if set(causes_of.get(i, ())) & set(inc.truth["types"])]
            knowledge.append(any(not i.startswith("case.") for i in found))
            cases.append(any(i.startswith("case.") for i in found))
    return {"cause_in_knowledge": share(knowledge), "cause_in_past_cases": share(cases)}


def _cost(results):
    asked = [rec for _, _, rec in results if rec["calls"]]
    if not asked:
        return {"incidents_asked": 0}

    def per_incident(key):
        return [sum(c.get(key) or 0 for c in rec["calls"]) for rec in asked]
    tokens_in = per_incident("prompt_tokens")
    return {"incidents_asked": len(asked), "calls": share([len(rec["calls"]) for rec in asked]),
            "tokens_in": share(tokens_in), "tokens_in_max": max(tokens_in),
            "tokens_out": share(per_incident("completion_tokens")),
            "model_s": share(per_incident("latency_s")), "retrieval_ms": share([rec["retrieval"]["ms"] for rec in asked]),
            "no_valid_answer": sum(rec["diagnosis"] is None for rec in asked),
            "answers_cut_short": sum(any(c.get("truncated") for c in rec["calls"]) for rec in asked),
            "prompts_too_long": sum(any(c.get("overflow") for c in rec["calls"]) for rec in asked)}
