# Testbed: Open vSwitch, FRR and os-ken

Injects a fault into a running network, records what every device reports, reverts the
fault, and saves the result as a labelled incident. FRR routers do layer 3, Open vSwitch
does layer 2 under an os-ken (OpenFlow) controller, and Containerlab runs it all on one
Linux server. The switches use the kernel's Open vSwitch datapath.

Run every command below from this folder. `../.venv` needs the `testbed` extra
(`pip install -e ".[testbed]"` in the repository root).

## Layout

| Path | What it is |
|---|---|
| `topologies/specs.py` | The three topologies as small Python specs |
| `topologies/build.py` | Generates Containerlab files, FRR configs, OVS scripts and `inventory.json` |
| `topologies/build/<name>/` | The generated files. Run `build.py` again after any change to `specs.py` |
| `controller/` | os-ken app: forwarding through OVS NORMAL, plus port events, counters, flows and LLDP as JSON lines |
| `faultlab/faults.py` | The fault catalogue: pick a target, inject, revert |
| `faultlab/record.py`, `runner.py` | Recorder (every 5 s), health check, the incident loop |
| `faultlab/queue.py` | The run queue for the full dataset |
| `faultlab/summarize.py` | Checks that each recorded incident shows its fault |
| `ops/` | `labctl.sh`, settings, dataset plan, systemd units, self-test; see [ops/RUN.md](ops/RUN.md) |
| `localtest/netns_lab.py` | Runs a topology in plain network namespaces, without Docker |

## Topologies

- **T1 campus:** 4 FRR routers (OSPF area 0, /31 links), 4 OVS access switches with VLANs
  10 to 40, 12 hosts. acc2 and acc4 hang off acc1 and acc3 over two trunks each, so RSTP
  blocks one and the L2 loop fault has somewhere to happen.
- **T2 leaf-spine:** 2 spines, 4 leaves (OSPF underlay), OVS rack switches under three of
  the leaves, 6 hosts, and eBGP from leaf4 to an external router (AS 65200).
- **T3 enterprise (held out):** 10 routers in a partial mesh, 4 OVS site switches, 8 hosts.
  Use it for the held-out test only.

Each VLAN gets its own router port, so no 802.1Q subinterfaces are needed. OSPF hello and
dead times are 2 and 8 s (`specs.py`), so faults show within the 120 s window.

## Run one lab

Needs root, Docker, Containerlab, Open vSwitch with its kernel module, `sch_netem`, and
`arping`, `traceroute`, `nft`, `iptables` and `tc` on the host. `preflight` checks all of it.

```sh
sudo ops/labctl.sh preflight
sudo ops/labctl.sh controller t1            # os-ken; leave it running in its own terminal

sudo ops/labctl.sh deploy t1                # bridges, containers, VLANs
sudo ops/labctl.sh health t1                # every OSPF and BGP session up, no probe loss

sudo ../.venv/bin/python -m faultlab --inv topologies/build/t1-campus/inventory.json \
     --ctrl-log /var/tmp/faultlab/t1-campus/controller.jsonl \
     run --count 5 --seed 1 --out ../data/try
../.venv/bin/python -m faultlab.summarize ../data/try

sudo ops/labctl.sh destroy t1
```

`t1`, `t2` and `t3` use different names and ports, so they can run side by side.
`python -m faultlab --inv ... list` prints the fault types, and `pick TYPE` shows where a
fault would go without injecting it.

## Run it without Docker

For developing the testbed itself on a laptop. Uses network namespaces and, with
`OVS_DPTYPE=netdev`, OVS's userspace datapath, so it needs no Open vSwitch kernel module.

```sh
sudo apt install frr openvswitch-switch iproute2 iputils-ping traceroute iperf3 nftables arping
sudo /usr/share/openvswitch/scripts/ovs-ctl start
sudo OVS_DPTYPE=netdev ../.venv/bin/python localtest/netns_lab.py up topologies/build/t1-campus
sudo ../.venv/bin/python controller/run_controller.py &
sudo ../.venv/bin/python -m faultlab --inv topologies/build/t1-campus/inventory.json --backend netns \
     run --types mtu_mismatch --count 1 --baseline 20 --window 45 --out /var/tmp/faultlab/try
sudo ../.venv/bin/python localtest/netns_lab.py down topologies/build/t1-campus
```

## The incident loop

Health check, 60 s baseline plus up to 10 s of random jitter, inject one fault with random
location and severity, 120 s fault window, revert, health check again. Transient faults
clear themselves after 20 to 40 s (`--transient-frac`); `--composite-frac` adds a second
fault. The loop stops if the lab does not heal. One incident takes about 3 minutes.

Each incident is a folder with `label.json` (the ground truth), `samples.jsonl` (what every
device reports, every 5 s) and `controller.jsonl` (the controller's stream). The revert
commands in `label.json` are the ground truth for the fix.

## Fault catalogue

"Evidence" is what moved in the fault window in the first tests (Dec 23, network namespaces).

| Fault | Root to symptom | Evidence |
|---|---|---|
| link_down | L2 to L3 | Routes reconverge, OSPF log; OVS port events on trunks |
| link_flap | L2 to L3 | Adjacency churn, over 120 FRR log lines; port events on a trunk |
| degraded_link | L2 to L3 | Probe loss that comes and goes. A corrupted OSPF packet can make FRR log a wrong area ID, which looks like `ospf_area_mismatch` (seen on the server) |
| unidirectional_link | L2 to L3 | OSPF stuck in Init on one side, probe loss. On a trunk: receive collapse, MAC moves |
| mtu_mismatch | L2 to L3 | OSPF ExStart/Exchange; the FRR log names both MTUs |
| vlan_mismatch | L2 to L3 | One VLAN's hosts lose their gateway |
| l2_loop | L2 | Heavy probe loss; healed 10 s after RSTP came back. T1 only: it needs redundant trunks |
| bad_flow_rule | L2/L3 to L3 | Loss to one host; a drop flow in `flow_stats` |
| ip_subnet_mismatch | L3 | Adjacency lost, routes change |
| duplicate_ip | L3 | Router and host ARP caches flip to the impostor's MAC (recordings from Dec 25 on) |
| wrong_arp_entry | L3 | Loss to one host; a bad entry in the router's ARP table |
| ospf_timer_mismatch | L3 | Adjacency lost; the FRR log shows the mismatch |
| ospf_area_mismatch | L3 | Adjacency lost; the FRR log shows the mismatch |
| bgp_session_failure | L3 | Session down, external prefixes withdrawn. T2 only: it needs an external peer |
| static_route_blackhole | L3 | Loss to one subnet, a new route |
| routing_loop | L3 | Loss; traceroute loops |
| acl_drop | L3 | Selective loss (some variants also block OSPF or BGP) |
| wrong_default_gateway | L3 | One host loses everything outside its subnet |
| normal | none | Quiet |

**Status:** under Containerlab, all 18 types have been recorded: 832
incidents by Dec 27, 13:17, with no failed injection. One incident did not heal by itself;
the others were healthy again within 13 s of the revert.

## Known limits

- **Blocked trunks:** a fault on the trunk that RSTP blocks would carry no traffic, so
  targets are chosen from forwarding trunks only. LLDP also sees only those.
- **One-way link on a switch port** needs the kernel datapath. With `OVS_DPTYPE=netdev` the
  fault is placed on router ports only.
- **Hosts run no LLDP,** so the controller's LLDP view covers switch-to-switch links only.
- **Containers only:** there are no physical switches, so hardware behaviour such as optics,
  ASIC tables or line-rate congestion is out of scope.
