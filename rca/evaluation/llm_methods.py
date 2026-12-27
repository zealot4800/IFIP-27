"""LLM methods for the evaluation: the pipeline, its two LLM baselines and ablations.

Every method uses the same model, schema, temperature (0) and fault list, so
differences come from the pipeline.

  llm_direct      raw telemetry cut to the context window, topology, no retrieval,
                  no evidence compiler, no checker                (baseline)
  flat_rag        compiled evidence + graph, one mixed index (all partitions),
                  single-shot retrieval of 13 chunks, checker      (baseline)
  xlrca           the full pipeline: compiled evidence + graph, escalating
                  layer-aware retrieval (5 + 5 + 3 cases), checker with feedback
  ablations (remove one component):
  xlrca_nograph   no topology, no dependency-graph facts, no graph checks or fill
  xlrca_single    single-stage retrieval (stage 1 only, 10 chunks) + cases
  xlrca_nocases   no case memory (stages 1 and 2)
  xlrca_noground  checker measures but never sends an answer back
  xlrca_norag     no retrieval at all (evidence + graph only)

The twin-verification ablation needs the verifier hook (--verifier).

Each (method, incident, run) result is cached as JSON under
<llm-cache>/<method>/<incident>.r<run>.json with the prompt, the answers, token
counts and timings, so an interrupted evaluation resumes where it stopped.
"""
import hashlib
import json
import os
import statistics
import sys
import time

from .. import __version__
from ..reasoning.grounding import CHECKER_VERSION
from ..reasoning.reasoner import PROMPT_VERSION, diagnose, load_verifier

BASE = {"input": "evidence", "graph": True, "grounding": True, "ground_retries": 1,
        "verify_retries": 1, "max_records": 60, "chars_per_token": 2.0, "raw_mode": "stride",
        "reserve_tokens": 3072}

METHODS = {
    # LLM-direct cites raw telemetry lines, which makes long chains; 3 of 50 dev answers
    # hit the 2,048-token cap on Dec 25, so it gets 4,096 (and that much more room
    # is kept free of raw telemetry so prompt plus answer still fit in num_ctx).
    "llm_direct": {"input": "raw", "graph": False, "grounding": False, "retrieval": None,
                   "min_num_predict": 4096},
    "flat_rag": {"retrieval": "flat"},
    "xlrca": {"retrieval": "escalating"},
    "xlrca_nograph": {"retrieval": "escalating", "graph": False},
    "xlrca_single": {"retrieval": "single"},
    "xlrca_nocases": {"retrieval": "nocases"},
    "xlrca_noground": {"retrieval": "escalating", "grounding": False},
    "xlrca_norag": {"retrieval": None},
}
LLM_METHODS = set(METHODS)
TITLES = {"llm_direct": "LLM-direct (raw telemetry, no retrieval)",
          "flat_rag": "LLM + flat RAG", "xlrca": "Pipeline (escalating layer-aware RAG + grounding)",
          "xlrca_nograph": "Ablation: no dependency graph", "xlrca_single": "Ablation: single-stage retrieval",
          "xlrca_nocases": "Ablation: no case memory", "xlrca_noground": "Ablation: no grounding feedback",
          "xlrca_norag": "Ablation: no retrieval"}


def config(name, args):
    if name not in METHODS:
        raise SystemExit(f"unknown method {name!r}; LLM methods: {', '.join(METHODS)}")
    c = {**BASE, **METHODS[name], "name": name}
    c["ground_retries"] = args.ground_retries
    c["verify_retries"] = args.verify_retries
    c["chars_per_token"] = args.chars_per_token
    c["raw_mode"] = args.raw_mode
    c["num_ctx"] = args.num_ctx
    c["num_predict"] = max(args.num_predict, c.get("min_num_predict", 0))
    c["reserve_tokens"] = max(c["reserve_tokens"], c["num_predict"] + 1024)
    return c


