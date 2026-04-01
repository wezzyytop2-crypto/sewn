#!/usr/bin/env bash
set -euo pipefail

export KMP_DUPLICATE_LIB_OK=TRUE

# Source environment variables
if [[ -f /home/fashion-search/data/.env ]]; then
  set -a; source /home/fashion-search/data/.env; set +a
fi
if [[ -f /home/fashion-search/.env ]]; then
  set -a; source /home/fashion-search/.env; set +a
fi

exec /usr/local/bin/uvicorn \
    app.main:app \
    --host 127.0.0.1 \
    --port 8000 \
    --workers 1 \
    --timeout-keep-alive 65 \
    --log-level info
