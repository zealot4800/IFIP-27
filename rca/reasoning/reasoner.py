"""The reasoner: one incident in, a grounded diagnosis out.

Flow for the full pipeline (method xlrca):
  1. The incident opens when an evidence record crosses the detection
     threshold (same rule as the other methods). A quiet incident is
     reported normal without an LLM call.
  2. Escalating retrieval (rca.knowledge.retrieve).
  3. Prompt: topology, dependency-graph facts, evidence records, retrieved
     knowledge, cross-layer candidate causes. Output is JSON constrained by
     rca.reasoning.llm.diagnosis_schema(): a causal chain whose steps cite evidence IDs,
     the fault type, ranked locations, fix and checks.
  4. Grounding checker (rca.reasoning.grounding). A failing answer goes back to the
     model with the checker's reasons, up to --ground-retries times.
  5. Repair hook: if a verifier is set (--verifier module:function), the fix
     goes to it; a failed verification goes back to the model with the reason
     (--verify-retries). Twin verification plugs in here later:

         def verify(incident, compiled, diagnosis) -> {"ok": bool, "reason": str, ...}

Method configurations live in rca.evaluation.llm_methods.
"""
import importlib
import json
import time

from ..evidence import describe, detection
from ..evidence.views import evidence_block
from ..graph import rank_locations
from ..incident import CATALOGUE, root_layer
from .grounding import check
from .llm import diagnosis_schema, parse_json
from .render import fault_menu, graph_block, raw_block, topology_block

PROMPT_VERSION = "2026-12-25.2"

SYSTEM_EVIDENCE = """You are a senior network operations engineer finding the root cause of one incident in an L2/L3 network (FRR routers running OSPF/BGP, Open vSwitch access switches under an OpenFlow controller, Linux hosts).

You get the topology, facts from a dependency graph, compiled evidence records and background knowledge. Each evidence record states one change against a known-good reference window and has an ID such as E07.

Rules:
1. Write a causal chain of 2 to 6 short steps, from the root cause to the observed symptoms. Every step must cite at least one evidence ID that directly supports it. Cite only IDs from the evidence list. Knowledge entries and past cases are background: never cite them.
2. Pick exactly one fault type from the list. Pick normal when nothing shows a fault; then leave chain, locations and fix empty.
3. locations: up to 3 candidate root-cause locations, most likely first, each a device and an interface name from the topology (iface "" when the fault is not tied to one interface). Name the place where the fault was introduced, not devices that only show consequences such as route changes.
4. Use only device names, interface names, values and states that appear in the topology or the evidence.
5. fix: the actions or commands that undo the fault. checks: what to verify after the fix.
6. Answer with a single JSON object and nothing else."""

SYSTEM_RAW = """You are a senior network operations engineer finding the root cause of one incident in an L2/L3 network (FRR routers running OSPF/BGP, Open vSwitch access switches under an OpenFlow controller, Linux hosts).

You get the topology and raw telemetry as JSON lines, each prefixed with seconds since the recording started: router snapshots (OSPF neighbours, routes, links, ARP), switch MAC tables, host ARP tables, probe results, FRR log lines and controller records (port statistics, port events, LLDP links, flows). The first 20 seconds are a known-good reference period.

Rules:
1. Write a causal chain of 2 to 6 short steps, from the root cause to the observed symptoms. In each step's evidence list, cite the telemetry lines it rests on as "t=<seconds> <source> <node>".
2. Pick exactly one fault type from the list. Pick normal when nothing shows a fault; then leave chain, locations and fix empty.
3. locations: up to 3 candidate root-cause locations, most likely first, each a device and an interface name from the topology (iface "" when the fault is not tied to one interface).
4. fix: the actions or commands that undo the fault. checks: what to verify after the fix.
5. Answer with a single JSON object and nothing else."""

OUTPUT_HINT = """Answer format (JSON):
{"chain": [{"step": "...", "evidence": ["E.."]}], "fault": "<fault type>", "layer": "<root layer>",
 "locations": [{"device": "...", "iface": "..."}], "fix": ["..."], "checks": ["..."]}"""


def _cap(t, n=1600):
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + " ..."


def knowledge_block(ret):
    if not ret or not ret.get("hits"):
        return ""
    parts = []
    stage_names = {0: "Retrieved knowledge", 1: "Knowledge at the symptoms' layer (stage 1)",
                   2: "Knowledge on candidate causes reached through cross-layer links (stage 2)",
                   3: "Nearest past cases (stage 3)"}
    if ret.get("links"):
        lines = [f"  {l['symptom']} (seen in {', '.join(l['evidence'])}) -> {', '.join(l['causes'])}: {l['why']}"
                 for l in ret["links"]]
        parts.append("Cross-layer links from the observed symptoms to possible causes:\n" + "\n".join(lines))
    for st in sorted({h["stage"] for h in ret["hits"]}):
        hs = [h for h in ret["hits"] if h["stage"] == st]
        body = "\n\n".join(f"[{h['id']}]\n{_cap(h['text'])}" for h in hs)
        parts.append(f"{stage_names.get(st, 'Knowledge')}:\n{body}")
    return "\n\n".join(parts)


