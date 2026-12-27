"""Deterministic grounding checker for the reasoner's diagnosis.

Per causal-chain step:
  no_citation      the step cites no evidence ID
  unknown_id       it cites an ID that is not in the incident's evidence
                   (a hallucinated citation)
  device_mismatch  the step names a device that is neither in its cited records
                   (device or peer), nor one link away from them, nor on the
                   reference-state path of a failing probe that a cited probe
                   record describes
  value_mismatch   the step states a number, IP address or protocol state that
                   appears in none of its cited records

Per diagnosis:
  location_unknown      the named device or interface is not in the topology
  location_unsupported  the named root location is more than two links away
                        from every device in the cited evidence and on no path
                        of the failing probes the chain cites (end-host probe
                        loss can implicate any device its paths cross; invented
                        IDs and devices off every path are still rejected)
  no_chain              a fault is named but the chain is empty
  layer_mismatch        the stated layer is not the fault type's root layer
                        (warning; the evaluation uses the catalogue layer)

A step is grounded when it cites at least one valid ID and has no device or
value mismatch. The diagnosis passes when every step is grounded and the
location is known and supported. Failures go back to the reasoner with these
messages.
"""
import json
import re
from collections import defaultdict, deque

from ..incident import CATALOGUE

# Part of the LLM cache key: answers checked by an older checker are re-run.
CHECKER_VERSION = "2026-12-25c"

# protocol states checked against the cited records; only names that are not
# ordinary words (so "database exchange" or "active links" are not flagged)
STATES = {"ExStart", "Init", "2-Way", "Loading", "OpenSent", "OpenConfirm", "Established"}
IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?\b")
NUM_RE = re.compile(r"(?<![\w.:/-])(\d{2,})(?![\w.:/-]|\.\d)")
ID_RE = re.compile(r"^E\d+$")
# an evidence ID inside whatever the model wrote: "E07", "e7", "[E07]", "E-07",
# "E 07", "E07 (mtu)", "E07,E09", "evidence E7"; never a digit run glued to letters
ID_TOKEN = re.compile(r"(?<![A-Za-z0-9])[Ee]\s?-?\s?0*(\d{1,4})(?![0-9])")
BARE_NUM = re.compile(r"^\s*#?0*(\d{1,4})\s*$")


def resolve_ids(cited, ev_ids):
    """Map what the model cited to real evidence IDs.

    Returns (valid_ids, rejected, trace). A citation is accepted when it names
    an ID that exists in this incident's evidence, in any of these forms:
    exact ("E07"), other case or zero padding ("e7", "E007"), wrapped or
    annotated ("[E07]", "E07: mtu change"), several in one string ("E07, E09"),
    or a bare number ("7") when the list uses E-numbers. Nothing that does not
    exist is ever accepted: "E99" in an incident with 20 records is rejected.
    """
    by_num = {}
    for i in ev_ids:
        m = re.match(r"^E(\d+)$", i)
        if m:
            by_num[int(m.group(1))] = i
    valid, rejected, trace = [], [], []
    for raw in cited:
        txt = str(raw)
        if txt.strip() in ev_ids:
            valid.append(txt.strip())
            trace.append({"cited": txt, "ids": [txt.strip()], "accepted": True, "why": "exact match"})
            continue
        nums = [int(n) for n in ID_TOKEN.findall(txt)]
        how = "normalised (case, padding, brackets or extra text)"
        if not nums:
            b = BARE_NUM.match(txt)
            if b:
                nums, how = [int(b.group(1))], "bare number read as an E-number"
        if not nums:
            # not an ID at all (e.g. a description): not counted as an invented ID
            trace.append({"cited": txt, "ids": [], "accepted": False, "why": "no evidence ID in it"})
            continue
        if len(nums) > 1:
            how = "several IDs in one string"
        for n in nums:
            if n in by_num:
                valid.append(by_num[n])
                trace.append({"cited": txt, "ids": [by_num[n]], "accepted": True, "why": how})
            else:
                rejected.append(f"E{n:02d}" if txt.strip().upper().startswith("E") else txt)
                trace.append({"cited": txt, "ids": [], "accepted": False,
                              "why": f"E{n} is not in this incident's {len(by_num)} records"})
    return list(dict.fromkeys(valid)), list(dict.fromkeys(rejected)), trace


def _numbers(obj, out=None):
    """Every number in a record, including numeric strings, as floats."""
    out = out if out is not None else set()
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        for m in re.findall(r"-?\d+(?:\.\d+)?", obj):
            try:
                out.add(float(m))
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _numbers(k, out)
            _numbers(v, out)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            _numbers(v, out)
    return out


