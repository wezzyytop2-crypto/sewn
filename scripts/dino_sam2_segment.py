"""
DINO+SAM2 segmentation backend for fashion search.

Usage:
    # Download checkpoints first:
    python dino_sam2_segment.py download-checkpoints

    # Test segmentation on a single image:
    python dino_sam2_segment.py test path/to/image.jpg

    # Benchmark:
    python dino_sam2_segment.py benchmark --samples 100

Requires GPU for reasonable performance.
Install: pip install groundingdino-py sam2
"""
import argparse
import os
import sys
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
CHECKPOINTS_DIR = ROOT / "checkpoints"

# Checkpoint paths
DINO_CONFIG = CHECKPOINTS_DIR / "groundingdino_swint_ogc.py"
DINO_WEIGHTS = CHECKPOINTS_DIR / "groundingdino_swint_ogc.pth"
SAM2_CONFIG = CHECKPOINTS_DIR / "sam2_hiera_l.yaml"
SAM2_WEIGHTS = CHECKPOINTS_DIR / "sam2_hiera_large.pt"

# URLs
URLS = {
    DINO_CONFIG: "https://raw.githubusercontent.com/IDEA-Research/GroundingDINO/main/groundingdino/config/GroundingDINO_SwinT_OGC.py",
    DINO_WEIGHTS: "https://github.com/IDEA-Research/GroundingDINO/releases/download/v0.1.0-alpha2/groundingdino_swint_ogc.pth",
    SAM2_CONFIG: "https://raw.githubusercontent.com/facebookresearch/sam2/main/sam2/configs/sam2_hiera_l.yaml",
    SAM2_WEIGHTS: "https://dl.fbaipublicfiles.com/segment_anything_2/072824/sam2_hiera_large.pt",
}


def download_checkpoints():
    """Download all required model checkpoints."""
    CHECKPOINTS_DIR.mkdir(parents=True, exist_ok=True)

    for path, url in URLS.items():
        if path.exists():
            print(f"  exists: {path.name}")
            continue
        print(f"  downloading: {url}")
        urllib.request.urlretrieve(url, str(path))
        print(f"  saved: {path.name} ({path.stat().st_size / 1e6:.1f} MB)")

    print("Done. Total checkpoints size:", sum(p.stat().st_size for p in URLS.keys() if p.exists()) / 1e9, "GB")


class DinoSAM2Segmenter:
    """Grounding DINO + SAM2 segmentation pipeline."""

    def __init__(
        self,
        dino_config: str = str(DINO_CONFIG),
        dino_weights: str = str(DINO_WEIGHTS),
        sam2_config: str = str(SAM2_CONFIG),
        sam2_weights: str = str(SAM2_WEIGHTS),
        box_threshold: float = 0.30,
        text_threshold: float = 0.25,
        device: str = "cuda",
    ):
        import torch
        from groundingdino.util.inference import Model as GroundingDINOModel
        from sam2.build_sam import build_sam2
        from sam2.sam2_image_predictor import SAM2ImagePredictor

        self.device = device if torch.cuda.is_available() else "cpu"
        self.box_threshold = box_threshold
        self.text_threshold = text_threshold

        print(f"Loading Grounding DINO on {self.device}...")
        self.gdino = GroundingDINOModel(
            model_config_path=dino_config,
            model_checkpoint_path=dino_weights,
        )

        print(f"Loading SAM2 on {self.device}...")
        sam2 = build_sam2(sam2_config, sam2_weights, device=self.device)
        self.sam2_predictor = SAM2ImagePredictor(sam2)

        print("Models loaded.")

    def detect_box(self, image_bgr: np.ndarray, prompt: str) -> np.ndarray | None:
        """Detect bounding box using Grounding DINO."""
        h, w = image_bgr.shape[:2]
        out = self.gdino.predict_with_caption(
            image=image_bgr,
            caption=prompt,
            box_threshold=self.box_threshold,
            text_threshold=self.text_threshold,
        )
        boxes = out[0] if isinstance(out, tuple) else out.xyxy
        if boxes is None or len(boxes) == 0:
            return None

        b = boxes[0]
        x1, y1, x2, y2 = [int(max(0, v)) for v in b]
        x1, x2 = max(0, min(x1, w - 1)), max(1, min(x2, w))
        y1, y2 = max(0, min(y1, h - 1)), max(1, min(y2, h))
        if x2 <= x1 or y2 <= y1:
            return None
        return np.array([x1, y1, x2, y2], dtype=np.int32)

    def segment_mask(self, image_rgb: np.ndarray, box_xyxy: np.ndarray) -> np.ndarray | None:
        """Segment using SAM2 with box prompt."""
        self.sam2_predictor.set_image(image_rgb)
        masks, scores, _ = self.sam2_predictor.predict(
            point_coords=None,
            point_labels=None,
            box=box_xyxy[None, :],
            multimask_output=False,
        )
        if masks is None or len(masks) == 0:
            return None
        return masks[0].astype(np.uint8)

    def segment(
        self,
        image: Image.Image | np.ndarray,
        prompt: str = "fashion clothing item",
        bg_color: tuple = (255, 255, 255),
    ) -> tuple[Image.Image, float]:
        """
        Full segmentation pipeline: DINO detect -> SAM2 mask -> crop to content.

        Returns:
            (cropped_image, mask_area_ratio)
        """
        if isinstance(image, Image.Image):
            image_rgb = np.array(image.convert("RGB"))
        else:
            image_rgb = image

        image_bgr = cv2.cvtColor(image_rgb, cv2.COLOR_RGB2BGR)
        h, w = image_rgb.shape[:2]

        # Detect with DINO
        box = self.detect_box(image_bgr, prompt)
        if box is None:
            # Fallback: return padded original
            return self._pad_to_square(Image.fromarray(image_rgb), bg_color), 1.0

        # Segment with SAM2
        mask = self.segment_mask(image_rgb, box)
        if mask is None:
            # Fallback: crop by box
            x1, y1, x2, y2 = box.tolist()
            crop = image_rgb[y1:y2, x1:x2]
            area_ratio = float((y2 - y1) * (x2 - x1)) / float(h * w + 1e-6)
            return self._pad_to_square(Image.fromarray(crop), bg_color), area_ratio

        # Apply mask and crop
        ys, xs = np.where(mask > 0)
        if len(xs) == 0 or len(ys) == 0:
            return self._pad_to_square(Image.fromarray(image_rgb), bg_color), 1.0

        x1, x2 = int(xs.min()), int(xs.max()) + 1
        y1, y2 = int(ys.min()), int(ys.max()) + 1

        # White background where mask is 0
        obj = image_rgb.copy()
        obj[mask == 0] = bg_color
        crop = obj[y1:y2, x1:x2]

        area_ratio = float(mask.sum()) / float(h * w + 1e-6)
        return self._pad_to_square(Image.fromarray(crop), bg_color), area_ratio

    def _pad_to_square(self, img: Image.Image, bg_color: tuple = (255, 255, 255)) -> Image.Image:
        """Pad image to square with margin."""
        w, h = img.size
        size = max(w, h)
        margin = int(size * 0.06)
        final_size = size + 2 * margin

        bg = Image.new("RGB", (final_size, final_size), bg_color)
        x = (final_size - w) // 2
        y = (final_size - h) // 2
        bg.paste(img, (x, y))
        return bg