class Resources:
    """Model clients and retrievers, created once and only when needed."""

    def __init__(self, args):
        self.a = args
        self._llm = self._kb = self._rr = None

    def llm(self):
        if self._llm is None:
            from ..reasoning.llm import make_llm
            think = {"on": True, "off": False, "unset": None}[self.a.think]
            self._llm = make_llm(self.a.llm, self.a.llm_url, self.a.model, num_ctx=self.a.num_ctx,
                                 think=think, api_key_env=self.a.api_key_env,
                                 num_predict=self.a.num_predict, hallucinate=self.a.mock_hallucinate)
        return self._llm

    def kb(self):
        if self._kb is None:
            from ..knowledge.embed import make_embedder, make_reranker
            from ..knowledge.kb import KB
            emb = make_embedder(self.a.embedder, self.a.embed_url or self.a.llm_url or "http://localhost:11434",
                                self.a.device)
            self._kb = KB(self.a.kb_index, emb)
            self._rr = make_reranker(self.a.reranker, self.a.device)
            if not any(c["partition"] == "case" for c in self._kb.chunks):
                print("  note: the knowledge-base index has no case memory "
                      "(build it with python -m rca kb build --cases-from ...)", file=sys.stderr)
        return self._kb

    def retriever(self, kind):
        if kind is None:
            return None
        from ..knowledge.retrieve import EscalatingRetriever, FlatRetriever
        kb = self.kb()
        if kind == "flat":
            return FlatRetriever(kb, self._rr, k=13)
        if kind == "single":
            return EscalatingRetriever(kb, self._rr, single_stage=True)
        if kind == "nocases":
            return EscalatingRetriever(kb, self._rr, use_cases=False)
        return EscalatingRetriever(kb, self._rr)


def _fingerprint(cfg, args, kb_meta):
    key = {"cfg": cfg, "llm": args.llm, "model": args.model, "url_kind": args.llm, "think": args.think,
           "num_ctx": args.num_ctx, "embedder": args.embedder, "reranker": args.reranker,
           "kb": kb_meta, "prompt": PROMPT_VERSION, "verifier": args.verifier,
           "mock_hallucinate": args.mock_hallucinate, "checker": CHECKER_VERSION,
           "compiler": __version__}
    return hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _kb_meta(args):
    p = os.path.join(args.kb_index, "meta.json")
    if os.path.exists(p):
        with open(p) as f:
            m = json.load(f)
        m["chunks_mtime"] = int(os.path.getmtime(os.path.join(args.kb_index, "chunks.jsonl")))
        return m
    return None


def run_method(name, incs, comps, args, res, log=print):
    """Return a list (one per run) of prediction lists, plus the records."""
    cfg = config(name, args)
    retr = res.retriever(cfg["retrieval"]) if cfg.get("retrieval") else None
    llm = res.llm()
    verifier = load_verifier(args.verifier)
    fp = _fingerprint(cfg, args, _kb_meta(args) if cfg.get("retrieval") else None)
    runs, recs_all = [], []
    for run in range(args.runs):
        preds, recs = [], []
        t0, n_new = time.time(), 0
        for k, (inc, comp) in enumerate(zip(incs, comps)):
            path = None
            if args.llm_cache:
                d = os.path.join(args.llm_cache, name)
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, f"{inc.id}.r{run}.json")
                if os.path.exists(path):
                    try:
                        with open(path) as f:
                            c = json.load(f)
                        if c.get("fingerprint") == fp:
                            preds.append(c["pred"])
                            recs.append(c["record"])
                            continue
                    except ValueError:
                        pass
            try:
                pred, rec = diagnose(inc, comp, cfg, llm, retr, seed=args.seed + run,
                                     threshold=args.threshold, verifier=verifier)
            except Exception as e:  # a dead server should stop the run, a bad answer should not
                if isinstance(e, (ConnectionError, OSError)) and not isinstance(e, FileNotFoundError):
                    raise SystemExit(f"{name}: cannot reach the model server ({e}); "
                                     "check --llm-url and that the model is pulled") from e
                raise
            n_new += 1
            preds.append(pred)
            recs.append(rec)
            if path:
                tmp = path + ".tmp"
                with open(tmp, "w") as f:
                    json.dump({"fingerprint": fp, "pred": pred, "record": rec}, f, default=str)
                os.replace(tmp, path)
            if n_new and (n_new % 10 == 0):
                log(f"  {name} run {run + 1}: {k + 1}/{len(incs)} incidents "
                    f"({(time.time() - t0) / n_new:.1f} s per new incident)")
        log(f"  {name} run {run + 1}/{args.runs}: {len(incs)} incidents, {n_new} new, "
            f"{time.time() - t0:.1f} s")
        runs.append(preds)
        recs_all.append(recs)
    return runs, recs_all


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


