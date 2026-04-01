#!/usr/bin/env python3
"""
Fine-tune OpenCLIP ViT-L-14 on fashion similarity data.

Usage:
    # Quick test (CPU, projection only)
    python fine_tune_clip.py --mode projection --epochs 5 --batch-size 8

    # Full training (GPU recommended)
    python fine_tune_clip.py --mode full --epochs 20 --batch-size 32

    # Partial training (last 2 transformer blocks)
    python fine_tune_clip.py --mode partial --epochs 10 --batch-size 16
"""

import argparse
import json
import logging
import os
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Paths
DATA_DIR = Path("/home/fashion-search/data")
IMAGES_DIR = DATA_DIR / "images"
LABELS_CSV = DATA_DIR / "clip_labels.csv"
OUTPUT_DIR = Path("/home/fashion-search/models/clip_finetuned")


@dataclass
class TrainingConfig:
    """Training configuration."""
    mode: str = "projection"  # projection, partial, full
    epochs: int = 10
    batch_size: int = 16
    learning_rate: float = 1e-4
    weight_decay: float = 0.01
    warmup_steps: int = 100
    margin: float = 0.3  # Triplet loss margin
    mining_strategy: str = "hard"  # hard, semi-hard, random
    num_workers: int = 4
    save_every: int = 2
    eval_every: int = 1
    seed: int = 42
    model_name: str = "ViT-L-14"
    pretrained: str = "openai"
    max_grad_norm: float = 1.0
    accumulation_steps: int = 1  # Gradient accumulation for CPU


def set_seed(seed: int):
    """Set random seeds for reproducibility."""
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class FashionTripletDataset(Dataset):
    """Dataset for triplet-based fashion similarity learning."""

    def __init__(
        self,
        labels_df: pd.DataFrame,
        images_dir: Path,
        preprocess,
        is_train: bool = True
    ):
        self.images_dir = images_dir
        self.preprocess = preprocess
        self.is_train = is_train

        # Build product -> image path mapping
        self.product_images = self._build_image_index()

        # Build anchor -> (positives, negatives) mapping
        self.anchors = defaultdict(lambda: {"good": [], "bad": []})
        for _, row in labels_df.iterrows():
            anchor = row['query_product_id']
            match = row['matched_product_id']
            label = row['label']
            if label in ['good', 'bad']:
                self.anchors[anchor][label].append(match)

        # Filter anchors that have both positives and negatives
        self.valid_anchors = [
            a for a in self.anchors
            if self.anchors[a]['good'] and self.anchors[a]['bad']
            and a in self.product_images
        ]

        logger.info(f"Dataset: {len(self.valid_anchors)} valid anchors with both good/bad matches")

        # Create triplets
        self.triplets = self._create_triplets()
        logger.info(f"Created {len(self.triplets)} triplets")

    def _build_image_index(self) -> dict:
        """Build mapping from product_id to image path."""
        product_images = {}

        # Scan images directory
        for brand_dir in self.images_dir.iterdir():
            if not brand_dir.is_dir():
                continue
            for img_file in brand_dir.glob("*.*"):
                if img_file.suffix.lower() in ['.jpg', '.jpeg', '.png', '.webp']:
                    # Product ID is filename without extension
                    product_id = img_file.stem
                    product_images[product_id] = img_file

                    # Also try brand_productid format
                    full_id = f"{brand_dir.name}_{img_file.stem}"
                    product_images[full_id] = img_file

        logger.info(f"Indexed {len(product_images)} product images")
        return product_images

    def _create_triplets(self) -> list:
        """Create (anchor, positive, negative) triplets."""
        triplets = []

        for anchor in self.valid_anchors:
            positives = [p for p in self.anchors[anchor]['good'] if p in self.product_images]
            negatives = [n for n in self.anchors[anchor]['bad'] if n in self.product_images]

            if not positives or not negatives:
                continue

            # Create triplets for each positive
            for pos in positives:
                # Sample negatives (all for training, limited for validation)
                neg_samples = negatives if self.is_train else negatives[:3]
                for neg in neg_samples:
                    triplets.append((anchor, pos, neg))

        return triplets

    def _load_image(self, product_id: str) -> Optional[torch.Tensor]:
        """Load and preprocess image for a product."""
        if product_id not in self.product_images:
            return None

        try:
            img_path = self.product_images[product_id]
            img = Image.open(img_path).convert('RGB')
            return self.preprocess(img)
        except Exception as e:
            logger.warning(f"Failed to load image for {product_id}: {e}")
            return None

    def __len__(self):
        return len(self.triplets)

    def __getitem__(self, idx):
        anchor_id, pos_id, neg_id = self.triplets[idx]

        anchor_img = self._load_image(anchor_id)
        pos_img = self._load_image(pos_id)
        neg_img = self._load_image(neg_id)

        # Handle missing images by returning random valid triplet
        if anchor_img is None or pos_img is None or neg_img is None:
            return self.__getitem__(random.randint(0, len(self) - 1))

        return {
            'anchor': anchor_img,
            'positive': pos_img,
            'negative': neg_img,
            'anchor_id': anchor_id,
            'pos_id': pos_id,
            'neg_id': neg_id
        }


