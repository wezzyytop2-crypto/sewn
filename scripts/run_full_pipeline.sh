#!/bin/bash
# ============================================================
# Full embedding pipeline with auto GPU shutdown on finish/crash
# Usage: bash run_full_pipeline.sh [existing_instance_id]
# ============================================================
set -uo pipefail

SCRIPTS_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPTS_DIR")"
LOCAL_OUTPUT="$ROOT_DIR/data/gpu_output"
LOG="$LOCAL_OUTPUT/pipeline.log"
MAX_RETRIES=8

mkdir -p "$LOCAL_OUTPUT"
exec > >(tee -a "$LOG") 2>&1

log() { echo "[$(date '+%H:%M:%S')] $*"; }

INSTANCE_ID="${1:-}"
SSH_HOST=""
SSH_PORT=""

# ── SSH ─────────────────────────────────────────────────────
SOPTS="-o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=6 -o ConnectTimeout=20 -o BatchMode=yes"
gpu() { ssh $SOPTS -p "$SSH_PORT" root@"$SSH_HOST" "$@"; }

# ── ALWAYS destroy on exit ───────────────────────────────────
cleanup() {
    local code=$?
    if [ -n "$INSTANCE_ID" ]; then
        log ">>> Destroying instance $INSTANCE_ID (exit code $code)..."
        vastai destroy instance "$INSTANCE_ID" --raw >/dev/null 2>&1 && log "Instance destroyed." || log "Destroy failed or already gone."
    fi
}
trap cleanup EXIT SIGINT SIGTERM SIGHUP ERR

# ── Rent GPU ─────────────────────────────────────────────────
USED_OFFERS=()
rent_gpu() {
    log "Finding cheapest RTX 4090 (excluding failed offers)..."
    local offer_id
    offer_id=$(vastai search offers 'gpu_name=RTX_4090 rentable=true num_gpus=1' --raw 2>/dev/null | python3 -c "
import json,sys
used=set('${USED_OFFERS[*]:-}'.split())
offers=json.load(sys.stdin)
offers.sort(key=lambda x: x.get('dph_total',999))
for o in offers:
    if str(o['id']) not in used:
        print(o['id'])
        break
")
    USED_OFFERS+=("$offer_id")
    log "Renting offer $offer_id..."
    local result
    result=$(vastai create instance "$offer_id" \
        --image pytorch/pytorch:2.3.0-cuda12.1-cudnn8-runtime \
        --disk 60 --ssh --raw 2>/dev/null)
    INSTANCE_ID=$(echo "$result" | python3 -c "import json,sys; print(json.load(sys.stdin)['new_contract'])")
    log "Rented instance $INSTANCE_ID"
}

# ── Wait for running ──────────────────────────────────────────
wait_for_running() {
    log "Waiting for instance $INSTANCE_ID (timeout 15 min)..."
    local last_msg="" stuck_count=0
    for i in $(seq 1 45); do
        local info status msg
        info=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null || echo '{}')
        status=$(echo "$info" | python3 -c "import json,sys; print(json.load(sys.stdin).get('actual_status','?'))" 2>/dev/null)
        msg=$(echo "$info" | python3 -c "import json,sys; print(json.load(sys.stdin).get('status_msg','')[-80:].replace(chr(10),' '))" 2>/dev/null)
        SSH_HOST=$(echo "$info" | python3 -c "import json,sys; print(json.load(sys.stdin).get('ssh_host',''))" 2>/dev/null)
        SSH_PORT=$(echo "$info" | python3 -c "import json,sys; print(json.load(sys.stdin).get('ssh_port',''))" 2>/dev/null)
        log "  [$i/45] status=$status $msg"
        [ "$status" = "running" ] && { log "Running at $SSH_HOST:$SSH_PORT"; return 0; }
        # Detect fatal errors
        echo "$msg" | grep -qi "no space\|not found\|error response" && { log "FATAL: $msg"; return 1; }
        # Detect stopped/exited state — GPU unavailable on this machine
        if [ "$status" = "stopped" ] || [ "$status" = "exited" ]; then
            log "Instance $status unexpectedly. GPU unavailable on this machine."
            vastai destroy instance "$INSTANCE_ID" --raw >/dev/null 2>&1 || true
            INSTANCE_ID=""
            return 1
        fi
        # Detect stuck loading (same message repeating with "Retry")
        if echo "$msg" | grep -qi "retry\|retrying"; then
            [ "$msg" = "$last_msg" ] && stuck_count=$((stuck_count + 1)) || stuck_count=0
            if [ $stuck_count -ge 10 ]; then
                log "Loading stuck for >3 min (same layer retrying). Giving up on this server."
                vastai destroy instance "$INSTANCE_ID" --raw >/dev/null 2>&1 || true
                INSTANCE_ID=""
                return 1
            fi
        fi
        last_msg="$msg"
        sleep 20
    done
    log "Timeout waiting for instance"; return 1
}

