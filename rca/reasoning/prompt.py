"""The prompt: what the model is told about one incident. The same incident always gives the same text."""
from collections import defaultdict

from ..evidence.views import evidence_block
from ..graph import tomography
from ..incident import CATALOGUE
from ..knowledge.symptoms import redundant_trunk_anomalies, redundant_trunks

# Part of the key of every stored answer: change it whenever the prompt text changes.
PROMPT_VERSION = "2026-12-29"

SYSTEM = """You are a senior network operations engineer finding the root cause of one incident in an L2/L3 network (FRR routers running OSPF/BGP, Open vSwitch access switches under an OpenFlow controller, Linux hosts).

You get the topology, facts from a dependency graph, compiled evidence records and background knowledge. Each evidence record states one change against a known-good reference window and has an ID such as E07.

Rules:
1. Write a causal chain of 2 to 6 short steps, from the root cause to the observed symptoms. Every step must cite at least one evidence ID that directly supports it. Cite only IDs from the evidence list. Knowledge entries and past cases are background: never cite them.
2. Pick exactly one fault type from the list. Pick normal when nothing shows a fault; then leave chain, locations and fix empty.
3. locations: up to 3 candidate root-cause locations, most likely first, each a device and an interface name from the topology (iface "" when the fault is not tied to one interface). Name the place where the fault was introduced, not devices that only show consequences such as route changes.
4. Use only device names, interface names, values and states that appear in the topology or the evidence.
5. fix: the actions or commands that undo the fault. checks: what to verify after the fix.
6. Answer with a single JSON object and nothing else."""

ANSWER_FORMAT = """Answer format (JSON):
{"chain": [{"step": "...", "evidence": ["E.."]}], "fault": "<fault type>", "layer": "<root layer>",
 "locations": [{"device": "...", "iface": "..."}], "fix": ["..."], "checks": ["..."]}"""

STAGES = {1: "Knowledge at the symptoms' layer (stage 1)",
          2: "Knowledge on candidate causes reached through cross-layer links (stage 2)",
          3: "Nearest past cases (stage 3)"}
MAX_CHUNK = 1600  # characters shown per knowledge entry
MAX_ITEMS = 8     # sessions and suspicious components listed


def build_messages(inc, compiled, retrieved):
    sections = [
        # without its name, which tells the split: "normal" or "stress_composite"
        f"An incident on topology {inc.topology}. The reference window is the first "
        f"{inc.ref_end - inc.t0:.0f} s of the recording; since_s counts from the start of the recording.",
        topology_section(inc.inv),
        "Dependency graph facts:\n" + graph_section(inc, compiled),
        "Fault types (name, root layer, symptom layer):\n" + "\n".join(
            f"  {fault} (root {root}, symptoms {symptom})" for fault, (root, symptom) in CATALOGUE.items()),
        "Evidence records:\n" + evidence_block(compiled["evidence"]),
        knowledge_section(retrieved),
        ANSWER_FORMAT]
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n\n".join(s for s in sections if s)}]


# ---------------------------------------------------------------- topology
def topology_section(inv):
    timers = inv.inv["ospf"]
    lines = [f"Topology {inv.name}: {inv.inv['description']}",
             f"Standard OSPF timers: hello {timers['hello']} s, dead {timers['dead']} s; "
             "all router links in area 0 unless stated.",
             "Routers:"]
    for r in inv.routers():
        d = inv.nodes[r]
        about = f"lo {d['lo']}" + (f" AS{d['asn']}" if d.get("asn") else "") + (" external" if d["external"] else "")
        lines.append(f"  router {r} ({about}): " + ", ".join(f"{i} {x['ip']}" for i, x in sorted(d["ifaces"].items())))
    lines.append("Links (end a -- end b, role, vlan/subnet):")
    for lid, l in sorted(inv.links.items(), key=lambda item: (len(item[0]), item[0])):
        carries = l.get("subnet") or (f"vlan {l['vlan']}" if l.get("vlan") else "")
        about = ", ".join(x for x in (l["role"], carries) if x)
        lines.append(f"  {lid}: {':'.join(l['a'])} -- {':'.join(l['b'])} ({about})")
    lines.append("Switch ports (port->peer, access tag or trunk VLANs):")
    for s in inv.switches():
        ports = [f"{p}->{x['peer']} " + (f"tag {x['tag']}" if x.get("tag") else f"trunks {x['trunks']}")
                 for p, x in sorted(inv.nodes[s]["ports"].items())]
        lines.append(f"  switch {s}: " + "; ".join(ports))
    hosts = [(h, inv.nodes[h]) for h in inv.hosts()]
    lines.append("Hosts: " + "; ".join(f"{h} {d['ip']} gw {d['gw']} on {d['sw']}:{d['sw_port']}" for h, d in hosts))
    return "\n".join(lines)