# Singleton for lazy loading
_segmenter: DinoSAM2Segmenter | None = None


def get_segmenter() -> DinoSAM2Segmenter:
    """Get or create the singleton segmenter instance."""
    global _segmenter
    if _segmenter is None:
        _segmenter = DinoSAM2Segmenter()
    return _segmenter


def segment_image(
    img: Image.Image,
    prompt: str = "fashion clothing item",
) -> Image.Image:
    """
    Segment a single image using DINO+SAM2.
    Drop-in replacement for rembg-based segmentation.
    """
    segmenter = get_segmenter()
    result, _ = segmenter.segment(img, prompt=prompt)
    return result


# ── CLI ──────────────────────────────────────────────────────────────────


def cmd_download_checkpoints(args):
    print("Downloading DINO+SAM2 checkpoints...")
    download_checkpoints()


def cmd_test(args):
    import torch
    print(f"Device: {'cuda' if torch.cuda.is_available() else 'cpu'}")

    if not Path(args.image).exists():
        print(f"Error: {args.image} not found")
        return

    print(f"Loading image: {args.image}")
    img = Image.open(args.image).convert("RGB")
    print(f"Size: {img.size}")

    print("Loading models...")
    segmenter = DinoSAM2Segmenter()

    print(f"Segmenting with prompt: '{args.prompt}'")
    t0 = time.time()
    result, area_ratio = segmenter.segment(img, prompt=args.prompt)
    elapsed = time.time() - t0

    out_path = Path(args.image).stem + "_segmented.jpg"
    result.save(out_path, quality=95)
    print(f"Saved: {out_path}")
    print(f"Mask area ratio: {area_ratio:.2%}")
    print(f"Time: {elapsed*1000:.0f}ms")


def cmd_benchmark(args):
    import torch
    print(f"Device: {'cuda' if torch.cuda.is_available() else 'cpu'}")

    images_dir = ROOT / "data" / "images_cache"
    if not images_dir.exists():
        print(f"Error: {images_dir} not found")
        return

    images = list(images_dir.glob("*.jpg"))[:args.samples]
    print(f"Benchmarking on {len(images)} images...")

    print("Loading models...")
    segmenter = DinoSAM2Segmenter()

    times = []
    for img_path in images:
        try:
            img = Image.open(img_path).convert("RGB")
            t0 = time.time()
            segmenter.segment(img, prompt="fashion clothing item")
            times.append(time.time() - t0)
        except Exception as e:
            print(f"  Error: {img_path.name}: {e}")

    if times:
        avg = sum(times) / len(times)
        print(f"\nResults ({len(times)} images):")
        print(f"  Avg: {avg*1000:.0f}ms")
        print(f"  Min: {min(times)*1000:.0f}ms")
        print(f"  Max: {max(times)*1000:.0f}ms")
        print(f"  Throughput: {1/avg:.1f} img/sec")
        print(f"\nEstimate for 367k items: {367000 * avg / 3600:.1f} hours")


def main():
    parser = argparse.ArgumentParser(description="DINO+SAM2 Segmentation")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("download-checkpoints", help="Download model checkpoints")

    test_p = sub.add_parser("test", help="Test on single image")
    test_p.add_argument("image", help="Path to image")
    test_p.add_argument("--prompt", default="fashion clothing item")

    bench_p = sub.add_parser("benchmark", help="Benchmark on cached images")
    bench_p.add_argument("--samples", type=int, default=100)

    args = parser.parse_args()
    if args.cmd == "download-checkpoints":
        cmd_download_checkpoints(args)
    elif args.cmd == "test":
        cmd_test(args)
    elif args.cmd == "benchmark":
        cmd_benchmark(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
