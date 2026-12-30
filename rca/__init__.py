"""XLRCA, cross-layer root-cause analysis: a recorded incident in, a grounded diagnosis out.

  incident     the folder the testbed writes, and the topology it was recorded on
  graph        cross-layer dependency graph, probe paths, location heuristic
  evidence     evidence compiler and detection
  knowledge    knowledge base, symptom keys, escalating layer-aware retrieval
  reasoning    prompt, model clients, the reasoner's loop, the grounding checker
  pipeline     all of the above in one object
  diagnose     the pipeline on one incident
  evaluation   the pipeline on a dataset, with the scores

A component imports only from those listed above it.
"""
# Version of the evidence and the graph. It is part of the key of every stored answer:
# change it whenever compile_incident gives a different result.
__version__ = "0.4.0"
