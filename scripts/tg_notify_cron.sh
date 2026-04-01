#!/bin/bash
export TELEGRAM_BOT_TOKEN=8663782519:AAHCOaNMAEEOx9HUFh_fMbWBfFlHuZMqYH0
export TELEGRAM_CHAT_ID=673646514
export DATABASE_URL=postgresql://fashion_user:Aeu53WRTsFyKpSdPerNXEeGM@127.0.0.1:5432/fashion_search
cd /home/fashion-search/scripts
/home/fashion-search/.venv/bin/python tg_notify_parser.py >> /home/fashion-search/data/logs/tg_notify.log 2>&1
