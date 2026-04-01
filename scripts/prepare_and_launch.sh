#!/bin/bash
# ══════════════════════════════════════════════════════════════
# Prepare data pack + Find GPU + Upload + Launch pipeline
# Fully automated — just run and wait for results
# ══════════════════════════════════════════════════════════════
set -euo pipefail

WORK_DIR="/home/fashion-search"
PACK_DIR="/tmp/gpu_pipeline_pack"
TRIPLETS=50000
IMG_SIZE=224
MIN_GPU_RAM=24          # GB — need 24+ for batch training + segmentation models
MAX_GPU_COST="0.60"     # $/hr — higher rate but faster = lower total cost
DOCKER_IMAGE="pytorch/pytorch:2.4.1-cuda12.4-cudnn9-runtime"
DISK_SIZE=40            # GB

echo "══════════════════════════════════════════════"
echo " Fashion Search — GPU Pipeline Launcher"
echo "══════════════════════════════════════════════"

# ── Pre-flight checks ──
command -v vastai >/dev/null || { echo "ERROR: vastai not installed"; exit 1; }
vastai show user 2>/dev/null | head -1 || { echo "ERROR: vastai not authenticated"; exit 1; }

# ══════════════════════════════════════════════════════════════
# STEP 1: Prepare data pack
# ══════════════════════════════════════════════════════════════
echo ""
echo "[1/5] Preparing data pack..."
rm -rf "$PACK_DIR"
mkdir -p "$PACK_DIR/images" "$PACK_DIR/scripts"

# Copy scripts
cp "$WORK_DIR/scripts/fine_tune_clip_v2.py" "$PACK_DIR/scripts/"
cp "$WORK_DIR/scripts/segment_clothing.py" "$PACK_DIR/scripts/"
cp "$WORK_DIR/scripts/gpu_master_pipeline.sh" "$PACK_DIR/"

# No skip_segmentation flag — full pipeline (segment + fine-tune)

# Copy CSV (needed for segmentation category prompts)
if [ -f "$WORK_DIR/data/legal_items_clean_final.csv" ]; then
    cp "$WORK_DIR/data/legal_items_clean_final.csv" "$PACK_DIR/"
    echo "  CSV copied"
fi

# Select triplets and resize images
python3 << 'PYEOF'
import json, os, random, sys
from PIL import Image
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

random.seed(42)
TRIPLETS = 50000
IMG_SIZE = 224
PACK_DIR = "/tmp/gpu_pipeline_pack"
IMG_DIR = "/home/fashion-search/data/images"

print("  Loading triplets...")
with open("/home/fashion-search/data/finetune_pairs.json") as f:
    all_pairs = json.load(f)
random.shuffle(all_pairs)

print("  Indexing images...")
img_index = {}
for brand in os.listdir(IMG_DIR):
    bp = os.path.join(IMG_DIR, brand)
    if not os.path.isdir(bp):
        continue
    for fname in os.listdir(bp):
        stem = os.path.splitext(fname)[0]
        img_index[stem] = os.path.join(bp, fname)
print(f"  {len(img_index):,} images indexed")

print("  Selecting valid triplets...")
valid = []
needed_ids = set()
for p in all_pairs:
    a, pos, neg = p["anchor"], p["positive"], p["negative"]
    if a in img_index and pos in img_index and neg in img_index:
        valid.append(p)
        needed_ids.update([a, pos, neg])
        if len(valid) >= TRIPLETS:
            break

print(f"  {len(valid):,} triplets, {len(needed_ids):,} unique images")

with open(f"{PACK_DIR}/finetune_pairs.json", "w") as f:
    json.dump(valid, f)

print(f"  Resizing images to {IMG_SIZE}x{IMG_SIZE}...")
done = errors = 0

def process_image(pid):
    src = img_index[pid]
    dst = os.path.join(PACK_DIR, "images", f"{pid}.jpg")
    try:
        img = Image.open(src).convert("RGB")
        w, h = img.size
        scale = IMG_SIZE / min(w, h)
        new_w, new_h = int(w * scale), int(h * scale)
        img = img.resize((new_w, new_h), Image.LANCZOS)
        left = (new_w - IMG_SIZE) // 2
        top = (new_h - IMG_SIZE) // 2
        img = img.crop((left, top, left + IMG_SIZE, top + IMG_SIZE))
        img.save(dst, "JPEG", quality=85)
        return True
    except:
        return False

