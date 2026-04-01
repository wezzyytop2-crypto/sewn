"""
Get full list of SSENSE brands/designers.
"""

import json
import sys
import io
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def main():
    from playwright.sync_api import sync_playwright
    from playwright_stealth import Stealth

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        stealth = Stealth()
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        stealth.apply_stealth_sync(ctx)
        page = ctx.new_page()

        print("Loading designers page...")
        page.goto("https://www.ssense.com/en-us/men/designers", timeout=60000)
        time.sleep(10)
        print(f"Title: {page.title()}")

        # Wait for designer list to render
        time.sleep(5)

        # Extract all designer links from the page
        brands = page.evaluate("""
            () => {
                // Look for designer links - they typically contain /designers/ in href
                const allLinks = document.querySelectorAll('a');
                const brands = [];
                const seen = new Set();
                allLinks.forEach(link => {
                    const href = link.getAttribute('href') || '';
                    const text = link.textContent.trim();
                    // Designer links look like /en-us/men/designers/brand-name
                    if (href.includes('/designers/') && text && text.length > 1 && text.length < 80) {
                        const slug = href.split('/designers/')[1];
                        if (slug && !seen.has(slug) && !slug.includes('?') && slug.length > 1) {
                            seen.add(slug);
                            brands.push({name: text, slug: slug, href: href});
                        }
                    }
                });
                return brands;
            }
        """)
        print(f"Brands found: {len(brands)}")
        for b in brands[:30]:
            print(f"  {b['name']} -> {b['slug']}")

        if not brands:
            # Try alternative: get from INITIAL_STATE
            print("\nTrying INITIAL_STATE...")
            state_brands = page.evaluate("""
                () => {
                    const state = window.INITIAL_STATE || {};
                    // Search for designers/brands in state
                    const listing = state.listing || {};
                    const designers = listing.designers || listing.brands || [];
                    if (designers.length) return designers.slice(0, 50);

                    // Try to find in navigation
                    const nav = state.navigation || {};
                    return JSON.stringify(Object.keys(state)).substring(0, 2000);
                }
            """)
            print(f"State: {state_brands}")

            # Try getting designer list from visible elements
            print("\nTrying visible text content...")
            designer_text = page.evaluate("""
                () => {
                    // Get all text that looks like brand names (in the main content area)
                    const main = document.querySelector('main') || document.body;
                    const items = main.querySelectorAll('li a, [class*="designer"] a, [class*="brand"] a');
                    const results = [];
                    items.forEach(el => {
                        const text = el.textContent.trim();
                        const href = el.getAttribute('href') || '';
                        if (text && href && text.length < 80) {
                            results.push({text, href});
                        }
                    });
                    return results.slice(0, 50);
                }
            """)
            print(f"Found {len(designer_text)} items")
            for d in designer_text[:30]:
                print(f"  {d['text']} -> {d['href']}")

            # Get full page HTML structure for analysis
            page_structure = page.evaluate("""
                () => {
                    const main = document.querySelector('main') || document.querySelector('[class*="content"]') || document.body;
                    return main.innerHTML.substring(0, 10000);
                }
            """)
            with open("data/ssense_designers_html.txt", "w", encoding="utf-8") as f:
                f.write(page_structure)
            print("\nSaved page HTML to data/ssense_designers_html.txt")

        # Save brands list
        if brands:
            with open("data/ssense_brands.json", "w", encoding="utf-8") as f:
                json.dump(brands, f, indent=2, ensure_ascii=False)
            print(f"\nSaved {len(brands)} brands to data/ssense_brands.json")

        browser.close()


if __name__ == "__main__":
    main()
