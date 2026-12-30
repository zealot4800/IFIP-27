"""Quick check that each recorded incident shows its fault.

    python3 -m faultlab.summarize DIR [DIR ...]

For every incident: OSPF adjacencies not Full, failed probes, route changes and
controller port events, in the baseline versus the fault window. A fault whose
window looks like its baseline is a weak incident (or a quiet one, for normal).
"""
import json
import os
import sys


def summarize(d):
    L = json.load(open(os.path.join(d, "label.json")))
    t_inj = L["time"]["inject"]
    end = L["time"]["window_end"]
    stats = {k: {"ospf_bad": 0, "probe_fail": 0, "route_chg": 0, "port_ev": 0, "logs": 0}
             for k in ("base", "fault")}
    last_routes = {}
    for line in open(os.path.join(d, "samples.jsonl")):
        r = json.loads(line)
        w = "base" if r["t"] < t_inj else ("fault" if r["t"] <= end else None)
        if w is None:
            continue
        s = stats[w]
        if r["src"] == "router" and r["kind"] == "snapshot":
            s["ospf_bad"] += sum(not (n["state"] or "").startswith("Full") for n in r["data"]["ospf"])
            routes = r["data"]["routes"]
            prev = last_routes.get(r["node"])
            if prev is not None and prev != routes:
                s["route_chg"] += 1
            last_routes[r["node"]] = routes
        elif r["src"] == "probe" and r["kind"] == "snapshot":
            s["probe_fail"] += sum(not ok for ok in r["data"]["ok"].values())
        elif r["src"] == "log":
            s["logs"] += len(r["data"])
    cpath = os.path.join(d, "controller.jsonl")
    if os.path.exists(cpath):
        for line in open(cpath):
            r = json.loads(line)
            if r["kind"] == "port_status":
                stats["base" if r["t"] < t_inj else "fault"]["port_ev"] += 1
    f = L["faults"][0]
    visible = any(stats["fault"][k] > stats["base"][k] for k in stats["fault"])
    return {"id": L["incident_id"], "type": "+".join(x["type"] for x in L["faults"]),
            "target": f"{f['device']}:{f['interface']}", "params": f["params"],
            "errors": L["inject_errors"], "healthy_after": L["healthy_after_revert"],
            "heal_s": L["heal_seconds"], "base": stats["base"], "fault": stats["fault"],
            "visible": visible}


if __name__ == "__main__":
    for root in sys.argv[1:]:
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if not os.path.isfile(os.path.join(d, "label.json")):
                continue
            s = summarize(d)
            fb = s["fault"]
            print(f"{s['type']:22} {s['target']:18} visible={str(s['visible']):5} "
                  f"healthy={s['healthy_after']!s:5} ({s['heal_s']}s) | fault window: "
                  f"ospf_bad={fb['ospf_bad']} probe_fail={fb['probe_fail']} "
                  f"route_chg={fb['route_chg']} port_ev={fb['port_ev']} logs={fb['logs']}"
                  + (f" | ERRORS {s['errors']}" if s["errors"] else ""))
