#!/bin/bash
# Setup DINO+SAM2 segmentation for fashion-search
# Run this on a GPU server (vast.ai, runpod, etc.)

set -e

echo "=== DINO+SAM2 Setup for Fashion Search ==="
echo ""

# Check GPU
if ! nvidia-smi &>/dev/null; then
    echo "WARNING: No GPU detected. DINO+SAM2 will be very slow on CPU."
    echo "Consider running on a GPU server."
    read -p "Continue anyway? [y/N] " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        exit 1
    fi
fi

# Create venv if needed
if [ ! -d ".venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv .venv
fi

source .venv/bin/activate

echo "Installing dependencies..."
pip install -q --upgrade pip

# Core deps
pip install -q torch torchvision --index-url https://download.pytorch.org/whl/cu121

# DINO + SAM2
pip install -q groundingdino-py
pip install -q git+https://github.com/facebookresearch/sam2.git

# Other deps
pip install -q open-clip-torch qdrant-client pillow numpy opencv-python-headless tqdm

echo ""
echo "Downloading model checkpoints (~2.5GB)..."
python scripts/dino_sam2_segment.py download-checkpoints

echo ""
echo "=== Setup Complete ==="
echo ""
echo "To build index with DINO+SAM2:"
echo "  python scripts/gpu_build_vectors.py build --dino-sam2 --model vit-l-14"
echo ""
echo "To test segmentation:"
echo "  python scripts/dino_sam2_segment.py test path/to/image.jpg"
echo ""
echo "To benchmark:"
echo "  python scripts/dino_sam2_segment.py benchmark --samples 100"
