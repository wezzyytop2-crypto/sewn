"""Digital wardrobe: upload garments, remove backgrounds, create outfits."""

import json
import sqlite3
import uuid
from io import BytesIO
from pathlib import Path

import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image

WARDROBE_DIR = Path("data/wardrobe")
WARDROBE_DB = Path("data/wardrobe.db")
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

wardrobe_router = APIRouter()

# Lazy-loaded background remover
_bg_remover = None


def get_bg_remover():
    global _bg_remover
    if _bg_remover is None:
        from rembg import new_session
        _bg_remover = new_session("u2net")
    return _bg_remover


def remove_background(img: Image.Image) -> Image.Image:
    """Remove background using BiRefNet model, return image on white background."""
    from rembg import remove
    session = get_bg_remover()
    # Get RGBA with transparent background
    result = remove(img, session=session)
    # Composite on white background
    white_bg = Image.new("RGB", result.size, (255, 255, 255))
    if result.mode == "RGBA":
        white_bg.paste(result, mask=result.split()[3])
    else:
        white_bg = result.convert("RGB")
    return white_bg


def init_db():
    """Initialize SQLite database for wardrobe."""
    WARDROBE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(WARDROBE_DB))
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS garments (
            id TEXT PRIMARY KEY,
            original_path TEXT NOT NULL,
            clean_path TEXT,
            category TEXT DEFAULT 'uncategorized',
            color TEXT DEFAULT '',
            brand TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            embedding BLOB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS outfits (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS outfit_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            outfit_id TEXT NOT NULL,
            garment_id TEXT NOT NULL,
            position_x REAL DEFAULT 0,
            position_y REAL DEFAULT 0,
            scale REAL DEFAULT 1.0,
            z_order INTEGER DEFAULT 0,
            FOREIGN KEY (outfit_id) REFERENCES outfits(id) ON DELETE CASCADE,
            FOREIGN KEY (garment_id) REFERENCES garments(id) ON DELETE CASCADE
        )
    """)
    conn.commit()
    conn.close()


def get_db():
    conn = sqlite3.connect(str(WARDROBE_DB))
    conn.row_factory = sqlite3.Row
    return conn


def get_engine():
    """Get the search engine from the main app."""
    from app.main import engine
    return engine


# ─── Upload garment ───────────────────────────────────

@wardrobe_router.post("/upload")
async def upload_garment(
    file: UploadFile = File(...),
    category: str = Form("uncategorized"),
    remove_bg: str = Form("false"),
):
    """Upload a garment photo. Set remove_bg=true to remove background."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")

    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (max 10MB).")

    try:
        img = Image.open(BytesIO(data)).convert("RGB")
    except Exception:
        raise HTTPException(status_code=400, detail="Cannot read image.")

    garment_id = str(uuid.uuid4())

    # Save original
    original_filename = f"{garment_id}_original.jpg"
    original_path = WARDROBE_DIR / original_filename
    img.save(str(original_path), "JPEG", quality=92)

    # Remove background only if requested
    clean_filename = None
    if remove_bg.lower() in ("true", "1", "yes"):
        try:
            clean_img = remove_background(img)
            clean_filename = f"{garment_id}_clean.jpg"
            clean_path = WARDROBE_DIR / clean_filename
            clean_img.save(str(clean_path), "JPEG", quality=92)
        except Exception:
            clean_filename = None

    # Compute CLIP embedding
    embedding_bytes = None
    eng = get_engine()
    if eng:
        try:
            vec = eng.embed_image_vector(img)
            embedding_bytes = vec.tobytes()
        except Exception:
            pass

    # Save to DB
    conn = get_db()
    conn.execute(
        "INSERT INTO garments (id, original_path, clean_path, category, embedding) VALUES (?, ?, ?, ?, ?)",
        (garment_id, original_filename, clean_filename, category, embedding_bytes),
    )
    conn.commit()
    conn.close()

    return {
        "id": garment_id,
        "original_url": f"/wardrobe/images/{original_filename}",
        "clean_url": f"/wardrobe/images/{clean_filename}" if clean_filename else None,
        "category": category,
    }


# ─── Remove background on demand ─────────────────────

