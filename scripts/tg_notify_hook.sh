#!/bin/bash
# Claude Code hook: send Telegram notification on assistant response
BOT_TOKEN="8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
CHAT_ID="673646514"

# Read hook input from stdin
INPUT=$(cat)

# Extract a preview of the message (first 200 chars)
MSG=$(echo "$INPUT" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    content = data.get('message', '')[:200]
    if content:
        print(content)
except:
    pass
" 2>/dev/null)

# Only send if there's actual content
if [ -n "$MSG" ]; then
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" \
        -d text="🤖 Claude Code:
$MSG" \
        -d parse_mode="" > /dev/null 2>&1
fi
