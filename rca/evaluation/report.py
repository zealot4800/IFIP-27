"""What an evaluation prints and writes: scores, grounding and cost figures, tables."""
import csv
import statistics



def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def llm_summary(recs, price_in=None, price_out=None):
    """Grounding, cost and robustness figures over one run's records."""
    called = [r for r in recs if r.get("calls")]
    out = {"incidents": len(recs), "llm_incidents": len(called)}
    if not called:
        return out
    pt = [sum(c.get("prompt_tokens") or 0 for c in r["calls"]) for r in called]
    ct = [sum(c.get("completion_tokens") or 0 for c in r["calls"]) for r in called]
    p1 = [r["calls"][0].get("prompt_tokens") or 0 for r in called]
    lat = [sum(c.get("latency_s") or 0 for c in r["calls"]) for r in called]
    rt = [(r.get("retrieval") or {}).get("timing_ms", {}).get("total") for r in called]
    out.update({
        "calls_per_incident": _mean([len(r["calls"]) for r in called]),
        "prompt_tokens_mean": _mean(pt), "prompt_tokens_median": statistics.median(pt),
        "prompt_tokens_max": max(pt), "first_prompt_tokens_mean": _mean(p1),
        "completion_tokens_mean": _mean(ct), "llm_latency_s_mean": _mean(lat),
        "llm_latency_s_median": statistics.median(lat), "retrieval_ms_mean": _mean(rt),
        "check_ms_mean": _mean([r.get("check_ms") for r in called]),
        "ground_rounds_mean": _mean([r.get("ground_rounds", 0) for r in called]),
        "parse_failures": sum(1 for r in called if r.get("failed")),
        "context_overflows": sum(1 for r in called if r.get("context_overflow")),
        "output_truncated": sum(1 for r in called if r.get("output_truncated")),
    })
    g = [r for r in called if r.get("grounding")]
    if g:
        steps = sum(r["grounding"]["n_steps"] for r in g)
        out["grounded_step_share"] = (sum(r["grounding"]["grounded_steps"] for r in g) / steps) if steps else None
        out["hallucination_rate"] = sum(r["grounding"]["hallucinated"] for r in g) / len(g)
        out["checker_pass_rate"] = sum(r["grounding"]["ok"] for r in g) / len(g)
        gf = [r["grounding_first"] for r in g]
        s1 = sum(x["n_steps"] for x in gf)
        out["grounded_step_share_first"] = (sum(x["grounded_steps"] for x in gf) / s1) if s1 else None
        out["hallucination_rate_first"] = sum(x["hallucinated"] for x in gf) / len(gf)
    if price_in is not None and price_out is not None:
        out["cost_per_incident_usd"] = _mean([a * price_in / 1e6 + b * price_out / 1e6 for a, b in zip(pt, ct)])
    return out


def retrieval_recall(recs, incs, kb):
    """Share of fault incidents whose retrieved knowledge (cases excluded / cases
    only) includes an entry tagged with the true cause. Uses labels for scoring only."""
    causes = {c["id"]: (c["partition"], set(c["causes"])) for c in kb.chunks}
    n = hit_kb = hit_case = 0
    for rec, inc in zip(recs, incs):
        r = rec.get("retrieval")
        if not r or inc.truth["type"] == "normal":
            continue
        n += 1
        tt = set(inc.truth["types"])
        hk = [causes.get(i, ("?", set())) for i, _ in r["hits"]]
        hit_kb += any(p != "case" and cs & tt for p, cs in hk)
        hit_case += any(p == "case" and cs & tt for p, cs in hk)
    return {"n": n, "kb_cause_recall": hit_kb / n if n else None,
            "case_cause_recall": hit_case / n if n else None}


def run_row(r):
    """Headline numbers of one run, for the mean and spread over runs."""
    llm = r.get("llm") or {}
    return {"type_accuracy": r["type_accuracy"], "type_macro_f1": r["type_macro_f1"],
            "layer_accuracy": r.get("layer_accuracy"),
            "device_top1": r.get("loc_strict", {}).get("device_top1"),
            "iface_top1": r.get("loc_strict", {}).get("iface_top1"),
            "detection_f1": r["detection"]["f1"],
            "grounded_step_share": llm.get("grounded_step_share"),
            "hallucination_rate": llm.get("hallucination_rate"),
            "prompt_tokens_mean": llm.get("prompt_tokens_mean")}


def fmt_scores(s):
    def pc(x):
        return "  n/a" if x is None else f"{100 * x:5.1f}"
    d = s.get("detection", {})
    ls, ll = s.get("loc_strict", {}), s.get("loc_link", {})
    lines = [
        f"== XLRCA, run 1  ({s['n']} incidents, {d.get('n_normal', 0)} normal)",
        f"  detection   P {pc(d.get('precision'))}  R {pc(d.get('recall'))}  "
        f"F1 {pc(d.get('f1'))}  false-alarm {pc(d.get('false_alarm_rate'))}  "
        f"median delay {d['delay_s_median']:.1f} s" if d.get("delay_s_median") is not None else
        f"  detection   P {pc(d.get('precision'))}  R {pc(d.get('recall'))}  "
        f"F1 {pc(d.get('f1'))}  false-alarm {pc(d.get('false_alarm_rate'))}  delay n/a",
        f"  diagnosis   type acc {pc(s.get('type_accuracy'))}  macro-F1 "
        f"{pc(s.get('type_macro_f1'))}  layer acc {pc(s.get('layer_accuracy'))}",
        f"  location    device top1 {pc(ls.get('device_top1'))} top3 {pc(ls.get('device_top3'))}"
        f"  iface top1 {pc(ls.get('iface_top1'))} top3 {pc(ls.get('iface_top3'))}  (strict)",
        f"              device top1 {pc(ll.get('device_top1'))} top3 {pc(ll.get('device_top3'))}"
        f"  iface top1 {pc(ll.get('iface_top1'))} top3 {pc(ll.get('iface_top3'))}  (either link end)",
    ]
    if s.get("groups"):
        lines.append("  groups      " + "  ".join(f"{g}: {pc(v['acc'])} (n={v['n']})"
                                                 for g, v in s["groups"].items()))
    return "\n".join(lines)


