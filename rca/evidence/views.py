"""Text views of evidence records, for prompts, case memory and retrieval queries.

Deterministic, so prompts are reproducible.
"""
import json

MAX_RECORDS = 60  # evidence records in one prompt
KEEP = ("id", "layer", "protocol", "kind", "signal", "device", "iface", "peer",
        "value", "baseline", "since_s", "count", "severity", "detail")


def _trim(x, n=8):
    if isinstance(x, list):
        return [_trim(v, n) for v in x[:n]] + ([f"...+{len(x) - n}"] if len(x) > n else [])
    if isinstance(x, dict):
        items = list(x.items())
        out = {k: _trim(v, n) for k, v in items[:12]}
        if len(items) > 12:
            out["..."] = f"+{len(items) - 12} keys"
        return out
    if isinstance(x, float):
        return round(x, 3)
    return x


def ev_dict(e):
    d = {k: _trim(e[k]) for k in KEEP if e.get(k) not in (None, "", {}, [])}
    return d


def ev_line(e):
    return json.dumps(ev_dict(e), separators=(",", ":"), default=str)


def select_evidence(evidence, max_records=MAX_RECORDS, min_sev=0.0):
    """Highest-severity records first when there are too many, then back in ID order."""
    ev = [e for e in evidence if e["severity"] >= min_sev]
    if len(ev) > max_records:
        ev = sorted(ev, key=lambda e: (-e["severity"], e["id"]))[:max_records]
    return sorted(ev, key=lambda e: e["id"])


def evidence_block(evidence, max_records=MAX_RECORDS):
    sel = select_evidence(evidence, max_records)
    lines = [ev_line(e) for e in sel]
    if len(sel) < len(evidence):
        lines.append(f"({len(evidence) - len(sel)} lower-severity records omitted)")
    return "\n".join(lines) if lines else "(no evidence records: nothing changed against the reference window)"


def role_line(e, inv):
    """Topology-independent description of a record, for case and KB matching."""
    kind = inv.kind(e.get("device")) or "device"
    v, b = e.get("value"), e.get("baseline")
    s = f"{e['layer']} {e['protocol']} {e['signal']} on {kind}"
    if isinstance(v, (str, int, float)) and not isinstance(v, bool):
        s += f" value {v}"
    if isinstance(b, (str, int, float)) and not isinstance(b, bool):
        s += f" was {b}"
    d = e.get("detail") or {}
    for k in ("expected", "received", "local_mtu", "neighbor_mtu", "to_states", "states",
              "transitions", "recovered", "permanent", "counter"):
        if k in d:
            s += f" {k} {json.dumps(d[k], default=str)}"
    return s
