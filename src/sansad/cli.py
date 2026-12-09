"""Single clean CLI entrypoint for Sansad archival digitization."""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from sansad.ember import EmberClient
from sansad.pipeline import run_streaming_pipeline, upload_output_to_hf
from sansad.portals import PRIORITY_ELIBRARY_COLLECTIONS, iter_elibrary_collection, iter_rajya_sabha_debates
from sansad.store import ManifestStore, render_progress_markdown

load_dotenv()
app = typer.Typer(help="Sansad archival digitization CLI (Meta Muse Ember 1.1).")
console = Console()

DATA_DIR = Path("data")
DEFAULT_DB = DATA_DIR / "manifest.db"


@app.command()
def models() -> None:
    """List models available on your Meta Model API key."""
    with EmberClient() as client:
        for m in client.list_models():
            console.print(f"- {m}")


@app.command()
def catalog_rs(
    start_session: int = 1,
    end_session: int = 270,
    versions: str = "Floor,English",
    db: Path = DEFAULT_DB,
) -> None:
    """Index Rajya Sabha debates into the local SQLite manifest (metadata only, zero PDFs downloaded)."""
    store = ManifestStore(db)
    wanted = tuple(v.strip() for v in versions.split(",") if v.strip())
    count = 0
    try:
        for rec in iter_rajya_sabha_debates(start_session, end_session, versions=wanted):
            store.upsert_document(rec)
            count += 1
    finally:
        store.close()
    console.print(f"[green]Cataloged {count} Rajya Sabha debate records into {db}.[/green]")


@app.command()
def catalog_elib(
    collection: str = typer.Argument(..., help=f"One of: {', '.join(PRIORITY_ELIBRARY_COLLECTIONS)}"),
    max_items: int = 100,
    db: Path = DEFAULT_DB,
) -> None:
    """Index an elibrary.sansad.in collection into the local SQLite manifest."""
    if collection not in PRIORITY_ELIBRARY_COLLECTIONS:
        raise typer.BadParameter(f"Unknown collection. Choose from: {', '.join(PRIORITY_ELIBRARY_COLLECTIONS)}")
    store = ManifestStore(db)
    count = 0
    try:
        for rec in iter_elibrary_collection(PRIORITY_ELIBRARY_COLLECTIONS[collection], collection, max_items=max_items):
            store.upsert_document(rec)
            count += 1
    finally:
        store.close()
    console.print(f"[green]Cataloged {count} items from {collection} into {db}.[/green]")


@app.command()
def extract_sample(
    pdf_path: Path,
    start_page: int = 1,
    end_page: int = 1,
    mode: str = typer.Option("image", help="'image' (PNG via /chat/completions) or 'pdf' (native via /responses)"),
    effort: str = typer.Option("minimal", help="Reasoning effort: minimal | low | medium | high"),
    dpi: int = 180,
    out: Path | None = None,
) -> None:
    """Transcribe selected pages of a local PDF using Muse Ember 1.1."""
    with EmberClient() as client:
        if mode == "pdf":
            res = client.extract_pdf_native(pdf_path, start_page=start_page, end_page=end_page, reasoning_effort=effort)
        else:
            res = client.extract_pdf_pages_as_images(
                pdf_path, start_page=start_page, end_page=end_page, dpi=dpi, reasoning_effort=effort
            )
    console.print(
        f"[cyan]model={res.model} mode={mode} effort={res.reasoning_effort} "
        f"latency={res.latency_s:.2f}s in_tok={res.input_tokens} out_tok={res.output_tokens} "
        f"reason_tok={res.reasoning_tokens}[/cyan]"
    )
    if res.rate_limit_headers:
        console.print(f"[dim]rate-limit headers: {res.rate_limit_headers}[/dim]")
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(res.text, encoding="utf-8")
        console.print(f"[green]Saved transcription to {out}[/green]")
    else:
        console.print(res.text[:2500])


@app.command()
def status(db: Path = DEFAULT_DB) -> None:
    """Show catalog and extraction counts from the SQLite manifest."""
    store = ManifestStore(db)
    try:
        rows = store.summary()
    finally:
        store.close()
    table = Table(title="Sansad Manifest Status")
    table.add_column("Collection")
    table.add_column("Status")
    table.add_column("Count", justify="right")
    for col, st, cnt in rows:
        table.add_row(col, st, str(cnt))
    console.print(table)


