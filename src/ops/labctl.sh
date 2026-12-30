#!/bin/bash
# Runs the labs and records the dataset. Needs root, except for preflight, plan and status.
#
#   labctl.sh preflight              can the labs run on this machine?
#   labctl.sh deploy     t1|t2|t3    create the switches, start the containers, set the VLANs
#   labctl.sh destroy    t1|t2|t3    remove them
#   labctl.sh redeploy   t1|t2|t3    destroy, then deploy (the queue does this to an unhealthy lab)
#   labctl.sh health     t1|t2|t3 [--wait SECONDS]    OSPF, BGP and all probes
#   labctl.sh controller t1|t2|t3    run the OpenFlow controller (systemd: faultlab-ctrl@t1)
#   labctl.sh record     t1|t2|t3 --out DIR [--types FAULT ...]    a few incidents of your choice
#
# The full dataset, in the DATA folder of labs.conf:
#   labctl.sh plan                   fix which incidents will be recorded
#   labctl.sh queue      t1|t2|t3    record those that are missing (systemd: faultlab-queue@t1)
#   labctl.sh status                 how far it is
#   labctl.sh stop|pause|resume [t1|t2|t3]    after the current incident; without a lab, for all
set -euo pipefail
TESTBED="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# shellcheck source=labs.conf
source "$TESTBED/ops/labs.conf"
# A relative PYTHON (e.g. .venv/bin/python) would break once we cd into the build folder.
case "$PYTHON" in /*) ;; */*) PYTHON="$(cd "$(dirname "$PYTHON")" && pwd)/$(basename "$PYTHON")" ;; esac

usage() { sed -n '2,/^set /p' "$0" | sed '$d;s/^# \{0,1\}//'; exit 2; }

cmd="${1:-}"; short="${2:-}"
need_lab() {
  [ -n "$short" ] || { echo "usage: $0 $cmd t1|t2|t3" >&2; exit 2; }
  local v="LAB_$short" p="PORT_$short"
  TOPO="${!v:-}"; PORT="${!p:-}"
  [ -n "$TOPO" ] || { echo "unknown lab $short (see ops/labs.conf)" >&2; exit 2; }
  BUILD="$TESTBED/topologies/build/$TOPO"
  CTRL_LOG="$STATE/$TOPO/controller.jsonl"
}
export PYTHONDONTWRITEBYTECODE=1  # as root it would leave files that only root can remove
faultlab() { PYTHONPATH="$TESTBED" exec "$PYTHON" -m faultlab "$@"; }

bridges() { "$PYTHON" -c 'import json,sys; i=json.load(open(sys.argv[1]))
print(" ".join(n for n,d in i["nodes"].items() if d["kind"]=="switch"))' "$BUILD/inventory.json"; }
# Host-side interfaces of links that end on an OVS bridge. A bridge-to-bridge veth
# has both ends on the host, so destroy and del-br leave it behind and the next
# deploy fails with "interface ... already exists".
host_links() { "$PYTHON" -c 'import json,sys; n=json.load(open(sys.argv[1]))["nodes"]
print(" ".join(sorted(p for d in n.values() if d["kind"]=="switch" for p in d["ports"])))' "$BUILD/inventory.json"; }
destroy() {
  containerlab destroy -t "$TOPO.clab.yml" --cleanup || true
  for b in $(bridges); do ovs-vsctl --if-exists del-br "$b"; done
  for l in $(host_links); do
    if ip link show "$l" >/dev/null 2>&1; then ip link del "$l" && echo "removed leftover host link $l"; fi
  done
}
deploy() {
  CONTROLLER="tcp:127.0.0.1:$PORT" OVS_DPTYPE="$OVS_DPTYPE" sh ./ovs-pre.sh
  containerlab deploy -t "$TOPO.clab.yml" --timeout "$CLAB_TIMEOUT" --reconfigure
  sh ./ovs-post.sh
  echo "$TOPO deployed, bridges on controller port $PORT"
}

case "$cmd" in
  preflight)      exec "$PYTHON" "$TESTBED/ops/preflight.py" ;;
  plan|status)    faultlab "$cmd" --data "$DATA" ;;
  deploy|destroy) need_lab; cd "$BUILD"; "$cmd" ;;
  redeploy)       need_lab; cd "$BUILD"; destroy; deploy ;;
  health)         need_lab; shift 2; faultlab health "$TOPO" "$@" ;;
  controller)
    need_lab; mkdir -p "$STATE/$TOPO"
    FAULTLAB_CTRL_LOG="$CTRL_LOG" exec "$PYTHON" "$TESTBED/controller/run_controller.py" --port "$PORT" ;;
  record)
    need_lab; shift 2
    faultlab record "$TOPO" --ctrl-log "$CTRL_LOG" "$@" ;;
  queue)
    need_lab; shift 2
    # %q: the path may hold a quote (IFIP'27)
    # shellcheck disable=SC2086
    faultlab queue "$TOPO" --data "$DATA" --ctrl-log "$CTRL_LOG" --lock-dir "$STATE/locks" \
      --redeploy-cmd "$(printf '%q' "$TESTBED/ops/labctl.sh") redeploy $short" $QUEUE_EXTRA "$@" ;;
  stop|pause|resume)
    dir="$DATA"; if [ -n "$short" ]; then need_lab; dir="$DATA/$TOPO"; fi
    if [ "$cmd" = resume ]; then rm -f "$dir/PAUSE" "$dir/STOP"; echo "removed $dir/{PAUSE,STOP}"
    else touch "$dir/${cmd^^}"; echo "created $dir/${cmd^^} (the current incident finishes first)"; fi ;;
  *) usage ;;
esac
