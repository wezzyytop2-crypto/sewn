#!/usr/bin/env bash
set -euo pipefail

if [[ -f /home/fashion-search/data/.env ]]; then
  set -a
  source /home/fashion-search/data/.env
  set +a
fi

export DB_AUTO_FALLBACK_SQLITE="0"
export DATABASE_URL="${DATABASE_URL:-postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search}"

set -a
source /home/fashion-search/data/.tg_env
set +a
INTERVAL_SEC="${TG_NOTIFY_INTERVAL_SEC:-60}"
while true; do
  if [[ -f /home/fashion-search/data/.tg_notify_disabled ]]; then
    echo "[$(date '+%F %T')] tg notify disabled"
    sleep "${INTERVAL_SEC}"
    continue
  fi
  echo "[$(date '+%F %T')] tick interval=${INTERVAL_SEC}s"
  /home/fashion-search/.venv/bin/python /home/fashion-search/scripts/tg_notify_parser.py
  sleep "${INTERVAL_SEC}"
done
