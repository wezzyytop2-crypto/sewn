#!/bin/bash
# Send a Telegram notification
# Usage: tg_notify.sh "message text"
BOT_TOKEN="8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
CHAT_ID="673646514"
MSG="${1:-No message}"
curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
    -d chat_id="$CHAT_ID" \
    -d text="$MSG" > /dev/null 2>&1
