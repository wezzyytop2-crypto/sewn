#!/usr/bin/env python3
"""
Extract CLIP ViT-L-14 embeddings for all crops on GPU.
Runs on vast.ai. Creates /workspace/DONE or /workspace/ERROR on finish.
"""
import os, sys, time, json, traceback, requests
import numpy as np
import torch
import open_clip
from PIL import Image
from torch.utils.data import Dataset, DataLoader

CROPS_DIR   = "/workspace/data/images_cropped"
OUTPUT      = "/workspace/data/clip_embeddings.npz"
CHECKPOINT  = "/workspace/data/clip_emb_checkpoint.npz"
DONE_FILE   = "/workspace/DONE"
ERROR_FILE  = "/workspace/ERROR"
LOG_FILE    = "/workspace/embed.log"

TG_TOKEN    = "8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk"
TG_CHAT     = "673646514"

BATCH_SIZE  = 256
WORKERS     = 0  # avoid shared memory issues in docker
MODEL_NAME  = "ViT-L-14"
PRETRAINED  = "openai"


def tg(msg):
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
    except:
        pass


def log(msg):
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


class CropDataset(Dataset):
    def __init__(self, pids, preprocess):
        self.pids = pids
        self.preprocess = preprocess

    def __len__(self):
        return len(self.pids)

    def __getitem__(self, i):
        pid = self.pids[i]
        path = os.path.join(CROPS_DIR, pid + ".webp")
        try:
            img = Image.open(path).convert("RGB")
            return self.preprocess(img), pid
        except:
            return torch.zeros(3, 224, 224), pid


def main():
    try:
        device = "cuda" if torch.cuda.is_available() else "cpu"
        log(f"Device: {device}")
        if device == "cuda":
            log(f"GPU: {torch.cuda.get_device_name(0)}")

        # Collect all crop PIDs
        all_pids = [f[:-5] for f in os.listdir(CROPS_DIR) if f.endswith(".webp")]
        log(f"Total crops: {len(all_pids):,}")
        tg(f"🚀 CLIP embeddings started\n{len(all_pids):,} crops on {device}")

        # Load checkpoint if exists
        done_pids = set()
        done_embs = []
        done_pid_list = []
        if os.path.exists(CHECKPOINT):
            data = np.load(CHECKPOINT, allow_pickle=True)
            done_pid_list = list(data["pids"])
            done_embs = list(data["embs"])
            done_pids = set(done_pid_list)
            log(f"Checkpoint: {len(done_pids):,} already done")

        remaining = [p for p in all_pids if p not in done_pids]
        log(f"Remaining: {len(remaining):,}")

        if not remaining:
            log("All already done!")
        else:
            # Load CLIP
            log(f"Loading {MODEL_NAME}...")
            model, _, preprocess = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=PRETRAINED)
            model = model.eval().to(device)
            if device == "cuda":
                model = model.half()  # fp16 for speed
            log("Model loaded, starting extraction...")

            ds = CropDataset(remaining, preprocess)
            loader = DataLoader(ds, batch_size=BATCH_SIZE, num_workers=WORKERS,
                                pin_memory=False)

            t0 = time.time()
            processed = 0
            log(f"DataLoader ready, {len(ds):,} images, batch={BATCH_SIZE}")

            with torch.no_grad():
                for imgs, batch_pids in loader:
                    imgs = imgs.to(device)
                    if device == "cuda":
                        imgs = imgs.half()

                    feats = model.encode_image(imgs)
                    feats = feats / feats.norm(dim=-1, keepdim=True)
                    feats = feats.cpu().float().numpy()

                    for pid, emb in zip(batch_pids, feats):
                        done_pid_list.append(pid)
                        done_embs.append(emb)
                    processed += len(batch_pids)

                    # Save checkpoint every 10k
                    if processed % 10000 == 0:
                        np.savez_compressed(CHECKPOINT,
                                            pids=np.array(done_pid_list),
                                            embs=np.array(done_embs, dtype=np.float32))
                        el = time.time() - t0
                        rate = processed / el
                        total_done = len(done_pid_list)
                        eta = (len(remaining) - processed) / rate / 60
                        msg = f"[{total_done:,}/{len(all_pids):,}] {rate:.0f} img/s ETA {eta:.0f}min"
                        log(msg)
                        tg(f"⚡ {msg}")

        # Save final output
        log("Saving final embeddings...")
        embs_array = np.array(done_embs, dtype=np.float32)
        np.savez_compressed(OUTPUT,
                            pids=np.array(done_pid_list),
                            embs=embs_array)

        size_mb = os.path.getsize(OUTPUT) / 1024 / 1024
        log(f"Saved {len(done_pid_list):,} embeddings → {size_mb:.0f}MB")
        tg(f"✅ CLIP embeddings done!\n{len(done_pid_list):,} vectors, {size_mb:.0f}MB\nDownloading to server...")

        # Signal done
        with open(DONE_FILE, "w") as f:
            f.write(f"{len(done_pid_list)}\n{size_mb:.0f}MB\n")

    except Exception as e:
        err = traceback.format_exc()
        log(f"ERROR: {err}")
        tg(f"❌ CLIP embedding ERROR:\n{str(e)[:300]}")
        with open(ERROR_FILE, "w") as f:
            f.write(err)
        sys.exit(1)


if __name__ == "__main__":
    main()
