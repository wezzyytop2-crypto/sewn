#!/usr/bin/env python3
"""
Extract CLIP ViT-L-14 embeddings. Saves checkpoints every 10k to avoid OOM.
Resumes from checkpoint if exists.
"""
import os, sys, time, traceback, requests
import numpy as np
import torch
import open_clip
from PIL import Image

CROPS_DIR   = '/workspace/data/images_cropped'
CKPT_DIR    = '/workspace/data/checkpoints'
OUTPUT      = '/workspace/data/clip_embeddings.npz'
DONE_FILE   = '/workspace/DONE'
ERROR_FILE  = '/workspace/ERROR'
TG_TOKEN    = '8287536055:AAH_uvcfgIWtqxwK_CZS7FAHQMtS84wHUjk'
TG_CHAT     = '673646514'
BATCH_SIZE  = 128
SAVE_EVERY  = 10000

def tg(msg):
    try: requests.post(f'https://api.telegram.org/bot{TG_TOKEN}/sendMessage',
                       json={'chat_id':TG_CHAT,'text':msg}, timeout=10)
    except: pass

def log(msg):
    print(f'[{time.strftime("%H:%M:%S")}] {msg}', flush=True)

try:
    os.makedirs(CKPT_DIR, exist_ok=True)

    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    log(f'Device: {device}, GPU: {torch.cuda.get_device_name(0) if device=="cuda" else "none"}')

    all_files = sorted(f for f in os.listdir(CROPS_DIR) if f.endswith('.webp'))
    log(f'Total crops: {len(all_files):,}')

    # Load checkpoint index
    done_pids = set()
    ckpt_files = sorted(f for f in os.listdir(CKPT_DIR) if f.endswith('.npz'))
    for ckpt in ckpt_files:
        data = np.load(os.path.join(CKPT_DIR, ckpt))
        done_pids.update(data['pids'].tolist())
    log(f'Checkpoint: {len(done_pids):,} already done ({len(ckpt_files)} chunks)')

    remaining = [f for f in all_files if f[:-5] not in done_pids]
    log(f'Remaining: {len(remaining):,}')

    if remaining:
        log('Loading ViT-L-14...')
        model, _, preprocess = open_clip.create_model_and_transforms('ViT-L-14', pretrained='openai')
        model = model.eval().to(device)
        if device == 'cuda':
            model = model.half()
        log('Model ready, starting extraction...')
        tg(f'🚀 CLIP start: {len(remaining):,} remaining, {len(done_pids):,} already done')

        batch_imgs, batch_pids = [], []
        chunk_pids, chunk_embs = [], []
        chunk_idx = len(ckpt_files)
        t0 = time.time()
        total_done = len(done_pids)

        for idx, fname in enumerate(remaining):
            pid = fname[:-5]
            try:
                img = Image.open(os.path.join(CROPS_DIR, fname)).convert('RGB')
                batch_imgs.append(preprocess(img))
                batch_pids.append(pid)
            except:
                continue

            if len(batch_imgs) >= BATCH_SIZE or idx == len(remaining) - 1:
                if not batch_imgs:
                    continue
                with torch.no_grad():
                    imgs_t = torch.stack(batch_imgs).to(device)
                    if device == 'cuda':
                        imgs_t = imgs_t.half()
                    feats = model.encode_image(imgs_t)
                    feats = feats / feats.norm(dim=-1, keepdim=True)
                    feats = feats.cpu().float().numpy()

                chunk_pids.extend(batch_pids)
                chunk_embs.extend(feats)
                total_done += len(batch_pids)
                batch_imgs, batch_pids = [], []

                # Save checkpoint every SAVE_EVERY
                if len(chunk_pids) >= SAVE_EVERY or idx == len(remaining) - 1:
                    ckpt_path = os.path.join(CKPT_DIR, f'chunk_{chunk_idx:04d}.npz')
                    np.savez_compressed(ckpt_path,
                                        pids=np.array(chunk_pids),
                                        embs=np.array(chunk_embs, dtype=np.float32))
                    el = time.time() - t0
                    rate = total_done / el if el > 0 else 0
                    eta = (len(all_files) - total_done) / rate / 60 if rate > 0 else 0
                    log(f'[{total_done:,}/{len(all_files):,}] saved chunk_{chunk_idx:04d} ({len(chunk_pids):,} vecs) {rate:.0f}/s eta={eta:.0f}min')
                    if chunk_idx % 5 == 0:
                        tg(f'⚡ {total_done:,}/{len(all_files):,} ({rate:.0f}/s, eta {eta:.0f}min)')
                    chunk_idx += 1
                    chunk_pids, chunk_embs = [], []

    # Merge all chunks into final file
    log('Merging chunks...')
    all_pids, all_embs = [], []
    for ckpt in sorted(f for f in os.listdir(CKPT_DIR) if f.endswith('.npz')):
        data = np.load(os.path.join(CKPT_DIR, ckpt))
        all_pids.extend(data['pids'].tolist())
        all_embs.append(data['embs'])

    all_embs = np.vstack(all_embs).astype(np.float32)
    np.savez_compressed(OUTPUT, pids=np.array(all_pids), embs=all_embs)
    mb = os.path.getsize(OUTPUT) / 1024 / 1024
    log(f'Done! {len(all_pids):,} vectors → {mb:.0f}MB')
    tg(f'✅ CLIP done! {len(all_pids):,} vectors, {mb:.0f}MB')
    open(DONE_FILE, 'w').write(f'{len(all_pids)}\n{mb:.0f}MB\n')

except Exception as e:
    err = traceback.format_exc()
    log(f'ERROR: {err}')
    tg(f'❌ ERROR: {str(e)[:300]}')
    open(ERROR_FILE, 'w').write(err)
    sys.exit(1)
