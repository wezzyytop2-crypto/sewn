#!/usr/bin/env python3
"""
Fine-tune OpenCLIP ViT-L-14 on fashion data with dual loss:
1. Text-image contrastive (CLIP loss) - aligns image embeddings with text descriptions
2. Image-image triplet loss - pushes apart different cuts/styles

Designed for vast.ai GPU. Saves checkpoints, auto-stops on timeout.

Usage:
    python fine_tune_clip_v3.py                          # Full training
    python fine_tune_clip_v3.py --test                   # Quick test on CPU
    python fine_tune_clip_v3.py --resume                 # Resume from checkpoint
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

# ── Paths ──
DATA_DIR = Path(os.environ.get("DATA_DIR", "/workspace/data"))
CROPS_DIR = Path(os.environ.get("CROPS_DIR", str(DATA_DIR / "images_cropped")))
PAIRS_FILE = DATA_DIR / "finetune_pairs_v2.json"
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/workspace/output"))
CHECKPOINT_FILE = OUTPUT_DIR / "checkpoint.pt"
DONE_FILE = Path("/workspace/DONE")
ERROR_FILE = Path("/workspace/ERROR")

MAX_RUNTIME_HOURS = float(os.environ.get("MAX_RUNTIME_HOURS", "2.5"))

# Telegram notifications
TG_TOKEN = "8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
TG_CHAT = "673646514"

def tg(msg):
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
    except: pass


class TimeoutError(Exception):
    pass

def setup_timeout():
    def handler(signum, frame):
        raise TimeoutError(f"Runtime exceeded {MAX_RUNTIME_HOURS}h")
    signal.signal(signal.SIGALRM, handler)
    signal.alarm(int(MAX_RUNTIME_HOURS * 3600))

def set_seed(seed=42):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


# ── Datasets ──

class TextImageDataset(Dataset):
    """Text-image pairs for contrastive learning."""

    def __init__(self, pairs, crops_dir, preprocess, tokenizer, max_items=None):
        self.crops_dir = Path(crops_dir)
        self.preprocess = preprocess
        self.tokenizer = tokenizer
        self.pairs = []

        for p in pairs:
            path = self.crops_dir / f"{p['pid']}.webp"
            if path.exists():
                self.pairs.append((path, p["text"]))
            if max_items and len(self.pairs) >= max_items:
                break

        log.info(f"TextImageDataset: {len(self.pairs):,} pairs")

    def __len__(self):
        return len(self.pairs)

    def __getitem__(self, idx):
        path, text = self.pairs[idx]
        try:
            img = Image.open(path).convert("RGB")
            img_tensor = self.preprocess(img)
        except:
            return self[random.randint(0, len(self) - 1)]
        text_tokens = self.tokenizer([text])[0]
        return img_tensor, text_tokens


class TripletDataset(Dataset):
    """Image triplets for triplet loss."""

    def __init__(self, triplets, crops_dir, preprocess, tokenizer, max_items=None):
        self.crops_dir = Path(crops_dir)
        self.preprocess = preprocess
        self.tokenizer = tokenizer
        self.triplets = []

        for t in triplets:
            a_path = self.crops_dir / f"{t['anchor']}.webp"
            p_path = self.crops_dir / f"{t['positive']}.webp"
            n_path = self.crops_dir / f"{t['negative']}.webp"
            if a_path.exists() and p_path.exists() and n_path.exists():
                self.triplets.append((
                    a_path, p_path, n_path,
                    t.get("anchor_text", ""), t.get("positive_text", ""), t.get("negative_text", "")
                ))
            if max_items and len(self.triplets) >= max_items:
                break

        log.info(f"TripletDataset: {len(self.triplets):,} triplets")

    def __len__(self):
        return len(self.triplets)

    def _load(self, path):
        try:
            img = Image.open(path).convert("RGB")
            return self.preprocess(img)
        except:
            return None

    def __getitem__(self, idx):
        a_path, p_path, n_path, a_text, p_text, n_text = self.triplets[idx]
        ai, pi, ni = self._load(a_path), self._load(p_path), self._load(n_path)
        if ai is None or pi is None or ni is None:
            return self[random.randint(0, len(self) - 1)]
        a_tok = self.tokenizer([a_text])[0]
        p_tok = self.tokenizer([p_text])[0]
        n_tok = self.tokenizer([n_text])[0]
        return ai, pi, ni, a_tok, p_tok, n_tok


def collate_text_image(batch):
    imgs = torch.stack([x[0] for x in batch])
    texts = torch.stack([x[1] for x in batch])
    return imgs, texts

def collate_triplets(batch):
    a = torch.stack([x[0] for x in batch])
    p = torch.stack([x[1] for x in batch])
    n = torch.stack([x[2] for x in batch])
    at = torch.stack([x[3] for x in batch])
    pt = torch.stack([x[4] for x in batch])
    nt = torch.stack([x[5] for x in batch])
    return a, p, n, at, pt, nt


# ── Model ──

class CLIPFineTuner(nn.Module):
    """Wraps full CLIP model (visual + text) with selective unfreezing."""

    def __init__(self, clip_model, mode="partial"):
        super().__init__()
        self.model = clip_model
        self.mode = mode
        self.logit_scale = clip_model.logit_scale
        self._freeze()

    def _freeze(self):
        for p in self.model.parameters():
            p.requires_grad = False

        if self.mode == "partial":
            # Unfreeze last 2 visual transformer blocks + projection + ln
            for name, p in self.model.visual.named_parameters():
                if any(f"blocks.{i}." in name for i in [22, 23]):
                    p.requires_grad = True
                elif "proj" in name.lower() or "ln_post" in name:
                    p.requires_grad = True

            # Unfreeze last 2 text transformer blocks + projection + ln
            for name, p in self.model.transformer.named_parameters():
                if any(f"resblocks.{i}." in name for i in [10, 11]):
                    p.requires_grad = True
            for name, p in self.model.named_parameters():
                if "text_projection" in name or "ln_final" in name:
                    p.requires_grad = True

            # Logit scale
            self.logit_scale.requires_grad = True

        elif self.mode == "full":
            for p in self.model.parameters():
                p.requires_grad = True

        trainable = sum(p.numel() for p in self.parameters() if p.requires_grad)
        total = sum(p.numel() for p in self.parameters())
        log.info(f"Trainable: {trainable:,} / {total:,} ({100*trainable/total:.1f}%)")

    def encode_image(self, x):
        return F.normalize(self.model.encode_image(x), dim=1)

    def encode_text(self, x):
        return F.normalize(self.model.encode_text(x), dim=1)

    def forward_contrastive(self, images, texts):
        """CLIP contrastive loss."""
        img_emb = self.encode_image(images)
        txt_emb = self.encode_text(texts)

        logit_scale = self.logit_scale.exp().clamp(max=100)
        logits = logit_scale * img_emb @ txt_emb.t()

        bs = images.size(0)
        labels = torch.arange(bs, device=images.device)
        loss_i2t = F.cross_entropy(logits, labels)
        loss_t2i = F.cross_entropy(logits.t(), labels)
        loss = (loss_i2t + loss_t2i) / 2

        # Accuracy: correct match on diagonal
        acc = (logits.argmax(dim=1) == labels).float().mean()
        return loss, acc

    def forward_triplet(self, anchor, pos, neg, margin=0.3):
        """Triplet loss on image embeddings. Process one at a time to save VRAM."""
        a_emb = self.encode_image(anchor)
        p_emb = self.encode_image(pos)
        n_emb = self.encode_image(neg)

        pos_dist = 1 - (a_emb * p_emb).sum(dim=1)
        neg_dist = 1 - (a_emb * n_emb).sum(dim=1)
        loss = F.relu(pos_dist - neg_dist + margin).mean()
        acc = (pos_dist < neg_dist).float().mean()
        return loss, acc


# ── Training ──

def train_epoch(model, ti_loader, trip_loader, optimizer, scheduler, device, epoch,
                scaler=None, trip_weight=0.5):
    model.train()
    use_amp = scaler is not None

    ti_iter = iter(ti_loader)
    trip_iter = iter(trip_loader)

    total_loss = total_ti_acc = total_trip_acc = 0
    steps = 0
    n_steps = min(len(ti_loader), len(trip_loader))

    pbar = tqdm(range(n_steps), desc=f"Epoch {epoch}")
    for _ in pbar:
        optimizer.zero_grad()

        # Text-image contrastive
        try:
            imgs, texts = next(ti_iter)
        except StopIteration:
            ti_iter = iter(ti_loader)
            imgs, texts = next(ti_iter)
        imgs, texts = imgs.to(device), texts.to(device)

        # Triplet
        try:
            a, p, n, at, pt, nt = next(trip_iter)
        except StopIteration:
            trip_iter = iter(trip_loader)
            a, p, n, at, pt, nt = next(trip_iter)
        a, p, n = a.to(device), p.to(device), n.to(device)

        with torch.amp.autocast("cuda", enabled=use_amp):
            ti_loss, ti_acc = model.forward_contrastive(imgs, texts)
            trip_loss, trip_acc = model.forward_triplet(a, p, n)
            loss = ti_loss + trip_weight * trip_loss

        if use_amp:
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(optimizer)
            scaler.update()
        else:
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()

        scheduler.step()

        total_loss += loss.item()
        total_ti_acc += ti_acc.item()
        total_trip_acc += trip_acc.item()
        steps += 1

        pbar.set_postfix({
            "loss": f"{total_loss/steps:.4f}",
            "clip_acc": f"{total_ti_acc/steps:.3f}",
            "trip_acc": f"{total_trip_acc/steps:.3f}",
            "lr": f"{scheduler.get_last_lr()[0]:.1e}",
        })

    return total_loss/steps, total_ti_acc/steps, total_trip_acc/steps


@torch.no_grad()
def evaluate(model, ti_loader, trip_loader, device, use_amp=False):
    model.eval()
    total_ti_loss = total_trip_loss = 0
    total_ti_acc = total_trip_acc = 0
    steps = 0
    n_steps = min(len(ti_loader), len(trip_loader))

    ti_iter = iter(ti_loader)
    trip_iter = iter(trip_loader)

    for _ in tqdm(range(n_steps), desc="Eval", leave=False):
        try:
            imgs, texts = next(ti_iter)
        except StopIteration:
            break
        try:
            a, p, n, at, pt, nt = next(trip_iter)
        except StopIteration:
            break

        imgs, texts = imgs.to(device), texts.to(device)
        a, p, n = a.to(device), p.to(device), n.to(device)

        with torch.amp.autocast("cuda", enabled=use_amp):
            ti_loss, ti_acc = model.forward_contrastive(imgs, texts)
            trip_loss, trip_acc = model.forward_triplet(a, p, n)

        total_ti_loss += ti_loss.item()
        total_trip_loss += trip_loss.item()
        total_ti_acc += ti_acc.item()
        total_trip_acc += trip_acc.item()
        steps += 1

    if steps == 0:
        return 0, 0, 0, 0
    return total_ti_loss/steps, total_ti_acc/steps, total_trip_loss/steps, total_trip_acc/steps


def save_checkpoint(model, optimizer, scheduler, epoch, best_acc, path):
    torch.save({
        "epoch": epoch,
        "model_state_dict": model.state_dict(),
        "optimizer_state_dict": optimizer.state_dict(),
        "scheduler_state_dict": scheduler.state_dict(),
        "best_acc": best_acc,
    }, path)
    log.info(f"Checkpoint saved: epoch {epoch}, best_acc {best_acc:.4f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="partial", choices=["partial", "full"])
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=24)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--trip-weight", type=float, default=0.5)
    args = parser.parse_args()

    set_seed()
    setup_timeout()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    log.info(f"Device: {device}")
    if device.type == "cuda":
        log.info(f"GPU: {torch.cuda.get_device_name()}")
        log.info(f"VRAM: {torch.cuda.mem_get_info()[1] / 1e9:.1f} GB")

    if args.test:
        args.epochs = 2
        args.batch_size = 4
        args.mode = "partial"
        log.info("TEST MODE")

    # Load pairs
    log.info(f"Loading pairs from {PAIRS_FILE}...")
    with open(PAIRS_FILE) as f:
        data = json.load(f)
    ti_pairs = data["text_image_pairs"]
    triplets = data["triplets"]
    log.info(f"  Text-image: {len(ti_pairs):,}, Triplets: {len(triplets):,}")

    # Load CLIP
    log.info("Loading OpenCLIP ViT-L-14...")
    import open_clip
    clip_model, _, preprocess = open_clip.create_model_and_transforms("ViT-L-14", pretrained="openai")
    tokenizer = open_clip.get_tokenizer("ViT-L-14")

    # Split 90/10
    random.shuffle(ti_pairs)
    random.shuffle(triplets)
    ti_split = int(len(ti_pairs) * 0.9)
    trip_split = int(len(triplets) * 0.9)

    max_ti = 100 if args.test else None
    max_trip = 100 if args.test else None

    train_ti_ds = TextImageDataset(ti_pairs[:ti_split], CROPS_DIR, preprocess, tokenizer, max_ti)
    val_ti_ds = TextImageDataset(ti_pairs[ti_split:], CROPS_DIR, preprocess, tokenizer,
                                  max_ti // 10 if max_ti else None)
    train_trip_ds = TripletDataset(triplets[:trip_split], CROPS_DIR, preprocess, tokenizer, max_trip)
    val_trip_ds = TripletDataset(triplets[trip_split:], CROPS_DIR, preprocess, tokenizer,
                                  max_trip // 10 if max_trip else None)

    nw = 0  # safe default for docker
    train_ti_loader = DataLoader(train_ti_ds, batch_size=args.batch_size, shuffle=True,
                                  num_workers=nw, collate_fn=collate_text_image,
                                  pin_memory=device.type == "cuda", drop_last=True)
    val_ti_loader = DataLoader(val_ti_ds, batch_size=args.batch_size, shuffle=False,
                                num_workers=nw, collate_fn=collate_text_image,
                                pin_memory=device.type == "cuda")
    train_trip_loader = DataLoader(train_trip_ds, batch_size=args.batch_size, shuffle=True,
                                    num_workers=nw, collate_fn=collate_triplets,
                                    pin_memory=device.type == "cuda", drop_last=True)
    val_trip_loader = DataLoader(val_trip_ds, batch_size=args.batch_size, shuffle=False,
                                  num_workers=nw, collate_fn=collate_triplets,
                                  pin_memory=device.type == "cuda")

    # Model
    model = CLIPFineTuner(clip_model, mode=args.mode).to(device)

    # Optimizer — separate LRs
    visual_params = [p for n, p in model.named_parameters()
                     if p.requires_grad and "visual" in n]
    text_params = [p for n, p in model.named_parameters()
                   if p.requires_grad and "visual" not in n]

    optimizer = torch.optim.AdamW([
        {"params": visual_params, "lr": args.lr},
        {"params": text_params, "lr": args.lr * 0.5},
    ], weight_decay=0.01)

    n_steps = min(len(train_ti_loader), len(train_trip_loader))
    total_steps = n_steps * args.epochs
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=[args.lr, args.lr * 0.5],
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

    # AMP
    use_amp = device.type == "cuda"
    scaler = torch.amp.GradScaler("cuda") if use_amp else None

    log.info(f"Training: {args.mode} mode, {args.epochs} epochs, bs={args.batch_size}")
    log.info(f"  Train TI: {len(train_ti_ds):,}, Train Trip: {len(train_trip_ds):,}")
    log.info(f"  Val TI: {len(val_ti_ds):,}, Val Trip: {len(val_trip_ds):,}")

    tg(f"🎯 CLIP fine-tune started\n{args.epochs} epochs, bs={args.batch_size}\n"
       f"TI pairs: {len(train_ti_ds):,}, Triplets: {len(train_trip_ds):,}")

    start_time = time.time()

    try:
        for epoch in range(start_epoch + 1, args.epochs + 1):
            train_loss, clip_acc, trip_acc = train_epoch(
                model, train_ti_loader, train_trip_loader,
                optimizer, scheduler, device, epoch, scaler, args.trip_weight
            )

            val_ti_loss, val_ti_acc, val_trip_loss, val_trip_acc = evaluate(
                model, val_ti_loader, val_trip_loader, device, use_amp
            )

            combined_acc = (val_ti_acc + val_trip_acc) / 2

            log.info(
                f"Epoch {epoch}: train_loss={train_loss:.4f} "
                f"clip_acc={clip_acc:.3f} trip_acc={trip_acc:.3f} | "
                f"val_clip={val_ti_acc:.3f} val_trip={val_trip_acc:.3f}"
            )

            save_checkpoint(model, optimizer, scheduler, epoch, max(best_acc, combined_acc),
                          CHECKPOINT_FILE)

            if combined_acc > best_acc:
                best_acc = combined_acc
                torch.save(model.state_dict(), OUTPUT_DIR / "best_model.pt")
                log.info(f"  New best! combined_acc={best_acc:.4f}")

            tg(f"📊 Epoch {epoch}/{args.epochs}\n"
               f"clip_acc: {val_ti_acc:.3f} trip_acc: {val_trip_acc:.3f}\n"
               f"best: {best_acc:.4f}")

    except (TimeoutError, KeyboardInterrupt) as e:
        log.warning(f"Stopped: {e}")
        save_checkpoint(model, optimizer, scheduler, epoch, best_acc, CHECKPOINT_FILE)

    # Save final
    torch.save(model.state_dict(), OUTPUT_DIR / "final_model.pt")

    # Also export just the visual encoder state dict for embedding extraction
    visual_state = {k.replace("model.visual.", ""): v
                    for k, v in model.state_dict().items()
                    if k.startswith("model.visual.")}
    torch.save(visual_state, OUTPUT_DIR / "visual_encoder.pt")

    elapsed = time.time() - start_time
    msg = (f"✅ CLIP fine-tune done in {elapsed/60:.0f}m\n"
           f"Best acc: {best_acc:.4f}\n"
           f"Models: {OUTPUT_DIR}")
    log.info(msg)
    tg(msg)

    # Signal done
    DONE_FILE.write_text(f"done {elapsed/60:.0f}m best_acc={best_acc:.4f}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        err = traceback.format_exc()
        log.error(f"FATAL: {err}")
        tg(f"❌ CLIP fine-tune crashed: {e}")
        ERROR_FILE.write_text(str(err))
        sys.exit(1)
