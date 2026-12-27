"""Our architecture: one incident folder in, a grounded root-cause diagnosis out.

  incident     the folder both environments write, and the topology inventory
  graph        cross-layer dependency graph, probe paths, location heuristic
  evidence     evidence compiler and detection
  baselines    rule-based expert system, XGBoost on aggregated counters
  knowledge    knowledge base, symptom keys, escalating layer-aware retrieval
  reasoning    prompts, model clients, the reasoner loop, the grounding checker
  evaluation   methods and ablations, metrics, the evaluation script

A component imports only from components listed above it.
"""
# The compiler's version. It is part of the evidence-cache and LLM-cache keys, so bump it
# only when compiled evidence changes: every cached model answer is then asked again.
__version__ = "0.3.0"
