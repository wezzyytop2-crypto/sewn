#!/bin/bash
# ══════════════════════════════════════════════════════════════
# GPU Master Pipeline — runs ON the vast.ai instance
# Segmentation → Embeddings → Fine-tune → Pack results → Self-destruct
# ══════════════════════════════════════════════════════════════
set -euo pipefail

WORKSPACE="/workspace"
DATA="$WORKSPACE/data"
IMAGES="$DATA/images"
CROPPED="$DATA/images_cropped"
OUTPUT="$WORKSPACE/output"
LOGFILE="$WORKSPACE/pipeline.log"

# Auto-destroy on ANY exit (success or failure)
INSTANCE_ID="${VAST_INSTANCE_ID:-}"
VASTAI_KEY="${VAST_API_KEY:-}"

self_destruct() {
    echo "════ PIPELINE FINISHED ════" | tee -a "$LOGFILE"
    
    # Pack whatever results we have
    echo "Packing results..." | tee -a "$LOGFILE"
    cd "$WORKSPACE"
    tar czf "$WORKSPACE/results.tar.gz" -C "$OUTPUT" . 2>/dev/null || true
    ls -lh "$WORKSPACE/results.tar.gz" 2>/dev/null || true
    
    echo "Results at: $WORKSPACE/results.tar.gz" | tee -a "$LOGFILE"
    
    # Self-destruct
    if [ -n "$INSTANCE_ID" ] && [ -n "$VASTAI_KEY" ]; then
        echo "AUTO-DESTROYING instance $INSTANCE_ID in 60 seconds..." | tee -a "$LOGFILE"
        echo "Download results NOW: vastai copy $INSTANCE_ID:/workspace/results.tar.gz ." | tee -a "$LOGFILE"
        sleep 60
        pip install -q vastai 2>/dev/null || true
        vastai destroy instance "$INSTANCE_ID" --api-key "$VASTAI_KEY" 2>/dev/null || true
    else
        echo "No VAST credentials — instance NOT destroyed. Destroy manually!" | tee -a "$LOGFILE"
    fi
}
trap self_destruct EXIT

log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOGFILE"; }

die() { log "FATAL: $*"; exit 1; }

check_gpu() {
    python3 -c "import torch; assert torch.cuda.is_available(), 'No GPU'; print(f'GPU: {torch.cuda.get_device_name(0)}, {torch.cuda.get_device_properties(0).total_mem/1e9:.1f}GB')" \
        || die "No GPU detected"
}

# ══════════════════════════════════════════════════════════════
# STEP 0: Validate everything before doing anything
# ══════════════════════════════════════════════════════════════
log "═══ STEP 0: VALIDATION ═══"
check_gpu

mkdir -p "$DATA" "$CROPPED" "$OUTPUT"

# Unpack data if needed
if [ -f "$WORKSPACE/pack.tar.gz" ] && [ ! -d "$WORKSPACE/pack" ]; then
    log "Unpacking data..."
    mkdir -p "$WORKSPACE/pack"
    tar xzf "$WORKSPACE/pack.tar.gz" -C "$WORKSPACE/pack"
fi

PACK="$WORKSPACE/pack"

# Move images to data dir (handle large file counts)
if [ -d "$PACK/images" ] && [ ! "$(ls -A $IMAGES 2>/dev/null)" ]; then
    log "Moving images to $IMAGES..."
    mkdir -p "$IMAGES"
    find "$PACK/images" -type f \( -name "*.jpg" -o -name "*.jpeg" -o -name "*.png" -o -name "*.webp" \) \
        -exec mv -t "$IMAGES" {} +
    log "  Moved $(ls $IMAGES | wc -l) images"
fi

# Copy pairs and CSV
[ -f "$PACK/finetune_pairs.json" ] && cp "$PACK/finetune_pairs.json" "$DATA/"
[ -f "$PACK/legal_items_clean_final.csv" ] && cp "$PACK/legal_items_clean_final.csv" "$DATA/"
[ -d "$PACK/scripts" ] && cp "$PACK/scripts/"*.py "$WORKSPACE/" 2>/dev/null || true

# Validate
IMG_COUNT=$(ls "$IMAGES" 2>/dev/null | wc -l)
[ "$IMG_COUNT" -gt 0 ] || die "No images in $IMAGES"
[ -f "$DATA/finetune_pairs.json" ] || die "No finetune_pairs.json in $DATA"
log "  Images: $IMG_COUNT"
log "  Pairs: $(python3 -c "import json; print(len(json.load(open('$DATA/finetune_pairs.json'))))")"
log "  Validation OK ✓"

# ══════════════════════════════════════════════════════════════
# STEP 1: Install dependencies
# ══════════════════════════════════════════════════════════════
log "═══ STEP 1: INSTALLING DEPS ═══"

pip install -q open-clip-torch pillow tqdm 2>&1 | tail -3

# Segmentation deps (Grounding DINO + SAM2)
SKIP_SEGMENT=0
if [ -f "$PACK/skip_segmentation" ]; then
    log "  Skipping segmentation (flag file found)"
    SKIP_SEGMENT=1
