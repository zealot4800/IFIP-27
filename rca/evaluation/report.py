"""What an evaluation prints, and the CSV with one line per answer."""
import csv
import statistics


def _pct(x):
    return "-" if x is None else f"{100 * x:.1f}"


def _row(name, s):
    d, exact = s["diagnosis"], s["location"]["exact"]
    cells = [s["n"], *map(_pct, (s["detection"]["recall"], s["detection"]["false_alarm_rate"], d["type_accuracy"],
                                 d["macro_f1"], d["layer_accuracy"], exact["device_top1"], exact["interface_top1"],
                                 s["grounding"]["final"]["grounded_steps"]))]
    return f"{name:18}" + "".join(f"{c:>10}" for c in cells)


def table(scores):
    """One line per split, then all of them together."""
    head = ("n", "detected", "false al.", "type", "macro-F1", "layer", "device", "interface", "grounded")
    lines = [f"{'split':18}" + "".join(f"{h:>10}" for h in head), "-" * 108]
    lines += [_row(name, s) for name, s in scores.items() if name != "all"]
    return "\n".join([*lines, "-" * 108, _row("all", scores["all"])])


def details(s):
    link, exact, g, r, c = s["location"]["link"], s["location"]["exact"], s["grounding"], s["retrieval"], s["cost"]
    d, delay = s["diagnosis"], s["detection"]["median_delay_s"]
    lines = [
        "In percent. detected: faults that opened an incident; false al.: normal incidents that did too;",
        "device, interface: the first place named is exactly where the fault was injected.", "",
        f"Location      either end of the link counts: device {_pct(link['device_top1'])}, interface "
        f"{_pct(link['interface_top1'])}; exact place in the top 3: device {_pct(exact['device_top3'])}, "
        f"interface {_pct(exact['interface_top3'])}",
        f"Cross-layer   type accuracy on faults rooted at L2 with symptoms at L3: {_pct(d['cross_layer_accuracy'])}",
        "Detection     median delay " + (f"{delay:.1f} s" if delay is not None else "-")
        + f"; {s['detection']['before_injection']} incident(s) opened before the injection",
        f"Grounding     supported steps {_pct(g['first']['grounded_steps'])} in the first answer, "
        f"{_pct(g['final']['grounded_steps'])} after correction; answers that invent something "
        f"{_pct(g['first']['hallucinated'])}, then {_pct(g['final']['hallucinated'])}",
        f"Retrieval     true cause in the retrieved knowledge {_pct(r['cause_in_knowledge'])}, in the past cases "
        f"{_pct(r['cause_in_past_cases'])}"]
    if c["incidents_asked"]:
        lines.append(f"Cost          {c['incidents_asked']} incidents reached the model: {c['tokens_in']:.0f} tokens in "
                     f"(at most {c['tokens_in_max']}), {c['tokens_out']:.0f} out, {c['calls']:.2f} calls, "
                     f"{c['model_s']:.1f} s model, {c['retrieval_ms'] / 1000:.1f} s retrieval each")
        lines += [f"Warning       {c[key]} {what}" for key, what in (
            ("no_valid_answer", "incident(s) got no valid answer and count as missed"),
            ("answers_cut_short", "answer(s) hit the output limit (MAX_ANSWER in rca/reasoning/llm.py)"),
            ("prompts_too_long", "prompt(s) did not fit the context window (--num-ctx)")) if c[key]]
    lines += ["", "Type accuracy per fault"]
    lines += [f"  {fault:24}{x['n']:5}{_pct(x['accuracy']):>8}" for fault, x in d["per_type"].items()]
    if d["confusions"]:
        lines += ["", "Most common confusions (truth -> answer)"]
        lines += [f"  {n:3} x {pair}" for pair, n in list(d["confusions"].items())[:8]]
    return "\n".join(lines)


def spread(runs):
    """Mean and standard deviation of the main figures over repeated runs."""
    figures = {"type": lambda s: s["diagnosis"]["type_accuracy"], "macro-F1": lambda s: s["diagnosis"]["macro_f1"],
               "device": lambda s: s["location"]["exact"]["device_top1"],
               "interface": lambda s: s["location"]["exact"]["interface_top1"],
               "grounded": lambda s: s["grounding"]["final"]["grounded_steps"]}
    parts = []
    for name, figure in figures.items():
        values = [figure(s["all"]) for s in runs]
        if None not in values:
            parts.append(f"{name} {_pct(statistics.mean(values))} +/- {_pct(statistics.stdev(values))}")
    return f"Over {len(runs)} runs  " + ", ".join(parts)


def _csv_row(run, inc, p, rec):
    truth, verdict = inc.truth, rec.get("grounding") or {}

    def total(key):
        return sum(c.get(key) or 0 for c in rec["calls"])
    return {
        "incident": inc.id, "topology": inc.topology, "split": inc.split, "run": run,
        "true_type": "+".join(truth["types"]), "true_device": truth["device"], "true_iface": truth["interface"] or "",
        "transient": int(truth["transient"]), "composite": int(truth["composite"]),
        "pred_type": p["type"], "pred_layer": p["layer"],
        "pred_devices": " ".join(p["devices"]), "pred_ifaces": " ".join(p["ifaces"]),
        "detected": int(p["detected"]),
        "detect_delay_s": round(p["t_detect"] - truth["t_inject"], 1) if p["detected"] else "",
        "detect_by": p["detect_by"],
        "prompt_tokens": total("prompt_tokens"), "completion_tokens": total("completion_tokens"),
        "llm_calls": len(rec["calls"]), "llm_latency_s": round(total("latency_s"), 2),
        "chain_steps": verdict.get("n_steps", ""), "grounded_steps": verdict.get("grounded_steps", ""),
        "hallucinated": int(verdict["hallucinated"]) if verdict else "",
    }


def write_csv(path, runs):
    rows = [_csv_row(k, *result) for k, results in enumerate(runs, 1) for result in results]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
