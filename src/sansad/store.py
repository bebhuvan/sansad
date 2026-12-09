"""SQLite manifest and storage-safe scratch budget manager."""

from __future__ import annotations

import json
import shutil
import sqlite3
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
