#!/bin/bash
# Full orchestration: rent GPU → upload crops → extract CLIP embeddings → download → destroy
set -e

CROPS_DIR="/home/fashion-search/data/images_cropped"
OUTPUT_DIR="/home/fashion-search/data"
SCRIPT="/home/fashion-search/scripts/extract_simple.py"
TG_TOKEN="8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
TG_CHAT="673646514"
STATE_FILE="/tmp/embedding_job_state.json"

tg() {
    curl -s -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
        -d chat_id="$TG_CHAT" -d text="$1" > /dev/null 2>&1
}

log() {
    echo "[$(date +%H:%M:%S)] $1"
}

# ── 1. Rent GPU ───────────────────────────────────────────────────────────────
log "Searching for GPU..."

# RTX 5060 Ti (ID 32543458) — fast internet, cheap. Fallback to RTX 4070.
OFFER_ID=$(vastai search offers \
    'reliability>0.97 num_gpus=1 inet_down>300 gpu_ram>10 dph_total<0.20' \
    --type on-demand -o dph_total 2>/dev/null | \
    awk 'NR==2 {print $1}')

if [ -z "$OFFER_ID" ]; then
    log "ERROR: No suitable GPU found"
    tg "❌ No GPU found on vast.ai"
    exit 1
fi

log "Renting offer $OFFER_ID..."
INSTANCE_JSON=$(vastai create instance $OFFER_ID \
    --image pytorch/pytorch:2.1.0-cuda11.8-cudnn8-runtime \
    --disk 30 \
    --env '-e TZ=UTC' \
    2>/dev/null)

INSTANCE_ID=$(echo "$INSTANCE_JSON" | python3 -c "import ast,sys; d=ast.literal_eval(sys.stdin.read().split('Started. ')[-1].strip()); print(d.get('new_contract',''))" 2>/dev/null)

if [ -z "$INSTANCE_ID" ]; then
    log "ERROR: Failed to create instance"
    log "Response: $INSTANCE_JSON"
    tg "❌ Failed to create GPU instance"
    exit 1
fi

log "Instance created: $INSTANCE_ID"
echo "{\"instance_id\": \"$INSTANCE_ID\"}" > "$STATE_FILE"
tg "🖥 GPU rented (instance $INSTANCE_ID). Waiting for boot..."

# ── 2. Wait for instance to boot ─────────────────────────────────────────────
log "Waiting for instance to be ready..."
for i in $(seq 1 60); do
    sleep 10
    INSTANCE_LINE=$(vastai show instances 2>/dev/null | grep "^$INSTANCE_ID ")
    STATUS=$(echo "$INSTANCE_LINE" | awk '{print $3}')
    SSH_ADDR=$(echo "$INSTANCE_LINE" | awk '{print $10}')
    SSH_PORT=$(echo "$INSTANCE_LINE" | awk '{print $11}')
    log "Status: $STATUS SSH: $SSH_ADDR:$SSH_PORT (attempt $i/30)"
    if [ "$STATUS" = "running" ] && [ -n "$SSH_PORT" ] && [ "$SSH_PORT" != "0" ] && [ "$SSH_PORT" != "-" ]; then
        log "Ready! SSH: $SSH_ADDR:$SSH_PORT"
        break
    fi
    if [ $i -eq 60 ]; then
        log "ERROR: Instance never became ready"
        tg "❌ Instance $INSTANCE_ID never booted. Destroying..."
        vastai destroy instance $INSTANCE_ID
        exit 1
    fi
done

# Save SSH info
echo "{\"instance_id\": \"$INSTANCE_ID\", \"ssh_addr\": \"$SSH_ADDR\", \"ssh_port\": \"$SSH_PORT\"}" > "$STATE_FILE"

SSH_CMD="ssh -o StrictHostKeyChecking=no -o ConnectTimeout=15 -p $SSH_PORT root@$SSH_ADDR"

# Wait for SSH to actually accept connections
log "Waiting for SSH..."
for i in $(seq 1 20); do
    if $SSH_CMD "echo ok" > /dev/null 2>&1; then
        log "SSH ready"
        break
    fi
    sleep 5
    if [ $i -eq 20 ]; then
        log "ERROR: SSH never connected"
        tg "❌ SSH failed for instance $INSTANCE_ID. Destroying..."
        vastai destroy instance $INSTANCE_ID
        exit 1
    fi
