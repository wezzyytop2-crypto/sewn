#!/bin/bash
# ============================================================
# run_pipeline.sh — запуск эмбеддинг-пайплайна на vast.ai GPU
# Автоматически уничтожает инстанс при любом завершении (успех/краш)
# Usage: ./scripts/run_pipeline.sh <instance_id>
# ============================================================
set -euo pipefail

INSTANCE_ID="${1:?Usage: $0 <instance_id>}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

# --- Получить SSH реквизиты инстанса ---
echo "[pipeline] Получаю SSH реквизиты для инстанса $INSTANCE_ID..."
INSTANCE_JSON=$(vastai show instance "$INSTANCE_ID" --raw 2>/dev/null)
SSH_HOST=$(echo "$INSTANCE_JSON" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['ssh_host'])")
SSH_PORT=$(echo "$INSTANCE_JSON" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['ssh_port'])")
echo "[pipeline] SSH: root@$SSH_HOST:$SSH_PORT"

SSH_OPTS="-o StrictHostKeyChecking=no -o ServerAliveInterval=15 -o ServerAliveCountMax=10 -o ConnectTimeout=30 -p $SSH_PORT"
GPU="root@$SSH_HOST"

# --- Авто-выключение при любом выходе ---
cleanup() {
    EXIT_CODE=$?
    echo ""
    echo "[pipeline] EXIT CODE=$EXIT_CODE — уничтожаю инстанс $INSTANCE_ID..."
    vastai destroy instance "$INSTANCE_ID" --raw 2>/dev/null && echo "[pipeline] Инстанс $INSTANCE_ID уничтожен."
    if [ "$EXIT_CODE" -ne 0 ]; then
        echo "[pipeline] ВНИМАНИЕ: пайплайн завершился с ошибкой (код $EXIT_CODE)"
    else
        echo "[pipeline] Пайплайн завершён успешно."
    fi
}
trap cleanup EXIT

# --- Дождаться SSH доступности ---
echo "[pipeline] Жду SSH..."
for i in $(seq 1 30); do
    ssh $SSH_OPTS "$GPU" "echo ok" 2>/dev/null && break
    echo "  попытка $i/30..."
    sleep 10
done

# --- Установить зависимости на GPU ---
echo "[pipeline] Устанавливаю зависимости..."
ssh $SSH_OPTS "$GPU" "
pip install -q open_clip_torch pillow numpy 2>&1 | tail -3
echo 'deps ok'
"

# --- Скопировать скрипты ---
echo "[pipeline] Копирую скрипты..."
scp -P "$SSH_PORT" -o StrictHostKeyChecking=no \
    "$SCRIPT_DIR/gpu_receive.py" \
    "$GPU:/root/gpu_receive.py"

# --- Запустить пайплайн (stream VPS → GPU через SSH pipe) ---
echo "[pipeline] Запускаю пайплайн..."
echo "[pipeline] Стримлю $(wc -l < "$PROJECT_DIR/data/legal_items.csv") товаров..."

SKIP_FILE=""
# Если есть уже готовые ids — пропустить их
if [ -f "$PROJECT_DIR/data/done_ids.txt" ]; then
    SKIP_FILE="$PROJECT_DIR/data/done_ids.txt"
    echo "[pipeline] Пропускаю $(wc -l < "$SKIP_FILE") уже готовых"
fi

cd "$PROJECT_DIR"
if [ -n "$SKIP_FILE" ]; then
    python3 scripts/stream_images.py "$SKIP_FILE" | \
        ssh $SSH_OPTS "$GPU" "python3 /root/gpu_receive.py"
else
    python3 scripts/stream_images.py | \
        ssh $SSH_OPTS "$GPU" "python3 /root/gpu_receive.py"
fi

echo "[pipeline] Эмбеддинги готовы. Скачиваю результаты..."

# --- Скачать результаты ---
mkdir -p "$PROJECT_DIR/data/embeddings"
scp -P "$SSH_PORT" -o StrictHostKeyChecking=no \
    "$GPU:/workspace/output/embeddings.npy" \
    "$PROJECT_DIR/data/embeddings/embeddings.npy"
scp -P "$SSH_PORT" -o StrictHostKeyChecking=no \
    "$GPU:/workspace/output/ids.txt" \
    "$PROJECT_DIR/data/embeddings/ids.txt"

echo "[pipeline] Скачано:"
ls -lh "$PROJECT_DIR/data/embeddings/"

# --- Загрузить в Qdrant ---
echo "[pipeline] Загружаю в Qdrant..."
python3 "$SCRIPT_DIR/load_embeddings_to_qdrant.py" \
    "$PROJECT_DIR/data/embeddings/embeddings.npy" \
    "$PROJECT_DIR/data/embeddings/ids.txt"

echo "[pipeline] ВСЁ ГОТОВО!"
# cleanup() вызовется автоматически через trap EXIT