# ---------------------------------------------------------------- dependency graph
def graph_section(inc, compiled):
    """Facts from the dependency graph that bear on the evidence."""
    return "\n".join(_session_lines(compiled) + _trunk_lines(inc.inv, compiled["evidence"])
                     + _suspect_lines(inc, compiled["graph"]))


def _session_lines(compiled):
    """The adjacencies and sessions the evidence names, with the interfaces and links under them."""
    known = {n["id"] for n in compiled["graph"]["nodes"]}
    below = defaultdict(list)  # (node, relation) -> what it depends on
    for e in compiled["graph"]["edges"]:
        below[(e["src"], e["rel"])].append(e["dst"])
    sessions = {}  # used as an ordered set
    for e in compiled["evidence"]:
        if e["node"].startswith(("ospf:", "bgp:")):
            sessions[e["node"]] = True
        elif e.get("peer") and e["protocol"] in ("ospf", "bgp"):
            pair = "-".join(sorted((e["device"], e["peer"])))
            sessions.update({s: True for s in (f"ospf:{pair}", f"bgp:{pair}") if s in known})
    lines = []
    for s in list(sessions)[:MAX_ITEMS]:
        ports = below[(s, "runs_over")]
        links = sorted({link.removeprefix("link:") for p in ports for link in below[(p, "attached")]})
        lines.append(f"{s} runs over {' and '.join(p.removeprefix('if:') for p in ports) or '?'}"
                     + (f" (link {', '.join(links)})" if links else ""))
    return lines


def _trunk_lines(inv, evidence):
    """Redundant trunks near the evidence: where a loop forms if spanning tree stops blocking."""
    disturbed = {pair: hit for pair, _, hit in redundant_trunk_anomalies(evidence, inv)}
    lines = []
    for pair, links in sorted(redundant_trunks(inv).items()):
        line = (f"{pair[0]} and {pair[1]} are joined by {len(links)} redundant trunks ({', '.join(links)}); "
                "spanning tree normally blocks all but one.")
        if pair in disturbed:
            hit = disturbed[pair]
            line += (" L2 anomalies touch " + "; ".join(f"{l} ({', '.join(hit[l])})" for l in sorted(hit))
                     + ": several redundant trunks at once, the pattern of a loop rather than one failed "
                       "or one-way link.")
            lines.append(line)
        elif any(e["device"] in pair and e["layer"] == "L2" and e["severity"] >= 0.3 for e in evidence):
            lines.append(line)
    return lines


def _suspect_lines(inc, graph):
    """Probe tomography: the components that failing probes share."""
    scores, n_failing = tomography(inc, graph)
    if not n_failing:
        return ["No probe pair fails consistently in the incident window."]
    worst = sorted(scores.items(), key=lambda item: (-item[1], str(item[0])))[:MAX_ITEMS]
    return [f"{n_failing} probe pairs fail in the incident window. Components on failing "
            "paths and not on working ones (score 0..1, higher = more suspicious):",
            *(f"  {device}{':' + iface if iface else ''} {score:.2f}" for (device, iface), score in worst)]


# ---------------------------------------------------------------- retrieved knowledge
def knowledge_section(retrieved):
    if not retrieved["hits"]:
        return ""
    parts = []
    if retrieved["links"]:
        parts.append("Cross-layer links from the observed symptoms to possible causes:\n" + "\n".join(
            f"  {l['symptom']} (seen in {', '.join(l['evidence'])}) -> {', '.join(l['causes'])}: {l['why']}"
            for l in retrieved["links"]))
    for stage, title in STAGES.items():
        entries = [f"[{h['id']}]\n{_cut(h['text'])}" for h in retrieved["hits"] if h["stage"] == stage]
        if entries:
            parts.append(f"{title}:\n" + "\n\n".join(entries))
    return "\n\n".join(parts)


def _cut(text):
    return text if len(text) <= MAX_CHUNK else text[:MAX_CHUNK].rsplit(" ", 1)[0] + " ..."