done

# ── 3. Install deps on remote ─────────────────────────────────────────────────
log "Installing open_clip on remote..."
$SSH_CMD "pip install open_clip_torch -q" 2>/dev/null
log "Deps installed"

# ── 4. Upload crops ───────────────────────────────────────────────────────────
CROP_COUNT=$(ls "$CROPS_DIR" | wc -l)
log "Uploading $CROP_COUNT crops to remote..."
tg "📤 Uploading ${CROP_COUNT} crops to GPU..."

$SSH_CMD "mkdir -p /workspace/data/images_cropped"

rsync -az --no-perms --no-owner --no-group \
    -e "ssh -o StrictHostKeyChecking=no -p $SSH_PORT" \
    "$CROPS_DIR/" \
    "root@$SSH_ADDR:/workspace/data/images_cropped/" \
    --info=progress2

log "Upload done"

# ── 5. Upload script ──────────────────────────────────────────────────────────
scp -o StrictHostKeyChecking=no -P $SSH_PORT \
    "$SCRIPT" \
    "root@$SSH_ADDR:/workspace/extract_simple.py"

# ── 6. Start extraction ───────────────────────────────────────────────────────
log "Starting CLIP extraction..."
$SSH_CMD "nohup python3 /workspace/extract_simple.py > /workspace/embed.log 2>&1 &"
tg "⚡ CLIP extraction started on GPU $INSTANCE_ID"

# ── 7. Monitor until done ─────────────────────────────────────────────────────
log "Monitoring..."
FAILED=0
i=0
while true; do
    sleep 10
    i=$((i+1))

    # Check for DONE file
    if $SSH_CMD "test -f /workspace/DONE" > /dev/null 2>&1; then
        log "DONE file found!"
        break
    fi

    # Check for ERROR file
    if $SSH_CMD "test -f /workspace/ERROR" > /dev/null 2>&1; then
        log "ERROR file found!"
        ERROR_MSG=$($SSH_CMD "cat /workspace/ERROR" 2>/dev/null | head -20)
        tg "❌ Embedding job failed:\n$ERROR_MSG"
        FAILED=1
        break
    fi

    # Check if process died (no python running)
    if [ $((i % 30)) -eq 0 ]; then
        PROC=$($SSH_CMD "pgrep -f extract_simple.py" 2>/dev/null || echo "")
        if [ -z "$PROC" ]; then
            log "Process died!"
            tg "❌ Embedding process died. Destroying instance..."
            FAILED=1
            break
        fi
        LAST_LOG=$($SSH_CMD "tail -1 /workspace/embed.log" 2>/dev/null || echo "no log")
        log "Remote: $LAST_LOG"
    fi
done

# ── 8. Download embeddings ────────────────────────────────────────────────────
if [ $FAILED -eq 0 ]; then
    log "Downloading embeddings..."
    tg "📥 Downloading embeddings..."

    scp -o StrictHostKeyChecking=no -P $SSH_PORT \
        "root@$SSH_ADDR:/workspace/data/clip_embeddings.npz" \
        "$OUTPUT_DIR/clip_embeddings.npz"

    SIZE=$(du -sh "$OUTPUT_DIR/clip_embeddings.npz" | cut -f1)
    log "Downloaded: $SIZE"
    tg "✅ Embeddings saved locally ($SIZE)"
else
    # Download logs for debugging
    scp -o StrictHostKeyChecking=no -P $SSH_PORT \
        "root@$SSH_ADDR:/workspace/embed.log" \
        "/tmp/embed_error.log" 2>/dev/null || true
    log "Error log saved to /tmp/embed_error.log"
fi

# ── 9. Destroy instance ───────────────────────────────────────────────────────
log "Destroying instance $INSTANCE_ID..."
vastai destroy instance $INSTANCE_ID
sleep 5
STATUS=$(vastai show instances 2>/dev/null | grep "$INSTANCE_ID" || echo "not found")
if echo "$STATUS" | grep -q "not found\|exited\|destroyed"; then
    log "Instance destroyed"
    tg "💀 Instance $INSTANCE_ID destroyed. Job complete!"
else
    tg "⚠️ Could not confirm instance destruction. Check vast.ai manually!"
fi

if [ $FAILED -eq 1 ]; then
    exit 1
fi

log "All done! Embeddings at: $OUTPUT_DIR/clip_embeddings.npz"