def build_messages(inc, compiled, cfg, ret=None, llm=None):
    menu = "Fault types (name, root layer, symptom layer):\n" + fault_menu()
    info = {}
    if cfg["input"] == "raw":
        head = [f"Incident {inc.id} on topology {inc.topology}.", topology_block(inc.inv), menu]
        fixed = SYSTEM_RAW + "\n".join(head) + OUTPUT_HINT
        num_ctx = getattr(llm, "num_ctx", None) or cfg.get("num_ctx", 32768)
        budget_tok = num_ctx - cfg.get("reserve_tokens", 3072) - int(len(fixed) / cfg["chars_per_token"])
        raw, info = raw_block(inc, max(2000, int(budget_tok * cfg["chars_per_token"])), cfg.get("raw_mode", "stride"))
        user = "\n\n".join(head + ["Raw telemetry (seconds since start, record):\n" + raw, OUTPUT_HINT])
        return [{"role": "system", "content": SYSTEM_RAW}, {"role": "user", "content": user}], info
    parts = [f"Incident {inc.id} on topology {inc.topology}. The reference window is the first "
             f"{inc.ref_end - inc.t0:.0f} s of the recording; since_s counts from its end."]
    if cfg.get("graph", True):
        parts += [topology_block(inc.inv), "Dependency graph facts:\n" + graph_block(inc, compiled)]
    else:
        parts.append(f"Devices: {', '.join(sorted(inc.inv.nodes))}")
    parts.append(menu)
    parts.append("Evidence records:\n" + evidence_block(compiled["evidence"], cfg.get("max_records", 60)))
    kb = knowledge_block(ret)
    if kb:
        parts.append(kb)
    parts.append(OUTPUT_HINT)
    return [{"role": "system", "content": SYSTEM_EVIDENCE}, {"role": "user", "content": "\n\n".join(parts)}], info


def _load_verifier(spec):
    if not spec:
        return None
    mod, _, fn = spec.partition(":")
    return getattr(importlib.import_module(mod), fn or "verify")


def _normalise(d):
    d = dict(d or {})
    f = str(d.get("fault", "")).strip()
    d["fault_raw"] = f
    d["fault"] = f if f in CATALOGUE else "normal"
    d["chain"] = [s for s in (d.get("chain") or []) if isinstance(s, dict)]
    for s in d["chain"]:
        ev = s.get("evidence")
        s["evidence"] = [str(x) for x in ev] if isinstance(ev, list) else ([str(ev)] if ev else [])
    locs = []
    for l in d.get("locations") or []:
        if isinstance(l, dict) and l.get("device"):
            locs.append({"device": str(l["device"]).strip(), "iface": str(l.get("iface") or "").strip()})
    d["locations"] = locs[:3]
    return d


