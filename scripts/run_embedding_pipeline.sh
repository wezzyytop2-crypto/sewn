#!/usr/bin/env bash
# ============================================================
# VPS-side wrapper for GPU embedding pipeline.
# CRITICAL: if anything crashes, GPU instance is auto-destroyed
# immediately so billing stops. No more wasted money.
# ============================================================
# Usage:
#   ./run_embedding_pipeline.sh [skip_ids_file]
#
# Env vars (or edit defaults below):
#   GPU_HOST  — vast.ai SSH host  (e.g. ssh3.vast.ai)
#   GPU_PORT  — vast.ai SSH port  (e.g. 14554)
# ============================================================
set -euo pipefail

SKIP_FILE="${1:-}"
LOG_DIR="/home/fashion-search/data/logs"
LOG="$LOG_DIR/pipeline_$(date +%Y%m%d_%H%M%S).log"
PROJ="/home/fashion-search"

mkdir -p "$LOG_DIR"

log() { echo "$(date '+%H:%M:%S') $*" | tee -a "$LOG"; }

# ---- Resolve GPU connection --------------------------------
if [[ -z "${GPU_HOST:-}" || -z "${GPU_PORT:-}" ]]; then
    log "Auto-detecting GPU instance from vastai..."
    INSTANCE_JSON=$(vastai show instances --raw 2>/dev/null)
    GPU_HOST=$(echo "$INSTANCE_JSON" | python3 -c "
import json, sys
inst = json.load(sys.stdin)
if not inst: raise SystemExit('No running instances')
print(inst[0]['ssh_host'])")
    GPU_PORT=$(echo "$INSTANCE_JSON" | python3 -c "
import json, sys
inst = json.load(sys.stdin)
print(inst[0]['ssh_port'])")
fi

log "=== EMBEDDING PIPELINE START ==="
log "GPU: $GPU_HOST:$GPU_PORT"
log "Log: $LOG"
[[ -n "$SKIP_FILE" ]] && log "Skip file: $SKIP_FILE" || log "Skip file: none"

GPU_SSH="ssh -o StrictHostKeyChecking=no \
             -o ServerAliveInterval=15 \
             -o ServerAliveCountMax=10 \
             -p $GPU_PORT root@$GPU_HOST"
GPU_SCP="scp -o StrictHostKeyChecking=no -P $GPU_PORT"

# ---- Auto-destroy on ANY exit (success handled separately) --
PIPELINE_OK=0
on_exit() {
    if [[ $PIPELINE_OK -ne 1 ]]; then
        log "!!! PIPELINE FAILED or CRASHED — destroying GPU instance NOW !!!"
        vastai show instances --raw 2>/dev/null \
        | python3 -c "
import json, sys, subprocess
try:
    for i in json.load(sys.stdin):
        print(f'  Destroying instance {i[\"id\"]}', flush=True)
        subprocess.run(['vastai', 'destroy', 'instance', str(i['id'])])
        print(f'  Done: {i[\"id\"]}', flush=True)
except Exception as e:
    print(f'  Destroy error: {e}', flush=True)
" 2>&1 | tee -a "$LOG" || true
        log "GPU destroy command sent."
    fi
}
trap on_exit EXIT

# ---- Set up GPU environment ---------------------------------
log "Setting up GPU environment..."
$GPU_SSH bash <<'SETUP'
set -euo pipefail
mkdir -p /root/scripts /workspace/output
# Symlink so load_embeddings_to_qdrant.py finds files at data/gpu_output/
mkdir -p /root/data
ln -sfn /workspace/output /root/data/gpu_output
echo "GPU dirs ready"
SETUP

# ---- Upload scripts -----------------------------------------
log "Uploading scripts to GPU..."
$GPU_SCP \
    "$PROJ/scripts/gpu_receive.py" \
    "$PROJ/scripts/load_embeddings_to_qdrant.py" \
    root@$GPU_HOST:/root/scripts/

# ---- Upload metadata ----------------------------------------
log "Uploading metadata.csv (~few MB)..."
$GPU_SCP \
    "$PROJ/data/gpu_output/metadata.csv" \
    root@$GPU_HOST:/workspace/output/
log "Upload done."

# ---- Streaming pipeline ------------------------------------
log "Starting image stream → GPU embedding..."
if [[ -n "$SKIP_FILE" ]]; then
    python3 "$PROJ/scripts/stream_images.py" "$SKIP_FILE" 2>>"$LOG" \
    | $GPU_SSH "python3 /root/scripts/gpu_receive.py" >>"$LOG" 2>&1
else
    python3 "$PROJ/scripts/stream_images.py" 2>>"$LOG" \
    | $GPU_SSH "python3 /root/scripts/gpu_receive.py" >>"$LOG" 2>&1
fi
log "Streaming complete."

# ---- Build Qdrant on GPU ------------------------------------
log "Building Qdrant on GPU..."
$GPU_SSH "python3 /root/scripts/load_embeddings_to_qdrant.py" >>"$LOG" 2>&1
log "Qdrant built."

# ---- Mark done ----------------------------------------------
$GPU_SSH "touch /root/PIPELINE_DONE"
PIPELINE_OK=1
log "=== STREAMING + QDRANT BUILD COMPLETE ==="

# ---- Fetch & deploy to VPS ----------------------------------
log "Fetching Qdrant from GPU and deploying..."
bash "$PROJ/scripts/fetch_vectors_from_gpu.sh"
log "=== PIPELINE FULLY COMPLETE ==="
