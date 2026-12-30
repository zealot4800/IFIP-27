"""XLRCA from end to end: a recorded incident in, a grounded diagnosis out.

    telemetry -> evidence compiler -> dependency graph -> escalating retrieval
              -> LLM reasoner <-> grounding checker -> diagnosis

`rca diagnose` runs it on one incident and `rca evaluate` on a dataset. Both take the
options below.
"""
import hashlib
import importlib
import json

from . import __version__
from .evidence import compile_incident
from .knowledge.kb import KB
from .knowledge.retrieve import EscalatingRetriever
from .knowledge.search import make_embedder, make_reranker
from .paths import KB_INDEX
from .reasoning.grounding import CHECKER_VERSION
from .reasoning.llm import DEFAULT_MODEL, make_llm
from .reasoning.prompt import PROMPT_VERSION
from .reasoning.reasoner import diagnose


def add_options(parser):
    g = parser.add_argument_group("model and retrieval")
    g.add_argument("--llm", default="ollama", choices=list(DEFAULT_MODEL),
                   help="who serves the model (default ollama); mock is a stand-in that needs no GPU")
    g.add_argument("--model", help="model name (default " + ", ".join(
        f"{model} for {kind}" for kind, model in DEFAULT_MODEL.items() if kind != "mock") + ")")
    g.add_argument("--llm-url", help="server address, if not the usual one (for Ollama also $OLLAMA_URL)")
    g.add_argument("--think", action="store_true", help="let Qwen3 think before it answers")
    g.add_argument("--num-ctx", type=int, default=32768, help="context window to ask Ollama for (default 32768)")
    g.add_argument("--embedder", default="ollama:bge-m3", help="ollama:MODEL, st:MODEL or none (default ollama:bge-m3)")
    g.add_argument("--reranker", default="st:BAAI/bge-reranker-v2-m3",
                   help="st:MODEL or none (default st:BAAI/bge-reranker-v2-m3)")
    g.add_argument("--device", help="cuda or cpu, for st: models (default: the GPU if there is one)")
    g.add_argument("--kb-index", default=KB_INDEX, help="knowledge-base index (default kb/index)")
    g.add_argument("--verifier", metavar="MODULE:FUNCTION", help="tries out the proposed fix; see rca/reasoning/reasoner.py")


class Pipeline:
    def __init__(self, options):
        self.kb = KB(options.kb_index)
        self.llm = make_llm(options.llm, options.llm_url, options.model, options.think, options.num_ctx)
        self.retriever = EscalatingRetriever(self.kb, make_embedder(options.embedder, options.device),
                                             make_reranker(options.reranker, options.device))
        self.verifier = _load_function(options.verifier)
        self.settings = {"llm": options.llm, "model": self.llm.model, "think": options.think,
                         "num_ctx": options.num_ctx, "embedder": options.embedder, "reranker": options.reranker,
                         "verifier": options.verifier, "knowledge_base": self.kb.digest,
                         "compiler": __version__, "prompt": PROMPT_VERSION, "checker": CHECKER_VERSION}

    @property
    def fingerprint(self):
        """Changes whenever a stored answer would no longer be the one this pipeline gives."""
        return hashlib.sha1(json.dumps(self.settings, sort_keys=True).encode()).hexdigest()[:12]

    def run(self, inc, seed=0):
        """(prediction, record): what gets scored, and everything that led to it."""
        return diagnose(inc, compile_incident(inc), self.llm, self.retriever, seed, self.verifier)


def _load_function(spec):
    if not spec:
        return None
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name or "verify")
