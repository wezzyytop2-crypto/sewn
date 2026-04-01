#!/usr/bin/env python3
"""
Fine-tune OpenCLIP ViT-L-14 on auto-generated fashion triplets.
Designed to run on vast.ai GPU — self-contained, with timeouts and checkpoints.

Usage:
    # Test locally (CPU, tiny subset)
    python fine_tune_clip_v2.py --test

    # Full training on GPU
    python fine_tune_clip_v2.py --mode partial --epochs 10 --batch-size 32

    # Resume from checkpoint
    python fine_tune_clip_v2.py --resume
"""
import argparse
import json
import logging
import os
import random
import signal
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
log = logging.getLogger(__name__)

# ── Paths (override via env vars for vast.ai) ──
DATA_DIR = Path(os.environ.get("DATA_DIR", "/home/fashion-search/data"))
IMAGES_DIR = Path(os.environ.get("IMAGES_OVERRIDE", str(DATA_DIR / "images")))
PAIRS_FILE = DATA_DIR / "finetune_pairs.json"
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/home/fashion-search/models/clip_finetuned_v2"))
CHECKPOINT_FILE = OUTPUT_DIR / "checkpoint.pt"

# ── Safety: auto-stop after N hours to avoid burning GPU money ──
MAX_RUNTIME_HOURS = float(os.environ.get("MAX_RUNTIME_HOURS", "3"))


class TimeoutError(Exception):
    pass


def setup_timeout():
    """Auto-kill after MAX_RUNTIME_HOURS."""
    def handler(signum, frame):
        raise TimeoutError(f"Runtime exceeded {MAX_RUNTIME_HOURS}h — stopping to save money")
    signal.signal(signal.SIGALRM, handler)
    signal.alarm(int(MAX_RUNTIME_HOURS * 3600))


def set_seed(seed=42):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class TripletImageDataset(Dataset):
    """Load triplets from pre-generated pairs JSON + images on disk."""

    def __init__(self, triplets, images_dir, preprocess, max_triplets=None):
        self.images_dir = Path(images_dir)
        self.preprocess = preprocess

        # Build image index once
        log.info("Building image index...")
        self.image_paths = self._build_index()
        log.info(f"  Indexed {len(self.image_paths):,} images")

        # Filter triplets to only those with all 3 images available
        log.info(f"Filtering {len(triplets):,} triplets...")
        self.triplets = []
        for t in triplets:
            a, p, n = t["anchor"], t["positive"], t["negative"]
            if a in self.image_paths and p in self.image_paths and n in self.image_paths:
                self.triplets.append((a, p, n))
            if max_triplets and len(self.triplets) >= max_triplets:
                break

        log.info(f"  Valid triplets: {len(self.triplets):,}")

    def _build_index(self):
        """Map product_id -> image path. Supports both flat and nested dirs."""
        idx = {}
        for item in self.images_dir.iterdir():
            if item.is_file() and item.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                # Flat structure: images/acoldwall_123.jpg
                idx[item.stem] = item
            elif item.is_dir():
                # Nested structure: images/brand/acoldwall_123.jpg
                for f in item.iterdir():
                    if f.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                        idx[f.stem] = f
        return idx

    def _load(self, pid):
        try:
            img = Image.open(self.image_paths[pid]).convert("RGB")
            return self.preprocess(img)
        except Exception:
            return None

    def __len__(self):
        return len(self.triplets)

    def __getitem__(self, idx):
        a, p, n = self.triplets[idx]
        ai, pi, ni = self._load(a), self._load(p), self._load(n)
        # If any image fails, pick another random triplet
        if ai is None or pi is None or ni is None:
            return self[random.randint(0, len(self) - 1)]
        return ai, pi, ni


def collate_triplets(batch):
    a = torch.stack([x[0] for x in batch])
    p = torch.stack([x[1] for x in batch])
    n = torch.stack([x[2] for x in batch])
    return a, p, n


class CLIPFineTuner(nn.Module):
    """Wraps CLIP visual encoder with configurable freezing."""

    def __init__(self, clip_model, mode="partial"):
        super().__init__()
        self.visual = clip_model.visual
        self.mode = mode
        self._freeze()

    def _freeze(self):
        # Freeze all first
        for p in self.visual.parameters():
            p.requires_grad = False

        if self.mode == "projection":
            for name, p in self.visual.named_parameters():
                if "proj" in name.lower():
                    p.requires_grad = True

        elif self.mode == "partial":
            # Unfreeze last 2 transformer blocks + projection + ln_post
            for name, p in self.visual.named_parameters():
                if any(f"blocks.{i}." in name for i in [22, 23]):
                    p.requires_grad = True
                elif "proj" in name.lower() or "ln_post" in name:
                    p.requires_grad = True

        elif self.mode == "full":
            for p in self.visual.parameters():
                p.requires_grad = True

        trainable = sum(p.numel() for p in self.parameters() if p.requires_grad)
        total = sum(p.numel() for p in self.parameters())
        log.info(f"Trainable: {trainable:,} / {total:,} ({100*trainable/total:.1f}%)")

    def forward(self, x):
        return self.visual(x)


