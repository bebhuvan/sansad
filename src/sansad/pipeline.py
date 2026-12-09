"""High-throughput, storage-safe multi-document streaming pipeline & batched HF uploader."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from huggingface_hub import HfApi
from pypdf import PdfReader
from rich.console import Console

from sansad.ember import DEFAULT_BASE_URL, DEFAULT_MODEL, TRANSCRIPTION_PROMPT
from sansad.store import ManifestStore, ensure_free_space_gb, render_progress_markdown

console = Console()


def _safe_slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_")


def _extract_year(date_str: str | None) -> str:
    if not date_str:
        return "unknown"
    m = re.search(r"(18|19|20)\d{2}", date_str)
    return m.group(0) if m else "unknown"


class AsyncRateLimiter:
    """Smooth async RPM pacer to stay just under Meta's 150 RPM ceiling without 429 thrashing."""

    def __init__(self, max_rpm: float = 135.0) -> None:
        self.min_interval = 60.0 / max(max_rpm, 1.0)
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                await asyncio.sleep(self._next_allowed - now)
                now = time.monotonic()
            self._next_allowed = now + self.min_interval


def _render_chunk_jpegs(pdf_path: Path, start_page: int, end_page: int, dpi: int) -> list[str]:
    """Render 1-indexed [start_page, end_page] to compact base64 JPEGs (3-5x smaller wire payload than PNG)."""
    with tempfile.TemporaryDirectory(prefix="sansad_chunk_") as tmpdir:
        prefix = str(Path(tmpdir) / "p")
        subprocess.run(
            [
                "pdftoppm",
                "-jpeg",
                "-jpegopt",
                "quality=85",
                "-r",
                str(dpi),
                "-f",
                str(start_page),
                "-l",
                str(end_page),
                str(pdf_path),
                prefix,
            ],
            check=True,
            capture_output=True,
        )
        return [
            base64.b64encode(p.read_bytes()).decode("ascii")
            for p in sorted(Path(tmpdir).glob("p-*.jpg"))
        ]


async def _call_ember_chunk(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    limiter: AsyncRateLimiter,
    model: str,
    effort: str,
    b64_images: list[str],
    start_page: int,
    end_page: int,
    max_retries: int = 6,
) -> dict[str, Any]:
    page_hint = (
        f"Page {start_page}."
        if start_page == end_page
        else f"Pages {start_page} to {end_page} (separate each page with `---\\n<!-- page: N -->`)."
    )
    content: list[dict[str, Any]] = [
        {"type": "text", "text": f"{TRANSCRIPTION_PROMPT}\n\nCurrent batch: {page_hint}"}
    ]
    for b64 in b64_images:
        content.append(
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}}
        )

    payload = {
        "model": model,
        "reasoning_effort": effort,
        "messages": [{"role": "user", "content": content}],
    }

    last_err = "unknown error"
    for attempt in range(max_retries):
        async with sem:
            await limiter.acquire()
            t0 = time.perf_counter()
            try:
                r = await client.post("/chat/completions", json=payload)
                dt = time.perf_counter() - t0
                if r.status_code == 429 or r.status_code >= 500:
                    retry_after = float(r.headers.get("retry-after", 0) or 0)
                    wait = max(retry_after, min(2**attempt * 2.0, 45.0))
                    last_err = f"HTTP {r.status_code}: {r.text[:250]}"
                elif r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
                else:
                    data = r.json()
                    usage = data.get("usage", {})
                    return {
                        "start_page": start_page,
                        "end_page": end_page,
                        "markdown": (data["choices"][0]["message"]["content"] or "").strip(),
                        "input_tokens": usage.get("prompt_tokens"),
                        "output_tokens": usage.get("completion_tokens"),
                        "latency_s": round(dt, 2),
                    }
            except httpx.HTTPError as exc:
                last_err = str(exc)
                wait = min(2**attempt * 2.0, 30.0)
        await asyncio.sleep(wait)
    raise RuntimeError(f"Chunk {start_page}-{end_page} failed after {max_retries} attempts: {last_err}")


