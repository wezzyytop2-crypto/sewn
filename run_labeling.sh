#!/bin/bash
PORT=${1:-8502}

# Kill any existing streamlit
pkill -9 -f streamlit 2>/dev/null
sleep 1

# Double-check port is free
PID=$(lsof -ti :$PORT 2>/dev/null)
if [ -n "$PID" ]; then
    kill -9 $PID 2>/dev/null
    sleep 1
fi

echo "Starting labeling UI on port $PORT..."
cd /home/fashion-search && streamlit run scripts/labeling_ui.py \
    --server.port $PORT \
    --server.address 0.0.0.0 \
    --server.headless true