def collate_fn(batch):
    """Custom collate function for triplet batches."""
    anchors = torch.stack([item['anchor'] for item in batch])
    positives = torch.stack([item['positive'] for item in batch])
    negatives = torch.stack([item['negative'] for item in batch])

    return {
        'anchor': anchors,
        'positive': positives,
        'negative': negatives
    }


class TripletLoss(nn.Module):
    """Triplet margin loss with optional hard negative mining."""

    def __init__(self, margin: float = 0.3, mining: str = "hard"):
        super().__init__()
        self.margin = margin
        self.mining = mining

    def forward(self, anchor: torch.Tensor, positive: torch.Tensor, negative: torch.Tensor):
        """
        Compute triplet loss.

        Args:
            anchor: Anchor embeddings [B, D]
            positive: Positive embeddings [B, D]
            negative: Negative embeddings [B, D]
        """
        # Normalize embeddings
        anchor = F.normalize(anchor, p=2, dim=1)
        positive = F.normalize(positive, p=2, dim=1)
        negative = F.normalize(negative, p=2, dim=1)

        # Compute distances (cosine similarity converted to distance)
        pos_dist = 1 - (anchor * positive).sum(dim=1)  # [B]
        neg_dist = 1 - (anchor * negative).sum(dim=1)  # [B]

        # Triplet loss
        losses = F.relu(pos_dist - neg_dist + self.margin)

        # Hard mining: only use triplets where loss > 0
        if self.mining == "hard":
            hard_triplets = losses > 0
            if hard_triplets.sum() > 0:
                return losses[hard_triplets].mean()

        return losses.mean()


