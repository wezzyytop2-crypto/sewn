#!/usr/bin/env bash
set -euo pipefail

DIR="${1:-forward}"
case "$DIR" in
  forward|reverse) ;;
  *)
    echo "Usage: $0 <forward|reverse>" >&2
    exit 2
    ;;
esac

cd /home/fashion-search

ENV_FILE="${FASHION_ENV_FILE:-/home/fashion-search/data/.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

export DB_AUTO_FALLBACK_SQLITE="${DB_AUTO_FALLBACK_SQLITE:-1}"

is_true() {
  [[ "${1:-0}" =~ ^(1|true|TRUE|yes|YES|on|ON)$ ]]
}

SPEED="${FARFETCH_SPEED:-fast}"
MODE="${FARFETCH_MODE:-throughput}"

auto_switch="${FARFETCH_AUTO_SWITCH:-0}"
free_chunk_limit="${FARFETCH_FREE_CHUNK_LIMIT:-80}"
paid_chunk_limit="${FARFETCH_PAID_CHUNK_LIMIT:-25}"
block_threshold="${FARFETCH_BLOCK_THRESHOLD:-5}"
max_cycles="${FARFETCH_MAX_CYCLES:-0}"

default_use_paid="${FARFETCH_USE_BRIGHTDATA_BROWSER:-1}"

do_chunk() {
  local use_paid="$1"
  local limit="$2"
  local label="$3"

  local -a cmd
  cmd=(/home/fashion-search/.venv/bin/python /home/fashion-search/scripts/farfetch_detail_pass.py "--${DIR}" --resume --speed "$SPEED" --mode "$MODE")

  if [[ -n "${FARFETCH_PROXY:-}" ]]; then
    cmd+=(--proxy-server "${FARFETCH_PROXY}")
  fi

  if [[ -n "${FARFETCH_PROXY_POOL_FILE:-}" ]]; then
    cmd+=(--proxy-pool-file "${FARFETCH_PROXY_POOL_FILE}")
  fi
  if is_true "${FARFETCH_PROXY_SHUFFLE:-0}"; then
    cmd+=(--proxy-shuffle)
  fi
  if [[ -n "${FARFETCH_PROXY_ROTATE_EVERY:-}" ]]; then
    cmd+=(--proxy-rotate-every "${FARFETCH_PROXY_ROTATE_EVERY}")
  fi

  if is_true "${FARFETCH_IGNORE_HTTPS_ERRORS:-0}"; then
    cmd+=(--ignore-https-errors)
  fi

  if [[ -n "$limit" && "$limit" != "0" ]]; then
    cmd+=(--limit "$limit")
  elif [[ -n "${FARFETCH_LIMIT:-}" ]]; then
    cmd+=(--limit "${FARFETCH_LIMIT}")
  fi

  if [[ "$use_paid" == "1" ]]; then
    cmd+=(--use-brightdata-browser)
    if is_true "${FARFETCH_AUTO_FALLBACK_TO_LOCAL:-1}"; then
      cmd+=(--auto-fallback-to-local)
    fi
    if [[ -n "${FARFETCH_BRIGHTDATA_ENV_FILE:-}" ]]; then
      cmd+=(--brightdata-env-file "${FARFETCH_BRIGHTDATA_ENV_FILE}")
    fi
    if [[ -n "${FARFETCH_BRIGHTDATA_ENDPOINT_ENV:-}" ]]; then
      cmd+=(--brightdata-endpoint-env "${FARFETCH_BRIGHTDATA_ENDPOINT_ENV}")
    fi
    if [[ -n "${FARFETCH_BRIGHTDATA_DISABLE_FLAG_FILE:-}" ]]; then
      cmd+=(--brightdata-disable-flag-file "${FARFETCH_BRIGHTDATA_DISABLE_FLAG_FILE}")
    fi
  fi

  echo "[$(date '+%F %T')] chunk=$label paid=$use_paid limit=${limit:-<none>}" >&2

  local logf
  logf="$(mktemp /tmp/farfetch_chunk.XXXXXX.log)"
  set +e
  "${cmd[@]}" 2>&1 | tee "$logf"
  CHUNK_RC=$?
  set -e

  if command -v rg >/dev/null 2>&1; then
    CHUNK_BLOCKED="$(rg -o 'Deferred blocked: [0-9]+' "$logf" | tail -n1 | awk '{print $3}' || true)"
  else
    CHUNK_BLOCKED="$(grep -Eo 'Deferred blocked: [0-9]+' "$logf" | tail -n1 | awk '{print $3}' || true)"
  fi
  CHUNK_BLOCKED="${CHUNK_BLOCKED:-0}"
  if grep -q 'Nothing to do!' "$logf"; then
    CHUNK_NOTHING=1
  else
    CHUNK_NOTHING=0
  fi

  rm -f "$logf"
}

# Default one-shot behavior (existing mode)
if ! is_true "$auto_switch"; then
  do_chunk "$default_use_paid" "${FARFETCH_LIMIT:-}" "oneshot"
  exit "$CHUNK_RC"
fi

cycle=0
while true; do
  cycle=$((cycle + 1))
  do_chunk 0 "$free_chunk_limit" "free"
  if [[ "$CHUNK_NOTHING" == "1" ]]; then
    echo "Nothing left to process. Exit." >&2
    exit 0
  fi

  use_paid_now=0
  if is_true "$default_use_paid"; then
    # if disable flag exists, paid mode is disabled until user clears the flag
    disable_flag="${FARFETCH_BRIGHTDATA_DISABLE_FLAG_FILE:-/home/fashion-search/data/.brightdata_disabled}"
    if [[ ! -f "$disable_flag" && "$CHUNK_BLOCKED" -ge "$block_threshold" ]]; then
      use_paid_now=1
    fi
  fi

  if [[ "$use_paid_now" == "1" ]]; then
    do_chunk 1 "$paid_chunk_limit" "paid-burst"
    if [[ "$CHUNK_NOTHING" == "1" ]]; then
      echo "Nothing left to process after paid burst. Exit." >&2
      exit 0
    fi
  fi

  if [[ "$max_cycles" =~ ^[0-9]+$ ]] && [[ "$max_cycles" -gt 0 ]] && [[ "$cycle" -ge "$max_cycles" ]]; then
    echo "Reached FARFETCH_MAX_CYCLES=$max_cycles, stop." >&2
    exit 0
  fi

done
