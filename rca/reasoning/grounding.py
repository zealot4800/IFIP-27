"""The grounding checker: does the evidence a diagnosis cites support what it says? Plain rules,
no model involved.

Each step of the causal chain is flagged when it
  no_citation          cites nothing
  citation_without_id  cites text instead of evidence IDs
  unknown_id           cites an ID that is not in the incident's evidence (invented)
  device_mismatch      names a device that is not in its cited records, not one link away from
                       them, and not on the path of a failing probe that they describe
  value_mismatch       states a number, IP address or protocol state that none of its cited
                       records holds (numbers within 10%, or within 2% from 1000 up)
A step is grounded when it cites at least one real ID and has no device or value mismatch.

A diagnosis that names a fault also needs a causal chain and a first location that exists in
the topology and is at most two links away from a device in the cited evidence, or on the path
of a failing probe that the chain cites.

The diagnosis passes when nothing is wrong. Otherwise the errors go back to the model as they are.
"""
import json
import re
from collections import defaultdict, deque

# Part of the key of every stored answer: change it whenever a verdict or a message can change.
CHECKER_VERSION = "2026-12-29"

INVENTED = {"unknown_id", "device_mismatch", "value_mismatch"}  # flags that count as a hallucination
PATH_MIN_LOST = 2  # a target lost once is noise, not a failing path

# An evidence ID in whatever form the model wrote it: "E07", "e7", "[E07]", "E-07", "E07 (mtu)"
CITED_ID = re.compile(r"(?<![A-Za-z0-9])[Ee]\s?-?\s?0*(\d{1,4})(?![0-9])")
BARE_NUMBER = re.compile(r"^\s*#?0*(\d{1,4})\s*$")
IP = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?\b")
PERCENT = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*%")
NUMBER = re.compile(r"(?<![\w.:/-])(\d{2,6})(?![\w:/-]|\.\d)")
NUMBERED_NAME = re.compile(r"\b(?:eth|E|L|lo|vlan|h|r)\d+\b", re.I)
# Protocol states that are not ordinary words, so "database exchange" is never read as one
STATE = re.compile(r"\b(?:ExStart|Init|2-Way|Loading|OpenSent|OpenConfirm|Established)\b")


def check(diagnosis, compiled, inv):
    """{"ok", "errors", "n_steps", "grounded_steps", "hallucinated", "steps": one dict per step}"""
    case = _Case(compiled, inv)
    steps = [_check_step(k, step, case) for k, step in enumerate(diagnosis["chain"], 1)]
    errors = [e for s in steps for e in s["errors"]]
    if diagnosis["fault"] != "normal":
        if not steps:
            errors.append("a fault is named but the causal chain is empty")
        errors += _check_location(diagnosis["locations"], steps, case)
    return {"ok": not errors, "errors": errors, "steps": steps, "n_steps": len(steps),
            "grounded_steps": sum(s["grounded"] for s in steps),
            "hallucinated": any(INVENTED & set(s["flags"]) for s in steps)}


class _Case:
    """What a diagnosis is checked against: the evidence, the topology and the probes' paths."""

    def __init__(self, compiled, inv):
        self.inv, self.paths = inv, compiled["graph"]["paths"]
        self.records = {e["id"]: e for e in compiled["evidence"]}
        self.id_of = {int(i.removeprefix("E")): i for i in self.records}  # 7 -> "E07"
        self.ports = {p for d in inv.nodes.values() for p in (*d.get("ifaces", ()), *d.get("ports", ()))}
        self.neighbours = defaultdict(set)
        for l in inv.links.values():
            a, b = l["a"][0], l["b"][0]
            self.neighbours[a].add(b)
            self.neighbours[b].add(a)

    def is_near(self, device, others, hops):
        """True when device is at most this many links away from one of the others."""
        distance, queue = {device: 0}, deque([device])
        while queue:
            d = queue.popleft()
            if d in others:
                return True
            if distance[d] < hops:
                for n in self.neighbours[d] - distance.keys():
                    distance[n] = distance[d] + 1
                    queue.append(n)
        return False

    def devices_named(self, records):
        """Every device the records name."""
        named = set()
        for r in records:
            named |= {r["device"], r.get("peer")}
            for key in ("new_mac_owner", "ip_owner", "mac_owner", "victim", "hop_devices", "nexthop_device", "lost_owner"):
                v = (r.get("detail") or {}).get(key)
                named |= set(v) if isinstance(v, list) else {v}
        return named - {None}

    def devices_on_failing_paths(self, records):
        """Devices that the failing probes in the records cross in the reference state."""
        probes = set()
        for r in records:
            detail = r.get("detail") or {}
            if r["signal"] == "probe_loss":
                probes |= {f"{r['device']}>{t}" for t, n in detail["lost"].items() if n >= PATH_MIN_LOST}
            elif r["signal"] == "path_stops_at":
                probes |= {f"{h}>{t}" for h in detail["src_hosts"] for t in detail["dsts"]}
            elif r["signal"] == "path_loop":
                probes.add(f"{r['device']}>{r['value']}")
        return {d for p in probes for component in self.paths.get(p, ()) for d in self._devices_of(component)}

    def _devices_of(self, component):
        kind, _, name = component.partition(":")
        if kind in ("dev", "if", "route"):
            return {name.split(":")[0]}
        if kind in ("ospf", "bgp"):
            return set(name.split("-", 1))
        if kind == "link":
            return {self.inv.links[name]["a"][0], self.inv.links[name]["b"][0]}
        return set()


