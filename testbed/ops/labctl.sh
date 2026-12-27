#!/bin/bash
# Lab and queue control for the full dataset run.
#
#   labctl.sh preflight            tools, kernel modules, names and ports for parallel labs
#   labctl.sh plan                 write the manifests (once, before recording)
#   labctl.sh deploy   t1|t2|t3    OVS bridges, containerlab deploy, VLANs
#   labctl.sh destroy  t1|t2|t3    containerlab destroy and remove this lab's bridges
#   labctl.sh redeploy t1|t2|t3    destroy, then deploy (the queue calls this when unhealthy)
#   labctl.sh health   t1|t2|t3
#   labctl.sh controller t1|t2|t3  run os-ken for that lab (systemd faultlab-ctrl@)
#   labctl.sh queue    t1|t2|t3 [extra queue options]   (systemd faultlab-queue@)
#   labctl.sh status
#   labctl.sh stop|pause|resume [t1|t2|t3]   STOP / PAUSE files (no lab name: all labs)
set -euo pipefail
TESTBED="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# shellcheck source=labs.conf
source "$TESTBED/ops/labs.conf"
# A relative PYTHON (e.g. .venv/bin/python) would break once we cd into the build folder.
case "$PYTHON" in /*) ;; */*) PYTHON="$(cd "$(dirname "$PYTHON")" && pwd)/$(basename "$PYTHON")" ;; esac

cmd="${1:-}"; short="${2:-}"
need_lab() {
  [ -n "$short" ] || { echo "usage: $0 $cmd t1|t2|t3" >&2; exit 2; }
  local v="LAB_$short" p="PORT_$short"
  TOPO="${!v:-}"; PORT="${!p:-}"
  [ -n "$TOPO" ] || { echo "unknown lab $short (see ops/labs.conf)" >&2; exit 2; }
  BUILD="$TESTBED/topologies/build/$TOPO"
  CTRL_LOG="$STATE/$TOPO/controller.jsonl"
}
bridges() { "$PYTHON" -c 'import json,sys; i=json.load(open(sys.argv[1]))
print(" ".join(n for n,d in i["nodes"].items() if d["kind"]=="switch"))' "$BUILD/inventory.json"; }
# Host-side interfaces of links that end on an OVS bridge. A bridge-to-bridge veth
# has both ends on the host, so destroy and del-br leave it behind and the next
# deploy fails with "interface ... already exists".
host_links() { "$PYTHON" -c 'import sys,yaml; t=yaml.safe_load(open(sys.argv[1]))["topology"]
br={n for n,d in t["nodes"].items() if d.get("kind")=="ovs-bridge"}
print(" ".join(sorted({e.split(":",1)[1] for l in t.get("links",[]) for e in l["endpoints"] if e.split(":",1)[0] in br})))' "$TOPO.clab.yml"; }

case "$cmd" in
  preflight)
    exec "$PYTHON" "$TESTBED/ops/preflight.py" "$TESTBED" ;;
  plan)
    cd "$TESTBED"; exec "$PYTHON" -m faultlab.queue plan --plan "$PLAN" --data "$DATA" ;;
  deploy|redeploy|destroy)
    need_lab; cd "$BUILD"
    if [ "$cmd" != deploy ]; then
      containerlab destroy -t "$TOPO.clab.yml" --cleanup || true
      for b in $(bridges); do ovs-vsctl --if-exists del-br "$b"; done
      for l in $(host_links); do
        if ip link show "$l" >/dev/null 2>&1; then ip link del "$l" && echo "removed leftover host link $l"; fi
      done
    fi
    if [ "$cmd" != destroy ]; then
      CONTROLLER="tcp:127.0.0.1:$PORT" OVS_DPTYPE="$OVS_DPTYPE" sh ./ovs-pre.sh
      containerlab deploy -t "$TOPO.clab.yml" --timeout "$CLAB_TIMEOUT" --reconfigure
      sh ./ovs-post.sh
      echo "$TOPO deployed, bridges on controller port $PORT"
    fi ;;
  health)
    need_lab; cd "$TESTBED"
    exec "$PYTHON" -m faultlab --inv "$BUILD/inventory.json" --backend clab --ctrl-log "$CTRL_LOG" health ;;
  controller)
    need_lab; mkdir -p "$STATE/$TOPO"; cd "$TESTBED"
    FAULTLAB_CTRL_LOG="$CTRL_LOG" exec "$PYTHON" controller/run_controller.py --port "$PORT" ;;
  queue)
    need_lab; shift 2; cd "$TESTBED"
    # shellcheck disable=SC2086
    exec "$PYTHON" -m faultlab.queue run --data "$DATA" --topology "$TOPO" --backend clab \
      --ctrl-log "$CTRL_LOG" --lock-dir "$STATE/locks" \
      --redeploy-cmd "$(printf '%q' "$TESTBED/ops/labctl.sh") redeploy $short" $QUEUE_EXTRA "$@" ;;  # %q: the path may hold a quote (IFIP'27)
  status)
    cd "$TESTBED"; exec "$PYTHON" -m faultlab.queue status --data "$DATA" ${short:+--types} ;;
  stop|pause|resume)
    f=STOP; [ "$cmd" = stop ] || f=PAUSE
    dir="$DATA"; if [ -n "$short" ]; then need_lab; dir="$DATA/$TOPO"; fi
    if [ "$cmd" = resume ]; then rm -f "$dir/PAUSE" "$dir/STOP"; echo "removed $dir/{PAUSE,STOP}"
    else touch "$dir/$f"; echo "created $dir/$f (the current incident finishes first)"; fi ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
