"""FastAPI application for fashion image similarity search."""

from io import BytesIO
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image

from app.search import QDRANT_PATH, VECTOR_GROUPS, SearchEngine
from app.query_log import init_db as init_query_log, log_query
from app.wardrobe import wardrobe_router

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB

app = FastAPI(title="Fashion Search")

# CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

templates = Jinja2Templates(directory="app/templates")

engine: SearchEngine | None = None


@app.on_event("startup")
def startup() -> None:
    global engine
    if not QDRANT_PATH.exists():
        raise RuntimeError(
            f"Qdrant DB not found at {QDRANT_PATH}. Run scripts/build_catalog_vectors.py first."
        )
    engine = SearchEngine()

    # Initialize wardrobe DB
    from app.wardrobe import init_db
    init_db()

    # Initialize query log
    init_query_log()


def _validate_upload(file: UploadFile, data: bytes) -> None:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Empty file.")
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(ALLOWED_EXTENSIONS)}",
        )
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large ({len(data) // 1024 // 1024} MB). Max: {MAX_FILE_SIZE // 1024 // 1024} MB.",
        )


@app.get("/health")
async def health():
    """Health check for systemd and Cloudflare Tunnel."""
    return {"status": "ok", "engine_ready": engine is not None}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("beta.html", {"request": request})


@app.get("/prototype", response_class=HTMLResponse)
async def prototype(request: Request):
    return templates.TemplateResponse("prototype.html", {"request": request})


@app.post("/api/search")
async def search_pipeline(
    file: UploadFile = File(...),
    top_k: int = Query(30, ge=1, le=100),
    category: str | None = Query(None),
    brand_hint: str = Query(""),
    price_min: float | None = Query(None),
    price_max: float | None = Query(None),
):
    """Full visual search pipeline: preprocess → embed → retrieve 200 → rerank → return top_k."""
    if engine is None:
        raise HTTPException(status_code=503, detail="Search engine not initialized.")

    data = await file.read()
    _validate_upload(file, data)

    try:
        img = Image.open(BytesIO(data))
    except Exception:
        raise HTTPException(status_code=400, detail="Cannot read image file.")

    try:
        result = engine.search_pipeline(
            img,
            top_k_retrieve=200,
            top_k_final=top_k,
            category_filter=category,
            brand_hint=brand_hint,
            price_min=price_min,
            price_max=price_max,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")

    # Log anonymously
    qi = result.get("query_info", {})
    log_query(
        query_type="image",
        query_vector=engine.last_query_vector,
        detected_category=qi.get("detected_category", ""),
        category_confidence=qi.get("category_confidence", 0),
        results=result.get("results", []),
        total_ms=result.get("pipeline", {}).get("total_ms", 0),
    )

    return result


@app.get("/api/categories")
async def get_categories():
    """Return available vector groups for filtering."""
    return {"categories": VECTOR_GROUPS}


@app.get("/api/proxy-image")
async def proxy_image(url: str = Query(...)):
    """Proxy external image URLs to avoid CORS issues."""
    if not url.startswith("http"):
        raise HTTPException(status_code=400, detail="Invalid URL")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True)
            resp.raise_for_status()
    except Exception:
        raise HTTPException(status_code=502, detail="Failed to fetch image")

    content_type = resp.headers.get("content-type", "image/jpeg")
    return StreamingResponse(
        BytesIO(resp.content),
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


# ── Legacy endpoints (backward compatibility) ────────────────────────────

@app.post("/search")
async def search_legacy(file: UploadFile = File(...), top_k: int = 10):
    """Legacy search endpoint without pipeline."""
    if engine is None:
        raise HTTPException(status_code=503, detail="Search engine not initialized.")

    data = await file.read()
    _validate_upload(file, data)

    try:
        img = Image.open(BytesIO(data))
    except Exception:
        raise HTTPException(status_code=400, detail="Cannot read image file.")

    top_k = max(1, min(top_k, 50))
    try:
        results = engine.search(img, top_k=top_k)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")

    return {"results": results}


@app.post("/search/text")
async def search_text(query: str, top_k: int = 10):
    if engine is None:
        raise HTTPException(status_code=503, detail="Search engine not initialized.")
    top_k = max(1, min(top_k, 60))
    try:
        results = engine.search_by_text(query, top_k=top_k)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}")

    log_query(
        query_type="text",
        query_vector=engine.last_query_vector,
        text_query=query,
        results=results,
    )

    return {"results": results}


@app.get("/images/{path:path}")
async def serve_image(path: str):
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Image not found.")
    return FileResponse(file_path)


# Register wardrobe routes
app.include_router(wardrobe_router, prefix="/wardrobe", tags=["wardrobe"])