# ---------------------------------------------------------------- one step
def _check_step(k, step, case):
    citations = [c for c in (read_citation(text, case) for text in step["evidence"] if text.strip())]
    valid = list(dict.fromkeys(i for c in citations for i in c["ids"]))
    invented = list(dict.fromkeys(i for c in citations for i in c["invented"]))
    records = [case.records[i] for i in valid]
    named, on_path = case.devices_named(records), case.devices_on_failing_paths(records)
    far, values = [], []
    if records:
        far = sorted(d for d in _devices_in(step["step"], case.inv)
                     if not case.is_near(d, named, 1) and d not in on_path)
        values = _check_values(step["step"], records, case)
    missing = [v["value"] for v in values if not v["ok"]]

    problems, cited = {}, ", ".join(valid)
    if not citations:
        problems["no_citation"] = "cites no evidence ID"
    elif not valid and not invented:
        problems["citation_without_id"] = "cites text instead of evidence IDs such as E07"
    if invented:
        problems["unknown_id"] = f"cites {', '.join(invented)}, which are not in the evidence list"
    if far:
        problems["device_mismatch"] = (f"names {', '.join(far)}, which none of its cited records ({cited}) "
                                       "concern or touch")
    if missing:
        problems["value_mismatch"] = (f"states {', '.join(missing[:4])}, which its cited records ({cited}) "
                                      "do not show")
    return {"text": step["step"], "grounded": bool(valid) and not far and not missing, "flags": list(problems),
            "errors": [f"step {k} {message}" for message in problems.values()], "valid_ids": valid,
            "devices": named | on_path, "named": named, "citations": citations, "values": values}


def read_citation(text, case):
    """What the model cited, as real evidence IDs. Any way of writing an existing ID is accepted;
    an ID that does not exist never is."""
    text = text.strip()
    if text in case.records:
        return {"text": text, "ids": [text], "invented": [], "read_as": "exact ID"}
    numbers, read_as = [int(n) for n in CITED_ID.findall(text)], "ID written another way"
    if not numbers and BARE_NUMBER.match(text):
        numbers, read_as = [int(BARE_NUMBER.match(text)[1])], "bare number read as an ID"
    if not numbers:
        return {"text": text, "ids": [], "invented": [], "read_as": "no evidence ID in it"}
    return {"text": text, "ids": [case.id_of[n] for n in numbers if n in case.id_of],
            "invented": [f"E{n:02d}" if text[:1] in "Ee" else text for n in numbers if n not in case.id_of],
            "read_as": read_as}


def _devices_in(text, inv):
    return {d for d in inv.nodes if _name_pattern(d).search(text)}


def _name_pattern(name):
    return re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")


def _check_values(text, records, case):
    """[{"value", "ok", "why"}] for every address, percentage, number and protocol state in a step."""
    blob = json.dumps(records, default=str)
    addresses, states, numbers = set(IP.findall(blob)), set(STATE.findall(blob)), _numbers_in(records)
    plain = text
    for name in sorted(case.ports | set(case.inv.nodes), key=len, reverse=True):
        if name in plain:  # digits in device and port names are not values
            plain = _name_pattern(name).sub(" ", plain)
    plain = NUMBERED_NAME.sub(" ", plain)
    values = [{"value": ip, "ok": ip in addresses, "why": "IP address"} for ip in sorted(set(IP.findall(plain)))]
    plain = IP.sub(" ", plain)
    values += [{"value": f"{p}%", **_supported(float(p), numbers, percent=True)} for p in PERCENT.findall(plain)]
    plain = PERCENT.sub(" ", plain)
    values += [{"value": n, **_supported(float(n), numbers)} for n in sorted(set(NUMBER.findall(plain)))]
    values += [{"value": s, "ok": s in states, "why": "protocol state"} for s in sorted(set(STATE.findall(text)))]
    return values


def _supported(value, numbers, percent=False):
    """Does a cited record hold the value, give or take rounding ("about 40 s" for 42.0)? A
    percentage may also be stored as a fraction."""
    if percent:
        close = [r for r in numbers if abs(r - value) <= 0.5
                 or 0 <= r <= 1 and abs(100 * r - value) <= max(1.0, 0.1 * value)]
    else:
        tolerance = 0.02 * value if value >= 1000 else max(1.0, 0.1 * value)
        close = [r for r in numbers if abs(r - value) <= tolerance]
    if not close:
        return {"ok": False, "why": "in none of the cited records"}
    return {"ok": True, "why": f"matches {min(close, key=lambda r: (abs(r - value), r)):g}"}


def _numbers_in(value):
    """Every number in a record, those inside strings included."""
    if isinstance(value, bool):
        return set()
    if isinstance(value, (int, float)):
        return {float(value)}
    if isinstance(value, str):
        return {float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", value)}
    if isinstance(value, dict):
        value = [*value, *value.values()]
    return set().union(*map(_numbers_in, value)) if isinstance(value, (list, tuple)) else set()


# ---------------------------------------------------------------- the location
def _check_location(locations, steps, case):
    """Errors about the first, most likely location."""
    if not locations:
        return ["a fault is named but no location is given"]
    device, iface = locations[0]["device"], locations[0]["iface"]
    if device not in case.inv.nodes:
        return [f"location device {device!r} is not in the topology"]
    if iface not in ("", "lo") and case.inv.iface_info(device, iface) is None:
        return [f"location interface {device}:{iface} does not exist"]
    named = set().union(*(s["named"] for s in steps))
    if named and not case.is_near(device, named, 2) and not any(device in s["devices"] for s in steps):
        return [f"location {device} is more than two links away from every device in "
                "the cited evidence and on no path of the failing probes it cites"]
    return []
