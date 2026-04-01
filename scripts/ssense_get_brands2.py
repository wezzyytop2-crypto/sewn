"""
Get SSENSE brands from INITIAL_STATE.navigation
"""
import json, sys, io, time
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

        page.goto("https://www.ssense.com/en-us/men/designers", timeout=60000)
        time.sleep(12)

        # Wait for dynamic content
        page.wait_for_timeout(5000)

        # Extract navigation data which should have designers
        nav_data = page.evaluate("""
            () => {
                const state = window.INITIAL_STATE || {};
                const nav = state.navigation || {};
                return JSON.stringify(nav).substring(0, 50000);
            }
        """)

        with open("data/ssense_nav.json", "w", encoding="utf-8") as f:
            f.write(nav_data)

        nav = json.loads(nav_data) if nav_data else {}
        print(f"Navigation keys: {list(nav.keys())[:20]}")

        # Also try to get the products state
        products_data = page.evaluate("""
            () => {
                const state = window.INITIAL_STATE || {};
                const products = state.products || {};
                return JSON.stringify(Object.keys(products));
            }
        """)
        print(f"Products keys: {products_data[:500]}")

        # Check context for locale/site info
        context_data = page.evaluate("""
            () => {
                const state = window.INITIAL_STATE || {};
                const ctx = state.context || {};
                return JSON.stringify(ctx).substring(0, 3000);
            }
        """)
        print(f"Context: {context_data[:500]}")

        # Try scrolling the designers page to load brands
        print("\nScrolling to load brands...")
        for i in range(10):
            page.evaluate(f"window.scrollTo(0, {(i+1) * 800})")
            time.sleep(0.5)

        time.sleep(3)

        # Try getting brands from fully rendered DOM
        brands = page.evaluate("""
            () => {
                // Get ALL links on the page
                const links = Array.from(document.querySelectorAll('a'));
                const brands = [];
                const seen = new Set();
                for (const link of links) {
                    const href = link.getAttribute('href') || '';
                    const text = link.textContent.trim();
                    // Any link to a designer page
                    if (href.match(/\\/designers\\/[a-z]/) && text.length > 1 && text.length < 80) {
                        const key = text.toLowerCase();
                        if (!seen.has(key)) {
                            seen.add(key);
                            brands.push({name: text, href});
                        }
                    }
                }
                return brands;
            }
        """)
        print(f"\nBrands from DOM after scroll: {len(brands)}")
        for b in brands[:20]:
            print(f"  {b['name']} -> {b['href']}")

        if not brands:
            # Last resort: get all text content that looks like brand names
            full_html = page.evaluate("() => document.body.innerHTML.substring(0, 100000)")
            with open("data/ssense_designers_full.html", "w", encoding="utf-8") as f:
                f.write(full_html)
            print("Saved full HTML to data/ssense_designers_full.html")

            # Try explicit wait and check
            page.wait_for_timeout(10000)
            brands2 = page.evaluate("""
                () => {
                    const els = document.querySelectorAll('.designer-list a, [class*="designer"] a, .row-fluid a');
                    return Array.from(els).map(el => ({
                        text: el.textContent.trim(),
                        href: el.getAttribute('href') || '',
                        class: el.className
                    })).filter(x => x.text.length > 1).slice(0, 50);
                }
            """)
            print(f"Designer list elements: {len(brands2)}")
            for b in brands2[:20]:
                print(f"  {b['text']} ({b['class']}) -> {b['href']}")

        if brands:
            with open("data/ssense_brands.json", "w", encoding="utf-8") as f:
                json.dump(brands, f, indent=2, ensure_ascii=False)
            print(f"\nSaved {len(brands)} brands")

        browser.close()

if __name__ == "__main__":
    main()
