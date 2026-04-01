import sqlite3, json, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
conn = sqlite3.connect('data/catalog.db')
imgs = conn.execute("SELECT COUNT(*) FROM product_images").fetchone()[0]
pw = conn.execute("SELECT COUNT(DISTINCT product_id) FROM product_images").fetchone()[0]
colors = conn.execute("SELECT COUNT(*) FROM products WHERE source='ssense' AND color != ''").fetchone()[0]
descs = conn.execute("SELECT COUNT(*) FROM products WHERE source='ssense' AND description != ''").fetchone()[0]
print(f"Images: {imgs} | Products with imgs: {pw} | Colors: {colors} | Descs: {descs}")
if pw:
    print(f"Avg: {imgs/pw:.1f} imgs/product")
try:
    with open('data/ssense_detail_progress.json', encoding='utf-8') as f:
        prog = json.load(f)
    print(f"Done: {len(prog['done_ids'])}/14470")
except:
    print("No progress yet")
conn.close()
