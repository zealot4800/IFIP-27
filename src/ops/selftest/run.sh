#!/bin/bash
# Dry run of the queue against a fake lab (no Docker, OVS or FRR touched):
# plan, 4 quick incidents, a kill -9 mid-incident and the resume after it.
#   bash ops/selftest/run.sh        (no sudo needed; writes only under /tmp)
set -u
TB="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
W=$(mktemp -d /tmp/faultlab-selftest.XXXX); export FAKE_DIR=$W/fake
F="python3 $TB/ops/selftest/fakelab.py $TB"
C="run --data $W/data --lock-dir $W/locks --baseline 0.5 --window 2 --interval 0.5 --jitter 0 --guard-poll 1 --gpu-guard-mb 0 --topology t1-campus --splits dev test_seen normal"
$F plan --plan "$TB/ops/plan-full.json" --data "$W/data" | tail -1
$F $C --limit 2 > "$W/a.log" 2>&1 || { echo "FAIL: first run"; cat "$W/a.log"; exit 1; }
$F $C --limit 3 > "$W/b.log" 2>&1 & P=$!; sleep 2; kill -9 $P; wait $P 2>/dev/null
$F $C --limit 2 > "$W/c.log" 2>&1 || { echo "FAIL: resume"; cat "$W/c.log"; exit 1; }
n=$(find "$W/data/t1-campus" -maxdepth 2 -name label.json | wc -l)
grep -q "unfinished incident" "$W/c.log" && [ "$n" -eq 4 ] && echo "selftest ok: 4 incidents, crash recovered ($W)" \
  || { echo "FAIL: expected 4 incidents and a recovery, got $n"; cat "$W/c.log"; exit 1; }
