"""
Get SSENSE brands from a listing page's filter menu.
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

        # Go to a category listing where filter brands are loaded
        page.goto("https://www.ssense.com/en-us/men/clothing", timeout=60000)
        time.sleep(10)

        # Get brands from INITIAL_STATE filter data
        brands = page.evaluate("""
            () => {
                const state = window.INITIAL_STATE || {};

                // Check navigation.data.brands
                const navBrands = ((state.navigation || {}).data || {}).brands || [];
                if (navBrands.length) return {source: 'nav.data.brands', brands: navBrands};

                // Check navigation.filterMenuData.brands
                const filterBrands = ((state.navigation || {}).filterMenuData || {}).brands || [];
                if (filterBrands.length) return {source: 'nav.filterMenuData.brands', brands: filterBrands};

                // Check products.facets
                const facets = ((state.products || {}).facets || {});
                if (facets.brands) return {source: 'products.facets.brands', brands: facets.brands};

                // Dump what we have
                const navKeys = Object.keys(state.navigation || {});
                const prodKeys = Object.keys(state.products || {});
                const facetKeys = Object.keys(facets);
                return {
                    source: 'debug',
                    navKeys,
                    prodKeys,
                    facetKeys,
                    filterMenuData: (state.navigation || {}).filterMenuData,
                    productsMeta: (state.products || {}).meta,
                    paginationInfo: (state.products || {}).paginationInfo,
                };
            }
        """)

        print(f"Source: {brands.get('source')}")
        if brands.get('brands'):
            brand_list = brands['brands']
            print(f"Brands count: {len(brand_list)}")
            for b in brand_list[:20]:
                print(f"  {json.dumps(b, ensure_ascii=False)[:200]}")
            with open("data/ssense_brands.json", "w", encoding="utf-8") as f:
                json.dump(brand_list, f, indent=2, ensure_ascii=False)
            print(f"\nSaved to data/ssense_brands.json")
        else:
            print(json.dumps(brands, indent=2, ensure_ascii=False)[:3000])

            # Try clicking the filter/brand button to load brands
            print("\nTrying to open brand filter...")
            try:
                # Look for filter button
                filter_btn = page.query_selector('button:has-text("Designer"), button:has-text("Brand"), [data-test*="brand"], [data-test*="designer"], [class*="filter"]')
                if filter_btn:
                    filter_btn.click()
                    time.sleep(3)
                    # Now check for brand checkboxes/links
                    brand_els = page.evaluate("""
                        () => {
                            const items = document.querySelectorAll('[class*="filter"] a, [class*="brand"] a, [class*="designer"] a, [class*="refine"] a, [class*="facet"] label, [class*="facet"] a');
                            return Array.from(items).map(el => ({
                                text: el.textContent.trim(),
                                href: el.getAttribute('href') || ''
                            })).filter(x => x.text.length > 1 && x.text.length < 80).slice(0, 100);
                        }
                    """)
                    print(f"Brand elements: {len(brand_els)}")
                    for b in brand_els[:20]:
                        print(f"  {b['text']} -> {b['href']}")
                else:
                    print("No filter button found")

                    # Just try getting brands from products we already have in DB
                    print("\nFalling back: extract unique brands from existing products")
            except Exception as e:
                print(f"Error: {e}")

        browser.close()

if __name__ == "__main__":
    main()
