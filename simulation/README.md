# Software simulation

Writes labelled incidents in the testbed's file format from a model of the lab, so
the whole pipeline can be developed and tested without a network, root or Docker.

```sh
python -m simulation --topology t1-campus --count 60 --seed 1 --out data/sim/t1
python -m simulation --topology t2-leafspine --count 20 --types bgp_session_failure,mtu_mismatch --out data/sim/bgp
```

Run it from the repository root. `--transient-frac`, `--composite-frac` and
`--normal-frac` set the mix, `--baseline` and `--window` the timing. The same options
and seed always give the same bytes. An incident takes about 2 s to make.

| Module | What it does |
|---|---|
| `network.py` | The state of the network and its behaviour every 5 s: OSPF adjacencies, routes, BGP, ARP, VLANs, RSTP, flow tables, probes |
| `faults.py` | The 18 fault types: where each may be placed and what it changes |
| `telemetry.py` | Writes the model's state as the records the testbed's recorder and controller produce |
| `generate.py` | The command line, and the timeline of one incident |

**Use it to test code, never to report a number.** The model comes from the same
reading of the fault catalogue as the rules and the knowledge base, so high scores
on it are expected and say nothing about a real network.

Differences from a testbed recording: `label.json` has `"synthetic": true`, and its
`fix`, `inject_commands` and `revert_commands` are empty, because no command ran.
Topologies are read from `testbed/topologies/build/`.
