"""
Explore SSENSE pagination and brand structure.
"""

import json
import sqlite3
import sys
import io
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def main():
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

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

        # Intercept all API/XHR responses
        def handle_response(response):
            url = response.url
            if response.status == 200 and ("api" in url or "json" in url.lower() or "product" in url.lower() or "brand" in url.lower() or "designer" in url.lower()):
                try:
                    ct = response.headers.get("content-type", "")
                    if "json" in ct:
                        body = response.json()
                        api_responses.append({"url": url, "data": body})
                except Exception:
                    pass

        page.on("response", handle_response)

        # 1. Check designers/brands page
        print("=== Loading designers page ===")
        page.goto("https://www.ssense.com/en-us/men/designers", timeout=60000)
        time.sleep(10)

        title = page.title()
        print(f"Title: {title}")

        # Get all brand links
        brand_links = page.evaluate("""
            () => {
                const links = document.querySelectorAll('a[href*="/men/"], a[href*="/women/"]');
                const brands = [];
                const seen = new Set();
                links.forEach(link => {
                    const href = link.getAttribute('href') || '';
                    const text = link.textContent.trim();
                    if (text && text.length > 1 && text.length < 60 && !seen.has(text)) {
                        seen.add(text);
                        brands.push({name: text, href});
                    }
                });
                return brands;
            }
        """)
        print(f"Brand links found: {len(brand_links)}")
        for b in brand_links[:20]:
            print(f"  {b['name']} -> {b['href']}")

        # 2. Check pagination - go to a brand page and see URL params
        print("\n=== Testing pagination ===")
        # Try a popular brand
        page.goto("https://www.ssense.com/en-us/men/designers/nike", timeout=60000)
        time.sleep(8)
        title = page.title()
        print(f"Title: {title}")

        count = len(page.query_selector_all('a[href*="/product/"]'))
        print(f"Products on page: {count}")

        # Check URL structure after scrolling
        current_url = page.url
        print(f"Current URL: {current_url}")

        # Check if there's a "page" or pagination in URL params
        # Try page 2
        print("\n=== Trying page 2 ===")
        page.goto("https://www.ssense.com/en-us/men/designers/nike?page=2", timeout=60000)
        time.sleep(8)
        count2 = len(page.query_selector_all('a[href*="/product/"]'))
        print(f"Page 2 products: {count2}")
        print(f"URL: {page.url}")

        # Try offset
        print("\n=== Trying offset ===")
        page.goto("https://www.ssense.com/en-us/men/designers/nike?offset=120", timeout=60000)
        time.sleep(8)
        count3 = len(page.query_selector_all('a[href*="/product/"]'))
        print(f"Offset 120 products: {count3}")

        # Check API calls captured
        print(f"\n=== API calls captured: {len(api_responses)} ===")
        for resp in api_responses:
            url = resp["url"]
            data = resp["data"]
            print(f"  {url[:150]}")
            if isinstance(data, dict):
                print(f"    Keys: {list(data.keys())[:10]}")
                if "products" in data:
                    print(f"    Products: {len(data['products'])}")
                if "total" in data:
                    print(f"    Total: {data['total']}")
                if "pagination" in data:
                    print(f"    Pagination: {data['pagination']}")
                if "meta" in data:
                    print(f"    Meta: {data['meta']}")

        # Save interesting API responses
        for i, resp in enumerate(api_responses):
            with open(f"data/ssense_api_{i}.json", "w", encoding="utf-8") as f:
                json.dump(resp, f, indent=2, ensure_ascii=False)

        # 3. Check navigation to see all available brands
        print("\n=== Checking brand list from page ===")
        brands_on_page = page.evaluate("""
            () => {
                // Check for any designer/brand data in page
                const state = window.INITIAL_STATE || window.__NEXT_DATA__ || {};
                return JSON.stringify(state).substring(0, 5000);
            }
        """)
        print(f"Page state (first 2000): {brands_on_page[:2000]}")

        browser.close()


if __name__ == "__main__":
    main()