def f2(v):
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
        lines.append(f"  retrieval   true cause in retrieved knowledge {f2(rr['kb_cause_recall'])}, "
                     f"in retrieved past cases {f2(rr['case_cause_recall'])} (n={rr['n']} fault incidents)")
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


def add_args(ap):
    g = ap.add_argument_group("LLM methods (llm_direct, flat_rag, xlrca, xlrca_* ablations)")
    g.add_argument("--llm", default="ollama", help="ollama, openai or mock (default ollama)")
    g.add_argument("--llm-url", default=os.environ.get("OLLAMA_URL"),
                   help="model server base URL (default http://localhost:11434 for ollama)")
    g.add_argument("--model", default=None, help="model name (default qwen3:8b for ollama)")
    g.add_argument("--api-key-env", default="OPENAI_API_KEY", help="env variable with the API key (openai)")
    g.add_argument("--num-ctx", type=int, default=32768, help="context window to request (default 32768)")
    g.add_argument("--num-predict", type=int, default=2048, help="max output tokens (default 2048)")
    g.add_argument("--think", choices=["off", "on", "unset"], default="off",
                   help="Qwen3 thinking mode (default off)")
    g.add_argument("--runs", type=int, default=3, help="runs per configuration (default 3, seeds seed..seed+2)")
    g.add_argument("--kb-index", default=None, help="knowledge-base index folder (default kb/index)")
    g.add_argument("--embedder", default="ollama:bge-m3", help="ollama:MODEL, st:MODEL, hash or none")
    g.add_argument("--embed-url", default=None, help="Ollama URL for embeddings (default --llm-url)")
    g.add_argument("--reranker", default="st:BAAI/bge-reranker-v2-m3", help="st:MODEL or none")
    g.add_argument("--device", default=None, help="torch device for st: models (cuda, cpu)")
    g.add_argument("--ground-retries", type=int, default=1)
    g.add_argument("--verify-retries", type=int, default=1)
    g.add_argument("--verifier", default=None, help="module:function for twin verification of fixes")
    g.add_argument("--chars-per-token", type=float, default=2.0,
                   help="for cutting raw telemetry to the window (LLM-direct); JSON with numbers is ~2")
    g.add_argument("--raw-mode", choices=["stride", "head", "tail"], default="stride")
    g.add_argument("--llm-cache", default=None, help="folder for per-incident LLM results (default OUT/llm)")
    g.add_argument("--price-in", type=float, default=None, help="USD per million input tokens (API model)")
    g.add_argument("--price-out", type=float, default=None, help="USD per million output tokens")
    g.add_argument("--mock-hallucinate", action="store_true", help=argparse_hidden())


def argparse_hidden():
    import argparse
    return argparse.SUPPRESS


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


def csv_extra(rec, run):
    """Extra predictions.csv columns: run, tokens, calls, latency, grounding."""
    if rec is None:
        return [run + 1 if run is not None else "", "", "", "", "", "", "", ""]
    calls = rec.get("calls") or []
    g = rec.get("grounding") or {}
    return [run + 1, sum(c.get("prompt_tokens") or 0 for c in calls),
            sum(c.get("completion_tokens") or 0 for c in calls), len(calls),
            round(sum(c.get("latency_s") or 0 for c in calls), 2),
            g.get("grounded_steps", ""), g.get("n_steps", ""),
            int(g["hallucinated"]) if "hallucinated" in g else ""]


def retrieval_recall(recs, incs, kb):
    """Share of fault incidents whose retrieved knowledge (cases excluded / cases
    only) includes an entry tagged with the true cause. Uses labels for scoring only."""
    if kb is None:
        return None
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
