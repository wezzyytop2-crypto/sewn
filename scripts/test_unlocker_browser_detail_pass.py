#!/usr/bin/env python3
"""
Unlocker/browser-mode tester for Farfetch detail pages (no HTTP API).

Purpose:
- Validate Bright Data Browser endpoint suitability for detail-pass style extraction.
- Measure success ratio and timings (navigation + extraction) on product pages.

Usage:
  python scripts/test_unlocker_browser_detail_pass.py --limit 5
  python scripts/test_unlocker_browser_detail_pass.py --ids farfetch_11180415,farfetch_11183802
  python scripts/test_unlocker_browser_detail_pass.py --endpoint-env BRIGHTDATA_UNLOCKER_WS_ENDPOINT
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

from db_common import connect_catalog_db

DEFAULT_ENV_FILE = Path("/home/fashion-search/data/.brightdata_env")
DEFAULT_REPORT_FILE = Path("/home/fashion-search/data/reports/unlocker_browser_detail_test.json")
DEFAULT_ENDPOINT_ENV = "BRIGHTDATA_UNLOCKER_WS_ENDPOINT"

EXTRACT_JS = r"""
() => {
  const out = {images: [], color: '', description: ''};
  const seen = new Set();
  const add = (u) => {
    if (!u || typeof u !== 'string') return;
    const x = u.trim();
    if (!x || !x.includes('farfetch-contents.com')) return;
    if (!/\.(jpg|jpeg|png|webp)(\?|$)/i.test(x)) return;
    const key = x.split('?')[0].replace(/_\d{2,4}(?=\.(jpg|jpeg|png|webp)$)/i, '');
    if (seen.has(key)) return;
    seen.add(key);
    out.images.push(x.replace(/_\d{2,4}(?=\.(jpg|jpeg|png|webp)(\?|$))/i, '_1000'));
  };

  const nextEl = document.querySelector('#__NEXT_DATA__');
  if (nextEl) {
    try {
      const data = JSON.parse(nextEl.textContent || '{}');
      const walk = (node, depth = 0) => {
        if (depth > 8 || node == null) return;
        if (Array.isArray(node)) {
          for (const item of node) walk(item, depth + 1);
          return;
        }
        if (typeof node === 'object') {
          for (const [k, v] of Object.entries(node)) {
            const kl = (k || '').toLowerCase();
            if (typeof v === 'string' && (kl.includes('image') || kl.includes('media') || kl.includes('url'))) add(v);
            else if (v && typeof v === 'object') walk(v, depth + 1);
          }
        }
      };
      walk(data);
    } catch (e) {}
  }

  const scripts = document.querySelectorAll('script[type="application/ld+json"]');
  for (const s of scripts) {
    try {
      const obj = JSON.parse(s.textContent || '{}');
      const nodes = Array.isArray(obj) ? obj : [obj];
      for (const n of nodes) {
        if (!n || typeof n !== 'object') continue;
        const t = (n['@type'] || '').toLowerCase();
        if (t !== 'product' && t !== 'productgroup') continue;
        const imgs = Array.isArray(n.image) ? n.image : (n.image ? [n.image] : []);
        for (const i of imgs) {
          if (typeof i === 'string') add(i);
          else if (i && typeof i === 'object') add(i.contentUrl || i.url || i.src || '');
        }
        if (!out.description && typeof n.description === 'string') out.description = n.description.slice(0, 1000);
        if (!out.color && typeof n.color === 'string') out.color = n.color.slice(0, 120);
      }
    } catch (e) {}
  }

  const c = document.querySelector('[data-testid="product-colour"], [class*="Colour"], [class*="color"]');
  if (!out.color && c) out.color = (c.textContent || '').trim().slice(0, 120);
  const d = document.querySelector('[data-testid="product-description"], [class*="Description"]');
  if (!out.description && d) out.description = (d.textContent || '').trim().slice(0, 1000);

  return out;
}
"""


@dataclass
class CaseResult:
    product_id: str
    url: str
    status: int | None
    blocked: bool
    images: int
    color: bool
    description: bool
    nav_ms: int
    extract_ms: int
    total_ms: int
    error: str = ""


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


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"(wss?://[^:@\s]+:)[^@\s]+@", r"\1***@", text)


def mask_ws_endpoint(ws: str) -> str:
    if "@" not in ws or "://" not in ws:
        return ws
    left, right = ws.split("@", 1)
    scheme, creds = left.split("://", 1)
    if ":" in creds:
        user, _ = creds.split(":", 1)
        return f"{scheme}://{user}:***@{right}"
    return f"{scheme}://***@{right}"


def build_ws_endpoint(endpoint_env: str) -> str:
    full = os.getenv(endpoint_env, "").strip() or os.getenv("BRIGHTDATA_WS_ENDPOINT", "").strip()
    if full:
        return full

    customer = os.getenv("BRIGHTDATA_CUSTOMER_ID", "").strip()
    zone = os.getenv("BRIGHTDATA_ZONE", "").strip()
    password = os.getenv("BRIGHTDATA_PASSWORD", "").strip()
    host = os.getenv("BRIGHTDATA_BROWSER_HOST", "brd.superproxy.io").strip()
    port = os.getenv("BRIGHTDATA_BROWSER_PORT", "9222").strip()

    if not customer or not zone or not password:
        raise SystemExit(
            f"Missing endpoint. Set {endpoint_env} or BRIGHTDATA_WS_ENDPOINT or split BRIGHTDATA_* credentials."
        )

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
        "challenge",
        "request blocked",
        "temporarily unavailable",
        "too many requests",
    ]
    return any(n in hay for n in needles)


def pick_urls(ids_csv: str, limit: int) -> list[tuple[str, str]]:
    conn = connect_catalog_db()
    try:
        if ids_csv.strip():
            ids = [x.strip() for x in ids_csv.split(",") if x.strip()]
            rows: list[tuple[str, str]] = []
            for pid in ids:
                rec = conn.execute("SELECT id, url FROM products WHERE id = ?", (pid,)).fetchone()
                if rec and rec[1]:
                    rows.append((rec[0], rec[1]))
            return rows

        rows = conn.execute(
            """
            SELECT id, url
            FROM products
            WHERE source='farfetch' AND url LIKE '%-item-%' AND url != ''
            ORDER BY RANDOM()
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    p.add_argument("--endpoint-env", default=DEFAULT_ENDPOINT_ENV)
    p.add_argument("--report-file", default=str(DEFAULT_REPORT_FILE))
    p.add_argument("--ids", default="", help="Comma-separated product ids, e.g. farfetch_123,farfetch_456")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--nav-timeout-ms", type=int, default=90000)
    p.add_argument("--settle-ms", type=int, default=2000)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file(Path(args.env_file))
    ws_endpoint = build_ws_endpoint(args.endpoint_env)

    cases = pick_urls(args.ids, args.limit)
    if not cases:
        raise SystemExit("No product URLs found for test")

    print(f"Endpoint env: {args.endpoint_env}", flush=True)
    print(f"Bright Data endpoint: {mask_ws_endpoint(ws_endpoint)}", flush=True)
    print(f"Cases: {len(cases)}", flush=True)

    started_at = int(time.time())
    results: list[CaseResult] = []

    with sync_playwright() as p:
        browser = None
        connect_errors: list[str] = []
        for mode in ("cdp", "ws"):
            try:
                if mode == "cdp":
                    browser = p.chromium.connect_over_cdp(ws_endpoint, timeout=args.nav_timeout_ms)
                else:
                    browser = p.chromium.connect(ws_endpoint, timeout=args.nav_timeout_ms)
                print(f"Connected via mode={mode}", flush=True)
                break
            except Exception as exc:
                connect_errors.append(f"{mode}: {redact_secrets(str(exc))}")

        if browser is None:
            raise SystemExit("Failed to connect to endpoint: " + " | ".join(connect_errors))

        for idx, (pid, url) in enumerate(cases, start=1):
            print(f"[{idx}/{len(cases)}] {pid}", flush=True)
            status = None
            blocked = False
            image_count = 0
            has_color = False
            has_desc = False
            nav_ms = 0
            extract_ms = 0
            total_ms = 0
            err = ""

            for attempt in range(1, args.retries + 1):
                context = None
                page = None
                started = time.perf_counter()
                try:
                    context = browser.new_context(locale="en-US", timezone_id="Europe/Berlin")
                    page = context.new_page()
                    page.set_default_navigation_timeout(args.nav_timeout_ms)

                    t0 = time.perf_counter()
                    resp = page.goto(url, wait_until="domcontentloaded")
                    nav_ms = int((time.perf_counter() - t0) * 1000)
                    status = resp.status if resp else None
                    page.wait_for_timeout(args.settle_ms)

                    title = page.title()
                    body = page.locator("body").inner_text(timeout=5000)[:4000]
                    blocked = is_blocked(status, title, body)

                    if not blocked:
                        t1 = time.perf_counter()
                        details = page.evaluate(EXTRACT_JS)
                        extract_ms = int((time.perf_counter() - t1) * 1000)
                        imgs = details.get("images", []) if isinstance(details, dict) else []
                        image_count = len(imgs)
                        has_color = bool((details.get("color", "") if isinstance(details, dict) else "").strip())
                        has_desc = bool((details.get("description", "") if isinstance(details, dict) else "").strip())

                    total_ms = int((time.perf_counter() - started) * 1000)
                    print(
                        f"  attempt={attempt} status={status} blocked={blocked} images={image_count} "
                        f"nav_ms={nav_ms} extract_ms={extract_ms} total_ms={total_ms}",
                        flush=True,
                    )

                    if (not blocked) and (image_count > 0 or has_color or has_desc):
                        break
                except Exception as exc:
                    err = redact_secrets(str(exc))
                    total_ms = int((time.perf_counter() - started) * 1000)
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
                    time.sleep(2.0 + attempt)

            results.append(
                CaseResult(
                    product_id=pid,
                    url=url,
                    status=status,
                    blocked=blocked,
                    images=image_count,
                    color=has_color,
                    description=has_desc,
                    nav_ms=nav_ms,
                    extract_ms=extract_ms,
                    total_ms=total_ms,
                    error=err,
                )
            )

        try:
            browser.close()
        except Exception:
            pass

    ok = [r for r in results if (not r.blocked) and (not r.error) and (r.images > 0 or r.color or r.description)]
    blocked_cnt = sum(1 for r in results if r.blocked)
    avg_total = int(sum(r.total_ms for r in results) / max(1, len(results)))
    avg_total_ok = int(sum(r.total_ms for r in ok) / max(1, len(ok))) if ok else 0

    payload = {
        "started_at": started_at,
        "finished_at": int(time.time()),
        "endpoint_env": args.endpoint_env,
        "endpoint_masked": mask_ws_endpoint(ws_endpoint),
        "cases": len(results),
        "ok_cases": len(ok),
        "blocked_cases": blocked_cnt,
        "success_rate": round(len(ok) / max(1, len(results)), 4),
        "avg_total_ms": avg_total,
        "avg_total_ms_ok": avg_total_ok,
        "results": [asdict(r) for r in results],
    }

    report_path = Path(args.report_file)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {report_path}", flush=True)

    return 0 if len(ok) > 0 else 2


if __name__ == "__main__":
    sys.exit(main())
