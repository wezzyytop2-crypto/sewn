# Fashion Image Search

Local MVP for visual fashion similarity search using OpenCLIP + FAISS.

Upload a photo and get the top-10 most visually similar clothing items from the dataset.

## Project Structure

```
fashion-search/
├── app/
│   ├── main.py            # FastAPI endpoints
│   ├── search.py          # CLIP model + FAISS search logic
│   └── templates/
│       └── index.html     # Web UI
├── scripts/
│   ├── prepare_dataset.py # Extract archive, build metadata.csv
│   └── build_index.py     # Generate embeddings, build FAISS index
├── data/
│   ├── dataset/           # Extracted images (auto-generated)
│   ├── metadata.csv       # Image metadata (auto-generated)
│   ├── embeddings.npy     # CLIP embeddings (auto-generated)
│   └── faiss.index        # FAISS index (auto-generated)
├── run.py                 # Server launcher
├── requirements.txt
└── README.md
```

## Setup

### 1. Install dependencies

```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Prepare dataset

Place `archive.zip` in `~/Downloads/`, then run:

```bash
python -m scripts.prepare_dataset
```

This extracts images into `data/dataset/` and generates `data/metadata.csv`.

### 3. Build index

```bash
python -m scripts.build_index
```

This generates CLIP embeddings and saves the FAISS index. Takes a few minutes depending on dataset size and hardware.

### 4. Run server

```bash
python run.py
```

Open http://localhost:8000 in your browser.

## Usage

1. Open the web page
2. Drag & drop or click to upload a fashion photo
3. Click "Search Similar"
4. View top-10 results with similarity scores, categories, and IDs

## Notes

- First run downloads the OpenCLIP model (~350 MB)
- GPU is used automatically if available (CUDA)
- Unreadable images are skipped gracefully during indexing
- No external APIs, databases, or authentication required
## Pre-vector normalization (recommended before DINO/SAM2/CLIP)

Normalize dirty categories in data/catalog.db and prepare clean CSV for vector generation:

```bash
python scripts/normalize_catalog.py
```

Outputs:
- data/items_for_vectors.csv (ready for vector pipeline, unknown categories excluded)
- data/reports/category_norm_counts.csv
- data/reports/vector_group_counts.csv
- data/reports/unmapped_examples.csv

If you want to include unknown items anyway:

```bash
python scripts/normalize_catalog.py --include-unknown
```
