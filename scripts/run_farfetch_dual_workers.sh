#!/usr/bin/env bash
set -euo pipefail

cd /home/fashion-search

if [[ -f /home/fashion-search/data/.env ]]; then
  set -a
  # shellcheck disable=SC1091
  source /home/fashion-search/data/.env
  set +a
fi

LOG_DIR="/home/fashion-search/data/logs"
mkdir -p "$LOG_DIR"

# Shared defaults (can override via env)
export FARFETCH_SPEED="${FARFETCH_SPEED:-fast}"
export FARFETCH_MODE="${FARFETCH_MODE:-throughput}"
export FARFETCH_PROXY_POOL_FILE="${FARFETCH_PROXY_POOL_FILE:-}"
export FARFETCH_PROXY_SHUFFLE="${FARFETCH_PROXY_SHUFFLE:-1}"
export FARFETCH_PROXY_ROTATE_EVERY="${FARFETCH_PROXY_ROTATE_EVERY:-20}"
export FARFETCH_AUTO_SWITCH="${FARFETCH_AUTO_SWITCH:-1}"
export FARFETCH_AUTO_FALLBACK_TO_LOCAL="${FARFETCH_AUTO_FALLBACK_TO_LOCAL:-1}"

# Optional dedicated proxies per direction
FWD_PROXY="${FARFETCH_FORWARD_PROXY:-${FARFETCH_PROXY:-}}"
REV_PROXY="${FARFETCH_REVERSE_PROXY:-${FARFETCH_PROXY:-}}"

(
  export FARFETCH_PROXY="$FWD_PROXY"
  exec /home/fashion-search/scripts/run_farfetch_worker.sh forward
) >> "$LOG_DIR/farfetch_detail_forward.log" 2>&1 &
FWD_PID=$!

(
  export FARFETCH_PROXY="$REV_PROXY"
  exec /home/fashion-search/scripts/run_farfetch_worker.sh reverse
) >> "$LOG_DIR/farfetch_detail_reverse.log" 2>&1 &
REV_PID=$!

echo "started forward pid=$FWD_PID"
echo "started reverse pid=$REV_PID"
echo "logs: $LOG_DIR/farfetch_detail_forward.log | $LOG_DIR/farfetch_detail_reverse.log"
