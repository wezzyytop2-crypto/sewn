#!/usr/bin/env bash
set -euo pipefail

cd /home/fashion-search

ENV_FILE="${MRPORTER_BRIGHTDATA_ENV:-/home/fashion-search/data/.brightdata_env}"

CMD=(
  /home/fashion-search/.venv/bin/python
  /home/fashion-search/scripts/scrape_mrporter_brightdata.py
  --env-file "$ENV_FILE"
  --resume
)

if [[ -n "${MRPORTER_DESIGNERS:-}" ]]; then
  CMD+=(--designers "$MRPORTER_DESIGNERS")
fi

if [[ -n "${MRPORTER_START_FROM:-}" ]]; then
  CMD+=(--start-from "$MRPORTER_START_FROM")
fi

if [[ -n "${MRPORTER_LIMIT_DESIGNERS:-}" ]]; then
  CMD+=(--limit-designers "$MRPORTER_LIMIT_DESIGNERS")
fi

if [[ -n "${MRPORTER_MAX_PAGES:-}" ]]; then
  CMD+=(--max-pages "$MRPORTER_MAX_PAGES")
fi

if [[ -n "${MRPORTER_DELAY_MIN:-}" ]]; then
  CMD+=(--delay-min "$MRPORTER_DELAY_MIN")
fi

if [[ -n "${MRPORTER_DELAY_MAX:-}" ]]; then
  CMD+=(--delay-max "$MRPORTER_DELAY_MAX")
fi

if [[ -n "${MRPORTER_NAV_TIMEOUT_MS:-}" ]]; then
  CMD+=(--nav-timeout-ms "$MRPORTER_NAV_TIMEOUT_MS")
fi

if [[ -n "${MRPORTER_PAGE_RETRIES:-}" ]]; then
  CMD+=(--page-retries "$MRPORTER_PAGE_RETRIES")
fi

if [[ -n "${MRPORTER_DESIGNER_RETRIES:-}" ]]; then
  CMD+=(--designer-retries "$MRPORTER_DESIGNER_RETRIES")
fi

if [[ "${MRPORTER_HEADED:-0}" =~ ^(1|true|TRUE|yes|YES|on|ON)$ ]]; then
  CMD+=(--headed)
fi

exec "${CMD[@]}"
