"""
Fix SSENSE image URLs — extract real URLs from lazy-loaded images.
Also try to use SSENSE internal API to get more products and proper image URLs.

Usage:
    python scripts/ssense_fix_images.py
"""

import json
import sqlite3
import sys
import io
import time
import re
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB_PATH = str(Path(__file__).parent.parent / "data" / "catalog.db")


def try_api_approach():
    """Try SSENSE internal API to get product data with real image URLs."""
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    conn = sqlite3.connect(DB_PATH)
    total_saved = 0
    api_responses = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        # Intercept API responses to capture product data
        def handle_response(response):
            url = response.url
            if "/api/" in url and response.status == 200:
                try:
                    body = response.json()
                    api_responses.append({"url": url, "data": body})
                except Exception:
                    pass

        page.on("response", handle_response)

        # Load one category page and observe API calls
        page.goto("https://www.ssense.com/en-us/men/clothing", timeout=60000)
        time.sleep(10)

        print(f"Captured {len(api_responses)} API responses")
        for resp in api_responses:
            print(f"  API: {resp['url'][:120]}")
            # Save first response for analysis
            if "product" in resp["url"].lower() or "listing" in resp["url"].lower() or "navigation" in resp["url"].lower():
                with open("data/ssense_api_sample.json", "w", encoding="utf-8") as f:
                    json.dump(resp["data"], f, indent=2, ensure_ascii=False)
                print(f"  Saved sample to data/ssense_api_sample.json")

        # Now try to get real image URLs by scrolling images into view
        print("\nTrying to extract real image URLs from loaded images...")

        # Scroll slowly to trigger lazy loading
        for i in range(30):
            page.evaluate(f"window.scrollTo(0, {(i + 1) * 500})")
            time.sleep(0.5)

        time.sleep(3)

        # Extract real image URLs from all img tags
        img_data = page.evaluate("""
            () => {
                const links = document.querySelectorAll('a[href*="/product/"]');
                const results = [];
                links.forEach(link => {
                    const href = link.getAttribute('href');
                    const imgs = link.querySelectorAll('img');
                    const imgUrls = [];
                    imgs.forEach(img => {
                        // Check currentSrc (actual loaded URL), then src, then srcset
                        const url = img.currentSrc || img.src || '';
                        if (url && !url.startsWith('data:')) {
                            imgUrls.push(url);
                        }
                        // Also check srcset
                        const srcset = img.getAttribute('srcset') || '';
                        if (srcset && !srcset.startsWith('data:')) {
                            imgUrls.push(srcset.split(',')[0].trim().split(' ')[0]);
                        }
                    });
                    // Also check picture > source
                    const sources = link.querySelectorAll('picture source');
                    sources.forEach(src => {
                        const srcset = src.getAttribute('srcset') || '';
                        if (srcset && !srcset.startsWith('data:')) {
                            imgUrls.push(srcset.split(',')[0].trim().split(' ')[0]);
                        }
                    });
                    results.push({href, imgUrls});
                });
                return results;
            }
        """)

        real_images = 0
        for item in img_data:
            if item["imgUrls"]:
                real_images += 1

        print(f"Products with real image URLs: {real_images}/{len(img_data)}")

        if real_images > 0:
            # Update DB with real image URLs
            for item in img_data:
                if not item["imgUrls"]:
                    continue
                href = item["href"]
                slug = href.rstrip("/").split("/")[-1]
                product_id = f"ssense_{slug}"
                image_url = item["imgUrls"][0]

                conn.execute(
                    "UPDATE products SET image_url = ? WHERE id = ? AND source = 'ssense'",
                    (image_url, product_id)
                )
            conn.commit()
            print(f"Updated image URLs in DB")

        # Sample what the first product link HTML looks like
        sample_html = page.evaluate("""
            () => {
                const link = document.querySelector('a[href*="/product/"]');
                return link ? link.outerHTML.substring(0, 2000) : 'none';
            }
        """)
        print(f"\nSample product HTML:\n{sample_html[:1500]}")

        browser.close()

    conn.close()


if __name__ == "__main__":
    try_api_approach()
