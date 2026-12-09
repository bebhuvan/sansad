# Sansad Archival Digitization — Architecture & Plan

## 1. Portal Map (Verified Live APIs)

No brittle HTML scraping or browser automation is required. Both houses expose structured JSON APIs:

### A. Parliament Digital Library (`elibrary.sansad.in`) — DSpace 7.4 REST API
- **Base API:** `https://elibrary.sansad.in/server/api`
- **Discovery endpoint:** `GET /discover/search/objects?scope={collection_uuid}&dsoType=ITEM&page={n}&size=50`
- **PDF download:** `GET /core/items/{item_uuid}/bundles` → `ORIGINAL` bundle → bitstream `content` URL
- **Total indexed volume:** **1,455,694 items** across 30 collections (verified live).

| Priority Tier | Collection | Items | Notes |
|---|---|---:|---|
| **Tier 1 (Core Historical & Full-Day EN)** | Lok Sabha Debates (Text) | 6,692 | Core full-day LS debates |
| Tier 1 | Text of Debates (English) | 2,925 | English LS debates |
| Tier 1 | Legislative Assembly Debates (1921–1947) | 1,758 | Pre-independence |
| Tier 1 | Indian Legislative Council Debates (1854–1920) | 1,641 | Earliest archival scans |
| Tier 1 | Council of States Debates (1921–1946) | 852 | Pre-independence upper house |
| Tier 1 | Constituent Assembly Draft Making Debates (1946–1950) | 336 | High-impact historic corpus |
| Tier 1 | Provisional Parliament Debates (1950–1952) | 276 | Post-Constitution transition |
| Tier 1 | Constituent Assembly (Legislative) (1947–1949) | 169 | Historic legislative debates |
| Tier 1 | PM Speeches / Budget Speeches / Presidential Addresses | 1,431 | Combined (1,041 + 209 + 181) |
| **Tier 2 (Hindi & Reports)** | Lok Sabha Debates (Hindi) | 6,538 | Full-day Hindi (some PDFs 40–100 MB) |
| Tier 2 | Parliamentary Committee Reports | 13,442 | High research value |
| Tier 2 | Bills | 11,629 | Legislative text |
| Tier 2 | Reports | 6,576 | Official reports |
| **Tier 3 (Granular High-Volume)** | Part 1 (Questions & Answers) | 1,160,018 | Individual Q&A PDFs (1–3 pp each) |
| Tier 3 | Part 2 (Other than Q&A) | 141,002 | Individual debate items |
| Tier 3 | Papers Laid On The Table | 98,030 | Tabled documents |

### B. Rajya Sabha Official Debates (`sansad.in`) — Date-Wise JSON API
- **Legacy redirect:** `rsdebate.nic.in` redirects to `https://sansad.in/rs/debates/officials`.
- **Direct API:** `GET https://sansad.in/api_rs/debate/date-wise-debate?sessionNo={1..270}`
- **Coverage:** Verified live from **Session 1 (August 1952)** through **Session 265+ (2024–2026)**.
- **PDF host:** `https://cms.rajyasabha.nic.in/UploadedFiles/Debates/OfficialDebatesDatewise/...` (fast: ~0.3–1 MB/s per file).
- **Available versions:** `Floor` (1952–present; bilingual EN+HI as spoken on the floor), `Hindi` (1980s–present), `English` & `Part-1 Questions and Answers` (modern sessions).
- **Observed edge case:** Some legacy `cms.rajyasabha.nic.in` URLs return HTTP 302 redirect loops. The pipeline records these cleanly as `broken_url` in SQLite without crashing.

### Why Vision Extraction Is Mandatory (Even on 2024 PDFs)
Testing `pdftotext` on downloaded samples revealed:
- **1950–1997 English PDFs** contain broken legacy OCR layers (e.g., `"Kleventh Series"`, `"{14(h March..."`).
- **2024 Rajya Sabha Hindi PDFs** suffer from corrupted legacy Devanagari font mappings (`"शुकर्वार"`, `"अिधकारीय ितवेदन"`, `"(िहन्दी-सं करण)"`).
- Therefore, **page-image multimodal transcription** is required across both old scans and modern Hindi PDFs.

---

## 2. Meta Muse Ember 1.1 (`muse-ember-1.1`) Integration