class CLIPFineTuner(nn.Module):
    """Wrapper for fine-tuning CLIP visual encoder."""

    def __init__(self, clip_model, mode: str = "projection"):
        super().__init__()
        self.visual = clip_model.visual
        self.mode = mode

        # Freeze layers based on mode
        self._setup_freezing()

    def _setup_freezing(self):
        """Setup which layers to freeze based on training mode."""
        if self.mode == "projection":
            # Freeze everything except the projection layer
            for name, param in self.visual.named_parameters():
                if 'proj' not in name.lower():
                    param.requires_grad = False
                else:
                    logger.info(f"Training: {name}")

        elif self.mode == "partial":
            # Freeze everything except last 2 transformer blocks + projection
            for name, param in self.visual.named_parameters():
                param.requires_grad = False

            # Unfreeze last 2 blocks (ViT-L-14 has 24 blocks)
            for name, param in self.visual.named_parameters():
                if any(f'blocks.{i}.' in name for i in [22, 23]) or 'proj' in name.lower() or 'ln_post' in name:
                    param.requires_grad = True
                    logger.info(f"Training: {name}")

        elif self.mode == "full":
            # Train everything
            for param in self.visual.parameters():
                param.requires_grad = True
            logger.info("Training: all parameters")

        # Count trainable params
        trainable = sum(p.numel() for p in self.parameters() if p.requires_grad)
        total = sum(p.numel() for p in self.parameters())
        logger.info(f"Trainable parameters: {trainable:,} / {total:,} ({100*trainable/total:.2f}%)")

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Extract visual embeddings."""
        return self.visual(x)


def get_optimizer(model: nn.Module, config: TrainingConfig):
    """Create optimizer with layer-wise learning rates."""
    # Group parameters
    projection_params = []
    other_params = []

    for name, param in model.named_parameters():
        if not param.requires_grad:
            continue
        if 'proj' in name.lower():
            projection_params.append(param)
        else:
            other_params.append(param)

    param_groups = []
    if projection_params:
        param_groups.append({
            'params': projection_params,
            'lr': config.learning_rate
        })
    if other_params:
        param_groups.append({
            'params': other_params,
            'lr': config.learning_rate * 0.1  # Lower LR for pretrained layers
        })

    return torch.optim.AdamW(
        param_groups,
        weight_decay=config.weight_decay
    )


def get_scheduler(optimizer, config: TrainingConfig, total_steps: int):
    """Create learning rate scheduler with warmup."""
    from torch.optim.lr_scheduler import OneCycleLR

    return OneCycleLR(
        optimizer,
        max_lr=[pg['lr'] for pg in optimizer.param_groups],
        total_steps=total_steps,
        pct_start=config.warmup_steps / total_steps if total_steps > 0 else 0.1,
        anneal_strategy='cos'
    )


def evaluate(model: nn.Module, dataloader: DataLoader, criterion: nn.Module, device: torch.device):
    """Evaluate model on validation set."""
    model.eval()
    total_loss = 0
    total_samples = 0

    correct_rankings = 0
    total_rankings = 0

    with torch.no_grad():
        for batch in tqdm(dataloader, desc="Evaluating", leave=False):
            anchor = batch['anchor'].to(device)
            positive = batch['positive'].to(device)
            negative = batch['negative'].to(device)

            # Get embeddings
            anchor_emb = model(anchor)
            pos_emb = model(positive)
            neg_emb = model(negative)

            # Compute loss
            loss = criterion(anchor_emb, pos_emb, neg_emb)
            total_loss += loss.item() * anchor.size(0)
            total_samples += anchor.size(0)

            # Compute ranking accuracy (positive closer than negative)
            anchor_emb = F.normalize(anchor_emb, p=2, dim=1)
            pos_emb = F.normalize(pos_emb, p=2, dim=1)
            neg_emb = F.normalize(neg_emb, p=2, dim=1)

            pos_sim = (anchor_emb * pos_emb).sum(dim=1)
            neg_sim = (anchor_emb * neg_emb).sum(dim=1)

            correct_rankings += (pos_sim > neg_sim).sum().item()
            total_rankings += anchor.size(0)

    avg_loss = total_loss / max(total_samples, 1)
    accuracy = correct_rankings / max(total_rankings, 1)

    return avg_loss, accuracy


def train(config: TrainingConfig):
    """Main training loop."""
    set_seed(config.seed)

    # Device
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logger.info(f"Using device: {device}")

    if device.type == "cpu":
        logger.warning("=" * 60)
        logger.warning("WARNING: Training on CPU! This will be very slow.")
        logger.warning("Consider using Google Colab or a cloud GPU.")
        logger.warning("Estimated time: projection mode ~2-4h, partial ~12-24h")
        logger.warning("=" * 60)

    # Load CLIP model
    logger.info(f"Loading {config.model_name} pretrained on {config.pretrained}...")
    import open_clip
    clip_model, _, preprocess = open_clip.create_model_and_transforms(
        config.model_name,
        pretrained=config.pretrained
    )

    # Create fine-tuner
    model = CLIPFineTuner(clip_model, mode=config.mode)
    model = model.to(device)

    # Load data
    logger.info("Loading training data...")
    df = pd.read_csv(LABELS_CSV)

    # Split into train/val (stratified by anchor)
    anchors = df['query_product_id'].unique()
    np.random.shuffle(anchors)
    split_idx = int(len(anchors) * 0.9)
    train_anchors = set(anchors[:split_idx])
    val_anchors = set(anchors[split_idx:])

    train_df = df[df['query_product_id'].isin(train_anchors)]
    val_df = df[df['query_product_id'].isin(val_anchors)]

    logger.info(f"Train: {len(train_df)} pairs, Val: {len(val_df)} pairs")

    # Create datasets
    train_dataset = FashionTripletDataset(train_df, IMAGES_DIR, preprocess, is_train=True)
    val_dataset = FashionTripletDataset(val_df, IMAGES_DIR, preprocess, is_train=False)

    # Create dataloaders
    train_loader = DataLoader(
        train_dataset,
        batch_size=config.batch_size,
        shuffle=True,
        num_workers=config.num_workers,
        collate_fn=collate_fn,
        pin_memory=device.type == "cuda"
    )

    val_loader = DataLoader(
        val_dataset,
        batch_size=config.batch_size,
        shuffle=False,
        num_workers=config.num_workers,
        collate_fn=collate_fn,
        pin_memory=device.type == "cuda"
    )

    # Loss function
    criterion = TripletLoss(margin=config.margin, mining=config.mining_strategy)

    # Optimizer and scheduler
    optimizer = get_optimizer(model, config)
    total_steps = len(train_loader) * config.epochs // config.accumulation_steps
    scheduler = get_scheduler(optimizer, config, total_steps)

    # Create output directory
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Training loop
    best_accuracy = 0
    global_step = 0

    logger.info("Starting training...")
    logger.info(f"Total epochs: {config.epochs}")
    logger.info(f"Batch size: {config.batch_size}")
    logger.info(f"Accumulation steps: {config.accumulation_steps}")
    logger.info(f"Effective batch size: {config.batch_size * config.accumulation_steps}")

    for epoch in range(config.epochs):
        model.train()
        epoch_loss = 0
        epoch_samples = 0

        pbar = tqdm(train_loader, desc=f"Epoch {epoch+1}/{config.epochs}")
        optimizer.zero_grad()

        for batch_idx, batch in enumerate(pbar):
            anchor = batch['anchor'].to(device)
            positive = batch['positive'].to(device)
            negative = batch['negative'].to(device)

            # Forward pass
            anchor_emb = model(anchor)
            pos_emb = model(positive)
            neg_emb = model(negative)

            # Compute loss
            loss = criterion(anchor_emb, pos_emb, neg_emb)
            loss = loss / config.accumulation_steps

            # Backward pass
            loss.backward()

            epoch_loss += loss.item() * config.accumulation_steps * anchor.size(0)
            epoch_samples += anchor.size(0)

            # Gradient accumulation
            if (batch_idx + 1) % config.accumulation_steps == 0:
                # Gradient clipping
                torch.nn.utils.clip_grad_norm_(model.parameters(), config.max_grad_norm)

                optimizer.step()
                scheduler.step()
                optimizer.zero_grad()
                global_step += 1

            # Update progress bar
            pbar.set_postfix({
                'loss': f"{epoch_loss/epoch_samples:.4f}",
                'lr': f"{scheduler.get_last_lr()[0]:.2e}"
            })

        avg_train_loss = epoch_loss / max(epoch_samples, 1)
        logger.info(f"Epoch {epoch+1} - Train Loss: {avg_train_loss:.4f}")

        # Evaluation
        if (epoch + 1) % config.eval_every == 0:
            val_loss, val_accuracy = evaluate(model, val_loader, criterion, device)
            logger.info(f"Epoch {epoch+1} - Val Loss: {val_loss:.4f}, Ranking Accuracy: {val_accuracy:.4f}")

            # Save best model
            if val_accuracy > best_accuracy:
                best_accuracy = val_accuracy
                save_path = OUTPUT_DIR / "best_model.pt"
                torch.save({
                    'epoch': epoch + 1,
                    'model_state_dict': model.state_dict(),
                    'optimizer_state_dict': optimizer.state_dict(),
                    'val_accuracy': val_accuracy,
                    'config': vars(config)
                }, save_path)
                logger.info(f"Saved best model to {save_path}")

        # Save checkpoint
        if (epoch + 1) % config.save_every == 0:
            checkpoint_path = OUTPUT_DIR / f"checkpoint_epoch_{epoch+1}.pt"
            torch.save({
                'epoch': epoch + 1,
                'model_state_dict': model.state_dict(),
                'optimizer_state_dict': optimizer.state_dict(),
                'config': vars(config)
            }, checkpoint_path)
            logger.info(f"Saved checkpoint to {checkpoint_path}")

    # Save final model
    final_path = OUTPUT_DIR / "final_model.pt"
    torch.save({
        'epoch': config.epochs,
        'model_state_dict': model.state_dict(),
        'config': vars(config)
    }, final_path)
    logger.info(f"Saved final model to {final_path}")

    # Save config
    config_path = OUTPUT_DIR / "config.json"
    with open(config_path, 'w') as f:
        json.dump(vars(config), f, indent=2)

    logger.info(f"Training complete! Best validation accuracy: {best_accuracy:.4f}")
    return best_accuracy


def main():
    parser = argparse.ArgumentParser(description="Fine-tune OpenCLIP for fashion similarity")

    parser.add_argument("--mode", type=str, default="projection",
                        choices=["projection", "partial", "full"],
                        help="Training mode: projection (fast), partial (medium), full (slow)")
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--learning-rate", type=float, default=1e-4)
    parser.add_argument("--margin", type=float, default=0.3)
    parser.add_argument("--mining", type=str, default="hard",
                        choices=["hard", "semi-hard", "random"])
    parser.add_argument("--num-workers", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--accumulation-steps", type=int, default=1,
                        help="Gradient accumulation steps (increase for CPU)")

    args = parser.parse_args()

    config = TrainingConfig(
        mode=args.mode,
        epochs=args.epochs,
        batch_size=args.batch_size,
        learning_rate=args.learning_rate,
        margin=args.margin,
        mining_strategy=args.mining,
        num_workers=args.num_workers,
        seed=args.seed,
        accumulation_steps=args.accumulation_steps
    )

    # Adjust for CPU training
    if not torch.cuda.is_available():
        logger.info("CPU mode detected - adjusting settings...")
        if config.batch_size > 8:
            logger.info(f"Reducing batch size from {config.batch_size} to 8 for CPU")
            config.batch_size = 8
        if config.accumulation_steps < 4:
            logger.info(f"Increasing accumulation steps to 4 for effective batch size")
            config.accumulation_steps = 4
        config.num_workers = min(config.num_workers, 2)

    train(config)


if __name__ == "__main__":
    main()
