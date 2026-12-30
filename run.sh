#!/bin/bash
# XLRCA from end to end. Run it as yourself: it asks for sudo where a lab needs root.
#
#   ./run.sh all                    everything below up to the scores: setup, then evaluate
#   ./run.sh setup                  once: Python packages and models (about 15 GB)
#   ./run.sh evaluate               score XLRCA on all recorded test incidents (1 to 2 hours)
#   ./run.sh evaluate --limit 20    a quick look: 20 of them (about 3 minutes)
#   ./run.sh diagnose INCIDENT      one incident, for example data/full/t2-leafspine/t2-test_seen-0004
#   ./run.sh demo t2 link_down      live: break a lab, record it, diagnose it (about 4 minutes)
#   ./run.sh faults                 the faults a demo can inject; the labs are t1, t2 and t3
#
# Recording the dataset, data/full (about 18 incidents an hour):
#   ./run.sh record                 record what is missing, in the background
#   ./run.sh status                 how far it is, and what else is ready
#   ./run.sh pause | resume | stop  after the current incident
#
# Scores go to results/<model>/. An evaluation or a recording that was stopped goes on where it
# was when you start it again.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
PY=.venv/bin/python
LABCTL=src/ops/labctl.sh
DATA=data/full
DEMO=data/demo
OLLAMA_MODELS=(qwen3:8b bge-m3)
RERANKER=BAAI/bge-reranker-v2-m3

say() { printf '\n== %s\n' "$*"; }
fail() { echo "$*" >&2; exit 1; }
need_setup() { "$PY" -c 'import rca, numpy' 2>/dev/null || fail "Run ./run.sh setup first."; }
need_ollama() { ollama list >/dev/null 2>&1 || fail "Ollama is not running. Install or start it: https://ollama.com/download"; }

# ---------------------------------------------------------------- setup
setup() {
  need_ollama
  say "Python packages, into .venv (the first time this takes a few minutes)"
  [ -x "$PY" ] || python3 -m venv .venv || fail "Install python3-venv first: sudo apt install python3-venv"
  "$PY" -m pip install -qq --disable-pip-version-check -e .
  say "Models"
  for model in "${OLLAMA_MODELS[@]}"; do
    ollama show "$model" >/dev/null 2>&1 || ollama pull "$model"
    echo "  $model"
  done
  "$PY" - "$RERANKER" <<'PY'
import sys
from huggingface_hub import snapshot_download
snapshot_download(sys.argv[1], allow_patterns=["*.json", "*.model", "*.safetensors"])
print(" ", sys.argv[1])
PY
  say "Self-test of the recording"
  "$PY" src/ops/selftest.py | grep -E '^  (ok|FAIL)|self-test'
}

# ---------------------------------------------------------------- diagnosis
# The past cases in the knowledge base are the dev incidents recorded so far. It takes a second or
# two and is done every time, because the sources and the recorded incidents can change.
build_kb() { "$PY" -m rca kb build --cases-from "$DATA"; }

evaluate() {
  need_setup; need_ollama
  say "Knowledge base"; build_kb
  say "XLRCA on the test incidents"; "$PY" -m rca evaluate --data "$DATA" "$@"
}

diagnose() {
  need_setup; need_ollama
  build_kb >/dev/null
  "$PY" -m rca diagnose "$@"
}

# ---------------------------------------------------------------- the labs
# The controllers and the recording run as systemd services, which have to know this folder.
install_services() {
  if ! grep -qxF "TESTBED=$PWD/src" /etc/faultlab/faultlab.env 2>/dev/null; then
    say "Installing the services of the labs"
    sudo src/ops/install-units.sh
    sudo systemctl try-restart 'faultlab-ctrl@*'
  fi
}

need_lab() {
  systemctl is-active -q "faultlab-ctrl@$1" || { install_services; sudo systemctl start "faultlab-ctrl@$1"; }
  sudo "$LABCTL" health "$1" && return
  say "Deploying $1"
  sudo "$LABCTL" redeploy "$1"
  sudo "$LABCTL" health "$1" --wait 300
}

# A demo and the recording of the dataset must not overlap: each would record the other's faults.
recording() { [ -n "$(systemctl list-units -q --state=active,activating,deactivating 'faultlab-queue@*')" ]; }
demo_running() { pgrep -f 'm faultlab record' >/dev/null; }

faults() { need_setup; PYTHONPATH=src "$PY" -m faultlab list; }

demo() {
  local lab="${1:-t2}" fault="${2:-link_down}" started incident
  need_setup; need_ollama
  [[ "$lab" =~ ^t[123]$ ]] || fail "There is no lab $lab: use t1, t2 or t3."
  grep -q "^$fault " <<<"$(faults)" || fail "There is no fault $fault. This lists them: ./run.sh faults"
  ! recording || fail "The dataset is being recorded, and a demo would spoil it. Stop that first: ./run.sh stop"
  ! demo_running || fail "Another demo is still running."
  say "Is $lab healthy?"; need_lab "$lab"
  say "Breaking $lab with $fault: 1 minute healthy, 2 minutes with the fault, then it is taken back"
  mkdir -p "$DEMO"
  started=$(date +%s)
  sudo "$LABCTL" record "$lab" --types "$fault" --out "$DEMO" || true
  sudo chown -R "$(id -u):$(id -g)" "$DEMO"
  incident=$(find "$DEMO" -maxdepth 1 -name "*-$lab-$fault" -newermt "@$started")
  [ -n "$incident" ] || fail "Nothing was recorded, so there is nothing to diagnose."
  say "Diagnosis"
  diagnose "$incident"
}

record() {
  need_setup
  ! demo_running || fail "A demo is still running. Start the recording when it is finished."
  "$LABCTL" preflight
  install_services
  "$LABCTL" plan >/dev/null
  "$LABCTL" resume
  # The recording waits while the GPU is in use, and Ollama keeps a model loaded for a while.
  for model in "${OLLAMA_MODELS[@]}"; do ollama stop "$model" 2>/dev/null || true; done
  for lab in t1 t2 t3; do
    sudo systemctl reset-failed "faultlab-queue@$lab" 2>/dev/null || true
    sudo systemctl start "faultlab-queue@$lab"
  done
  echo "Recording in the background. ./run.sh status shows how far it is."
}

status() {
  need_setup
  say "Dataset"; "$LABCTL" status
  say "Services"
  for unit in faultlab-{ctrl,queue}@{t1,t2,t3}; do printf '  %-20s %s\n' "$unit" "$(systemctl is-active "$unit" || true)"; done
  say "Knowledge base"; if [ -e kb/index/chunks.jsonl ]; then "$PY" -m rca kb show | tail -1; else echo "not built yet"; fi
  say "Results"; ls results/*/results.json 2>/dev/null || echo "none yet"
}

case "${1:-}" in
  all)                         setup; evaluate ;;
  setup|faults|record|status)  "$1" ;;
  evaluate|diagnose|demo)      "$@" ;;
  pause|resume|stop)           "$LABCTL" "$1" ;;
  *)                           sed -n '2,/^set /p' "$0" | sed '$d;s/^# \{0,1\}//'; exit 2 ;;
esac