def _pct(v):
    return "n/a" if v is None else f"{100 * v:.1f}%"


def fmt_llm(s):
    def f(k, nd=0, pc=False):
        v = s.get(k)
        if v is None:
            return "n/a"
        return f"{100 * v:.1f}" if pc else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))
    lines = [f"  llm         {s.get('llm_incidents', 0)} of {s.get('incidents', 0)} incidents sent to the model; "
             f"tokens in {f('prompt_tokens_mean')} (median {f('prompt_tokens_median')}, max {f('prompt_tokens_max')}) "
             f"out {f('completion_tokens_mean')}; calls {f('calls_per_incident', 2)}; "
             f"model time {f('llm_latency_s_mean', 1)} s; retrieval {f('retrieval_ms_mean', 0)} ms"]
    if "grounded_step_share" in s:
        lines.append(f"  grounding   steps grounded {f('grounded_step_share', pc=True)} "
                     f"(first answer {f('grounded_step_share_first', pc=True)}); hallucination "
                     f"{f('hallucination_rate', pc=True)} (first {f('hallucination_rate_first', pc=True)}); "
                     f"checker pass {f('checker_pass_rate', pc=True)}")
    rr = s.get("retrieval_recall")
    if rr and rr.get("n"):
        lines.append(f"  retrieval   true cause in retrieved knowledge {_pct(rr['kb_cause_recall'])}, "
                     f"in retrieved past cases {_pct(rr['case_cause_recall'])} (n={rr['n']} fault incidents)")
    extra = []
    if s.get("parse_failures"):
        extra.append(f"{s['parse_failures']} unparseable answers")
    if s.get("output_truncated"):
        extra.append(f"{s['output_truncated']} answers hit the output cap (--num-predict)")
    if s.get("context_overflows"):
        extra.append(f"{s['context_overflows']} prompts hit num_ctx (server truncated them)")
    if "cost_per_incident_usd" in s:
        extra.append(f"cost ${s['cost_per_incident_usd']:.4f} per incident")
    if extra:
        lines.append("  notes       " + "; ".join(extra))
    return "\n".join(lines)


def fmt_runs(rows):
    def ms(key):
        v = [x[key] for x in rows if x.get(key) is not None]
        if not v:
            return "n/a"
        m = sum(v) / len(v)
        sd = (sum((x - m) ** 2 for x in v) / max(1, len(v) - 1)) ** 0.5
        return f"{100 * m:.1f} +/- {100 * sd:.1f}"
    return (f"  {len(rows)} runs    type acc {ms('type_accuracy')}  macro-F1 {ms('type_macro_f1')}  "
            f"device top1 {ms('device_top1')}  iface top1 {ms('iface_top1')}  "
            f"detection F1 {ms('detection_f1')}  grounded steps {ms('grounded_step_share')}")


def print_details(incs, preds, scores):
    """Accuracy per fault type, the common confusions, and detections that came too early."""
    print("Per-type accuracy")
    for t, x in scores["per_type"].items():
        print(f"  {t:24}{x['n']:4}{100 * x['acc']:8.0f}%")
    if scores["confusion"]:
        print("\nmost common confusions: " + ", ".join(f"{k} ({v})" for k, v in list(scores["confusion"].items())[:8]))
    # Detections before the fault was injected (or on normal incidents): which
    # record opened them, so leftover churn can be told from real early signs.
    early = [(i, p) for i, p in zip(incs, preds) if p["detected"] and p["t_detect"] < i.truth["t_inject"]]
    if early:
        print(f"\n{len(early)} detection(s) before injection")
        for i, p in early:
            print(f"  {i.id}  {i.truth['type']:22} {p['t_detect'] - i.truth['t_inject']:+6.1f} s  "
                  f"opened by {p['detect_by']}")


def _csv_row(inc, run, p, rec):
    tr, calls, g = inc.truth, rec["calls"], rec.get("grounding") or {}
    return {
        "incident": inc.id, "topology": inc.topology, "split": inc.split, "run": run,
        "true_type": "+".join(tr["types"]), "true_device": tr["device"], "true_iface": tr["interface"] or "",
        "transient": int(tr["transient"]), "composite": int(tr["composite"]),
        "pred_type": p["type"], "pred_layer": p["layer"],
        "pred_devices": " ".join(p["devices"][:3]), "pred_ifaces": " ".join(p["ifaces"][:3]),
        "detected": int(p["detected"]),
        "detect_delay_s": round(p["t_detect"] - tr["t_inject"], 1) if p["detected"] else "",
        "detect_by": p.get("detect_by", ""), "evidence_ids": " ".join(p["evidence"]),
        "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls),
        "completion_tokens": sum(c.get("completion_tokens") or 0 for c in calls),
        "llm_calls": len(calls), "llm_latency_s": round(sum(c.get("latency_s") or 0 for c in calls), 2),
        "grounded_steps": g.get("grounded_steps", ""), "chain_steps": g.get("n_steps", ""),
        "hallucinated": int(g["hallucinated"]) if g else "",
    }


def write_predictions(path, incs, runs):
    """One CSV row per incident and run."""
    rows = [_csv_row(i, k, p, rec) for k, run in enumerate(runs, 1) for i, (p, rec) in zip(incs, run)]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
