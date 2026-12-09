# Muse Ember 1.1 (`muse-ember-1.1`) Empirical Benchmarks

Tested live against real Indian Parliament PDFs downloaded from `elibrary.sansad.in` and `cms.rajyasabha.nic.in` on 2026-12-09. Every output was verified visually against the rendered source page PNG.

## Observed API Rate Limits (Live Headers)

- **Endpoint:** `https://api.meta.ai/v1`
- **Model:** `muse-ember-1.1`
- **Requests per minute (`x-ratelimit-limit-requests`):** **150 RPM**
- **Tokens per minute (`x-ratelimit-limit-tokens`):** **3,000,000 TPM**
- **Throughput implication:** Batching 4 pages per request at ~100–120 safe RPM yields **~24,000–28,800 pages/hour** (~575K–690K pages/day), or **~4M+ pages over a 7-day window** (bounded mainly by government PDF server download speed).

## Test Results (`reasoning_effort="minimal"`)

| # | Sample Document | Mode | Latency | Input Tok | Output Tok (Reason) | Visual Verification Verdict |
|---|---|---|---:|---:|---:|---|
| 1 | 1950 Provisional Parliament (`ppd_04-04-1950.pdf`, p. 5) — noisy hot-metal EN + HI | `image` (180 DPI PNG) | **3.36 s** | 2,378 | 777 (136) | **Near-perfect.** Every English turn, punctuation mark, and Seth Govind Das's Hindi question transcribed cleanly. |
| 2 | 1950 Provisional Parliament (`ppd_04-04-1950.pdf`, p. 5) — same page | `pdf` (native `/responses`) | **7.03 s** | 2,324 | 679 (36) | **Near-perfect text, 2× slower.** Injected stray `\hfill` on header line. Prefer `image` mode. |
| 3 | 1952 Rajya Sabha (`01/08/1952`, p. 3) — **2-column bilingual EN + 1952 hot-metal Hindi** | `image` (180 DPI PNG) | **4.62 s** | 3,998 | 1,005 (81) | **Exceptional.** Preserved 2-column reading order, old Devanagari numerals (`२० फ़ीसदी`), archaic 1952 Hindi spellings (`पहिली`, `रक्खी`, `इसलिये`), inline English `(amended Bill)`, and nuktas (`इजाज़त`, `फ़ीसदी`). |
| 4 | 2024 Rajya Sabha Hindi (`09/08/2024`, p. 5) — broken legacy Devanagari font (`pdftotext` garbled) | `image` (180 DPI PNG) | **3.98 s** | 4,193 | 731 (37) | **100% flawless Unicode Devanagari.** Every proper noun (`नबाम दुमसाप`, `जितिन प्रसाद`), matra, chandrabindu, and italic stage direction exact. |
| 5 | 2022 Lok Sabha Hindi TOC (`15-12-2022`, p. 5) | `image` (180 DPI PNG) | **2.92 s** | 3,998 | 423 (41) | **100% text & number accuracy.** Minor quirk: padded spaces for visual right-alignment (fixable with one prompt rule). |

## Key Takeaways

1. **Hindi hunch disproven:** `muse-ember-1.1` is **remarkably strong on Hindi** — including 1952 hot-metal Devanagari in 2-column bilingual scans and 2024 PDFs whose embedded font tables break `pdftotext`. We do **not** need to exclude Hindi from the digitization plan.
2. **Use `image` mode (`/v1/chat/completions`) + `reasoning_effort="minimal"`:** Half the latency of native PDF `/responses` (3–4.6s vs 7s), cleaner Markdown, and avoids server-side PDF text-layer contamination from broken legacy OCR/fonts.
3. **Never trust `pdftotext`:** Even 2024 Hindi PDFs extract as corrupted Devanagari (`अिधकारीय ितवेदन`); 1950–1997 English PDFs have broken legacy OCR (`Kleventh Series`). Vision extraction is required across the board.
