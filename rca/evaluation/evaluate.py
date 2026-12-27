"""Score every method on the same incidents with the same metrics.

  python -m rca evaluate --data DATA_DIR [DATA_DIR ...] [--testbed PATH/testbed] \
      [--split dev] [--methods rules,xgb] [--train-data DIR ...] [--train-split train] \
      [--cv 5] [--out results/t1-dev]

LLM methods (rca.evaluation.llm_methods) run through the same script and report the same
metrics, plus grounding, tokens and latency:

  python -m rca evaluate --data DATA_DIR --methods rules,xgb,llm_direct,flat_rag,xlrca \
      --llm ollama --model qwen3:8b --runs 3 --out results/t1-dev

Without --train-data, XGBoost is scored by stratified k-fold cross-validation
on the evaluation incidents themselves (fine for the dev run, not for the
paper's test split). With --train-data it trains once on those incidents
(filtered by --train-split) and predicts the evaluation split.
"""
import argparse
import csv
import json
import os
import sys
import time
import warnings
from collections import Counter

from .. import __version__
from ..baselines.features import extract
from ..baselines.rules import classify
from ..baselines.xgb import XGBTypeModel, predict_one
from ..evidence import compiled_for
from ..incident import Incident, find_incidents
from ..paths import KB_INDEX, default_testbed
from . import llm_methods as LM
from .metrics import fmt, score


def load(paths, testbed, split, ref_seconds, skip_errors=True, log=print):
    dirs = find_incidents(paths)
    incs, skipped = [], Counter()
    for d in dirs:
        try:
            inc = Incident(d, testbed, ref_seconds=ref_seconds)
        except (OSError, ValueError, KeyError) as e:
            skipped[f"unreadable ({type(e).__name__})"] += 1
            log(f"  skip {d}: {e}")
            continue
        if split not in (None, "all") and inc.split != split:
            skipped[f"split {inc.split}"] += 1
            continue
        if skip_errors and inc.truth["inject_errors"]:
            skipped["injection failed"] += 1
            continue
        if not inc.samples:
            skipped["no samples"] += 1
            continue
        incs.append(inc)
    return incs, skipped