@app.command()
def run(
    collection: str | None = typer.Option(None, help="Filter to one collection name from `sansad status`."),
    limit: int = typer.Option(100, help="Maximum documents to process in this run."),
    doc_workers: int = typer.Option(4, help="Concurrent PDF download/extraction workers."),
    concurrency: int = typer.Option(22, help="Global max concurrent Muse Ember chunk requests."),
    max_rpm: float = typer.Option(135.0, help="Smooth RPM cap (stay safely below 150 RPM team limit)."),
    pages_per_chunk: int = typer.Option(5, help="Pages per Ember API call."),
    dpi: int = typer.Option(150, help="JPEG render DPI for PDF pages."),
    effort: str = typer.Option("minimal", help="Reasoning effort: minimal | low | medium."),
    min_free_gb: float = typer.Option(10.0, help="Abort if free disk space drops below this GB threshold."),
    hf_repo: str | None = typer.Option(None, help="Hugging Face dataset repo ID (e.g. bebhuvan/sansad-debates)."),
    upload_every: int = typer.Option(50, help="Batch-upload to Hugging Face every N extracted documents."),
    prune_after_upload: bool = typer.Option(True, help="Delete local extracted JSON files after verified HF upload."),
    db: Path = DEFAULT_DB,
) -> None:
    """Run the high-throughput, storage-safe multi-document streaming extraction pool."""
    stats = asyncio.run(
        run_streaming_pipeline(
            db_path=db,
            collection=collection,
            limit=limit,
            doc_workers=doc_workers,
            concurrency=concurrency,
            max_rpm=max_rpm,
            pages_per_chunk=pages_per_chunk,
            dpi=dpi,
            effort=effort,
            min_free_gb=min_free_gb,
            hf_repo=hf_repo,
            upload_every=upload_every,
            prune_after_upload=prune_after_upload,
        )
    )
    console.print(f"[green]Run complete:[/green] {stats}")


@app.command()
def upload(
    hf_repo: str = typer.Argument(..., help="Hugging Face dataset repo ID (e.g. username/sansad-debates)."),
    prune: bool = typer.Option(False, help="Delete local JSON outputs after verified upload."),
    db: Path = DEFAULT_DB,
) -> None:
    """Batch-upload all extracted local JSON outputs in data/output/ to Hugging Face Datasets."""
    store = ManifestStore(db)
    try:
        url = upload_output_to_hf(
            output_dir=db.parent / "output",
            repo_id=hf_repo,
            prune_after_upload=prune,
            store=store,
        )
    finally:
        store.close()
    console.print(f"[green]Uploaded to Hugging Face:[/green] {url}")


@app.command()
def progress(
    push_hf: str | None = typer.Option(None, help="Also upload PROGRESS.md to this Hugging Face dataset repo."),
    out: Path = DATA_DIR / "PROGRESS.md",
    db: Path = DEFAULT_DB,
) -> None:
    """Generate a clean human-readable PROGRESS.md and optionally push it to Hugging Face for remote tracking."""
    import os
    from huggingface_hub import HfApi

    md = render_progress_markdown(db)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    console.print(md)
    if push_hf:
        token = os.environ.get("HF_TOKEN", "")
        if not token:
            raise typer.BadParameter("HF_TOKEN is not set in .env.")
        commit = HfApi(token=token).upload_file(
            path_or_fileobj=str(out),
            path_in_repo="PROGRESS.md",
            repo_id=push_hf,
            repo_type="dataset",
            commit_message="Update PROGRESS.md",
        )
        console.print(f"[green]Published live progress to HF:[/green] {commit.commit_url}")


@app.command()
def watch(
    interval: int = typer.Option(60, help="Refresh local PROGRESS.md every N seconds."),
    push_hf: str | None = typer.Option(None, help="Optionally push PROGRESS.md to HF dataset repo."),
    push_hf_every: int = typer.Option(15, help="Push to HF every N local refreshes (e.g. 15 => every 15 min)."),
    out: Path = DATA_DIR / "PROGRESS.md",
    db: Path = DEFAULT_DB,
) -> None:
    """Continuously refresh local data/PROGRESS.md (and periodically sync it to Hugging Face)."""
    import os
    import time
    from huggingface_hub import HfApi

    tick = 0
    while True:
        try:
            md = render_progress_markdown(db)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(md, encoding="utf-8")
            tick += 1
            if push_hf and (tick == 1 or tick % max(push_hf_every, 1) == 0):
                token = os.environ.get("HF_TOKEN", "")
                if token:
                    HfApi(token=token).upload_file(
                        path_or_fileobj=str(out),
                        path_in_repo="PROGRESS.md",
                        repo_id=push_hf,
                        repo_type="dataset",
                        commit_message="Update PROGRESS.md",
                    )
        except Exception as exc:
            console.print(f"[yellow]watch tick error:[/yellow] {exc}")
        time.sleep(interval)