# ── Setup GPU ─────────────────────────────────────────────────
setup_gpu() {
    log "Waiting for SSH..."
    for i in $(seq 1 30); do
        gpu "echo ok" 2>/dev/null && break
        sleep 10
    done
    log "Installing open_clip_torch..."
    gpu "pip install open_clip_torch Pillow --quiet 2>&1 | tail -2"
    log "Copying gpu_receive.py..."
    scp $SOPTS -P "$SSH_PORT" "$SCRIPTS_DIR/gpu_receive.py" root@"$SSH_HOST":/root/
    gpu "mkdir -p /workspace/output"
    log "GPU ready."
}

# ── Sync checkpoint GPU→VPS ───────────────────────────────────
sync_checkpoint() {
    scp $SOPTS -P "$SSH_PORT" "root@${SSH_HOST}:/workspace/output/checkpoint_ids.txt" "$LOCAL_OUTPUT/" 2>/dev/null && \
        log "  checkpoint synced: $(wc -l < "$LOCAL_OUTPUT/checkpoint_ids.txt") items" || true
    scp $SOPTS -P "$SSH_PORT" "root@${SSH_HOST}:/workspace/output/checkpoint_emb.npy" "$LOCAL_OUTPUT/" 2>/dev/null || true
}

# ── One pipeline attempt ──────────────────────────────────────
run_once() {
    # Upload checkpoint to GPU if we have one
    if [ -f "$LOCAL_OUTPUT/checkpoint_ids.txt" ]; then
        local n
        n=$(wc -l < "$LOCAL_OUTPUT/checkpoint_ids.txt")
        log "Uploading checkpoint ($n items) to GPU..."
        scp $SOPTS -P "$SSH_PORT" "$LOCAL_OUTPUT/checkpoint_ids.txt" root@"$SSH_HOST":/workspace/output/
        [ -f "$LOCAL_OUTPUT/checkpoint_emb.npy" ] && \
            scp $SOPTS -P "$SSH_PORT" "$LOCAL_OUTPUT/checkpoint_emb.npy" root@"$SSH_HOST":/workspace/output/
    fi

    local skip_arg=""
    [ -f "$LOCAL_OUTPUT/checkpoint_ids.txt" ] && skip_arg="$LOCAL_OUTPUT/checkpoint_ids.txt"

    log "Starting stream pipeline..."
    # Pipe images from VPS to GPU; gpu_receive.py reads stdin
    python3 "$SCRIPTS_DIR/stream_images.py" $skip_arg 2>>"$LOCAL_OUTPUT/stream.log" | \
        ssh $SOPTS -p "$SSH_PORT" root@"$SSH_HOST" \
            "python3 /root/gpu_receive.py 2>&1 | tee /workspace/output/gpu.log"
    return $?
}

# ── Download final results ────────────────────────────────────
download_results() {
    log "Downloading final embeddings..."
    scp $SOPTS -P "$SSH_PORT" "root@${SSH_HOST}:/workspace/output/embeddings.npy" "$LOCAL_OUTPUT/" && log "  embeddings.npy OK"
    scp $SOPTS -P "$SSH_PORT" "root@${SSH_HOST}:/workspace/output/ids.txt" "$LOCAL_OUTPUT/" && log "  ids.txt OK"
}

# ── Load into Qdrant ──────────────────────────────────────────
load_qdrant() {
    log "Loading into Qdrant..."
    cd "$ROOT_DIR"
    python3 "$SCRIPTS_DIR/load_embeddings_to_qdrant.py"
    printf "model=ViT-L-14\npretrained=laion2b_s32b_b82k\ndim=768\n" \
        > "$ROOT_DIR/data/qdrant_db/model_config.txt"
    log "Qdrant loaded. model_config.txt updated."
}

# ═══════════════════════════════════════════════════════════════
log "=== Fashion Embedding Pipeline Start ==="

# Rent a working GPU (retry different offers if loading gets stuck)
if [ -z "$INSTANCE_ID" ]; then
    for rent_try in $(seq 1 5); do
        rent_gpu
        wait_for_running && break
        log "Offer failed (try $rent_try), trying next..."
        INSTANCE_ID=""
    done
    [ -z "$INSTANCE_ID" ] && { log "Could not get a working GPU. Exiting."; exit 1; }
else
    wait_for_running || { log "Instance not ready. Exiting."; exit 1; }
fi
setup_gpu

# Start background checkpoint sync every 10 min
(while true; do sleep 600; sync_checkpoint 2>/dev/null; done) &
SYNC_BG=$!
trap "kill $SYNC_BG 2>/dev/null; cleanup" EXIT SIGINT SIGTERM SIGHUP ERR

for attempt in $(seq 1 $MAX_RETRIES); do
    log "--- Attempt $attempt/$MAX_RETRIES ---"
    run_once
    EXIT_CODE=$?
    sync_checkpoint 2>/dev/null || true

    # Check if GPU completed successfully
    if gpu "grep -q 'COMPLETED' /workspace/output/gpu.log 2>/dev/null"; then
        log "Pipeline COMPLETED!"
        download_results
        kill $SYNC_BG 2>/dev/null || true
        load_qdrant
        log "=== ALL DONE. GPU will be destroyed now. ==="
        exit 0
    fi

    log "Attempt $attempt failed (exit=$EXIT_CODE). Retrying in 20s..."
    sleep 20
done

log "All $MAX_RETRIES attempts failed. Partial checkpoint saved to $LOCAL_OUTPUT"
exit 1