def diagnose(inc, compiled, cfg, llm, retriever=None, seed=0, threshold=0.6, verifier=None):
    """Return (prediction, record). prediction follows the baselines' format."""
    rec = {"method": cfg["name"], "incident": inc.id, "seed": seed, "calls": [], "prompt_version": PROMPT_VERSION}
    t_start = time.time()
    if cfg["input"] == "evidence":
        detected, t_det, opener = detection(compiled["evidence"], threshold, with_record=True)
    else:
        detected, t_det, opener = True, None, None
    pred = {"type": "normal", "layer": "-", "devices": [], "ifaces": [], "rule": cfg["name"],
            "evidence": [], "detected": False, "t_detect": None}
    if not detected:
        rec.update(skipped="no evidence above threshold", total_s=0.0)
        return pred, rec

    ret = None
    if retriever is not None:
        ret = retriever.retrieve(inc, compiled)
        rec["retrieval"] = {"hits": [(h["id"], h["stage"]) for h in ret["hits"]],
                            "links": [l["symptom"] for l in ret.get("links", [])],
                            "symptoms": sorted(ret.get("symptoms", {})), "timing_ms": ret["timing_ms"]}
    msgs, info = build_messages(inc, compiled, cfg, ret, llm)
    rec["raw_info"] = info or None
    rec["prompt_chars"] = sum(len(m["content"]) for m in msgs)
    schema = diagnosis_schema()
    diag, first_check, last_check = None, None, None
    ground_left, verify_left, parse_left = cfg.get("ground_retries", 1), cfg.get("verify_retries", 1), 1
    rec["ground_rounds"] = rec["verify_rounds"] = rec["parse_retries"] = 0
    while True:
        r = llm.chat(msgs, schema=schema, seed=seed, num_predict=cfg.get("num_predict"))
        if r.get("done_reason") == "length":
            rec["output_truncated"] = rec.get("output_truncated", 0) + 1
        rec["calls"].append({k: r.get(k) for k in ("prompt_tokens", "completion_tokens", "latency_s",
                                                   "prefill_s", "decode_s", "load_s", "done_reason")})
        if r.get("prompt_tokens") and r.get("num_ctx") and r["prompt_tokens"] >= r["num_ctx"] - 8:
            rec["context_overflow"] = True
        obj, err = parse_json(r["content"])
        msgs = msgs + [{"role": "assistant", "content": r["content"]}]
        if obj is None:
            rec.setdefault("parse_errors", []).append(err)
            if parse_left:
                parse_left -= 1
                rec["parse_retries"] += 1
                msgs.append({"role": "user", "content": "That was not a valid JSON object. Answer again with only the JSON object."})
                continue
            break
        diag = _normalise(obj)
        if cfg["input"] != "evidence":
            break
        t = time.time()
        last_check = check(diag, compiled, inc.inv, use_graph=cfg.get("graph", True))
        rec.setdefault("check_ms", 0.0)
        rec["check_ms"] += (time.time() - t) * 1000
        if first_check is None:
            first_check = last_check
        if cfg.get("grounding", True) and not last_check["ok"] and ground_left:
            ground_left -= 1
            rec["ground_rounds"] += 1
            msgs.append({"role": "user", "content": "The grounding checker rejected the answer:\n- "
                         + "\n- ".join(last_check["errors"])
                         + "\nCorrect these problems and answer again with the complete JSON object. "
                           "Cite only IDs from the evidence list; every step needs at least one."})
            continue
        if verifier is not None and diag["fault"] != "normal" and verify_left:
            v = verifier(inc, compiled, diag)
            rec.setdefault("verify", []).append(v)
            if not v.get("ok", True):
                verify_left -= 1
                rec["verify_rounds"] += 1
                msgs.append({"role": "user", "content": "The proposed fix failed verification on the twin: "
                             + str(v.get("reason", "no reason given"))
                             + "\nRevise the diagnosis and the fix, and answer again with the complete JSON object."})
                continue
        break

    rec["total_s"] = round(time.time() - t_start, 3)
    rec["final_output"] = msgs[-1]["content"] if msgs and msgs[-1]["role"] == "assistant" else None
    rec["messages"] = msgs
    if diag is None:
        rec["failed"] = "no parseable answer"  # scored as a normal (missed) prediction
        return pred, rec
    rec["diagnosis"] = diag
    if first_check is not None:
        rec["grounding_first"] = {k: first_check[k] for k in ("ok", "n_steps", "grounded_steps", "hallucinated", "unknown_ids")}
        rec["grounding"] = {k: last_check[k] for k in ("ok", "n_steps", "grounded_steps", "hallucinated", "unknown_ids", "errors", "warnings")}
    ft = diag["fault"]
    devs, ifs = [], []
    for l in diag["locations"]:
        if l["device"] not in devs:
            devs.append(l["device"])
        if l["iface"]:
            k = f"{l['device']}:{l['iface']}"
            if k not in ifs:
                ifs.append(k)
    if ft != "normal" and cfg.get("graph", True) and cfg["input"] == "evidence":
        gd, gi = rank_locations(inc, compiled["graph"], compiled["evidence"])
        devs += [d for d in gd if d not in devs]
        ifs += [i for i in gi if i not in ifs]
    pred.update(type=ft, layer=root_layer(ft) if ft != "normal" else "-",
                devices=devs[:5] if ft != "normal" else [], ifaces=ifs[:5] if ft != "normal" else [],
                evidence=sorted({i for s in diag["chain"] for i in s["evidence"]})[:8],
                detected=ft != "normal", t_detect=t_det if ft != "normal" else None,
                detect_by=describe(opener) if ft != "normal" else "",
                llm_layer=diag.get("layer"))
    return pred, rec


def load_verifier(spec):
    return _load_verifier(spec)


def tokens_of(rec):
    pt = sum(c.get("prompt_tokens") or 0 for c in rec.get("calls", []))
    ct = sum(c.get("completion_tokens") or 0 for c in rec.get("calls", []))
    return pt, ct


def dumps(x):
    return json.dumps(x, default=str)
