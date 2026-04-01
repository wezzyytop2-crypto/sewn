"""Telegram bot for parser status notifications in readable Russian."""

import json
import os
import subprocess
import time
from pathlib import Path

import requests

from db_common import connect_catalog_db

FARFETCH_PROGRESS = Path("/home/fashion-search/data/farfetch_detail_progress.json")
STATE = Path("/home/fashion-search/data/.tg_state.json")
DISABLE_FLAG = Path("/home/fashion-search/data/.tg_notify_disabled")
FWD_LOG = Path("/home/fashion-search/data/logs/farfetch_detail_forward.log")
REV_LOG = Path("/home/fashion-search/data/logs/farfetch_detail_reverse.log")

if DISABLE_FLAG.exists() or os.getenv("TG_NOTIFY_ENABLED", "1").lower() not in {"1", "true", "yes", "on"}:
    raise SystemExit(0)

BOT = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
if not BOT or not CHAT:
    raise SystemExit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

MRP_NOTIFY_INTERVAL_SEC = int(os.getenv("MRP_NOTIFY_INTERVAL_SEC", "60"))


def send_message(text: str) -> None:
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT}/sendMessage",
            json={"chat_id": CHAT, "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
    except Exception:
        pass


def fmt_delta(val: int) -> str:
    if val > 0:
        return f"+{val}"
    elif val < 0:
        return str(val)
    return "0"


def get_pids(pattern: str) -> list[str]:
    proc = subprocess.run(
        ["pgrep", "-f", pattern],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        text=True,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def count_log_events(path: Path, old_offset: int) -> tuple[dict, int]:
    if not path.exists():
        return {"errors": 0, "blocks": 0, "cooldowns": 0, "ok": 0}, 0

    size = path.stat().st_size
    if old_offset > size:
        old_offset = 0

    with path.open("r", encoding="utf-8", errors="ignore") as f:
        f.seek(old_offset)
        chunk = f.read()
        new_offset = f.tell()

    stats = {
        "errors": chunk.count("ERROR:"),
        "blocks": chunk.count("BLOCK("),
        "cooldowns": chunk.count("cooldown after block streak"),
        "ok": chunk.count("imgs="),
    }
    return stats, new_offset


def load_state() -> dict:
    base = {
        "images": 0,
        "products": 0,
        "done_ids": 0,
        "done_with_images": 0,
        "done_without_images": 0,
        "fwd_offset": 0,
        "rev_offset": 0,
        "fwd_running": False,
        "rev_running": False,
        "fwd_pids": [],
        "rev_pids": [],
        "mrp_products": 0,
        "mrp_running": False,
        "mrp_pids": [],
        "mrp_last_notify_ts": 0,
    }

    if not STATE.exists():
        return base

    try:
        raw = json.loads(STATE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base.update(raw)
    except Exception:
        pass

    return base


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state), encoding="utf-8")


def main() -> None:
    if os.getenv("TG_NOTIFY_ENABLED", "1").lower() not in {"1", "true", "yes", "on"}:
        return
    if DISABLE_FLAG.exists():
        return

    old = load_state()

    con = connect_catalog_db()
    ff_images = con.execute(
        "SELECT COUNT(*) FROM product_images WHERE product_id LIKE 'farfetch_%'"
    ).fetchone()[0]
    ff_products = con.execute(
        "SELECT COUNT(DISTINCT product_id) FROM product_images WHERE product_id LIKE 'farfetch_%'"
    ).fetchone()[0]
    mrp_products = con.execute(
        "SELECT COUNT(*) FROM products WHERE source='mrporter'"
    ).fetchone()[0]
    con.close()

    ff_done_ids = 0
    ff_done_with_images = 0
    ff_done_without_images = 0
    if FARFETCH_PROGRESS.exists():
        try:
            done_ids = json.loads(FARFETCH_PROGRESS.read_text(encoding="utf-8")).get("done_ids", [])
            ff_done_ids = len(done_ids)
            con2 = connect_catalog_db()
            have_rows = con2.execute(
                "SELECT DISTINCT product_id FROM product_images WHERE product_id LIKE 'farfetch_%'"
            ).fetchall()
            con2.close()
            have_images = {r[0] for r in have_rows}
            ff_done_with_images = sum(1 for pid in done_ids if pid in have_images)
            ff_done_without_images = ff_done_ids - ff_done_with_images
        except Exception:
            ff_done_ids = 0
            ff_done_with_images = 0
            ff_done_without_images = 0

    fwd_stats, fwd_offset = count_log_events(FWD_LOG, int(old.get("fwd_offset", 0)))
    rev_stats, rev_offset = count_log_events(REV_LOG, int(old.get("rev_offset", 0)))

    ff_err_delta = fwd_stats["errors"] + rev_stats["errors"]
    ff_block_delta = fwd_stats["blocks"] + rev_stats["blocks"]
    ff_cooldown_delta = fwd_stats["cooldowns"] + rev_stats["cooldowns"]

    d_ff_images = ff_images - int(old.get("images", 0))
    d_ff_products = ff_products - int(old.get("products", 0))
    d_ff_done = ff_done_ids - int(old.get("done_ids", 0))
    d_ff_done_with_images = ff_done_with_images - int(old.get("done_with_images", 0))
    d_ff_done_without_images = ff_done_without_images - int(old.get("done_without_images", 0))
    d_mrp_products = mrp_products - int(old.get("mrp_products", 0))

    fwd_pids = get_pids("farfetch_detail_pass.py --forward --resume")
    rev_pids = get_pids("farfetch_detail_pass.py --reverse --resume")
    mrp_pids = get_pids("scrape_mrporter.py")

    fwd_running = bool(fwd_pids)
    rev_running = bool(rev_pids)
    mrp_running = bool(mrp_pids)

    old_fwd_running = bool(old.get("fwd_running", False))
    old_rev_running = bool(old.get("rev_running", False))
    old_mrp_running = bool(old.get("mrp_running", False))

    old_fwd_pids = list(old.get("fwd_pids", []))
    old_rev_pids = list(old.get("rev_pids", []))
    old_mrp_pids = list(old.get("mrp_pids", []))

    # ── Farfetch: start event ────────────────────────────────────
    ff_started = []
    if fwd_running and (not old_fwd_running or fwd_pids != old_fwd_pids):
        ff_started.append("forward")
    if rev_running and (not old_rev_running or rev_pids != old_rev_pids):
        ff_started.append("reverse")

    if ff_started:
        workers = " + ".join(ff_started)
        send_message(
            f"<b>Farfetch парсер запущен!</b>\n"
            f"Воркеры: {workers}\n\n"
            f"Фото в базе: <b>{ff_images:,}</b>\n"
            f"Товаров с фото: <b>{ff_products:,}</b>\n"
            f"Обработано товаров: <b>{ff_done_ids:,}</b>\n"
            f"  - с фото: {ff_done_with_images:,}\n"
            f"  - без фото: {ff_done_without_images:,}"
        )

    # ── Farfetch: periodic update ────────────────────────────────
    has_changes = (
        d_ff_images != 0
        or d_ff_products != 0
        or d_ff_done != 0
        or ff_err_delta > 0
        or ff_block_delta > 0
    )

    if has_changes:
        status_icon = ""
        if not fwd_running and not rev_running:
            status_icon = "ОСТАНОВЛЕН"
        elif fwd_running and rev_running:
            status_icon = "forward + reverse"
        elif fwd_running:
            status_icon = "forward"
        else:
            status_icon = "reverse"

        lines = [f"<b>Farfetch - обновление</b>"]
        lines.append(f"Статус: {status_icon}")
        lines.append("")
        lines.append(f"Новых фото: <b>{fmt_delta(d_ff_images)}</b> (всего {ff_images:,})")
        lines.append(f"Новых товаров: <b>{fmt_delta(d_ff_products)}</b> (всего {ff_products:,})")
        lines.append(f"Обработано: <b>{fmt_delta(d_ff_done)}</b> (всего {ff_done_ids:,})")

        if ff_err_delta > 0 or ff_block_delta > 0:
            lines.append("")
            if ff_err_delta > 0:
                lines.append(f"Ошибок: {ff_err_delta}")
            if ff_block_delta > 0:
                lines.append(f"Блокировок (429): {ff_block_delta}")
            if ff_cooldown_delta > 0:
                lines.append(f"Кулдаунов: {ff_cooldown_delta}")

        send_message("\n".join(lines))

    # ── Farfetch: stop event ─────────────────────────────────────
    ff_stopped = []
    if old_fwd_running and not fwd_running:
        ff_stopped.append("forward")
    if old_rev_running and not rev_running:
        ff_stopped.append("reverse")

    if ff_stopped and not ff_started:
        workers = " + ".join(ff_stopped)
        send_message(
            f"<b>Farfetch парсер остановлен</b>\n"
            f"Воркеры: {workers}\n\n"
            f"Фото в базе: {ff_images:,}\n"
            f"Товаров с фото: {ff_products:,}\n"
            f"Обработано товаров: {ff_done_ids:,}"
        )

    # ── MR PORTER ────────────────────────────────────────────────
    now_ts = int(time.time())
    last_mrp_notify_ts = int(old.get("mrp_last_notify_ts", 0) or 0)

    mrp_start = mrp_running and (not old_mrp_running or mrp_pids != old_mrp_pids)
    mrp_stop = old_mrp_running and not mrp_running

    if mrp_start:
        send_message(
            f"<b>MR PORTER парсер запущен!</b>\n"
            f"Товаров в базе: <b>{mrp_products:,}</b>"
        )

    should_send_mrp_update = False
    if d_mrp_products != 0:
        should_send_mrp_update = True
    elif mrp_running and (now_ts - last_mrp_notify_ts >= MRP_NOTIFY_INTERVAL_SEC):
        should_send_mrp_update = True
    elif mrp_stop:
        should_send_mrp_update = True

    if should_send_mrp_update:
        status = "работает" if mrp_running else "остановлен"
        send_message(
            f"<b>MR PORTER - обновление</b>\n"
            f"Статус: {status}\n"
            f"Новых товаров: <b>{fmt_delta(d_mrp_products)}</b> (всего {mrp_products:,})"
        )
        last_mrp_notify_ts = now_ts

    if mrp_stop and not mrp_start:
        send_message(
            f"<b>MR PORTER парсер остановлен</b>\n"
            f"Товаров в базе: {mrp_products:,}"
        )

    new_state = {
        "images": ff_images,
        "products": ff_products,
        "done_ids": ff_done_ids,
        "done_with_images": ff_done_with_images,
        "done_without_images": ff_done_without_images,
        "fwd_offset": fwd_offset,
        "rev_offset": rev_offset,
        "fwd_running": fwd_running,
        "rev_running": rev_running,
        "fwd_pids": fwd_pids,
        "rev_pids": rev_pids,
        "mrp_products": mrp_products,
        "mrp_running": mrp_running,
        "mrp_pids": mrp_pids,
        "mrp_last_notify_ts": last_mrp_notify_ts,
    }
    save_state(new_state)


if __name__ == "__main__":
    main()
