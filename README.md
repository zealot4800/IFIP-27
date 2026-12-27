# Cross-layer root-cause analysis for networks

When a network breaks, the symptom usually shows at layer 3 (a lost OSPF
neighbour, an unreachable subnet) while the cause may sit at layer 2 (an MTU
mismatch, a one-way link). This repository holds our architecture for finding that
cause, and the two environments that produce incidents for it.

```text
   simulation/                      testbed/
   a software model                 FRR + Open vSwitch + os-ken,
   of the network                   run by Containerlab
             \                        /
              one folder per incident          label.json, samples.jsonl, controller.jsonl
                         |
                        rca/
     evidence compiler      raw telemetry -> a few layer-tagged records with IDs
     dependency graph       routes and sessions -> interfaces and cables
     retrieval              symptoms -> cross-layer links -> candidate causes (kb/)
     LLM reasoner           a causal chain in which every step cites evidence IDs
     grounding checker      sends back any step the cited records do not support
                         |
     fault type, location, causal chain, proposed fix
```

## The two environments

Both cover the same 18 L2/L3 fault types plus a normal class, on the same three
topologies, and write the same files. `rca/` reads either without knowing which.

| | [`simulation/`](simulation/README.md) | [`testbed/`](testbed/README.md) |
|---|---|---|
| What runs | A Python model of OSPF, BGP, ARP, VLANs, RSTP and the switch tables | Real FRR routers, Open vSwitch bridges and an os-ken controller, in containers on one Linux server |
| Needs | Python | Root, Docker, Containerlab, Open vSwitch |
| Time per incident | About 2 s | About 3 min |
| Use it for | Developing and testing code | Every reported result |

Scores on simulated incidents mean nothing: the model and the rules were written
from the same fault catalogue. The testbed is an emulated network. Its protocol
stacks and switch are real, its links are virtual, and it has no physical switches.

## Quick start

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[llm,testbed]"     # llm brings PyTorch, about 6 GB; without extras you still get
                                    # the simulation and the baselines

python -m simulation --topology t1-campus --count 20 --seed 1 --out data/sim/t1
python -m rca evaluate --data data/sim/t1 --methods rules --out results/sim
```

The full pipeline also needs [Ollama](https://ollama.com) running:

```sh
ollama pull qwen3:8b && ollama pull bge-m3
python -m rca kb build              # once per clone; writes kb/index
python -m rca evaluate --data data/sim/t1 --methods rules,xlrca --out results/sim-llm
```

To record real incidents, see [testbed/README.md](testbed/README.md) for one lab and
[testbed/ops/RUN.md](testbed/ops/RUN.md) for the full dataset.

## Layout

| Path | What it holds |
|---|---|
| `rca/` | The architecture, one package per component; `python -m rca --help` lists its commands |
| `simulation/` | The software simulation |
| `testbed/` | Topologies, os-ken controller, fault injection, recorder, run queue |
| `kb/` | Knowledge base: specifications, implementation notes, runbooks, cross-layer links; see [kb/README.md](kb/README.md) |
| `results/` | Scores and cached model answers from `python -m rca evaluate` (not in git) |
| `data/` | Recorded and simulated incidents (not in git) |