else
    log "  Installing Grounding DINO..."
    pip install -q grounding-dino-py 2>&1 | tail -3 || {
        log "  grounding-dino-py failed, trying from source..."
        pip install -q "git+https://github.com/IDEA-Research/GroundingDINO.git" 2>&1 | tail -3 || {
            log "  WARNING: Grounding DINO install failed — skipping segmentation"
            SKIP_SEGMENT=1
        }
    }

    if [ "$SKIP_SEGMENT" -eq 0 ]; then
        log "  Installing SAM2..."
        pip install -q sam-2 2>&1 | tail -3 || {
            pip install -q "git+https://github.com/facebookresearch/sam2.git" 2>&1 | tail -3 || {
                log "  WARNING: SAM2 install failed — skipping segmentation"
                SKIP_SEGMENT=1
            }
        }
    fi

    if [ "$SKIP_SEGMENT" -eq 0 ]; then
        log "  Downloading model weights..."
        mkdir -p /root/models
        [ -f /root/models/groundingdino_swint_ogc.pth ] || \
            wget -q -O /root/models/groundingdino_swint_ogc.pth \
            "https://github.com/IDEA-Research/GroundingDINO/releases/download/v0.1.0-alpha/groundingdino_swint_ogc.pth"
        [ -f /root/models/GroundingDINO_SwinT_OGC.py ] || \
            wget -q -O /root/models/GroundingDINO_SwinT_OGC.py \
            "https://raw.githubusercontent.com/IDEA-Research/GroundingDINO/main/groundingdino/config/GroundingDINO_SwinT_OGC.py"
        [ -f /root/models/sam2.1_hiera_s.pt ] || \
            wget -q -O /root/models/sam2.1_hiera_s.pt \
            "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_small.pt"
        log "  Weights downloaded"
    fi
fi

log "  Dependencies OK ✓"

# ══════════════════════════════════════════════════════════════
# STEP 2: Segmentation (crop clothing items)
# ══════════════════════════════════════════════════════════════
if [ "$SKIP_SEGMENT" -eq 0 ] && [ -f "$WORKSPACE/segment_clothing.py" ]; then
    log "═══ STEP 2: SEGMENTATION ═══"
    
    CSV_ARG=""
    [ -f "$DATA/legal_items_clean_final.csv" ] && CSV_ARG="--csv $DATA/legal_items_clean_final.csv"
    
    python3 "$WORKSPACE/segment_clothing.py" \
        --input-dir "$IMAGES" \
        --output-dir "$CROPPED" \
        --sam-size small \
        --max-hours 5 \
        --save-format jpg \
        $CSV_ARG \
        2>&1 | tee -a "$LOGFILE"
    
    CROP_COUNT=$(ls "$CROPPED" 2>/dev/null | wc -l)
    log "  Segmented: $CROP_COUNT images"
    
    # Use cropped images for training if we got enough
    if [ "$CROP_COUNT" -gt 1000 ]; then
        TRAIN_IMAGES="$CROPPED"
        log "  Using cropped images for training"
    else
        TRAIN_IMAGES="$IMAGES"
        log "  Too few crops — using original images"
    fi
else
    log "═══ STEP 2: SEGMENTATION SKIPPED ═══"
    TRAIN_IMAGES="$IMAGES"
fi

# ══════════════════════════════════════════════════════════════
# STEP 3: Fine-tune CLIP
# ══════════════════════════════════════════════════════════════
log "═══ STEP 3: FINE-TUNE CLIP ═══"

# Point training at correct directories
export DATA_DIR="$DATA"
export OUTPUT_DIR="$OUTPUT"
export MAX_RUNTIME_HOURS="3"

# If using cropped images, symlink them into data/images
if [ "$TRAIN_IMAGES" = "$CROPPED" ]; then
    rm -rf "$DATA/images_train"
    ln -sf "$CROPPED" "$DATA/images_train"
    # Patch IMAGES_DIR in the script
    export IMAGES_OVERRIDE="$CROPPED"
fi

GPU_MEM=$(python3 -c "import torch; print(torch.cuda.get_device_properties(0).total_mem // (1024**3))")
log "  GPU memory: ${GPU_MEM}GB"

# Pick batch size based on GPU memory
if [ "$GPU_MEM" -ge 40 ]; then
    BS=48
elif [ "$GPU_MEM" -ge 24 ]; then
    BS=24
elif [ "$GPU_MEM" -ge 16 ]; then
    BS=16
elif [ "$GPU_MEM" -ge 12 ]; then
    BS=8
else
    BS=4
fi
log "  Batch size: $BS"

python3 "$WORKSPACE/fine_tune_clip_v2.py" \
    --mode partial \
    --epochs 5 \
    --batch-size "$BS" \
    --lr 5e-5 \
    2>&1 | tee -a "$LOGFILE"

log "  Fine-tune complete ✓"

# ══════════════════════════════════════════════════════════════
# STEP 4: Pack results
# ══════════════════════════════════════════════════════════════
log "═══ STEP 4: PACKING RESULTS ═══"
ls -lh "$OUTPUT/" 2>/dev/null | tee -a "$LOGFILE"
log "  Pipeline complete! Results in $OUTPUT"
log "  Download: vastai copy $INSTANCE_ID:/workspace/results.tar.gz ."