def xgb_cv(incs, feats, k, seed, log):
    from sklearn.model_selection import KFold, StratifiedKFold
    y = [i.truth["type"] for i in incs]
    k = max(2, min(k, len(incs)))
    splitter = StratifiedKFold(n_splits=k, shuffle=True, random_state=seed)
    preds = [None] * len(incs)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            folds = list(splitter.split(feats, y))
        except ValueError:
            folds = list(KFold(n_splits=k, shuffle=True, random_state=seed).split(feats))
    imps = Counter()
    for tr, te in folds:
        m = XGBTypeModel(seed=seed).fit([feats[i] for i in tr], [y[i] for i in tr])
        for i, p in zip(te, m.predict([feats[i] for i in te])):
            preds[i] = p
        for n, v in m.importances(30):
            imps[n] += v / len(folds)
    log(f"  xgboost: {len(folds)}-fold cross-validation on {len(incs)} incidents")
    return preds, imps.most_common(12)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rca evaluate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", nargs="+", required=True, help="dataset folder(s) of incidents")
    ap.add_argument("--testbed", nargs="+", default=None,
                    help="testbed folder (for topologies/build/<topo>/inventory.json)")
    ap.add_argument("--split", default="all", help="label split to evaluate (dev, test, ... or all)")
    ap.add_argument("--methods", default="rules,xgb")
    ap.add_argument("--train-data", nargs="*", default=None)
    ap.add_argument("--train-split", default="train")
    ap.add_argument("--cv", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--ref-seconds", type=float, default=20.0,
                    help="reference window at the start of each recording (default 20)")
    ap.add_argument("--threshold", type=float, default=0.6, help="detection threshold")
    ap.add_argument("--keep-inject-errors", action="store_true",
                    help="keep incidents whose injection failed (skipped by default)")
    ap.add_argument("--cache", default=None, help="folder for compiled evidence JSON")
    ap.add_argument("--out", default=None, help="write results.json and predictions.csv here")
    ap.add_argument("--quiet", action="store_true")
    LM.add_args(ap)
    a = ap.parse_args(argv)
    log = (lambda *x: None) if a.quiet else (lambda *x: print(*x, file=sys.stderr))
    testbed = a.testbed or default_testbed()
    methods = [m.strip() for m in a.methods.split(",") if m.strip()]

    t0 = time.time()
    incs, skipped = load(a.data, testbed, a.split, a.ref_seconds, not a.keep_inject_errors, log)
    log(f"loaded {len(incs)} incidents from {', '.join(a.data)}"
        + (f"; skipped {dict(skipped)}" if skipped else ""))
    if not incs:
        print("no incidents to evaluate", file=sys.stderr)
        return 1
    log("  types: " + ", ".join(f"{k} {v}" for k, v in sorted(Counter(i.truth['type'] for i in incs).items())))
    comp = [compiled_for(i, a.cache) for i in incs]
    log(f"  compiled evidence in {time.time() - t0:.1f} s "
        f"(mean {sum(len(c['evidence']) for c in comp) / len(comp):.1f} records per incident)")

    results, preds = {}, {}
    if "rules" in methods:
        preds["rules"] = [classify(i, c, a.threshold) for i, c in zip(incs, comp)]
    if "xgb" in methods and not a.train_data and len(incs) < 10:
        log("  xgboost skipped: cross-validation needs at least 10 incidents (or pass --train-data)")
        methods.remove("xgb")
    if "xgb" in methods:
        feats = [extract(i) for i in incs]
        if a.train_data:
            tr, sk = load(a.train_data, testbed, a.train_split, a.ref_seconds,
                          not a.keep_inject_errors, log)
            tr_ids = {i.id for i in tr}
            overlap = tr_ids & {i.id for i in incs}
            if overlap:
                log(f"  warning: {len(overlap)} incidents are in both train and eval sets")
            m = XGBTypeModel(seed=a.seed).fit([extract(i) for i in tr], [i.truth["type"] for i in tr])
            types = m.predict(feats)
            imps = m.importances(12)
            log(f"  xgboost: trained on {len(tr)} incidents (split {a.train_split})")
        else:
            types, imps = xgb_cv(incs, feats, a.cv, a.seed, log)
        preds["xgb"] = [predict_one(t, i, c) for t, i, c in zip(types, incs, comp)]
        results["xgb_top_features"] = imps

    llm_runs, llm_recs = {}, {}
    llm_methods = [m for m in methods if m in LM.LLM_METHODS]
    unknown = [m for m in methods if m not in LM.LLM_METHODS and m not in ("rules", "xgb")]
    if unknown:
        print(f"unknown methods: {', '.join(unknown)}", file=sys.stderr)
        return 1
    if llm_methods:
        if a.kb_index is None:
            a.kb_index = KB_INDEX
        if a.llm_cache is None and a.out:
            a.llm_cache = os.path.join(a.out, "llm")
        res = LM.Resources(a)
        for m in llm_methods:
            runs, recs = LM.run_method(m, incs, comp, a, res, log)
            llm_runs[m], llm_recs[m] = runs, recs
            preds[m] = runs[0]

    for m, P in preds.items():
        rows = [{"truth": i.truth, "pred": p, "inv": i.inv} for i, p in zip(incs, P)]
        s = score(rows)
        results[m] = s
        title = {"rules": "Rule-based expert system", "xgb": "XGBoost + graph heuristic",
                 **LM.TITLES}.get(m, m)
        print(fmt(title + (f", run 1 of {len(llm_runs[m])}" if m in llm_runs else ""), s))
        if m in llm_runs:
            s["llm"] = LM.llm_summary(llm_recs[m][0], a.price_in, a.price_out)
            s["llm"]["retrieval_recall"] = LM.retrieval_recall(llm_recs[m][0], incs, res._kb)
            print(LM.fmt_llm(s["llm"]))
            if len(llm_runs[m]) > 1:
                per = [s] + [score([{"truth": i.truth, "pred": p, "inv": i.inv} for i, p in zip(incs, R)])
                             for R in llm_runs[m][1:]]
                for k, r in enumerate(per[1:], 1):
                    r["llm"] = LM.llm_summary(llm_recs[m][k], a.price_in, a.price_out)
                s["runs"] = [LM.run_row(r) for r in per]
                print(LM.fmt_runs(s["runs"]))
        print()

    # per-type table (RQ3)
    types = sorted({i.truth["type"] for i in incs})
    hdr = f"{'fault type':24}{'n':>4}" + "".join(f"{m:>9}" for m in preds)
    print("Per-type accuracy\n" + hdr)
    for t in types:
        n = sum(1 for i in incs if i.truth["type"] == t)
        cells = "".join(f"{100 * results[m]['per_type'].get(t, {}).get('acc', 0):8.0f}%" for m in preds)
        print(f"{t:24}{n:4}{cells}")
    for m in preds:
        conf = results[m].get("confusion")
        if conf:
            print(f"\n{m} most common confusions: " + ", ".join(f"{k} ({v})" for k, v in list(conf.items())[:8]))
    # Detections before the fault was injected (or on normal incidents): which
    # record opened them, so leftover churn can be told from real early signs.
    for m, P in preds.items():
        early = [(i, p) for i, p in zip(incs, P) if p.get("detected") and p.get("t_detect")
                 and p["t_detect"] < i.truth["t_inject"]]
        if early:
            print(f"\n{m}: {len(early)} detection(s) before injection")
            for i, p in early:
                print(f"  {i.id}  {i.truth['type']:22} {p['t_detect'] - i.truth['t_inject']:+6.1f} s  "
                      f"opened by {p.get('detect_by') or '?'}")
    if results.get("xgb_top_features"):
        print("\nxgboost top features: " + ", ".join(f"{n} {v:.3f}" for n, v in results["xgb_top_features"]))

    if a.out:
        os.makedirs(a.out, exist_ok=True)
        meta = {"data": a.data, "split": a.split, "n": len(incs), "skipped": dict(skipped),
                "ref_seconds": a.ref_seconds, "threshold": a.threshold, "version": __version__,
                "train_data": a.train_data, "train_split": a.train_split if a.train_data else None,
                "cv": None if a.train_data else a.cv}
        if llm_runs:
            meta["llm"] = {"backend": a.llm, "model": a.model, "url": a.llm_url, "think": a.think,
                           "num_ctx": a.num_ctx, "runs": a.runs, "embedder": a.embedder,
                           "reranker": a.reranker, "kb_index": a.kb_index, "seed": a.seed,
                           "ground_retries": a.ground_retries, "verifier": a.verifier}
        with open(os.path.join(a.out, "results.json"), "w") as f:
            json.dump({"meta": meta, **results}, f, indent=1, default=str)
        with open(os.path.join(a.out, "predictions.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["incident", "topology", "split", "true_type", "true_device", "true_iface",
                        "transient", "composite", "method", "pred_type", "pred_layer",
                        "pred_devices", "pred_ifaces", "detected", "detect_delay_s", "rule",
                        "evidence_ids", "run", "prompt_tokens", "completion_tokens", "llm_calls",
                        "llm_latency_s", "grounded_steps", "chain_steps", "hallucinated",
                        "detect_by"])
            for m, P in preds.items():
                for run, RP in enumerate(llm_runs.get(m, [P])):
                    rr = llm_recs[m][run] if m in llm_recs else [None] * len(incs)
                    for i, p, rec in zip(incs, RP, rr):
                        tr = i.truth
                        w.writerow([i.id, i.topology, i.split, "+".join(tr["types"]), tr["device"],
                                    tr["interface"] or "", int(tr["transient"]), int(tr["composite"]),
                                    m, p["type"], p["layer"], " ".join(p["devices"][:3]),
                                    " ".join(p["ifaces"][:3]), int(p["detected"]),
                                    round(p["t_detect"] - tr["t_inject"], 1) if p.get("t_detect") else "",
                                    p.get("rule", ""), " ".join(p.get("evidence", []))]
                                   + LM.csv_extra(rec, run if m in llm_runs else None)
                                   + [p.get("detect_by", "")])
        log(f"wrote {a.out}/results.json and predictions.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
