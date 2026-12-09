# Sansad Archival Digitization

Open, storage-safe digitization pipeline for Indian Parliament (**Lok Sabha** and **Rajya Sabha**) debates and historical legislative archives, powered by **Meta Muse Ember 1.1** (`muse-ember-1.1`).

## Repository Layout

```text
Sansad/
├── README.md               # Overview & quickstart
├── pyproject.toml          # uv-managed Python package
├── .env.example            # API key template (copy to .env; never commit .env)
├── docs/
│   ├── ARCHITECTURE.md     # Portal APIs, storage-safe pipeline, hosting, Stage 2 embeddings
│   └── BENCHMARKS.md       # Empirical Muse Ember 1.1 quality & speed tests (English & Hindi)
├── src/sansad/
│   ├── cli.py              # Single CLI entrypoint (`uv run sansad ...`)
│   ├── portals.py          # elibrary.sansad.in (DSpace 7) & sansad.in (Rajya Sabha) adapters
│   ├── ember.py            # Meta Muse Ember 1.1 multimodal client
│   ├── pipeline.py         # Async storage-safe streaming worker & batched HF uploader
│   └── store.py            # SQLite manifest + disk-space safety guardrail
└── data/                   # Gitignored runtime directory (manifest.db, samples/, scratch/, output/)
```

## Quickstart

```bash
cd ~/Documents/Sansad
uv sync
uv run sansad models

# 1. Catalog metadata only (zero PDFs downloaded)
uv run sansad catalog-rs --start-session 1 --end-session 270 --versions "Floor,English"
uv run sansad status

# 2. Stream-extract & batch-upload to Hugging Face (deletes each PDF right after extraction)
uv run sansad run --limit 5 --hf-repo <your-username>/sansad-debates --upload-every 5 --prune-after-upload
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full portal map, storage plan, and Stage 2 embedding strategy, and [docs/BENCHMARKS.md](docs/BENCHMARKS.md) for empirical English & Hindi test results.
