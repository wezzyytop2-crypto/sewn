#!/usr/bin/env bash
set -euo pipefail

# Fetch completed vectors from Vast.ai GPU and deploy
# This script is meant to be run periodically (e.g. every 10 min via cron/timer)

GPU_HOST="ssh3.vast.ai"
GPU_PORT="14554"
GPU_SSH="ssh -o StrictHostKeyChecking=no -o ConnectTimeout=15 -p $GPU_PORT root@$GPU_HOST"
LOG="/home/fashion-search/data/logs/fetch_vectors.log"
LOCK="/tmp/fetch_vectors.lock"

mkdir -p "$(dirname "$LOG")"
exec >> "$LOG" 2>&1
echo ""
echo "=== CHECK $(date) ==="

# Prevent concurrent runs
if [ -f "$LOCK" ]; then
    echo "Lock file exists, skipping"
    exit 0
fi
trap "rm -f $LOCK" EXIT
touch "$LOCK"

# Check if GPU instance is reachable
if ! $GPU_SSH "echo ok" > /dev/null 2>&1; then
    echo "GPU not reachable, skipping"
    exit 0
fi

# Check if pipeline is done
if ! $GPU_SSH "test -f /root/PIPELINE_DONE" 2>/dev/null; then
    # Show progress
    PROGRESS=$($GPU_SSH "tail -3 /root/pipeline.log 2>/dev/null" 2>/dev/null || echo "no log")
    echo "Pipeline still running:"
    echo "  $PROGRESS"
    exit 0
fi

echo "PIPELINE DONE! Fetching results..."

# Stop fashion-search service to release Qdrant lock
echo "Stopping fashion-search service..."
systemctl stop fashion-search
sleep 2
rm -f /home/fashion-search/data/qdrant_db/.lock

# Backup current Qdrant
echo "Backing up current Qdrant..."
BACKUP="/home/fashion-search/data/qdrant_db_backup_$(date +%Y%m%d_%H%M)"
cp -r /home/fashion-search/data/qdrant_db "$BACKUP"

# Download new Qdrant from GPU
echo "Downloading new Qdrant from GPU..."
$GPU_SSH "cd /root/data && tar czf - qdrant_db/" | tar xzf - -C /home/fashion-search/data/
rm -f /home/fashion-search/data/qdrant_db/.lock

echo "Qdrant downloaded successfully"

# Start fashion-search service
echo "Starting fashion-search service..."
systemctl start fashion-search
sleep 30

# Health check
HEALTH=$(curl -s http://127.0.0.1:8000/health 2>/dev/null || echo "FAIL")
echo "Health: $HEALTH"

if echo "$HEALTH" | grep -q "engine_ready.*true"; then
    echo "SUCCESS! Service is healthy with new vectors."

    # Destroy GPU instance to stop billing
    echo "Destroying GPU instance..."
    INSTANCES=$(vastai show instances --raw 2>/dev/null | python3 -c "import json,sys; [print(i['id']) for i in json.load(sys.stdin)]" 2>/dev/null || true)
    for IID in $INSTANCES; do
        echo "  Destroying instance $IID"
        vastai destroy instance "$IID" 2>/dev/null || true
    done

    # Remove backup (new one works)
    rm -rf "$BACKUP"

    echo "=== DEPLOYMENT COMPLETE $(date) ==="
else
    echo "ERROR: Service not healthy! Rolling back..."
    rm -rf /home/fashion-search/data/qdrant_db
    mv "$BACKUP" /home/fashion-search/data/qdrant_db
    rm -f /home/fashion-search/data/qdrant_db/.lock
    systemctl restart fashion-search
    echo "Rolled back to previous Qdrant"
fi
