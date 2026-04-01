"""
Segmentation backend configuration.

Switch between rembg (fast, CPU) and DINO+SAM2 (better quality, GPU required).
"""
from dataclasses import dataclass
from enum import Enum


class SegmentationBackend(Enum):
    REMBG = "rembg"          # Fast, works on CPU, good for query pipeline
    DINO_SAM2 = "dino_sam2"  # Better quality, requires GPU, for build pipeline


@dataclass
class SegmentationConfig:
    # Backend selection
    backend: SegmentationBackend = SegmentationBackend.REMBG

    # DINO settings
    dino_config_path: str = "checkpoints/groundingdino_swint_ogc.py"
    dino_checkpoint_path: str = "checkpoints/groundingdino_swint_ogc.pth"
    dino_box_threshold: float = 0.30
    dino_text_threshold: float = 0.25

    # SAM2 settings
    sam2_config: str = "checkpoints/sam2_hiera_l.yaml"
    sam2_checkpoint: str = "checkpoints/sam2_hiera_large.pt"

    # rembg settings
    rembg_model: str = "u2net"

    # General
    default_prompt: str = "fashion clothing item"
    use_category_prompt: bool = True


# Checkpoint download URLs
CHECKPOINT_URLS = {
    "dino_config": "https://raw.githubusercontent.com/IDEA-Research/GroundingDINO/main/groundingdino/config/GroundingDINO_SwinT_OGC.py",
    "dino_weights": "https://github.com/IDEA-Research/GroundingDINO/releases/download/v0.1.0-alpha2/groundingdino_swint_ogc.pth",
    "sam2_config": "https://raw.githubusercontent.com/facebookresearch/sam2/main/sam2/configs/sam2_hiera_l.yaml",
    "sam2_weights": "https://dl.fbaipublicfiles.com/segment_anything_2/072824/sam2_hiera_large.pt",
}
