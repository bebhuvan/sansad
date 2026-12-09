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
- historical-archive
- political-history
- india
pretty_name: Indian Parliament (Sansad) Debates Archive
---

# Indian Parliament (Sansad) Debates Archive

An open, machine-readable archival digitization of official Indian Parliament (**Lok Sabha**, **Rajya Sabha**, **Constituent Assembly**, **Provisional Parliament**, and pre-independence legislative councils) debates.

## Motivation

Official Indian parliamentary proceedings span more than a century of political, constitutional, and social history, but remain locked in multi-hundred-page scanned PDFs—many with broken legacy OCR layers or corrupted legacy Devanagari font mappings. This dataset makes the corpus cleanly searchable and accessible for historians, journalists, activists, and scholars.

## Structure

Each document is stored under `data/<collection>/<year>/<doc_id>.json` with:
- Document-level metadata (`doc_id`, `source`, `collection`, `title`, `date`, `year`, `language`, `source_url`, `page_count`, `size_bytes`)
- Page-chunked transcriptions (`chunks`: list of `{start_page, end_page, markdown, input_tokens, output_tokens, latency_s}`)
- Full concatenated Markdown (`full_markdown`) preserving speaker turns, headings, tables, footnotes, and original English/Devanagari wording.

## Digitization Pipeline

- **Sources:** Official public APIs of `elibrary.sansad.in` (DSpace 7) and `sansad.in` / `cms.rajyasabha.nic.in`.
- **Extraction:** Multimodal vision transcription via Meta **Muse Ember 1.1** (`muse-ember-1.1`) on 170–180 DPI page renders (`reasoning_effort="minimal"`), preserving both English and Devanagari Unicode cleanly.
- **Provenance:** Every record links back to its original official source PDF URL for citation and verification.
