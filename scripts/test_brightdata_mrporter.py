#!/usr/bin/env python3
"""
Quick MR PORTER connectivity test through Bright Data Scraping Browser.

This script does NOT write to DB. It only validates if target pages load and
how many product links are visible on first page for selected designers.

Usage:
  python scripts/test_brightdata_mrporter.py --designers acne-studios,balenciaga
  python scripts/test_brightdata_mrporter.py --env-file /home/fashion-search/data/.brightdata_env
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright


DEFAULT_ENV_FILE = Path("/home/fashion-search/data/.brightdata_env")
DEFAULT_REPORT_FILE = Path("/home/fashion-search/data/reports/brightdata_mrporter_test.json")
DEFAULT_DESIGNERS = ["acne-studios", "balenciaga"]
DEFAULT_BASE_URL = "https://www.mrporter.com/en-us/mens/designer/{slug}?pageNumber=1"


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def mask_ws_endpoint(ws: str) -> str:
    if "@" not in ws or "://" not in ws:
        return ws
    left, right = ws.split("@", 1)
    scheme, creds = left.split("://", 1)
    if ":" in creds:
        user, _ = creds.split(":", 1)
        return f"{scheme}://{user}:***@{right}"
    return f"{scheme}://***@{right}"


def build_ws_endpoint() -> str:
    full = os.getenv("BRIGHTDATA_WS_ENDPOINT", "").strip()
    if full:
        return full

    customer = os.getenv("BRIGHTDATA_CUSTOMER_ID", "").strip()
    zone = os.getenv("BRIGHTDATA_ZONE", "").strip()
    password = os.getenv("BRIGHTDATA_PASSWORD", "").strip()
    host = os.getenv("BRIGHTDATA_BROWSER_HOST", "brd.superproxy.io").strip()
    port = os.getenv("BRIGHTDATA_BROWSER_PORT", "9222").strip()

    if not customer or not zone or not password:
        raise SystemExit(
            "Missing Bright Data credentials. Set BRIGHTDATA_CUSTOMER_ID, BRIGHTDATA_ZONE, BRIGHTDATA_PASSWORD "
            "or provide full BRIGHTDATA_WS_ENDPOINT."
        )

    user = f"brd-customer-{customer}-zone-{zone}"
    return f"wss://{quote(user, safe='-._~')}:{quote(password, safe='-._~')}@{host}:{port}"


def is_blocked(title: str, body_text: str) -> bool:
    t = (title or "").lower()
    b = (body_text or "").lower()
    needles = [
        "access denied",
        "forbidden",
        "captcha",
        "challenge",
        "temporarily unavailable",
        "blocked",
    ]
    return any(n in t or n in b for n in needles)


@dataclass
class DesignerResult:
    designer: str
    url: str
    status: int | None
    title: str
    blocked: bool
    product_links: int
    sample_ids: list[str]
    error: str = ""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    p.add_argument("--report-file", default=str(DEFAULT_REPORT_FILE))
    p.add_argument("--designers", default=",".join(DEFAULT_DESIGNERS))
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p.add_argument("--nav-timeout-ms", type=int, default=90000)
    p.add_argument("--pause-sec", type=float, default=3.0)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file(Path(args.env_file))

    ws_endpoint = build_ws_endpoint()
    designers = [x.strip() for x in args.designers.split(",") if x.strip()]
    if not designers:
        raise SystemExit("No designers provided")

    print(f"Bright Data endpoint: {mask_ws_endpoint(ws_endpoint)}", flush=True)
    print(f"Designers: {', '.join(designers)}", flush=True)

    results: list[DesignerResult] = []
    started_at = int(time.time())

    with sync_playwright() as p:
        browser = None
        connect_errors: list[str] = []
        for mode in ("cdp", "ws"):
            try:
                if mode == "cdp":
                    browser = p.chromium.connect_over_cdp(ws_endpoint, timeout=90000)
                else:
                    browser = p.chromium.connect(ws_endpoint, timeout=90000)
                print(f"Connected via mode={mode}", flush=True)
                break
            except Exception as exc:
                connect_errors.append(f"{mode}: {exc}")
        if browser is None:
            raise SystemExit("Failed to connect to Bright Data endpoint: " + " | ".join(connect_errors))

        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_navigation_timeout(args.nav_timeout_ms)

        for slug in designers:
            url = args.base_url.format(slug=slug)
            status = None
            title = ""
            blocked = False
            sample_ids: list[str] = []
            product_links = 0
            err = ""

            print(f"[{slug}] {url}", flush=True)
            try:
                resp = page.goto(url, wait_until="domcontentloaded")
                status = resp.status if resp else None
                time.sleep(args.pause_sec)
                title = page.title()
                body_text = page.inner_text("body")[:4000]
                blocked = is_blocked(title, body_text)

                hrefs = page.eval_on_selector_all(
                    "a[href*='/product/']",
                    "els => Array.from(new Set(els.map(e => e.href).filter(Boolean)))",
                )
                ids: list[str] = []
                for h in hrefs:
                    m = re.search(r"/product/([A-Za-z0-9]+)", h or "")
                    if m:
                        ids.append(m.group(1))
                product_links = len(ids)
                sample_ids = ids[:8]
                print(
                    f"  status={status} blocked={blocked} links={product_links} title={title[:80]}",
                    flush=True,
                )
            except Exception as exc:
                err = str(exc)
                print(f"  error={err}", flush=True)

            results.append(
                DesignerResult(
                    designer=slug,
                    url=url,
                    status=status,
                    title=title,
                    blocked=blocked,
                    product_links=product_links,
                    sample_ids=sample_ids,
                    error=err,
                )
            )

        try:
            page.close()
            context.close()
            browser.close()
        except Exception:
            pass

    report_path = Path(args.report_file)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "started_at": started_at,
        "finished_at": int(time.time()),
        "endpoint_masked": mask_ws_endpoint(ws_endpoint),
        "designers": designers,
        "results": [asdict(r) for r in results],
    }
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {report_path}", flush=True)

    ok_any = any((not r.blocked) and (not r.error) and (r.product_links > 0) for r in results)
    return 0 if ok_any else 2


if __name__ == "__main__":
    sys.exit(main())
