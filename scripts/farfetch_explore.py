"""Farfetch exploration script — find product structure and brand list."""
import sys
import time
import json
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            locale="en-US",
        )
        Stealth().apply_stealth_sync(ctx)
        page = ctx.new_page()

        # Go to men's clothing
        page.goto("https://www.farfetch.com/de/shopping/men/clothing-2/items.aspx", timeout=60000)
        time.sleep(15)

        # Scroll to load products
        for _ in range(5):
            page.evaluate("window.scrollBy(0, 2000)")
            time.sleep(1)

        print(f"Title: {page.title()}", flush=True)

        # Extract products
        products = page.evaluate("""() => {
            const items = [];
            const links = document.querySelectorAll('a');
            for (const a of links) {
                const href = a.href || '';
                if (!href.includes('item-')) continue;
                const container = a.closest('li') || a.parentElement;
                if (!container) continue;
                const img = container.querySelector('img') || a.querySelector('img');
                items.push({
                    url: href,
                    image: img ? img.src : '',
                    alt: img ? img.alt : '',
                    text: container.innerText.substring(0, 300).replace(/\\n/g, ' | ')
                });
            }
            const seen = new Set();
            return items.filter(i => {
                if (seen.has(i.url)) return false;
                seen.add(i.url);
                return true;
            });
        }""")

        print(f"Products: {len(products)}", flush=True)
        for pr in products[:10]:
            print(json.dumps(pr, ensure_ascii=False)[:300], flush=True)

        # Try to find brand filter / brand list on page
        brands = page.evaluate("""() => {
            const items = [];
            const links = document.querySelectorAll('a');
            for (const a of links) {
                const href = a.href || '';
                const text = (a.innerText || '').trim();
                if (href.includes('/shopping/men/') && text.length > 1 && text.length < 60) {
                    if (href.includes('/items.aspx') && !href.includes('clothing') && !href.includes('designers')) {
                        items.push({name: text, slug: href.split('/shopping/men/')[1]?.split('/')[0] || ''});
                    }
                }
            }
            const seen = new Set();
            return items.filter(i => {
                if (seen.has(i.slug)) return false;
                seen.add(i.slug);
                return true;
            });
        }""")

        print(f"\nBrands on page: {len(brands)}", flush=True)
        for b in brands[:20]:
            print(f"  {b['name']} -> {b['slug']}", flush=True)

        # Check pagination
        pagination = page.evaluate("""() => {
            const links = document.querySelectorAll('a[href*="page="]');
            return [...links].map(a => ({text: a.innerText.trim(), href: a.href})).slice(0, 5);
        }""")
        print(f"\nPagination: {json.dumps(pagination)}", flush=True)

        browser.close()


if __name__ == "__main__":
    main()
