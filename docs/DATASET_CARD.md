---
license: cc-by-4.0
language:
- en
- hi
tags:
- indian-parliament
- sansad
- lok-sabha
- rajya-sabha
- parliamentary-debates
- parliamentary-proceedings
- historical-archive
- political-history
- india
pretty_name: Indian Parliament (Sansad) Proceedings & Debates Archive
---

# Indian Parliament (Sansad) Proceedings & Debates Archive

An open, machine-readable archival digitization of official Indian Parliament proceedings — covering **Rajya Sabha** (1952–2026), **Lok Sabha**, **Constituent Assembly** (1946–1950), **Provisional Parliament** (1950–1952), and pre-independence legislative councils (1854–1947), including floor debates, oral/written Question Hour proceedings, and major parliamentary speeches.

- **Live Digitization Progress:** See [`PROGRESS.md`](./PROGRESS.md)
- **Open-Source Extraction Pipeline:** https://github.com/bebhuvan/sansad

## Motivation

Official Indian parliamentary proceedings span more than a century of political, constitutional, and social history, but remain locked in multi-hundred-page scanned PDFs — many with broken legacy OCR layers or corrupted legacy Devanagari font mappings. This archive makes the corpus cleanly searchable, verifiable, and accessible for historians, journalists, activists, and scholars.

## Structure

Each document is stored under `data/<collection>/<year>/<doc_id>.json` with:
- **Document-level metadata:** `doc_id`, `source`, `collection`, `title`, `date`, `year`, `language`, `source_url`, `page_count`, `size_bytes`
- **Page-chunked transcriptions (`chunks`):** `{start_page, end_page, markdown, input_tokens, output_tokens, latency_s}`
- **Full text (`full_markdown`):** Complete sitting-day Markdown preserving speaker turns, headings, column numbers, `<!-- page: N -->` anchors, tables, footnotes, and original English/Devanagari wording.

*(Sharded Parquet tables and a lightweight `catalog.parquet` index will be published alongside the canonical JSONs upon completion of the extraction pass.)*

## Digitization Pipeline

- **Official Sources:** Public APIs of `elibrary.sansad.in` (DSpace 7) and `sansad.in` / `cms.rajyasabha.nic.in`.
- **Extraction:** Multimodal vision transcription via Meta **Muse Ember 1.1** (`muse-ember-1.1`) on 150 DPI page renders (`reasoning_effort="minimal"`), preserving both English and Unicode Devanagari cleanly.
- **Provenance:** Every record links directly back to its official source PDF URL (`source_url`) for citation and verification.