with ThreadPoolExecutor(max_workers=8) as ex:
    futures = {ex.submit(process_image, pid): pid for pid in needed_ids}
    for f in as_completed(futures):
        if f.result():
            done += 1
        else:
            errors += 1
        if (done + errors) % 10000 == 0:
            print(f"    {done + errors:,} / {len(needed_ids):,}")

print(f"  Done: {done:,} images, {errors} errors")
PYEOF

PACK_SIZE=$(du -sh "$PACK_DIR" | cut -f1)
IMG_COUNT=$(ls "$PACK_DIR/images/" | wc -l)
echo "  Pack: $PACK_SIZE, $IMG_COUNT images"

# ══════════════════════════════════════════════════════════════
# STEP 2: Compress
# ══════════════════════════════════════════════════════════════
echo ""
echo "[2/5] Compressing..."
cd /tmp && tar czf gpu_pipeline_pack.tar.gz -C "$PACK_DIR" .
ARCHIVE_SIZE=$(du -sh /tmp/gpu_pipeline_pack.tar.gz | cut -f1)
echo "  Archive: $ARCHIVE_SIZE"

# ══════════════════════════════════════════════════════════════
# STEP 3: Find cheapest GPU
# ══════════════════════════════════════════════════════════════
echo ""
echo "[3/5] Finding GPU (>=${MIN_GPU_RAM}GB, <\$${MAX_GPU_COST}/hr)..."

