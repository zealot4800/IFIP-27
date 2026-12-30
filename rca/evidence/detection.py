"""Detection: when does the evidence open an incident?"""

THRESHOLD = 0.6
PERSIST_EXEMPT_KINDS = {"config_diff", "log", "route"}


def opening_record(evidence, threshold=THRESHOLD):
    """The record that opens the incident, or None when all is quiet: the first one that
    crosses the threshold and persists (seen in at least two samples). Config diffs, routes
    and protocol log messages count at once. Records marked unstable_in_reference never
    cross the threshold (see records.gate)."""
    hits = [e for e in evidence if e["severity"] >= threshold and e["signal"] != "log_other"
            and (e.get("count", 1) >= 2 or e["kind"] in PERSIST_EXEMPT_KINDS)]
    return min(hits, key=lambda e: (e["t_first"], e["id"]), default=None)


def describe(e):
    """'E07 ospf_neighbor_state core1:eth2', the record that opened the incident."""
    if not e:
        return ""
    where = e.get("device") or ""
    if e.get("iface"):
        where += f":{e['iface']}"
    return f"{e['id']} {e['signal']} {where}".strip()
