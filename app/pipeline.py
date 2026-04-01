"""Query image preprocessing pipeline v2.

Two-track approach:
  Track A — segmented: rembg → crop → pad to square (isolates garment)
  Track B — original:  center-crop → resize to square  (preserves context/colors)

Both tracks produce images suitable for CLIP embedding. Dual-vector search
uses both to capture shape+detail (A) and style+color (B).
"""

import time
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter

TARGET_SIZE = 224  # CLIP input size


@dataclass
class ProcessedQuery:
    """Result of preprocessing a user-uploaded image."""
    segmented: Image.Image      # bg removed, cropped, padded to square
    original: Image.Image       # center-cropped, resized to square
    original_size: tuple[int, int]
    cropped_size: tuple[int, int]
    bg_removed: bool
    seg_quality: float          # 0-1, how much content remained after rembg
    processing_ms: float
    steps: dict = field(default_factory=dict)


# ── Lazy-loaded rembg ────────────────────────────────────────────────────

_rembg_session = None


def _get_rembg():
    global _rembg_session
    if _rembg_session is None:
        from rembg import new_session
        _rembg_session = new_session("u2net")
    return _rembg_session


def _remove_bg(img: Image.Image) -> Image.Image:
    from rembg import remove
    return remove(img.convert("RGB"), session=_get_rembg())


# ── Image processing helpers ─────────────────────────────────────────────

def _crop_to_content(img_rgba: Image.Image, padding_frac: float = 0.03) -> tuple[Image.Image, float]:
    """Crop RGBA image to bounding box of non-transparent pixels.
    Returns (cropped_image, quality_ratio) where quality_ratio is
    the fraction of non-transparent pixels (0-1)."""
    alpha = np.array(img_rgba.split()[-1])
    total_pixels = alpha.size
    visible = np.sum(alpha > 20)
    quality = visible / total_pixels if total_pixels > 0 else 0

    rows = np.any(alpha > 20, axis=1)
    cols = np.any(alpha > 20, axis=0)

    if not rows.any() or not cols.any():
        return img_rgba, 0.0

    rmin, rmax = np.where(rows)[0][[0, -1]]
    cmin, cmax = np.where(cols)[0][[0, -1]]

    h, w = alpha.shape
    pad = int(max(h, w) * padding_frac)
    rmin = max(0, rmin - pad)
    rmax = min(h - 1, rmax + pad)
    cmin = max(0, cmin - pad)
    cmax = min(w - 1, cmax + pad)

    cropped = img_rgba.crop((cmin, rmin, cmax + 1, rmax + 1))
    return cropped, quality


def _pad_to_square(img: Image.Image, bg_color=(255, 255, 255)) -> Image.Image:
    """Pad image to square, centering content. Composites RGBA onto bg_color."""
    w, h = img.size
    size = max(w, h)
    # Add 6% margin around the item
    margin = int(size * 0.06)
    final_size = size + 2 * margin

    bg = Image.new("RGB", (final_size, final_size), bg_color)
    x = (final_size - w) // 2
    y = (final_size - h) // 2

    if img.mode == "RGBA":
        bg.paste(img, (x, y), mask=img.split()[3])
    else:
        bg.paste(img, (x, y))
    return bg


def _center_crop_square(img: Image.Image) -> Image.Image:
    """Crop the center square from an image (no distortion)."""
    img = img.convert("RGB")
    w, h = img.size
    size = min(w, h)
    left = (w - size) // 2
    top = (h - size) // 2
    return img.crop((left, top, left + size, top + size))


def _smart_resize(img: Image.Image, max_side: int = 768) -> Image.Image:
    """Resize keeping aspect ratio, max dimension = max_side."""
    w, h = img.size
    if max(w, h) <= max_side:
        return img
    ratio = max_side / max(w, h)
    return img.resize((int(w * ratio), int(h * ratio)), Image.LANCZOS)


# ── Main pipeline ────────────────────────────────────────────────────────

def preprocess_query(img: Image.Image) -> ProcessedQuery:
    """Full preprocessing: produces segmented + original tracks.

    Track A (segmented): resize → rembg → crop → pad to square
      Best for: matching garment shape, silhouette, details
      Removes: background, body, distractions

    Track B (original): center-crop to square → resize
      Best for: matching color palette, style, overall look
      Preserves: colors, textures, context
    """
    t0 = time.time()
    steps = {}
    original_size = img.size

    # ── Track B: original path (fast) ────────────────────────────────
    t_orig = time.time()
    original_square = _center_crop_square(img)
    original_square = original_square.resize((TARGET_SIZE, TARGET_SIZE), Image.LANCZOS)
    steps["original_crop_ms"] = round((time.time() - t_orig) * 1000, 1)

    # ── Track A: segmented path ──────────────────────────────────────
    # Step A1: Resize for rembg (smaller = faster, 768 is plenty)
    t_resize = time.time()
    img_resized = _smart_resize(img, max_side=768)
    steps["resize_ms"] = round((time.time() - t_resize) * 1000, 1)

    # Step A2: Background removal
    t_rembg = time.time()
    bg_removed = True
    seg_quality = 1.0
    try:
        img_rgba = _remove_bg(img_resized)
        img_cropped, seg_quality = _crop_to_content(img_rgba)
        cropped_size = img_cropped.size
    except Exception:
        bg_removed = False
        seg_quality = 0.0
        img_cropped = img_resized
        cropped_size = img_resized.size
    steps["rembg_ms"] = round((time.time() - t_rembg) * 1000, 1)

    # Step A3: Quality check — if rembg removed too much, fall back to center crop
    if seg_quality < 0.02:
        # rembg failed (removed nearly everything) — use center crop instead
        img_segmented = _center_crop_square(img_resized)
        img_segmented = img_segmented.resize((TARGET_SIZE, TARGET_SIZE), Image.LANCZOS)
        bg_removed = False
    else:
        # Step A4: Pad to square with white bg
        img_segmented = _pad_to_square(img_cropped)
        img_segmented = img_segmented.resize((TARGET_SIZE, TARGET_SIZE), Image.LANCZOS)

    steps["total_ms"] = round((time.time() - t0) * 1000, 1)

    return ProcessedQuery(
        segmented=img_segmented,
        original=original_square,
        original_size=original_size,
        cropped_size=cropped_size,
        bg_removed=bg_removed,
        seg_quality=round(seg_quality, 4),
        processing_ms=round((time.time() - t0) * 1000, 1),
        steps=steps,
    )