@wardrobe_router.post("/garments/{garment_id}/remove-bg")
async def remove_bg_on_demand(garment_id: str):
    """Remove background from an existing garment (on demand)."""
    conn = get_db()
    row = conn.execute("SELECT * FROM garments WHERE id = ?", (garment_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Garment not found.")

    if row["clean_path"]:
        conn.close()
        return {"clean_url": f"/wardrobe/images/{row['clean_path']}"}

    # Load original image
    original_fpath = WARDROBE_DIR / row["original_path"]
    if not original_fpath.exists():
        conn.close()
        raise HTTPException(status_code=404, detail="Original image not found.")

    img = Image.open(str(original_fpath)).convert("RGB")
    clean_img = remove_background(img)
    clean_filename = f"{garment_id}_clean.jpg"
    clean_path = WARDROBE_DIR / clean_filename
    clean_img.save(str(clean_path), "JPEG", quality=92)

    conn.execute("UPDATE garments SET clean_path = ? WHERE id = ?", (clean_filename, garment_id))
    conn.commit()
    conn.close()

    return {"clean_url": f"/wardrobe/images/{clean_filename}"}


# ─── List garments ────────────────────────────────────

@wardrobe_router.get("/garments")
async def list_garments(category: str | None = None):
    conn = get_db()
    if category and category != "all":
        rows = conn.execute(
            "SELECT * FROM garments WHERE category = ? ORDER BY created_at DESC", (category,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM garments ORDER BY created_at DESC").fetchall()
    conn.close()

    return [
        {
            "id": r["id"],
            "original_url": f"/wardrobe/images/{r['original_path']}",
            "clean_url": f"/wardrobe/images/{r['clean_path']}" if r["clean_path"] else None,
            "category": r["category"],
            "color": r["color"],
            "brand": r["brand"],
            "notes": r["notes"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


# ─── Update garment ───────────────────────────────────

@wardrobe_router.patch("/garments/{garment_id}")
async def update_garment(
    garment_id: str,
    category: str | None = None,
    color: str | None = None,
    brand: str | None = None,
    notes: str | None = None,
):
    conn = get_db()
    row = conn.execute("SELECT * FROM garments WHERE id = ?", (garment_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Garment not found.")

    updates = {}
    if category is not None:
        updates["category"] = category
    if color is not None:
        updates["color"] = color
    if brand is not None:
        updates["brand"] = brand
    if notes is not None:
        updates["notes"] = notes

    if updates:
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [garment_id]
        conn.execute(f"UPDATE garments SET {set_clause} WHERE id = ?", values)
        conn.commit()

    conn.close()
    return {"ok": True}


# ─── Delete garment ───────────────────────────────────

@wardrobe_router.delete("/garments/{garment_id}")
async def delete_garment(garment_id: str):
    conn = get_db()
    row = conn.execute("SELECT * FROM garments WHERE id = ?", (garment_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Garment not found.")

    # Delete files
    for path_field in ["original_path", "clean_path"]:
        if row[path_field]:
            fpath = WARDROBE_DIR / row[path_field]
            if fpath.exists():
                fpath.unlink()

    conn.execute("DELETE FROM outfit_items WHERE garment_id = ?", (garment_id,))
    conn.execute("DELETE FROM garments WHERE id = ?", (garment_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


# ─── Find similar from dataset ────────────────────────

@wardrobe_router.get("/garments/{garment_id}/similar")
async def find_similar(garment_id: str, top_k: int = 10):
    conn = get_db()
    row = conn.execute("SELECT embedding FROM garments WHERE id = ?", (garment_id,)).fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Garment not found.")
    if not row["embedding"]:
        raise HTTPException(status_code=400, detail="No embedding for this garment.")

    vec = np.frombuffer(row["embedding"], dtype=np.float32)
    eng = get_engine()
    if not eng:
        raise HTTPException(status_code=503, detail="Search engine not available.")

    results = eng.search_by_vector(vec, top_k=max(1, min(top_k, 50)))
    return {"results": results}


# ─── Serve wardrobe images ────────────────────────────

@wardrobe_router.get("/images/{filename}")
async def serve_wardrobe_image(filename: str):
    fpath = WARDROBE_DIR / filename
    if not fpath.exists():
        raise HTTPException(status_code=404, detail="Image not found.")
    return FileResponse(fpath)


# ─── Outfits CRUD ─────────────────────────────────────

@wardrobe_router.post("/outfits")
async def create_outfit(name: str = Form(...), items: str = Form("[]")):
    """Create outfit. items is JSON array of {garment_id, position_x, position_y, scale, z_order}."""
    outfit_id = str(uuid.uuid4())
    conn = get_db()
    conn.execute("INSERT INTO outfits (id, name) VALUES (?, ?)", (outfit_id, name))

    try:
        item_list = json.loads(items)
    except json.JSONDecodeError:
        item_list = []

    for item in item_list:
        conn.execute(
            "INSERT INTO outfit_items (outfit_id, garment_id, position_x, position_y, scale, z_order) VALUES (?, ?, ?, ?, ?, ?)",
            (
                outfit_id,
                item.get("garment_id"),
                item.get("position_x", 0),
                item.get("position_y", 0),
                item.get("scale", 1.0),
                item.get("z_order", 0),
            ),
        )

    conn.commit()
    conn.close()
    return {"id": outfit_id, "name": name}


@wardrobe_router.get("/outfits")
async def list_outfits():
    conn = get_db()
    outfits = conn.execute("SELECT * FROM outfits ORDER BY created_at DESC").fetchall()
    result = []
    for o in outfits:
        items = conn.execute(
            """SELECT oi.*, g.original_path, g.clean_path, g.category
               FROM outfit_items oi
               JOIN garments g ON oi.garment_id = g.id
               WHERE oi.outfit_id = ?
               ORDER BY oi.z_order""",
            (o["id"],),
        ).fetchall()
        result.append({
            "id": o["id"],
            "name": o["name"],
            "created_at": o["created_at"],
            "items": [
                {
                    "garment_id": i["garment_id"],
                    "image_url": f"/wardrobe/images/{i['clean_path'] or i['original_path']}",
                    "category": i["category"],
                    "position_x": i["position_x"],
                    "position_y": i["position_y"],
                    "scale": i["scale"],
                    "z_order": i["z_order"],
                }
                for i in items
            ],
        })
    conn.close()
    return result


@wardrobe_router.get("/outfits/{outfit_id}")
async def get_outfit(outfit_id: str):
    conn = get_db()
    outfit = conn.execute("SELECT * FROM outfits WHERE id = ?", (outfit_id,)).fetchone()
    if not outfit:
        conn.close()
        raise HTTPException(status_code=404, detail="Outfit not found.")

    items = conn.execute(
        """SELECT oi.*, g.original_path, g.clean_path, g.category
           FROM outfit_items oi
           JOIN garments g ON oi.garment_id = g.id
           WHERE oi.outfit_id = ?
           ORDER BY oi.z_order""",
        (outfit_id,),
    ).fetchall()
    conn.close()

    return {
        "id": outfit["id"],
        "name": outfit["name"],
        "created_at": outfit["created_at"],
        "items": [
            {
                "garment_id": i["garment_id"],
                "image_url": f"/wardrobe/images/{i['clean_path'] or i['original_path']}",
                "category": i["category"],
                "position_x": i["position_x"],
                "position_y": i["position_y"],
                "scale": i["scale"],
                "z_order": i["z_order"],
            }
            for i in items
        ],
    }


@wardrobe_router.put("/outfits/{outfit_id}")
async def update_outfit(outfit_id: str, name: str = Form(None), items: str = Form(None)):
    conn = get_db()
    outfit = conn.execute("SELECT * FROM outfits WHERE id = ?", (outfit_id,)).fetchone()
    if not outfit:
        conn.close()
        raise HTTPException(status_code=404, detail="Outfit not found.")

    if name:
        conn.execute("UPDATE outfits SET name = ? WHERE id = ?", (name, outfit_id))

    if items:
        try:
            item_list = json.loads(items)
            conn.execute("DELETE FROM outfit_items WHERE outfit_id = ?", (outfit_id,))
            for item in item_list:
                conn.execute(
                    "INSERT INTO outfit_items (outfit_id, garment_id, position_x, position_y, scale, z_order) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        outfit_id,
                        item.get("garment_id"),
                        item.get("position_x", 0),
                        item.get("position_y", 0),
                        item.get("scale", 1.0),
                        item.get("z_order", 0),
                    ),
                )
        except json.JSONDecodeError:
            pass

    conn.commit()
    conn.close()
    return {"ok": True}


@wardrobe_router.delete("/outfits/{outfit_id}")
async def delete_outfit(outfit_id: str):
    conn = get_db()
    outfit = conn.execute("SELECT * FROM outfits WHERE id = ?", (outfit_id,)).fetchone()
    if not outfit:
        conn.close()
        raise HTTPException(status_code=404, detail="Outfit not found.")

    conn.execute("DELETE FROM outfit_items WHERE outfit_id = ?", (outfit_id,))
    conn.execute("DELETE FROM outfits WHERE id = ?", (outfit_id,))
    conn.commit()
    conn.close()
    return {"ok": True}