def train_one_epoch(model, loader, optimizer, scheduler, device, epoch, accumulation_steps=1, scaler=None):
    model.train()
    total_loss = 0
    total_correct = 0
    total_samples = 0
    margin = 0.3
    use_amp = scaler is not None

    optimizer.zero_grad()
    pbar = tqdm(loader, desc=f"Epoch {epoch}")

    for i, (anchor, pos, neg) in enumerate(pbar):
        # Concat all 3 into one batch for single forward pass (3x faster)
        all_imgs = torch.cat([anchor, pos, neg], dim=0).to(device)

        with torch.amp.autocast("cuda", enabled=use_amp):
            all_emb = F.normalize(model(all_imgs), dim=1)
            bs = anchor.size(0)
            a_emb, p_emb, n_emb = all_emb[:bs], all_emb[bs:2*bs], all_emb[2*bs:]

            pos_dist = 1 - (a_emb * p_emb).sum(dim=1)
            neg_dist = 1 - (a_emb * n_emb).sum(dim=1)
            loss = F.relu(pos_dist - neg_dist + margin).mean()
            loss = loss / accumulation_steps

        if use_amp:
            scaler.scale(loss).backward()
        else:
            loss.backward()

        if (i + 1) % accumulation_steps == 0:
            if use_amp:
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                scaler.step(optimizer)
                scaler.update()
            else:
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
            scheduler.step()
            optimizer.zero_grad()

        total_loss += loss.item() * accumulation_steps * bs
        total_correct += (pos_dist < neg_dist).sum().item()
        total_samples += bs

        pbar.set_postfix({
            "loss": f"{total_loss/total_samples:.4f}",
            "acc": f"{total_correct/total_samples:.3f}",
            "lr": f"{scheduler.get_last_lr()[0]:.1e}",
        })

    return total_loss / total_samples, total_correct / total_samples


@torch.no_grad()
def evaluate(model, loader, device, use_amp=False):
    model.eval()
    total_loss = 0
    total_correct = 0
    total_samples = 0
    margin = 0.3

    for anchor, pos, neg in tqdm(loader, desc="Eval", leave=False):
        all_imgs = torch.cat([anchor, pos, neg], dim=0).to(device)

        with torch.amp.autocast("cuda", enabled=use_amp):
            all_emb = F.normalize(model(all_imgs), dim=1)
            bs = anchor.size(0)
            a_emb, p_emb, n_emb = all_emb[:bs], all_emb[bs:2*bs], all_emb[2*bs:]

            pos_dist = 1 - (a_emb * p_emb).sum(dim=1)
            neg_dist = 1 - (a_emb * n_emb).sum(dim=1)
            loss = F.relu(pos_dist - neg_dist + margin).mean()

        total_loss += loss.item() * bs
        total_correct += (pos_dist < neg_dist).sum().item()
        total_samples += bs

    return total_loss / total_samples, total_correct / total_samples


