"""SQLite manifest and storage-safe scratch budget manager."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sansad.portals import DocumentRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    collection TEXT NOT NULL,
    title TEXT,
    date TEXT,
    language TEXT,
    pdf_url TEXT NOT NULL,
    filename TEXT,
    size_bytes INTEGER,
    page_count INTEGER,
    status TEXT NOT NULL DEFAULT 'discovered', -- discovered | extracting | extracted | uploaded | broken_url | failed
    error TEXT,
    metadata_json TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chunks (
    doc_id TEXT NOT NULL,
    start_page INTEGER NOT NULL,
    end_page INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | done | failed
    output_path TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    latency_s REAL,
    error TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (doc_id, start_page, end_page),
    FOREIGN KEY (doc_id) REFERENCES documents(doc_id)
);
"""


class ManifestStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def upsert_document(self, rec: DocumentRecord) -> None:
        self.conn.execute(
            """
            INSERT INTO documents (doc_id, source, collection, title, date, language, pdf_url, filename, size_bytes, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_id) DO NOTHING
            """,
            (
                rec.doc_id,
                rec.source,
                rec.collection,
                rec.title,
                rec.date,
                rec.language,
                rec.pdf_url,
                rec.filename,
                rec.size_bytes,
                json.dumps(rec.metadata_json, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def summary(self) -> list[tuple[str, str, int]]:
        cur = self.conn.execute(
            "SELECT collection, status, COUNT(*) FROM documents GROUP BY collection, status ORDER BY collection, status"
        )
        return cur.fetchall()


def ensure_free_space_gb(path: str | Path, min_free_gb: float = 10.0) -> float:
    """Guardrail: verify disk has at least `min_free_gb` free before downloading a new PDF."""
    usage = shutil.disk_usage(path)
    free_gb = usage.free / (1024**3)
    if free_gb < min_free_gb:
        raise RuntimeError(
            f"Disk safety guardrail triggered: only {free_gb:.2f} GB free at {path} (minimum required: {min_free_gb:.1f} GB)."
        )
    return free_gb


def render_progress_markdown(db_path: str | Path) -> str:
    """Generate a clean human-readable PROGRESS.md report from manifest.db (safe read-only WAL query)."""
    db = Path(db_path)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10.0)
    try:
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(ist).strftime("%Y-%m-%d %H:%M IST")
        free_gb = shutil.disk_usage(db.parent).free / (1024**3)

        totals = conn.execute(
            """
            SELECT status, COUNT(*), COALESCE(SUM(page_count), 0)
            FROM documents
            GROUP BY status
            """
        ).fetchall()
        status_map = {st: (cnt, pages) for st, cnt, pages in totals}

        uploaded_docs, uploaded_pages = status_map.get("uploaded", (0, 0))
        extracted_docs, extracted_pages = status_map.get("extracted", (0, 0))
        done_docs = uploaded_docs + extracted_docs
        done_pages = uploaded_pages + extracted_pages
        total_docs = sum(cnt for cnt, _ in status_map.values())
        pct = (done_docs / total_docs * 100.0) if total_docs else 0.0

        # Per-collection breakdown
        col_rows = conn.execute(
            """
            SELECT
                collection,
                COUNT(*) AS total,
                SUM(CASE WHEN status IN ('uploaded', 'extracted') THEN 1 ELSE 0 END) AS done,
                SUM(CASE WHEN status = 'uploaded' THEN 1 ELSE 0 END) AS uploaded,
                SUM(CASE WHEN status = 'broken_url' THEN 1 ELSE 0 END) AS broken,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                COALESCE(SUM(CASE WHEN status IN ('uploaded', 'extracted') THEN page_count ELSE 0 END), 0) AS pages
            FROM documents
            GROUP BY collection
            ORDER BY collection
            """
        ).fetchall()

        # Recent throughput (last 10 minutes of chunks)
        recent_perf = conn.execute(
            """
            SELECT
                COUNT(*),
                COALESCE(SUM(end_page - start_page + 1), 0),
                COALESCE(SUM(input_tokens), 0),
                COALESCE(SUM(output_tokens), 0)
            FROM chunks
            WHERE status = 'done' AND updated_at >= datetime('now', '-10 minutes')
            """
        ).fetchone()
        all_tokens = conn.execute(
            "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0) FROM chunks WHERE status='done'"
        ).fetchone()

        # Recent 15 completed docs
        recent = conn.execute(
            """
            SELECT updated_at, doc_id, date, page_count, status
            FROM documents
            WHERE status IN ('uploaded', 'extracted')
            ORDER BY updated_at DESC
            LIMIT 15
            """
        ).fetchall()

        # Recent 10 errors (if any)
        errors = conn.execute(
            """
            SELECT updated_at, doc_id, status, error
            FROM documents
            WHERE status IN ('failed', 'broken_url')
            ORDER BY updated_at DESC
            LIMIT 10
            """
        ).fetchall()
    finally:
        conn.close()

    recent_chunks, recent_pages, _, _ = recent_perf
    total_in_tok, total_out_tok = all_tokens
    ppm = recent_pages / 10.0 if recent_pages else 0.0
    pph = ppm * 60.0

    # Rough ETA for remaining discovered docs based on average pages/doc so far
    avg_pages = (done_pages / done_docs) if done_docs else 80.0
    rem_docs = status_map.get("discovered", (0, 0))[0]
    eta_str = f"~{(rem_docs * avg_pages) / pph:.1f} hrs (all cataloged)" if pph > 1 else "calculating..."

    lines = [
        "# Sansad Archival Digitization — Live Progress",
        "",
        f"- **Last Updated:** {now_ist}",
        f"- **Completed Documents:** **{done_docs:,} / {total_docs:,}** ({pct:.2f}%) — `{uploaded_docs:,}` uploaded to HF, `{extracted_docs:,}` staged locally",
        f"- **Total Pages Digitized:** **{done_pages:,}** (avg {avg_pages:.1f} pages/doc)",
        f"- **Rolling Speed (last 10 min):** **{ppm:.0f} pages/min** (~{pph:,.0f} pages/hr) · **Est. Remaining:** {eta_str}",
        f"- **Tokens Processed:** {total_in_tok/1e6:.2f}M input / {total_out_tok/1e6:.2f}M output",
        f"- **Local Free Disk Space:** **{free_gb:.1f} GB**",
        "",
        "## Collection Breakdown",
        "",
        "| Collection | Done / Total | Uploaded | Pages | Broken URL | Failed |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for col, tot, done, upl, brk, fld, pgs in col_rows:
        lines.append(f"| `{col}` | {done:,} / {tot:,} | {upl:,} | {pgs:,} | {brk:,} | {fld:,} |")

    lines += [
        "",
        "## Latest Completed Documents",
        "",
        "| Updated (UTC) | Document ID | Sitting Date | Pages | Status |",
        "|---|---|---|---:|---|",
    ]
    for ts, did, dt, pgs, st in recent:
        lines.append(f"| {ts} | `{did}` | {dt or '-'} | {pgs or 0} | {st} |")

    if errors:
        lines += [
            "",
            "## Recent Errors / Broken Source URLs",
            "",
            "| Updated (UTC) | Document ID | Status | Error |",
            "|---|---|---|---|",
        ]
        for ts, did, st, err in errors:
            clean_err = (err or "").replace("\n", " ").replace("|", "/")[:120]
            lines.append(f"| {ts} | `{did}` | {st} | {clean_err} |")

    return "\n".join(lines) + "\n"

