#!/usr/bin/env python3
"""
Quick Farfetch connectivity test through Bright Data Browser API.

Does not write to DB. Validates that listing pages load and product links are visible.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

DEFAULT_ENV_FILE = Path("/home/fashion-search/data/.brightdata_env")
DEFAULT_REPORT_FILE = Path("/home/fashion-search/data/reports/brightdata_farfetch_test.json")
DEFAULT_BRANDS = ["balenciaga", "acne-studios"]
DEFAULT_BASE_URL = "https://www.farfetch.com/de/shopping/men/{slug}/items.aspx?page={page}"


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


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"(wss?://[^:@\\s]+:)[^@\\s]+@", r"\\1***@", text)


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
        raise SystemExit("Missing Bright Data credentials")

    user = f"brd-customer-{customer}-zone-{zone}"
    return f"wss://{quote(user, safe='-._~')}:{quote(password, safe='-._~')}@{host}:{port}"


def is_blocked(status: int | None, title: str, body: str) -> bool:
    if status in (403, 429):
        return True
    hay = f"{title}\n{body}".lower()
    needles = [
        "access denied",
        "forbidden",
        "captcha",
        "verify you are human",
        "attention required",
        "blocked",
        "temporarily unavailable",
    ]
    return any(n in hay for n in needles)


@dataclass
class BrandResult:
    slug: str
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
    p.add_argument("--brands", default=",".join(DEFAULT_BRANDS))
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--nav-timeout-ms", type=int, default=90000)
    p.add_argument("--pause-sec", type=float, default=2.2)
    p.add_argument("--retries", type=int, default=3)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file(Path(args.env_file))

    ws_endpoint = build_ws_endpoint()
    brands = [x.strip() for x in args.brands.split(",") if x.strip()]
    if not brands:
        raise SystemExit("No brands provided")

    print(f"Bright Data endpoint: {mask_ws_endpoint(ws_endpoint)}", flush=True)
    print(f"Brands: {', '.join(brands)}", flush=True)

    started_at = int(time.time())
    results: list[BrandResult] = []

    with sync_playwright() as p:
        browser = None
        errors: list[str] = []
        for mode in ("cdp", "ws"):
            try:
                if mode == "cdp":
                    browser = p.chromium.connect_over_cdp(ws_endpoint, timeout=args.nav_timeout_ms)
                else:
                    browser = p.chromium.connect(ws_endpoint, timeout=args.nav_timeout_ms)
                print(f"Connected via mode={mode}", flush=True)
                break
            except Exception as exc:
                errors.append(f"{mode}: {redact_secrets(str(exc))}")

        if browser is None:
            raise SystemExit("Failed to connect to Bright Data endpoint: " + " | ".join(errors))

        for slug in brands:
            url = args.base_url.format(slug=slug, page=args.page)
            status = None
            title = ""
            blocked = False
            product_links = 0
            sample_ids: list[str] = []
            err = ""

            print(f"[{slug}] {url}", flush=True)

            for attempt in range(1, args.retries + 1):
                context = None
                page = None
                try:
                    context = browser.new_context(locale="en-US", timezone_id="Europe/Berlin")
                    page = context.new_page()
                    page.set_default_navigation_timeout(args.nav_timeout_ms)

                    resp = page.goto(url, wait_until="domcontentloaded")
                    status = resp.status if resp else None
                    page.wait_for_timeout(int(args.pause_sec * 1000))
                    try:
                        page.wait_for_selector("a[href*='item-']", timeout=12000)
                    except Exception:
                        pass
                    for _ in range(6):
                        page.mouse.wheel(0, 1400)
                        page.wait_for_timeout(380)
                    page.wait_for_timeout(1200)

                    title = page.title()
                    body = page.locator("body").inner_text(timeout=4000)[:4000]
                    blocked = is_blocked(status, title, body)

                    hrefs = page.eval_on_selector_all(
                        "a[href*='item-']",
                        "els => Array.from(new Set(els.map(e => e.href).filter(Boolean)))",
                    )
                    ids = []
                    for h in hrefs:
                        m = re.search(r"item-(\\d+)", h or "")
                        if m:
                            ids.append(m.group(1))
                    product_links = len(ids)
                    sample_ids = ids[:8]

                    print(
                        f"  attempt={attempt} status={status} blocked={blocked} links={product_links} title={title[:80]}",
                        flush=True,
                    )

                    if (not blocked) and product_links > 0:
                        break
                except Exception as exc:
                    err = str(exc)
                    print(f"  attempt={attempt} error={err}", flush=True)
                finally:
                    try:
                        if page:
                            page.close()
                    except Exception:
                        pass
                    try:
                        if context:
                            context.close()
                    except Exception:
                        pass

                if attempt < args.retries:
                    time.sleep(2.0 + attempt * 1.5)

            results.append(
                BrandResult(
                    slug=slug,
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
            browser.close()
        except Exception:
            pass

    report_path = Path(args.report_file)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "started_at": started_at,
        "finished_at": int(time.time()),
        "endpoint_masked": mask_ws_endpoint(ws_endpoint),
        "brands": brands,
        "results": [asdict(x) for x in results],
    }
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {report_path}", flush=True)

    ok_any = any((not r.blocked) and (not r.error) and (r.product_links > 0) for r in results)
    return 0 if ok_any else 2


if __name__ == "__main__":
    raise SystemExit(main())