def save_checkpoint(model, optimizer, scheduler, epoch, best_acc, path):
    torch.save({
        "epoch": epoch,
        "model_state_dict": model.state_dict(),
        "optimizer_state_dict": optimizer.state_dict(),
        "scheduler_state_dict": scheduler.state_dict(),
        "best_acc": best_acc,
    }, path)
    log.info(f"Checkpoint saved: epoch {epoch}, acc {best_acc:.4f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="partial", choices=["projection", "partial", "full"])
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=5e-5)
    parser.add_argument("--test", action="store_true", help="Quick test with 100 triplets on CPU")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint")
    parser.add_argument("--max-triplets", type=int, default=0, help="Limit triplets (0=all)")
    args = parser.parse_args()

    set_seed()
    setup_timeout()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    log.info(f"Device: {device}")

    if args.test:
        args.epochs = 2
        args.batch_size = 4
        args.max_triplets = 100
        args.mode = "projection"
        log.info("TEST MODE: 100 triplets, 2 epochs, projection only")

    # Load pairs
    log.info(f"Loading triplets from {PAIRS_FILE}...")
    with open(PAIRS_FILE) as f:
        all_triplets = json.load(f)
    log.info(f"  Total triplets: {len(all_triplets):,}")

    # Split 90/10
    random.shuffle(all_triplets)
    split = int(len(all_triplets) * 0.9)
    train_triplets = all_triplets[:split]
    val_triplets = all_triplets[split:]

    # Load CLIP
    log.info("Loading OpenCLIP ViT-L-14...")
    import open_clip
    clip_model, _, preprocess = open_clip.create_model_and_transforms("ViT-L-14", pretrained="openai")

    # Datasets
    max_t = args.max_triplets if args.max_triplets > 0 else None
    train_ds = TripletImageDataset(train_triplets, IMAGES_DIR, preprocess, max_triplets=max_t)
    val_ds = TripletImageDataset(val_triplets, IMAGES_DIR, preprocess,
                                  max_triplets=max_t // 10 if max_t else None)

    if len(train_ds) == 0:
        log.error("No valid triplets with images found! Check IMAGES_DIR.")
        sys.exit(1)

    num_workers = 4 if device.type == "cuda" else 2
    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True,
                              num_workers=num_workers, collate_fn=collate_triplets,
                              pin_memory=device.type == "cuda", drop_last=True)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False,
                            num_workers=num_workers, collate_fn=collate_triplets,
                            pin_memory=device.type == "cuda")

    # Model
    model = CLIPFineTuner(clip_model, mode=args.mode).to(device)

    # Optimizer
    param_groups = []
    proj_params = [p for n, p in model.named_parameters() if p.requires_grad and "proj" in n.lower()]
    other_params = [p for n, p in model.named_parameters() if p.requires_grad and "proj" not in n.lower()]
    if proj_params:
        param_groups.append({"params": proj_params, "lr": args.lr})
    if other_params:
        param_groups.append({"params": other_params, "lr": args.lr * 0.1})

    optimizer = torch.optim.AdamW(param_groups, weight_decay=0.01)

    accumulation_steps = 1
    if device.type == "cpu":
        accumulation_steps = max(1, 32 // args.batch_size)
        log.info(f"CPU mode: accumulation_steps={accumulation_steps}")

    total_steps = len(train_loader) * args.epochs // accumulation_steps
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=[pg["lr"] for pg in param_groups],
        total_steps=max(total_steps, 1),
        pct_start=0.1,
        anneal_strategy="cos",
    )

    # Resume
    start_epoch = 0
    best_acc = 0
    if args.resume and CHECKPOINT_FILE.exists():
        ckpt = torch.load(CHECKPOINT_FILE, map_location=device)
        model.load_state_dict(ckpt["model_state_dict"])
        optimizer.load_state_dict(ckpt["optimizer_state_dict"])
        scheduler.load_state_dict(ckpt["scheduler_state_dict"])
        start_epoch = ckpt["epoch"]
        best_acc = ckpt["best_acc"]
        log.info(f"Resumed from epoch {start_epoch}, best_acc={best_acc:.4f}")

    # Mixed precision
    use_amp = device.type == "cuda"
    scaler = torch.amp.GradScaler("cuda") if use_amp else None
    if use_amp:
        log.info("Using mixed precision (fp16)")

    # Train
    log.info(f"Training: {args.mode} mode, {args.epochs} epochs, bs={args.batch_size}")
    log.info(f"  Train: {len(train_ds):,} triplets, Val: {len(val_ds):,} triplets")
    start_time = time.time()

    try:
        for epoch in range(start_epoch + 1, args.epochs + 1):
            train_loss, train_acc = train_one_epoch(
                model, train_loader, optimizer, scheduler, device, epoch, accumulation_steps, scaler
            )
            val_loss, val_acc = evaluate(model, val_loader, device, use_amp)

            log.info(
                f"Epoch {epoch}: train_loss={train_loss:.4f} train_acc={train_acc:.3f} "
                f"val_loss={val_loss:.4f} val_acc={val_acc:.3f}"
            )

            # Save checkpoint every epoch
            save_checkpoint(model, optimizer, scheduler, epoch, max(best_acc, val_acc), CHECKPOINT_FILE)

            # Save best model
            if val_acc > best_acc:
                best_acc = val_acc
                torch.save(model.state_dict(), OUTPUT_DIR / "best_model.pt")
                log.info(f"  New best model! acc={best_acc:.4f}")

    except (TimeoutError, KeyboardInterrupt) as e:
        log.warning(f"Stopped: {e}")
        save_checkpoint(model, optimizer, scheduler, epoch, best_acc, CHECKPOINT_FILE)

    # Save final
    torch.save(model.state_dict(), OUTPUT_DIR / "final_model.pt")
    elapsed = time.time() - start_time

    log.info(f"\n{'='*50}")
    log.info(f"DONE in {elapsed/60:.1f} min")
    log.info(f"  Best val accuracy: {best_acc:.4f}")
    log.info(f"  Models saved to: {OUTPUT_DIR}")
    log.info(f"{'='*50}")


if __name__ == "__main__":
    main()