def _download_pdf(url: str, dest: Path, timeout: float = 120.0) -> int:
    """Stream-download a PDF with redirect-loop protection and PDF header verification."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        max_redirects=5,
        headers={"User-Agent": "SansadArchiver/0.1"},
    ) as client:
        with client.stream("GET", url) as r:
            r.raise_for_status()
            ctype = (r.headers.get("content-type") or "").lower()
            total = 0
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(chunk_size=65536):
                    f.write(chunk)
                    total += len(chunk)
    with dest.open("rb") as f:
        head = f.read(5)
    if head != b"%PDF-":
        dest.unlink(missing_ok=True)
        raise ValueError(f"Non-PDF response (content-type={ctype}, header={head!r})")
    return total


def upload_output_to_hf(
    output_dir: Path,
    repo_id: str,
    token: str | None = None,
    commit_message: str = "Upload extracted Sansad debates batch",
    prune_after_upload: bool = False,
    store: ManifestStore | None = None,
    doc_ids: list[str] | None = None,
) -> str:
    """Batch-upload extracted JSON outputs to a public Hugging Face dataset repository."""
    hf_token = token or os.environ.get("HF_TOKEN", "")
    if not hf_token:
        raise ValueError("HF_TOKEN is not set. Add it to .env or pass --hf-token.")

    files_to_prune = list(output_dir.rglob("*.json"))
    if not files_to_prune:
        return "nothing-to-upload"

    api = HfApi(token=hf_token)
    api.create_repo(repo_id=repo_id, repo_type="dataset", private=False, exist_ok=True)
    commit_info = api.upload_folder(
        repo_id=repo_id,
        repo_type="dataset",
        folder_path=str(output_dir),
        path_in_repo="data",
        commit_message=commit_message,
    )
    if store is not None:
        if doc_ids:
            store.conn.executemany(
                "UPDATE documents SET status='uploaded', updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                [(d,) for d in doc_ids],
            )
        else:
            store.conn.execute(
                "UPDATE documents SET status='uploaded', updated_at=CURRENT_TIMESTAMP WHERE status='extracted'"
            )
        store.conn.commit()
    if prune_after_upload:
        for p in files_to_prune:
            p.unlink(missing_ok=True)
    return str(commit_info.commit_url)


async def run_streaming_pipeline(
    db_path: Path,
    collection: str | None = None,
    limit: int = 100,
    doc_workers: int = 4,
    concurrency: int = 22,
    max_rpm: float = 135.0,
    pages_per_chunk: int = 5,
    dpi: int = 150,
    effort: str = "minimal",
    min_free_gb: float = 10.0,
    hf_repo: str | None = None,
    upload_every: int = 50,
    prune_after_upload: bool = True,
) -> dict[str, Any]:
    """Multi-document producer-consumer pool saturating Ember RPM/TPM with zero local PDF accumulation."""
    api_key = os.environ.get("META_API_KEY", "")
    if not api_key:
        raise ValueError("META_API_KEY is not set.")
    base_url = os.environ.get("META_API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("META_MODEL", DEFAULT_MODEL)

    scratch_dir = db_path.parent / "scratch"
    output_dir = db_path.parent / "output"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    store = ManifestStore(db_path)
    store.conn.row_factory = lambda cursor, row: {col[0]: row[i] for i, col in enumerate(cursor.description)}
    db_lock = asyncio.Lock()
    upload_lock = asyncio.Lock()

    query = "SELECT * FROM documents WHERE status IN ('discovered', 'failed')"
    params: list[Any] = []
    if collection:
        query += " AND collection = ?"
        params.append(collection)
    query += " ORDER BY date ASC, doc_id ASC LIMIT ?"
    params.append(limit)
    rows = store.conn.execute(query, params).fetchall()

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    for r in rows:
        queue.put_nowait(r)

    stats: dict[str, Any] = {
        "processed": 0,
        "extracted": 0,
        "broken_url": 0,
        "failed": 0,
        "pages": 0,
        "uploads": 0,
    }
    pending_upload_ids: list[str] = []
    t_start = time.perf_counter()

    sem = asyncio.Semaphore(concurrency)
    limiter = AsyncRateLimiter(max_rpm=max_rpm)

    upload_tasks: list[asyncio.Task[Any]] = []

    async def maybe_flush_hf(force: bool = False) -> None:
        if not hf_repo:
            return
        async with upload_lock:
            if not pending_upload_ids:
                return
            if not force and len(pending_upload_ids) < upload_every:
                return
            batch_ids = list(pending_upload_ids)
            pending_upload_ids.clear()
            stage_dir = db_path.parent / f"stage_{int(time.time() * 1000)}"
            stage_dir.mkdir(parents=True, exist_ok=True)
            moved = 0
            for p in list(output_dir.rglob("*.json")):
                rel = p.relative_to(output_dir)
                dest = stage_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                p.rename(dest)
                moved += 1
            if moved == 0:
                stage_dir.rmdir()
                return

            uploaded_ok = False
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    url = await asyncio.to_thread(
                        upload_output_to_hf,
                        stage_dir,
                        hf_repo,
                        None,
                        f"Upload batch ({moved} docs)",
                        prune_after_upload,
                        None,
                        None,
                    )
                    uploaded_ok = True
                    break
                except Exception as exc:
                    last_err = exc
                    console.print(f"[yellow]HF upload retry {attempt + 1}/3 failed:[/yellow] {str(exc)[:180]}")
                    await asyncio.sleep(5 * (attempt + 1))

            if uploaded_ok:
                async with db_lock:
                    store.conn.executemany(
                        "UPDATE documents SET status='uploaded', updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                        [(d,) for d in batch_ids],
                    )
                    store.conn.commit()
                stats["uploads"] += 1
                console.print(f"[green]HF batch uploaded ({moved} docs):[/green] {url}")
                try:
                    md = render_progress_markdown(db_path)
                    prog_path = db_path.parent / "PROGRESS.md"
                    prog_path.write_text(md, encoding="utf-8")
                    await asyncio.to_thread(
                        HfApi(token=os.environ.get("HF_TOKEN", "")).upload_file,
                        path_or_fileobj=str(prog_path),
                        path_in_repo="PROGRESS.md",
                        repo_id=hf_repo,
                        repo_type="dataset",
                        commit_message=f"Update PROGRESS.md ({stats['extracted']} extracted)",
                    )
                except Exception:
                    pass
                if prune_after_upload:
                    import shutil
                    shutil.rmtree(stage_dir, ignore_errors=True)
            else:
                # Preserve staged files safely back into output_dir for next flush
                for p in list(stage_dir.rglob("*.json")):
                    rel = p.relative_to(stage_dir)
                    dest = output_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    p.rename(dest)
                pending_upload_ids.extend(batch_ids)
                console.print(f"[red]HF batch upload deferred after 3 attempts:[/red] {last_err}")

    async def worker(worker_id: int, api_client: httpx.AsyncClient) -> None:
        while True:
            try:
                row = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            doc_id = row["doc_id"]
            slug = _safe_slug(doc_id)
            pdf_path = scratch_dir / f"{slug}.pdf"
            year = _extract_year(row.get("date"))
            doc_out_dir = output_dir / row["collection"] / year
            doc_out_dir.mkdir(parents=True, exist_ok=True)
            out_path = doc_out_dir / f"{slug}.json"

            try:
                ensure_free_space_gb(scratch_dir, min_free_gb=min_free_gb)
                async with db_lock:
                    store.conn.execute(
                        "UPDATE documents SET status='extracting', error=NULL, updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                        (doc_id,),
                    )
                    store.conn.commit()

                try:
                    size_bytes = await asyncio.to_thread(_download_pdf, row["pdf_url"], pdf_path)
                except (httpx.TooManyRedirects, httpx.HTTPStatusError, ValueError) as exc:
                    async with db_lock:
                        store.conn.execute(
                            "UPDATE documents SET status='broken_url', error=?, updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                            (str(exc)[:400], doc_id),
                        )
                        store.conn.commit()
                    stats["processed"] += 1
                    stats["broken_url"] += 1
                    continue

                page_count = await asyncio.to_thread(lambda: len(PdfReader(str(pdf_path)).pages))
                async with db_lock:
                    store.conn.execute(
                        "UPDATE documents SET size_bytes=?, page_count=? WHERE doc_id=?",
                        (size_bytes, page_count, doc_id),
                    )
                    store.conn.commit()

                ranges = [
                    (s, min(s + pages_per_chunk - 1, page_count))
                    for s in range(1, page_count + 1, pages_per_chunk)
                ]

                async def _run_chunk(s: int, e: int) -> dict[str, Any]:
                    imgs = await asyncio.to_thread(_render_chunk_jpegs, pdf_path, s, e, dpi)
                    res = await _call_ember_chunk(api_client, sem, limiter, model, effort, imgs, s, e)
                    async with db_lock:
                        store.conn.execute(
                            """
                            INSERT INTO chunks (doc_id, start_page, end_page, status, input_tokens, output_tokens, latency_s)
                            VALUES (?, ?, ?, 'done', ?, ?, ?)
                            ON CONFLICT(doc_id, start_page, end_page) DO UPDATE SET
                                status='done', input_tokens=excluded.input_tokens,
                                output_tokens=excluded.output_tokens, latency_s=excluded.latency_s,
                                error=NULL, updated_at=CURRENT_TIMESTAMP
                            """,
                            (doc_id, s, e, res["input_tokens"], res["output_tokens"], res["latency_s"]),
                        )
                        store.conn.commit()
                    return res

                chunk_results = await asyncio.gather(*[_run_chunk(s, e) for s, e in ranges])
                chunk_results.sort(key=lambda c: c["start_page"])

                full_markdown = "\n\n---\n\n".join(c["markdown"] for c in chunk_results)
                record = {
                    "doc_id": doc_id,
                    "source": row["source"],
                    "collection": row["collection"],
                    "title": row["title"],
                    "date": row["date"],
                    "year": year,
                    "language": row["language"],
                    "source_url": row["pdf_url"],
                    "filename": row["filename"],
                    "size_bytes": size_bytes,
                    "page_count": page_count,
                    "model": model,
                    "reasoning_effort": effort,
                    "extracted_at": datetime.now(timezone.utc).isoformat(),
                    "metadata": json.loads(row["metadata_json"] or "{}"),
                    "chunks": chunk_results,
                    "full_markdown": full_markdown,
                }
                await asyncio.to_thread(out_path.write_text, json.dumps(record, ensure_ascii=False, indent=2), "utf-8")

                async with db_lock:
                    store.conn.execute(
                        "UPDATE documents SET status='extracted', error=NULL, updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                        (doc_id,),
                    )
                    store.conn.commit()

                stats["processed"] += 1
                stats["extracted"] += 1
                stats["pages"] += page_count
                pending_upload_ids.append(doc_id)

                elapsed_min = max((time.perf_counter() - t_start) / 60.0, 1e-6)
                ppm = stats["pages"] / elapsed_min
                console.print(
                    f"[cyan][w{worker_id}] {doc_id}[/cyan] | {page_count}p | "
                    f"total={stats['extracted']}/{len(rows)} docs, {stats['pages']}p ({ppm:.0f} pages/min)"
                )

                if hf_repo and len(pending_upload_ids) >= upload_every:
                    upload_tasks.append(asyncio.create_task(maybe_flush_hf(force=False)))

            except Exception as exc:
                async with db_lock:
                    store.conn.execute(
                        "UPDATE documents SET status='failed', error=?, updated_at=CURRENT_TIMESTAMP WHERE doc_id=?",
                        (str(exc)[:400], doc_id),
                    )
                    store.conn.commit()
                stats["processed"] += 1
                stats["failed"] += 1
                console.print(f"[red][w{worker_id}] FAILED {doc_id}:[/red] {str(exc)[:180]}")
            finally:
                pdf_path.unlink(missing_ok=True)
                queue.task_done()

    try:
        limits = httpx.Limits(max_connections=concurrency + 10, max_keepalive_connections=concurrency + 5)
        async with httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=180.0,
            limits=limits,
        ) as api_client:
            workers = [asyncio.create_task(worker(i + 1, api_client)) for i in range(max(1, doc_workers))]
            await asyncio.gather(*workers)
            if upload_tasks:
                await asyncio.gather(*upload_tasks, return_exceptions=True)
            await maybe_flush_hf(force=True)
    finally:
        store.close()

    elapsed_s = time.perf_counter() - t_start
    stats["elapsed_s"] = round(elapsed_s, 1)
    stats["pages_per_min"] = round(stats["pages"] / max(elapsed_s / 60.0, 1e-6), 1)
    return stats