OFFER=$(vastai search offers \
    "gpu_ram>=${MIN_GPU_RAM} num_gpus=1 inet_down>200 disk_space>=${DISK_SIZE} reliability>0.95 dph_total<=${MAX_GPU_COST}" \
    -o 'dph_total' --raw 2>/dev/null | python3 -c "
import json, sys
offers = json.load(sys.stdin)
if not offers:
    print('NONE')
    sys.exit(0)

# Rank by estimated total cost (price * estimated_hours)
# More VRAM & faster GPU = fewer hours
# Rough estimate: RTX4090(24GB)~3h, A6000(48GB)~2.5h, A100(80GB)~1.5h
gpu_speed = {
    'RTX_4090': 1.0, 'A100_SXM4': 0.6, 'A100_PCIE': 0.7, 'A100': 0.65,
    'RTX_A6000': 1.3, 'A6000': 1.3, 'RTX_3090': 1.8, 'RTX_A5000': 2.0,
    'RTX_4080': 1.3, 'RTX_4070_Ti': 1.6, 'L40': 0.9, 'L40S': 0.85,
    'H100': 0.5, 'RTX_3090_Ti': 1.7,
}
BASE_HOURS = 4  # estimated hours on RTX 4090

scored = []
for o in offers:
    name = o.get('gpu_name', '')
    speed = gpu_speed.get(name, 2.0)
    est_hours = BASE_HOURS * speed
    est_total = o['dph_total'] * est_hours
    scored.append((est_total, o, name, est_hours))

scored.sort(key=lambda x: x[0])
est_total, best, gpu_name, est_hours = scored[0]
print(f\"{best['id']}|{gpu_name}|{best['gpu_ram']/1024:.0f}GB|\${best['dph_total']:.3f}/hr|est \${est_total:.2f} total|~{est_hours:.1f}h|{best['inet_down']:.0f}Mbps\")
")

if [ "$OFFER" = "NONE" ]; then
    echo "  ERROR: No GPU found matching criteria. Try increasing MAX_GPU_COST."
    echo "  Pack is ready at: /tmp/gpu_pipeline_pack.tar.gz"
    exit 1
fi

OFFER_ID=$(echo "$OFFER" | cut -d'|' -f1)
GPU_INFO=$(echo "$OFFER" | cut -d'|' -f2-)
echo "  Best deal: $GPU_INFO (offer $OFFER_ID)"

# ══════════════════════════════════════════════════════════════
# STEP 4: Rent + Upload + Launch
# ══════════════════════════════════════════════════════════════
echo ""
echo "[4/5] Renting GPU..."

INSTANCE_ID=$(vastai create instance "$OFFER_ID" \
    --image "$DOCKER_IMAGE" \
    --disk "$DISK_SIZE" \
    --raw 2>/dev/null | python3 -c "
import json, sys
data = json.load(sys.stdin)
print(data.get('new_contract', 'ERROR'))
")

if [ "$INSTANCE_ID" = "ERROR" ] || [ -z "$INSTANCE_ID" ]; then
    echo "  ERROR: Failed to create instance"
    exit 1
fi

echo "  Instance: $INSTANCE_ID"
echo "  Waiting for instance to start..."

# Wait for running state (max 5 min)
for i in $(seq 1 30); do
    STATUS=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null | python3 -c "
import json, sys
d = json.load(sys.stdin)
print(d.get('actual_status', d.get('status_msg', 'unknown')))" 2>/dev/null || echo "unknown")
    echo "  [$i/30] Status: $STATUS"
    if [ "$STATUS" = "running" ]; then
        break
    fi
    if [ "$STATUS" = "error" ]; then
        echo "  ERROR: Instance failed to start. Destroying..."
        vastai destroy instance "$INSTANCE_ID"
        exit 1
    fi
    sleep 10
done

if [ "$STATUS" != "running" ]; then
    echo "  TIMEOUT: Instance not ready after 5 min. Destroying..."
    vastai destroy instance "$INSTANCE_ID"
    exit 1
fi

# Get SSH info
SSH_INFO=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null | python3 -c "
import json, sys
d = json.load(sys.stdin)
host = d.get('ssh_host', '')
port = d.get('ssh_port', '')
print(f'{host}|{port}')
")
SSH_HOST=$(echo "$SSH_INFO" | cut -d'|' -f1)
SSH_PORT=$(echo "$SSH_INFO" | cut -d'|' -f2)

echo "  SSH: ssh -p $SSH_PORT root@$SSH_HOST"
echo ""
echo "[5/5] Uploading data ($ARCHIVE_SIZE)..."

# Upload
scp -o StrictHostKeyChecking=no -o ConnectTimeout=30 -P "$SSH_PORT" \
    /tmp/gpu_pipeline_pack.tar.gz "root@$SSH_HOST:/workspace/pack.tar.gz"

echo "  Upload complete. Launching pipeline..."

# Get vast.ai API key for self-destruct
VASTAI_KEY=$(cat ~/.vast_api_key 2>/dev/null || echo "")

# Launch pipeline in background (nohup so it survives SSH disconnect)
ssh -o StrictHostKeyChecking=no -p "$SSH_PORT" "root@$SSH_HOST" bash -c "'
export VAST_INSTANCE_ID=$INSTANCE_ID
export VAST_API_KEY=$VASTAI_KEY

mkdir -p /workspace/pack
cd /workspace && tar xzf pack.tar.gz -C pack

# Copy scripts to workspace root
cp pack/scripts/*.py /workspace/
cp pack/gpu_master_pipeline.sh /workspace/

# Launch in background
nohup bash /workspace/gpu_master_pipeline.sh > /workspace/pipeline.log 2>&1 &
echo \"Pipeline launched (PID: \$!)\"
echo \"Monitor: ssh -p $SSH_PORT root@$SSH_HOST tail -f /workspace/pipeline.log\"
'"

echo ""
echo "══════════════════════════════════════════════"
echo " LAUNCHED!"
echo ""
echo " Instance: $INSTANCE_ID"
echo " SSH:      ssh -p $SSH_PORT root@$SSH_HOST"
echo " Logs:     ssh -p $SSH_PORT root@$SSH_HOST tail -f /workspace/pipeline.log"
echo " Results:  vastai copy $INSTANCE_ID:/workspace/results.tar.gz ."
echo ""
echo " Instance will self-destruct when done (or on error)."
echo " If self-destruct fails: vastai destroy instance $INSTANCE_ID"
echo "══════════════════════════════════════════════"
