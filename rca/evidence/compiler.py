"""Evidence compiler: raw incident telemetry in, compact evidence records out.

Each record says what changed against the reference (known good) window:

  {"id": "E07", "layer": "L2", "protocol": "eth", "kind": "config_diff",
   "signal": "mtu", "device": "dist2", "iface": "eth2", "value": 1400,
   "baseline": 1500, "t_first": ..., "t_last": ..., "since_s": 42.0,
   "count": 9, "severity": 1.0, "node": "if:dist2:eth2", "detail": {...}}

Sources, all relative to the reference window (the first --ref-seconds of the
recording), one module each:
  routers      OSPF neighbours, BGP peers, routes, link state, MTU, counters and
               ARP tables; host ARP tables too (recordings from Dec 25 on)
  switches     MAC tables (moves, VLAN changes)
  probes       per-host loss, traceroute loops and where paths stop
  frr_logs     adjacency changes and the mismatch messages FRR prints
  controller   OpenFlow port events, LLDP links, port counters, flows, packet-ins

IDs are assigned after a deterministic sort, so the same incident always
compiles to the same IDs.
"""
from .. import __version__
from ..graph import build_graph
from .controller import controller
from .frr_logs import frr_logs
from .probes import probes
from .records import Records
from .routers import hosts, mac_owners, routers
from .switches import switches


def compile_incident(inc):
    """One incident in, its evidence records and dependency graph out."""
    acc = Records(inc)
    mac_owner = mac_owners(inc)
    routers(inc, acc, mac_owner)
    hosts(inc, acc, mac_owner)
    switches(inc, acc, mac_owner)
    probes(inc, acc)
    frr_logs(inc, acc)
    controller(inc, acc)
    evidence = acc.finish()
    graph = build_graph(inc)
    nodes = {n["id"] for n in graph["nodes"]}
    for e in evidence:
        if e["node"] not in nodes:
            # keep the reference but say it is not in the static graph
            e["node_in_graph"] = False
    return {
        "version": __version__,
        "ref_end": inc.ref_end,
        "incident_id": inc.id,
        "topology": inc.topology,
        "window": {"record_start": inc.t0, "ref_end": inc.ref_end, "end": inc.t_end},
        "evidence": evidence,
        "graph": graph,
        "stats": {"raw_records": len(inc.samples) + len(inc.ctrl), "evidence_records": len(evidence),
                  "controller_records": len(inc.ctrl)},
    }