def value_supported(text_val, is_percent, rec_numbers, blob):
    """(ok, why). A stated number is supported when a cited record holds it:
    as written, as a fraction for a percentage (30% ~ 0.3), or within 10% for
    approximate figures ("about 40 s" ~ 42.0). Counters of 1000 or more must
    match within 2%."""
    if not is_percent and text_val in blob:
        return True, "appears in a cited record"
    try:
        v = float(text_val)
    except ValueError:
        return False, "not a number"
    if is_percent:
        for r in sorted(rec_numbers, key=lambda r: abs(r * 100 - v)):
            if 0 <= r <= 1 and abs(r * 100 - v) <= max(1.0, 0.1 * v):
                return True, f"{text_val}% matches the fraction {r:g} in a cited record"
            break
        for r in rec_numbers:
            if abs(r - v) <= 0.5:
                return True, f"{text_val}% matches {r:g} in a cited record"
        return False, f"{text_val}% matches no number in the cited records"
    tol = 0.02 if v >= 1000 else 0.10
    for r in rec_numbers:
        if abs(r - v) <= max(1.0 if v < 1000 else 0.0, tol * abs(v)):
            return True, f"{text_val} is close to {r:g} in a cited record"
    return False, f"{text_val} matches no number in the cited records"


PROBE_SIGNALS = ("probe_loss", "path_stops_at", "path_loop")
PATH_MIN_LOST = 2  # a target lost once in the window is noise, not a failing path


def _comp_devices(c, inv):
    """Devices a dependency-graph component belongs to."""
    if c.startswith("dev:"):
        return {c[4:]}
    if c.startswith(("if:", "route:")):
        return {c.split(":")[1]}
    if c.startswith(("ospf:", "bgp:")):
        return set(c.split(":", 1)[1].split("-", 1))
    if c.startswith("link:"):
        l = inv.links.get(c[5:])
        return {l["a"][0], l["b"][0]} if l else set()
    return set()


def path_devices(recs, compiled, inv):
    """Devices on the reference-state paths of the failing probes that the cited
    probe records describe (probe_loss: source host to each target it lost at
    least twice; path_stops_at: its source hosts to its targets; path_loop: the
    host to the looping target). These are the components the probes' loss can
    implicate, so a location on them is supported by that evidence."""
    paths = (compiled.get("graph") or {}).get("paths") or {}
    pairs = set()
    for r in recs:
        d = r.get("detail") or {}
        if r["signal"] == "probe_loss":
            for t, n in (d.get("lost") or {}).items():
                if n >= PATH_MIN_LOST:
                    pairs.add((r["device"], t))
        elif r["signal"] == "path_stops_at":
            pairs |= {(h, t) for h in d.get("src_hosts") or [] for t in d.get("dsts") or []}
        elif r["signal"] == "path_loop" and isinstance(r.get("value"), str):
            pairs.add((r["device"], r["value"]))
    out = set()
    for h, t in pairs:
        for c in paths.get(f"{h}>{t}") or []:
            out |= _comp_devices(c, inv)
    return out


def _adjacency(inv):
    adj = defaultdict(set)
    for l in inv.links.values():
        a, b = l["a"][0], l["b"][0]
        adj[a].add(b)
        adj[b].add(a)
    return adj


def _within(adj, src, dsts, hops):
    if src in dsts:
        return True
    seen, q = {src}, deque([(src, 0)])
    while q:
        n, d = q.popleft()
        if d == hops:
            continue
        for m in adj[n]:
            if m in dsts:
                return True
            if m not in seen:
                seen.add(m)
                q.append((m, d + 1))
    return False


def _strip_names(text, names):
    """Blank out device/interface names so their digits are not read as values."""
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(n)}(?![\w-])", " ", text)
    return re.sub(r"\b(?:eth|E|L|lo|vlan|h|r)\d+\b", " ", text, flags=re.I)


def _names_in(text, devices):
    out = set()
    for d in devices:
        if re.search(rf"(?<![\w-]){re.escape(d)}(?![\w-])", text):
            out.add(d)
    return out


