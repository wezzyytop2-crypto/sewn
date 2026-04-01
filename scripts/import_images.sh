#!/usr/bin/env bash
# Import images from GPU to local storage + update DB
set -euo pipefail

GPU_HOST="root@ssh3.vast.ai"
GPU_PORT=14554
LOCAL_DIR="/home/fashion-search/data/images"
LOG="/home/fashion-search/data/logs/import_images.log"

mkdir -p "$LOCAL_DIR" "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1

echo "=== IMPORT START $(date) ==="

# Step 1: Check GPU is done
echo "[1/4] Checking GPU status..."
DONE=$(ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -p "$GPU_PORT" "$GPU_HOST" \
    "test -f /root/data/PIPELINE_DONE && echo yes || echo no" 2>/dev/null)

if [ "$DONE" != "yes" ]; then
    echo "GPU pipeline not done yet. Exiting."
    exit 0
fi

# Step 2: Copy images via rsync
echo "[2/4] Syncing images..."
rsync -avz --progress \
    -e "ssh -o StrictHostKeyChecking=no -p $GPU_PORT" \
    "$GPU_HOST:/root/data/images_cache/" "$LOCAL_DIR/"

TOTAL=$(find "$LOCAL_DIR" -type f -name "*.jpg" | wc -l)
echo "Synced $TOTAL images to $LOCAL_DIR"

# Step 3: Update DB with local paths
echo "[3/4] Updating database..."
sudo -u postgres psql -d fashion_search << 'SQL'
-- Update product_images table
-- Filename format: {product_id}__{position}.jpg
UPDATE product_images pi
SET local_image_path = '/images/' || pi.product_id || '__' || pi.position || '.jpg'
WHERE EXISTS (
    SELECT 1 FROM pg_catalog.pg_stat_file(
        '/home/fashion-search/data/images/' || pi.product_id || '__' || pi.position || '.jpg'
    )
);

-- Update products table (main image = position 0 or from image_url)
UPDATE products p
SET local_image_path = '/images/' || p.id || '__0.jpg'
WHERE EXISTS (
    SELECT 1 FROM pg_catalog.pg_stat_file(
        '/home/fashion-search/data/images/' || p.id || '__0.jpg'
    )
);
SQL

echo "[4/4] Done!"
echo "=== IMPORT COMPLETE $(date) ==="
