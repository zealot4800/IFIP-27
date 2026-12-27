"""Prompt sections: topology, dependency-graph facts, raw telemetry, fault menu.
(Evidence records are rendered by rca.evidence.views.)

Deterministic, so prompts are reproducible.
"""
import json
from collections import defaultdict

from ..graph import tomography
from ..incident import CATALOGUE
from ..knowledge.symptoms import redundant_trunk_anomalies, redundant_trunks


# ---------------------------------------------------------------- topology
def topology_block(inv):
    lines = [f"Topology {inv.name}: {inv.inv.get('description', '')}".rstrip()]
    o = inv.inv.get("ospf") or {}
    if o:
        lines.append(f"Standard OSPF timers: hello {o.get('hello')} s, dead {o.get('dead')} s; "
                     f"all router links in area 0 unless stated.")
    rs = []
    for r in inv.routers():
        d = inv.nodes[r]
        ifs = ", ".join(f"{i} {x.get('ip', '')}".strip() for i, x in sorted((d.get("ifaces") or {}).items()))
        extra = f" AS{d['asn']}" if d.get("asn") else ""
        ext = " external" if d.get("external") else ""
        rs.append(f"  router {r} (lo {d.get('lo')}{extra}{ext}): {ifs}")
    lines.append("Routers:")
    lines += rs
    lines.append("Links (end a -- end b, role, vlan/subnet):")
    for lid in sorted(inv.links, key=lambda x: (len(x), x)):
        l = inv.links[lid]
        (a, ai), (b, bi) = l["a"], l["b"]
        extra = l.get("subnet") or (f"vlan {l['vlan']}" if l.get("vlan") else "")
        lines.append(f"  {lid}: {a}:{ai} -- {b}:{bi} ({l['role']}{', ' + extra if extra else ''})")
    sw = []
    for s in inv.switches():
        ports = []
        for p, x in sorted((inv.nodes[s].get("ports") or {}).items()):
            v = f"tag {x['tag']}" if x.get("tag") else (f"trunks {x.get('trunks')}" if x.get("trunks") else "")
            ports.append(f"{p}->{x.get('peer')} {v}".strip())
        sw.append(f"  switch {s}: " + "; ".join(ports))
    if sw:
        lines.append("Switch ports (port->peer, access tag or trunk VLANs):")
        lines += sw
    hs = []
    for h in inv.hosts():
        d = inv.nodes[h]
        hs.append(f"{h} {d.get('ip')} gw {d.get('gw', '?')} on {d.get('sw')}:{d.get('sw_port')}")
    if hs:
        lines.append("Hosts: " + "; ".join(hs))
    return "\n".join(lines)


# ---------------------------------------------------------------- graph context
def graph_block(inc, compiled, max_items=8):
    """Facts from the dependency graph that bear on the evidence."""
    g = compiled["graph"]
    ev = compiled["evidence"]
    nodes = {n["id"]: n for n in g["nodes"]}
    out_edges = defaultdict(list)
    for e in g["edges"]:
        out_edges[e["src"]].append(e)
    lines = []
    # adjacencies and sessions named by the evidence, with the interfaces they run over
    sess = []
    for e in ev:
        n = e.get("node") or ""
        if n.startswith(("ospf:", "bgp:")) and n not in sess:
            sess.append(n)
        elif e.get("device") and e.get("peer") and e["protocol"] in ("ospf", "bgp"):
            a, b = sorted([e["device"], e["peer"]])
            for p in ("ospf", "bgp"):
                k = f"{p}:{a}-{b}"
                if k in nodes and k not in sess:
                    sess.append(k)
    for s in sess[:max_items]:
        over = [x["dst"][3:] for x in out_edges.get(s, []) if x["rel"] == "runs_over"]
        links = sorted({y["dst"][5:] for o in over for y in out_edges.get(f"if:{o}", [])
                        if y["rel"] == "attached"})
        lines.append(f"{s} runs over {' and '.join(over) or '?'}"
                     + (f" (link {', '.join(links)})" if links else ""))
    # redundant trunks: where a loop forms if spanning tree stops blocking
    hits = {pair: hit for pair, _, hit in redundant_trunk_anomalies(ev, inc.inv)}
    for pair, links in sorted(redundant_trunks(inc.inv).items()):
        line = (f"{pair[0]} and {pair[1]} are joined by {len(links)} redundant trunks ({', '.join(links)}); "
                "spanning tree normally blocks all but one.")
        if pair in hits:
            h = hits[pair]
            line += (" L2 anomalies touch " + "; ".join(f"{l} ({', '.join(h[l])})" for l in sorted(h))
                     + ": several redundant trunks at once, the pattern of a loop rather than one failed "
                       "or one-way link.")
            lines.append(line)
        elif any(e.get("device") in pair and e["layer"] == "L2" and e["severity"] >= 0.3 for e in ev):
            lines.append(line)
    # probe tomography: components shared by failing probes
    try:
        scores, n_fail = tomography(inc, g)
    except Exception:  # noqa: BLE001 - graph view is best effort
        scores, n_fail = {}, 0
    if n_fail:
        top = sorted(scores.items(), key=lambda x: (-x[1], str(x[0])))[:max_items]
        lines.append(f"{n_fail} probe pairs fail in the incident window. Components on failing "
                     "paths and not on working ones (score 0..1, higher = more suspicious):")
        for (d, i), s in top:
            lines.append(f"  {d}{':' + i if i else ''} {s:.2f}")
    else:
        lines.append("No probe pair fails consistently in the incident window.")
    return "\n".join(lines)


# ---------------------------------------------------------------- raw telemetry
def _raw_records(inc):
    for r in inc.samples:
        yield r["t"], json.dumps(r, separators=(",", ":"))
    for r in inc.ctrl:
        yield r["t"], json.dumps(r, separators=(",", ":"))


def raw_block(inc, budget_chars, mode="stride"):
    """Raw samples and controller records as JSON lines, cut to budget_chars.

    mode "stride" keeps every k-th record (whole window, thinned), "head" the
    first records, "tail" the last ones. Times are shown relative to the start
    of the recording.
    """
    recs = sorted(_raw_records(inc), key=lambda x: x[0])
    t0 = inc.t0
    lines = [f"{t - t0:7.2f} {s}" for t, s in recs]
    total = sum(len(x) + 1 for x in lines)
    kept = lines
    if total > budget_chars:
        if mode == "head":
            kept, n = [], 0
            for x in lines:
                if n + len(x) + 1 > budget_chars:
                    break
                kept.append(x)
                n += len(x) + 1
        elif mode == "tail":
            kept, n = [], 0
            for x in reversed(lines):
                if n + len(x) + 1 > budget_chars:
                    break
                kept.append(x)
                n += len(x) + 1
            kept.reverse()
        else:
            k = 2
            while k < len(lines):
                kept = lines[::k]
                if sum(len(x) + 1 for x in kept) <= budget_chars:
                    break
                k += 1
            kept = [x for x in kept if True]
            n = sum(len(x) + 1 for x in kept)
            while kept and n > budget_chars:  # single huge records
                n -= len(kept.pop()) + 1
    info = {"raw_records": len(lines), "raw_chars": total, "kept_records": len(kept),
            "kept_chars": sum(len(x) + 1 for x in kept), "mode": mode}
    return "\n".join(kept), info


def fault_menu():
    rows = [f"  {t} (root {CATALOGUE[t][0]}, symptoms {CATALOGUE[t][1]})" for t in CATALOGUE]
    return "\n".join(rows)