def check(diag, compiled, inv, use_graph=True):
    ev = {e["id"]: e for e in compiled["evidence"]}
    devices = set(inv.nodes)
    adj = _adjacency(inv)
    iface_names = {i for d in inv.nodes.values() for i in
                   list((d.get("ifaces") or {}).keys()) + list((d.get("ports") or {}).keys())}
    steps_out, errors, warnings = [], [], []
    cited_devs, path_devs = set(), set()
    chain = diag.get("chain") or []
    for k, st in enumerate(chain, 1):
        text = str(st.get("step", ""))
        ids = [str(x).strip() for x in (st.get("evidence") or []) if str(x).strip()]
        flags = []
        valid, bad, id_trace = resolve_ids(ids, ev)
        if not ids:
            flags.append("no_citation")
        elif not valid and not bad:
            flags.append("citation_without_id")
        if bad:
            flags.append("unknown_id")
        recs = [ev[i] for i in valid]
        rdevs = {r.get("device") for r in recs} | {r.get("peer") for r in recs}
        for r in recs:
            d = r.get("detail") or {}
            for key in ("new_mac_owner", "ip_owner", "mac_owner", "victim", "hop_devices",
                        "nexthop_device", "lost_owner"):
                v = d.get(key)
                rdevs |= set(v) if isinstance(v, list) else {v}
        rdevs.discard(None)
        cited_devs |= rdevs
        pdevs = path_devices(recs, compiled, inv) if use_graph else set()
        path_devs |= pdevs
        far = []
        if recs and use_graph:
            named = _names_in(text, devices)
            far = [n for n in named if not _within(adj, n, rdevs, 1) and n not in pdevs]
            if far:
                flags.append("device_mismatch")
        val_trace = []
        if recs:
            blob = json.dumps(recs, default=str).lower()
            nums = _numbers(recs)
            clean = _strip_names(text, devices | iface_names)
            miss = []
            for ip in sorted(set(IP_RE.findall(clean))):
                ok = ip in blob
                miss += [] if ok else [ip]
                val_trace.append({"value": ip, "ok": ok, "why": "IP address " + ("in" if ok else "not in")
                                  + " the cited records"})
            no_ip = IP_RE.sub(" ", clean)
            pcts = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*%", no_ip)
            for pv in pcts:
                ok, why = value_supported(pv, True, nums, blob)
                miss += [] if ok else [pv + "%"]
                val_trace.append({"value": pv + "%", "ok": ok, "why": why})
            no_pct = re.sub(r"(?<![\w.])\d+(?:\.\d+)?\s*%", " ", no_ip)
            for n in sorted({n for n in NUM_RE.findall(no_pct) if len(n) <= 6}):
                ok, why = value_supported(n, False, nums, blob)
                miss += [] if ok else [n]
                val_trace.append({"value": n, "ok": ok, "why": why})
            for w in sorted({w for w in re.findall(r"[A-Za-z0-9-]+", text) if w in STATES}):
                ok = w.lower() in blob
                miss += [] if ok else [w]
                val_trace.append({"value": w, "ok": ok, "why": "protocol state " + ("in" if ok else "not in")
                                  + " the cited records"})
            if miss:
                flags.append("value_mismatch")
                st_miss = miss
            else:
                st_miss = []
        else:
            st_miss = []
        grounded = bool(valid) and not ({"device_mismatch", "value_mismatch"} & set(flags))
        steps_out.append({"step": k, "flags": flags, "unknown_ids": bad, "grounded": grounded,
                          "missing_values": st_miss[:5], "valid_ids": valid,
                          "trace": {"text": text, "ids": id_trace, "values": val_trace,
                                    "far_devices": sorted(far) if "device_mismatch" in flags else []}})
        if "no_citation" in flags:
            errors.append(f"step {k} cites no evidence ID")
        if "citation_without_id" in flags:
            errors.append(f"step {k} cites text instead of evidence IDs such as E07")
        if bad:
            errors.append(f"step {k} cites {', '.join(bad)}, which are not in the evidence list")
        if "device_mismatch" in flags:
            errors.append(f"step {k} names {', '.join(sorted(far))}, which none of its cited "
                          f"records ({', '.join(valid)}) concern or touch")
        if "value_mismatch" in flags:
            errors.append(f"step {k} states {', '.join(map(str, st_miss[:4]))}, which its cited "
                          f"records ({', '.join(valid)}) do not show")
    fault = diag.get("fault")
    locs = diag.get("locations") or []
    if fault and fault != "normal":
        if not chain:
            errors.append("a fault is named but the causal chain is empty")
        if not locs:
            errors.append("a fault is named but no location is given")
        for j, l in enumerate(locs[:1]):
            d, i = l.get("device"), (l.get("iface") or "")
            if d not in devices:
                errors.append(f"location device {d!r} is not in the topology")
            elif i and inv.iface_info(d, i) is None and i != "lo":
                errors.append(f"location interface {d}:{i} does not exist")
            elif use_graph and cited_devs and not _within(adj, d, cited_devs, 2) and d not in path_devs:
                errors.append(f"location {d} is more than two links away from every device in "
                              "the cited evidence and on no path of the failing probes it cites")
        root = CATALOGUE.get(fault, ("?",))[0]
        if diag.get("layer") and diag.get("layer") != root:
            warnings.append(f"stated layer {diag.get('layer')} differs from {fault}'s root layer {root}")
    n = len(steps_out)
    g = sum(s["grounded"] for s in steps_out)
    hallucinated = any(s["unknown_ids"] or {"device_mismatch", "value_mismatch"} & set(s["flags"])
                       for s in steps_out)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "steps": steps_out,
            "n_steps": n, "grounded_steps": g, "hallucinated": hallucinated,
            "unknown_ids": sorted({i for s in steps_out for i in s["unknown_ids"]})}