- **Endpoint:** `https://api.meta.ai/v1` (OpenAI-compatible `/v1/chat/completions`, native `/v1/responses`, `/v1/files`, and Batch JSONL).
- **Capabilities:** Native multimodal (text, image, PDF, audio, video), **1,048,576** token context window, **524,288** max output tokens.
- **Critical parameter:** `reasoning_effort` defaults to `"max"`. For verbatim archival OCR, always set `reasoning_effort="minimal"` (or `"low"` for heavily degraded 19th-century scans). Note: `"none"` is not supported and returns HTTP 400.
- **Chunking strategy:** Never send 100 MB / 200-page PDFs in one request. Process in **3–5 page chunks** (rendered PNGs at 150–180 DPI via `pdftoppm`). This avoids the 50 MB inline limit, prevents long-output truncation, enables high parallelism, and allows exact page-chunk resumability in SQLite.

---

## 3. Storage-Safe Streaming Pipeline (41 GB Free Disk Constraint)

Your laptop currently has **~41 GB free** (`92%` used). The pipeline is designed to never exceed **2–3 GB** of local scratch:

```text
1. Catalog Pass (Metadata Only)
   Portals API  ──►  data/manifest.db (SQLite, ~50–200 MB for full catalog)

2. Streaming Worker Loop (Bounded Concurrency)
   Check disk guardrail (>= 10 GB free)
        │
        ▼
   Download 1 PDF ──► data/scratch/{doc_id}.pdf
        │
        ▼
   Split into 3–5 page PNG batches ──► Muse Ember 1.1 API (parallel workers)
        │
        ▼
   Write structured outputs (JSONL + Markdown + page metadata)
        │
        ▼
   Flush completed shard (e.g. every 50–100 docs) ──► Remote Storage (HF / Google Drive)
        │
        ▼
   Verify remote upload ──► Delete local PDF & scratch PNGs immediately
```

---

## 4. Storage & Open-Access Hosting Strategy

| Platform | Best Role | Limits & Practical Reality |
|---|---|---|
| **GitHub** | Code, schemas, CLI, small catalog metadata **only** | **Does NOT support unlimited storage.** Hard 100 MB/file limit, ~1–5 GB practical repo ceiling, tiny free Git LFS. Never push PDFs or large corpora here. |
| **Hugging Face Datasets (Xet)** | **Primary public home** for extracted Markdown/JSON/Parquet + metadata | Free "best-effort" public storage with Xet byte-level deduplication. Shard outputs as Parquet/JSONL (<20 GB/file) via `hf upload`. For >300 GB public datasets, email `website@huggingface.co` (standard for civic/research corpora). |
| **Google Drive (Your 30 TB Plan)** | **Staging vault & raw PDF backup** | Use `rclone` to stream raw PDFs and backups straight from `data/scratch/` to Drive without keeping them locally. Subject to a **750 GB/day** upload limit (ample for multi-night runs). |
| **Internet Archive** | Optional permanent public mirror for raw PDFs | Free, built specifically for public historical PDFs, supports bulk upload via `ia` CLI and automatic torrent/HTTP mirrors. |

---

## 5. Stage 2: Embeddings & NVIDIA Build

### What Do Embedding Models Do?
An embedding model converts a passage of text (e.g., a single MP's speech or a 500-word debate chunk) into a fixed-length vector of numbers (e.g., 1,024 floats) representing its **semantic meaning**. Passages discussing similar concepts land near each other in vector space, even when they share zero exact keywords.

### Why Embeddings Are Transformative for Sansad Debates
1. **Concept search across 70+ years of shifting terminology:** A historian searching *"agrarian distress and land reform"* retrieves 1951 debates on *"zamindari abolition"*, 1970s debates on *"land ceiling"*, and 2020 debates on *"MSP / farm laws"*.
2. **Cross-lingual English ↔ Hindi search:** Multilingual embedding models (like `baai/bge-m3`) map English and Hindi speeches into the **same vector space**, so an English query can surface relevant Hindi floor speeches (and vice versa).
3. **Topic clustering & longitudinal analysis:** Track when issues (nuclear policy, telecom, environment, federalism) rise and fall across decades.
4. **Grounded RAG for scholars & citizens:** Let researchers ask natural-language questions backed by exact citations (House, Session, Date, Column/Page, Speaker).

### How NVIDIA Build Fits
- **Endpoint:** `https://integrate.api.nvidia.com/v1/embeddings` (OpenAI SDK compatible, `nvapi-...` key).
- **Free models:** Includes `nvidia/nv-embedqa-e5-v5` (strong English retrieval) and `baai/bge-m3` (multilingual English+Hindi, 8K context).
- **Best use:** Ideal for **free prototyping, evaluation, and smaller collections** (~40 RPM free tier). For embedding the entire multi-million-chunk corpus later, batch-running open-weight `bge-m3` on a rented GPU for a few hours will be much faster than 40 RPM.
