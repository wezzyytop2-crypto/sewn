#!/bin/bash
set -e
echo "════════════════════════════════════════"
echo " Fashion Search — Full GPU Pipeline"
echo "════════════════════════════════════════"
START=$(date +%s)

WORKSPACE="/workspace"
IMAGES="$WORKSPACE/images"
CROPPED="$WORKSPACE/images_cropped"
SCRIPTS="$WORKSPACE/scripts"
CHECKPOINTS="$WORKSPACE/checkpoints"
OUTPUT="$WORKSPACE/output"

mkdir -p "$CHECKPOINTS" "$OUTPUT" "$CROPPED"

# ── Step 1: Install dependencies ──
echo ""
echo "[1/5] Installing dependencies..."
pip install -q groundingdino-py --no-deps 2>/dev/null
pip install -q git+https://github.com/facebookresearch/sam2.git --no-deps 2>/dev/null
pip install -q open_clip_torch supervision 2>/dev/null

# Verify
python3 -c "
from groundingdino.util.inference import load_model, load_image, predict
from sam2.build_sam import build_sam2
from sam2.sam2_image_predictor import SAM2ImagePredictor
import open_clip
print('All imports OK')
" || { echo "FATAL: imports failed"; exit 1; }
echo "  Dependencies OK"

# ── Step 2: Download model weights ──
echo ""
echo "[2/5] Downloading model weights..."
cd "$CHECKPOINTS"

if [ ! -f groundingdino_swint_ogc.pth ] || [ ! -s groundingdino_swint_ogc.pth ]; then
    echo "  GroundingDINO config..."
    wget -q "https://raw.githubusercontent.com/IDEA-Research/GroundingDINO/main/groundingdino/config/GroundingDINO_SwinT_OGC.py" -O groundingdino_swint_ogc.py
    echo "  GroundingDINO weights (662MB)..."
    wget -q "https://github.com/IDEA-Research/GroundingDINO/releases/download/v0.1.0-alpha/groundingdino_swint_ogc.pth" -O groundingdino_swint_ogc.pth
fi

if [ ! -f sam2.1_hiera_small.pt ] || [ ! -s sam2.1_hiera_small.pt ]; then
    echo "  SAM2 hiera_small (176MB)..."
    wget -q "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_small.pt" -O sam2.1_hiera_small.pt
fi

echo "  Weights:"
ls -lh "$CHECKPOINTS"/*.pth "$CHECKPOINTS"/*.pt 2>/dev/null
echo "  Weights OK"

# ── Step 3: Segmentation ──
echo ""
echo "[3/5] Segmenting clothing from images..."
TOTAL_IMGS=$(find "$IMAGES" -type f \( -name "*.jpg" -o -name "*.png" -o -name "*.webp" \) | wc -l)
echo "  Total images: $TOTAL_IMGS"

python3 "$SCRIPTS/segment_clothing.py" \
    --input-dir "$IMAGES" \
    --output-dir "$CROPPED" \
    --csv "$WORKSPACE/legal_items_clean_final.csv" \
    --checkpoints-dir "$CHECKPOINTS" \
    --sam-size small \
    --save-format jpg \
    --max-hours 6.0 \
    2>&1 | tee "$OUTPUT/segmentation.log"

CROPPED_COUNT=$(find "$CROPPED" -type f | wc -l)
echo "  Cropped images: $CROPPED_COUNT"

# ── Step 4: Fine-tune CLIP on cropped images ──
echo ""
echo "[4/5] Fine-tuning CLIP on cropped images..."

# Point fine-tune to use cropped images
export DATA_DIR="$WORKSPACE"
export IMAGES_OVERRIDE="$CROPPED"
export OUTPUT_DIR="$OUTPUT"
export MAX_RUNTIME_HOURS="2"

python3 "$SCRIPTS/fine_tune_clip_v2.py" \
    --mode partial \
    --epochs 5 \
    --batch-size 24 \
    --lr 5e-5 \
    2>&1 | tee "$OUTPUT/training.log"

# ── Step 5: Pack results ──
echo ""
echo "[5/5] Packing results..."
cd "$OUTPUT"
tar czf /workspace/results.tar.gz \
    best_model.pt final_model.pt checkpoint.pt \
    segmentation.log training.log \
    2>/dev/null || true

ELAPSED=$(( $(date +%s) - START ))
echo ""
echo "════════════════════════════════════════"
echo " DONE in $(( ELAPSED / 60 )) min"
echo " Results: /workspace/results.tar.gz"
echo "════════════════════════════════════════"
