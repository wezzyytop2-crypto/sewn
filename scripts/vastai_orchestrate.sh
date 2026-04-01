#!/bin/bash
set -euo pipefail

# ══════════════════════════════════════════════════
# Vast.ai Fine-Tune Orchestrator
# Prepares data, rents GPU, trains, downloads, destroys
# ══════════════════════════════════════════════════

WORK_DIR="/home/fashion-search"
PACK_DIR="/tmp/finetune_pack"
TRIPLETS=50000        # number of triplets to use
IMG_SIZE=224          # resize images to this (CLIP native)
MAX_HOURS=2           # auto-kill training after this
GPU_BUDGET="3.00"     # max $/hr

echo "═══════════════════════════════════════"
echo " Vast.ai CLIP Fine-Tune Orchestrator"
echo "═══════════════════════════════════════"

# ── Step 1: Prepare data pack ──
echo ""
echo "[1/6] Preparing data pack..."
rm -rf "$PACK_DIR"
mkdir -p "$PACK_DIR/images" "$PACK_DIR/scripts"

python3 << 'PYEOF'
import json, os, random, sys
from PIL import Image
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

random.seed(42)
TRIPLETS = 50000
IMG_SIZE = 224
PACK_DIR = "/tmp/finetune_pack"
IMG_DIR = "/home/fashion-search/data/images"

# Load and subsample triplets
print("  Loading triplets...")
with open("/home/fashion-search/data/finetune_pairs.json") as f:
    all_pairs = json.load(f)

random.shuffle(all_pairs)

# Build image index
print("  Indexing images...")
img_index = {}
for brand in os.listdir(IMG_DIR):
    bp = os.path.join(IMG_DIR, brand)
    if not os.path.isdir(bp):
        continue
    for fname in os.listdir(bp):
        stem = os.path.splitext(fname)[0]
        img_index[stem] = os.path.join(bp, fname)

# Select triplets where all 3 images exist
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

print(f"  Selected {len(valid):,} triplets, {len(needed_ids):,} unique images")

# Save triplets
with open(f"{PACK_DIR}/finetune_pairs.json", "w") as f:
    json.dump(valid, f)

# Resize and copy images
print(f"  Resizing {len(needed_ids):,} images to {IMG_SIZE}x{IMG_SIZE}...")
done = 0
errors = 0

def process_image(pid):
    src = img_index[pid]
    dst = os.path.join(PACK_DIR, "images", f"{pid}.jpg")
    try:
        img = Image.open(src).convert("RGB")
        # Resize shortest side to IMG_SIZE, then center crop — preserves proportions
        w, h = img.size
        scale = IMG_SIZE / min(w, h)
        new_w, new_h = int(w * scale), int(h * scale)
        img = img.resize((new_w, new_h), Image.LANCZOS)
        # Center crop to IMG_SIZE x IMG_SIZE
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

# Copy training script
cp "$WORK_DIR/scripts/fine_tune_clip_v2.py" "$PACK_DIR/scripts/"

# Create remote runner script
cat > "$PACK_DIR/run_training.sh" << 'RUNNER'
#!/bin/bash
set -euo pipefail

echo "=== Remote Training Script ==="
INSTANCE_ID=$(cat /tmp/instance_id 2>/dev/null || echo "")
VASTAI_KEY=$(cat /tmp/vastai_key 2>/dev/null || echo "")

cleanup() {
    echo "=== Saving results ==="
    # Pack model files
    cd /workspace
    tar czf /workspace/results.tar.gz -C /workspace/output . 2>/dev/null || true
    echo "Results packed. Download with: vastai copy $INSTANCE_ID:/workspace/results.tar.gz ."

    # Auto-destroy if we have credentials
    if [ -n "$INSTANCE_ID" ] && [ -n "$VASTAI_KEY" ]; then
        echo "=== Auto-destroying instance $INSTANCE_ID ==="
        pip install -q vastai 2>/dev/null
        vastai destroy instance "$INSTANCE_ID" --api-key "$VASTAI_KEY" || true
    fi
}
trap cleanup EXIT

echo "Installing dependencies..."
pip install -q open-clip-torch pillow tqdm 2>&1 | tail -1

echo "Setting up data..."
mkdir -p /workspace/output

export DATA_DIR="/workspace/data"
export OUTPUT_DIR="/workspace/output"
export MAX_RUNTIME_HOURS="2"

mkdir -p "$DATA_DIR/images"

# Images are flat in pack/images/ — move to data/images/
if [ -d /workspace/pack/images ]; then
    mv /workspace/pack/images/* "$DATA_DIR/images/" 2>/dev/null || true
fi
cp /workspace/pack/finetune_pairs.json "$DATA_DIR/"

echo "Starting training..."
python3 /workspace/pack/scripts/fine_tune_clip_v2.py \
    --mode partial \
    --epochs 10 \
    --batch-size 32 \
    --lr 5e-5

echo "=== Training Complete ==="
RUNNER
chmod +x "$PACK_DIR/run_training.sh"

# Check pack size
echo ""
PACK_SIZE=$(du -sh "$PACK_DIR" | cut -f1)
echo "  Pack size: $PACK_SIZE"
IMG_COUNT=$(ls "$PACK_DIR/images/" | wc -l)
echo "  Images: $IMG_COUNT"

echo ""
echo "[2/6] Compressing..."
cd /tmp && tar czf finetune_pack.tar.gz -C "$PACK_DIR" .
ARCHIVE_SIZE=$(du -sh /tmp/finetune_pack.tar.gz | cut -f1)
echo "  Archive: $ARCHIVE_SIZE"

echo ""
echo "═══════════════════════════════════════"
echo " Data pack ready: /tmp/finetune_pack.tar.gz ($ARCHIVE_SIZE)"
echo ""
echo " Next steps (run manually):"
echo ""
echo " # 1. Find cheapest GPU:"
echo " vastai search offers 'gpu_ram>=12 num_gpus=1 inet_down>200 disk_space>=30' -o 'dph_total' --raw | head -5"
echo ""
echo " # 2. Create instance (replace OFFER_ID):"
echo " vastai create instance OFFER_ID --image pytorch/pytorch:2.1.0-cuda12.1-cudnn8-runtime --disk 30"
echo ""
echo " # 3. Upload data:"
echo " vastai copy /tmp/finetune_pack.tar.gz INSTANCE_ID:/workspace/pack.tar.gz"
echo ""
echo " # 4. SSH in and run:"
echo " vastai ssh INSTANCE_ID"
echo " cd /workspace && tar xzf pack.tar.gz -C pack && bash pack/run_training.sh"
echo ""
echo " # 5. Download results:"
echo " vastai copy INSTANCE_ID:/workspace/results.tar.gz /home/fashion-search/models/"
echo ""
echo " # 6. Destroy instance:"
echo " vastai destroy instance INSTANCE_ID"
echo ""
echo "═══════════════════════════════════════"
