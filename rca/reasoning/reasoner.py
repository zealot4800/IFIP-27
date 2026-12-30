"""The reasoner: one incident in, a grounded diagnosis out.

  1. The incident opens when an evidence record crosses the detection threshold. A quiet
     incident is normal and never reaches the model.
  2. Escalating retrieval (rca/knowledge/retrieve.py).
  3. The model answers with a JSON diagnosis: a causal chain whose steps cite evidence IDs,
     the fault type, ranked locations, the fix and the checks to make after it.
  4. The grounding checker (rca/reasoning/grounding.py) sends a failing answer back with its
     reasons, at most GROUND_RETRIES times.
  5. Optionally a verifier (--verifier module:function) tries the fix, for example on a twin
     of the network, and a failure goes back to the model as well:

         def verify(incident, compiled, diagnosis) -> {"ok": bool, "reason": str}
"""
import time

from ..evidence import describe, opening_record
from ..graph import rank_locations
from ..incident import CATALOGUE, root_layer
from .grounding import check
from .llm import diagnosis_schema, parse_json
from .prompt import build_messages

GROUND_RETRIES = 1
VERIFY_RETRIES = 1

NOT_JSON = "That was not a valid JSON object. Answer again with only the JSON object."
NOT_GROUNDED = ("The grounding checker rejected the answer:\n- {}\nCorrect these problems and answer again with the "
                "complete JSON object. Cite only IDs from the evidence list; every step needs at least one.")
NOT_VERIFIED = ("The proposed fix failed verification on the twin: {}\nRevise the diagnosis and the fix, and answer "
                "again with the complete JSON object.")


def diagnose(inc, compiled, llm, retriever, seed=0, verifier=None):
    """(prediction, record): what gets scored, and everything that led to it."""
    record = {"incident": inc.id, "seed": seed, "calls": [], "corrections": 0}
    opener = opening_record(compiled["evidence"])
    if opener is None:
        return _prediction(None, inc, compiled, None), {**record, "skipped": "no evidence above the threshold"}

    started = time.time()
    retrieved = retriever.retrieve(inc, compiled)
    record["retrieval"] = {"hits": [(h["id"], h["stage"]) for h in retrieved["hits"]],
                           "links": [l["symptom"] for l in retrieved["links"]], "ms": retrieved["ms"]}
    messages = build_messages(inc, compiled, retrieved)
    diagnosis, verdicts = None, []
    tries = {"json": 1, "grounding": GROUND_RETRIES, "verification": VERIFY_RETRIES if verifier else 0}

    def send_back(reason, message):
        """Ask again, unless this kind of problem has used up its tries."""
        if not tries[reason]:
            return False
        tries[reason] -= 1
        messages.append({"role": "user", "content": message})
        return True

    while True:
        answer, error = _ask(llm, messages, seed, record)
        if answer is None:
            record.setdefault("parse_errors", []).append(error)
            if send_back("json", NOT_JSON):
                continue
            break
        diagnosis = normalise(answer)
        verdicts.append(check(diagnosis, compiled, inc.inv))
        if not verdicts[-1]["ok"] and send_back("grounding", NOT_GROUNDED.format("\n- ".join(verdicts[-1]["errors"]))):
            record["corrections"] += 1
            continue
        if diagnosis["fault"] != "normal" and tries["verification"]:
            result = verifier(inc, compiled, diagnosis)
            record.setdefault("verification", []).append(result)
            if not result["ok"] and send_back("verification", NOT_VERIFIED.format(result.get("reason", "no reason given"))):
                continue
        break

    record.update(seconds=round(time.time() - started, 3), messages=messages, diagnosis=diagnosis)
    if verdicts:
        record["grounding_first"], record["grounding"] = _summary(verdicts[0]), _summary(verdicts[-1])
    return _prediction(diagnosis, inc, compiled, opener), record


def _ask(llm, messages, seed, record):
    """One model call. Returns (the parsed answer or None, error) and logs the call."""
    reply = llm.chat(messages, schema=diagnosis_schema(), seed=seed)
    messages.append({"role": "assistant", "content": reply.pop("content")})
    record["calls"].append(reply)
    return parse_json(messages[-1]["content"])


def _summary(verdict):
    return {k: v for k, v in verdict.items() if k != "steps"}


def normalise(answer):
    """The model's answer with every field present and of the expected type."""
    chain = []
    for step in answer.get("chain") or []:
        if isinstance(step, dict):
            cited = step.get("evidence") or []
            chain.append({"step": str(step.get("step", "")),
                          "evidence": [str(i) for i in (cited if isinstance(cited, list) else [cited])]})
    fault = str(answer.get("fault", "")).strip()
    return {"fault": fault if fault in CATALOGUE else "normal",
            "layer": answer.get("layer"),
            "chain": chain,
            "locations": [{"device": str(l["device"]).strip(), "iface": str(l.get("iface") or "").strip()}
                          for l in answer.get("locations") or [] if isinstance(l, dict) and l.get("device")][:3],
            "fix": [str(x) for x in answer.get("fix") or []],
            "checks": [str(x) for x in answer.get("checks") or []]}


def _prediction(diagnosis, inc, compiled, opener):
    """What rca/evaluation/metrics.py scores. The model's locations come first; the graph
    heuristic fills the rest of the list. No answer counts as normal, a missed fault."""
    if diagnosis is None or diagnosis["fault"] == "normal":
        return {"type": "normal", "layer": "-", "devices": [], "ifaces": [], "detected": False,
                "t_detect": None, "detect_by": ""}
    devices, ifaces = rank_locations(inc, compiled["graph"], compiled["evidence"])
    named = diagnosis["locations"]
    devices = [l["device"] for l in named] + devices
    ifaces = [f"{l['device']}:{l['iface']}" for l in named if l["iface"]] + ifaces
    return {"type": diagnosis["fault"], "layer": root_layer(diagnosis["fault"]),
            "devices": list(dict.fromkeys(devices))[:3], "ifaces": list(dict.fromkeys(ifaces))[:3],
            "detected": True, "t_detect": opener["t_first"], "detect_by": describe(opener)}
