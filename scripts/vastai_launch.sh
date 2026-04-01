#!/bin/bash
set -e
echo "════════════════════════════════════════"
echo " vast.ai Launcher"
echo "════════════════════════════════════════"

# ── Config ──
PACK="/tmp/finetune_pack.tar.gz"
SCRIPTS_DIR="/home/fashion-search/scripts"
CSV="/home/fashion-search/data/legal_items_clean_final.csv"
MIN_GPU_RAM=24
MAX_PRICE=0.40
DOCKER_IMAGE="pytorch/pytorch:2.4.1-cuda12.4-cudnn9-runtime"
DISK_GB=80

# ── Step 1: Check pack exists ──
echo ""
echo "[1/6] Checking data pack..."
if [ ! -f "$PACK" ]; then
    echo "  ERROR: $PACK not found. Run prepare_and_launch.sh first to build it."
    exit 1
fi
PACK_SIZE=$(du -h "$PACK" | cut -f1)
echo "  Pack: $PACK ($PACK_SIZE)"

# ── Step 2: Find GPU ──
echo ""
echo "[2/6] Finding GPU..."
# Search for reliable GPUs with fast internet
OFFER_ID=$(vastai search offers \
    "gpu_ram>=${MIN_GPU_RAM} num_gpus=1 inet_down>500 disk_space>=${DISK_GB} reliability>0.98 dph_total<=${MAX_PRICE}" \
    -o 'dph_total' --raw 2>/dev/null | python3 -c "
import json, sys
offers = json.load(sys.stdin)
if not offers:
    print('NONE')
    sys.exit(0)
# Pick cheapest
o = offers[0]
print(o['id'])
print(f\"  {o['gpu_name']} {o['gpu_ram']/1024:.0f}GB \${o['dph_total']:.3f}/hr dl:{o['inet_down']:.0f}Mbps\", file=sys.stderr)
")

if [ "$OFFER_ID" = "NONE" ]; then
    echo "  No GPUs found matching criteria. Try increasing MAX_PRICE."
    exit 1
fi
echo "  Selected offer: $OFFER_ID"

# ── Step 3: Rent GPU ──
echo ""
echo "[3/6] Renting GPU..."
INSTANCE_ID=$(vastai create instance "$OFFER_ID" --image "$DOCKER_IMAGE" --disk "$DISK_GB" --raw 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin).get('new_contract','FAIL'))")

if [ "$INSTANCE_ID" = "FAIL" ]; then
    echo "  ERROR: Failed to create instance"
    exit 1
fi
echo "  Instance: $INSTANCE_ID"

# Wait for ready (up to 10 min)
echo "  Waiting for instance..."
for i in $(seq 1 60); do
    STATUS=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin).get('actual_status','unknown'))" 2>/dev/null || echo "unknown")
    if [ "$STATUS" = "running" ]; then
        echo "  Ready after $((i * 10))s"
        break
    fi
    if [ "$STATUS" = "error" ]; then
        echo "  Instance errored. Destroying..."
        vastai destroy instance "$INSTANCE_ID"
        exit 1
    fi
    sleep 10
done

if [ "$STATUS" != "running" ]; then
    echo "  Timeout waiting for instance. Destroying..."
    vastai destroy instance "$INSTANCE_ID"
    exit 1
fi

# Get SSH info
SSH_INFO=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null | python3 -c "import json,sys; d=json.load(sys.stdin); print(f\"{d['ssh_host']} {d['ssh_port']}\")")
SSH_HOST=$(echo "$SSH_INFO" | cut -d' ' -f1)
SSH_PORT=$(echo "$SSH_INFO" | cut -d' ' -f2)
SSH_CMD="ssh -o StrictHostKeyChecking=no -p $SSH_PORT root@$SSH_HOST"
SCP_CMD="scp -o StrictHostKeyChecking=no -P $SSH_PORT"
echo "  SSH: ssh -p $SSH_PORT root@$SSH_HOST"

# ── Step 4: Upload data ──
echo ""
echo "[4/6] Uploading data..."
# Upload pack
echo "  Uploading pack ($PACK_SIZE)..."
$SCP_CMD "$PACK" "root@$SSH_HOST:/workspace/pack.tar.gz"
echo "  Uploading scripts..."
$SCP_CMD "$SCRIPTS_DIR/segment_clothing.py" "$SCRIPTS_DIR/fine_tune_clip_v2.py" "$SCRIPTS_DIR/gpu_pipeline.sh" "root@$SSH_HOST:/workspace/"
echo "  Uploading CSV..."
$SCP_CMD "$CSV" "root@$SSH_HOST:/workspace/legal_items_clean_final.csv"
echo "  Upload done"

# ── Step 5: Extract and run ──
echo ""
echo "[5/6] Extracting and launching pipeline..."
$SSH_CMD << 'REMOTE'
set -e
cd /workspace
echo "Extracting pack..."
tar xzf pack.tar.gz 2>/dev/null
# Move files to expected locations
mv scripts/segment_clothing.py segment_clothing.py.bak 2>/dev/null || true
mv scripts/fine_tune_clip_v2.py fine_tune_clip_v2.py.bak 2>/dev/null || true
# Use fresh scripts from upload
mkdir -p scripts
mv /workspace/segment_clothing.py scripts/ 2>/dev/null || true
mv /workspace/fine_tune_clip_v2.py scripts/ 2>/dev/null || true
mv /workspace/gpu_pipeline.sh scripts/ 2>/dev/null || true
rm -f pack.tar.gz
echo "Ready. Starting pipeline..."
nohup bash scripts/gpu_pipeline.sh > pipeline.log 2>&1 &
echo "PID: $!"
echo "Pipeline running in background"
REMOTE

# ── Step 6: Monitor info ──
echo ""
echo "[6/6] Pipeline launched!"
echo ""
echo "════════════════════════════════════════"
echo " Monitor commands:"
echo "   ssh -p $SSH_PORT root@$SSH_HOST 'tail -f /workspace/pipeline.log'"
echo ""
echo " Download results when done:"
echo "   scp -P $SSH_PORT root@$SSH_HOST:/workspace/results.tar.gz ."
echo ""
echo " Destroy when done:"
echo "   vastai destroy instance $INSTANCE_ID"
echo ""
echo " Instance: $INSTANCE_ID"
echo " Cost: check with 'vastai show instance $INSTANCE_ID'"
echo "════════════════════════════════════════"

# Save info for later
echo "$INSTANCE_ID $SSH_HOST $SSH_PORT" > /tmp/vastai_current.txt
