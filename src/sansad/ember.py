"""Meta Model API (Muse Ember 1.1) multimodal extraction client."""

from __future__ import annotations

import base64
import io
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pypdf import PdfReader, PdfWriter

DEFAULT_BASE_URL = "https://api.meta.ai/v1"
DEFAULT_MODEL = "muse-ember-1.1"

TRANSCRIPTION_PROMPT = """You are an expert archival transcriber digitizing official Indian Parliament (Sansad) debates.
Transcribe the provided page(s) faithfully and completely into clean Markdown.

Rules:
- Preserve exact wording, spelling, speaker names, dates, column numbers, question numbers, and citations as printed.
- Do NOT summarize, paraphrase, omit, or silently "modernize" historical text.
- Preserve two-column reading order cleanly (left column top-to-bottom, then right column top-to-bottom).
- Format speaker turns clearly (e.g., **Mr. Speaker:** or **Shri Jawaharlal Nehru:**).
- Preserve tables as clean, valid GitHub-Flavored Markdown tables (always include a `| --- |` header separator). For tables with multi-level or spanned headers, ALWAYS flatten them into separate proper columns (e.g., `| State | Metric (Period 1) | Metric (Period 2) |`) — NEVER merge multiple columns into one cell with `\|`. Preserve footnotes at the bottom of the page.
- Do NOT pad lines with repeated spaces for visual alignment (e.g., in tables of contents, use a clean Markdown list or table).
- For Hindi / Devanagari text, output clean, properly encoded Unicode Devanagari (fixing any visual scan noise, never transliterating to Latin).
- If a word is genuinely illegible in the scan, mark it `[illegible]`.
- Output ONLY the transcribed Markdown, with no preamble or commentary.
"""


@dataclass
class ExtractionResult:
    text: str
    model: str
    reasoning_effort: str
    latency_s: float
    input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    rate_limit_headers: dict[str, str]
    raw_usage: dict[str, Any]


class EmberClient:
    """Thin, retry-capable client for Meta's Muse Ember multimodal API."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 180.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("META_API_KEY", "")
        if not self.api_key:
            raise ValueError("META_API_KEY is not set.")
        self.base_url = (base_url or os.environ.get("META_API_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.model = model or os.environ.get("META_MODEL", DEFAULT_MODEL)
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EmberClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def list_models(self) -> list[str]:
        r = self._client.get("/models")
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    def extract_pdf_pages_as_images(
        self,
        pdf_path: str | Path,
        start_page: int = 1,
        end_page: int = 1,
        dpi: int = 180,
        reasoning_effort: str = "minimal",
        prompt: str = TRANSCRIPTION_PROMPT,
        detail: str = "high",
    ) -> ExtractionResult:
        """Render selected 1-indexed PDF pages to PNG via pdftoppm and transcribe via /chat/completions."""
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        with tempfile.TemporaryDirectory(prefix="sansad_pages_") as tmpdir:
            prefix = str(Path(tmpdir) / "page")
            subprocess.run(
                [
                    "pdftoppm",
                    "-png",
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
            for img_path in sorted(Path(tmpdir).glob("page-*.png")):
                b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}", "detail": detail},
                    }
                )

        return self._chat_completion(content, reasoning_effort=reasoning_effort)

    def extract_pdf_native(
        self,
        pdf_path: str | Path,
        start_page: int = 1,
        end_page: int = 5,
        reasoning_effort: str = "minimal",
        prompt: str = TRANSCRIPTION_PROMPT,
    ) -> ExtractionResult:
        """Slice selected 1-indexed pages into a mini PDF and send natively via /responses."""
        reader = PdfReader(str(pdf_path))
        writer = PdfWriter()
        for idx in range(start_page - 1, min(end_page, len(reader.pages))):
            writer.add_page(reader.pages[idx])
        buf = io.BytesIO()
        writer.write(buf)
        pdf_bytes = buf.getvalue()

        b64 = base64.b64encode(pdf_bytes).decode("ascii")
        payload = {
            "model": self.model,
            "reasoning": {"effort": reasoning_effort},
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {
                            "type": "input_file",
                            "filename": Path(pdf_path).name,
                            "file_data": f"data:application/pdf;base64,{b64}",
                        },
                    ],
                }
            ],
        }
        t0 = time.perf_counter()
        r = self._client.post("/responses", json=payload)
        dt = time.perf_counter() - t0
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:600]}")
        data = r.json()

        # Extract output text from Responses API payload
        chunks: list[str] = []
        if isinstance(data.get("output_text"), str):
            chunks.append(data["output_text"])
        else:
            for item in data.get("output", []):
                if item.get("type") == "message":
                    for c in item.get("content", []):
                        if c.get("type") in ("output_text", "text") and c.get("text"):
                            chunks.append(c["text"])

        usage = data.get("usage", {})
        rl = {k: v for k, v in r.headers.items() if "rate" in k.lower() or "limit" in k.lower() or "retry" in k.lower()}
        return ExtractionResult(
            text="\n".join(chunks).strip(),
            model=data.get("model", self.model),
            reasoning_effort=reasoning_effort,
            latency_s=dt,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            reasoning_tokens=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
            rate_limit_headers=rl,
            raw_usage=usage,
        )

    def _chat_completion(
        self,
        content: list[dict[str, Any]],
        reasoning_effort: str = "minimal",
        max_retries: int = 3,
    ) -> ExtractionResult:
        payload = {
            "model": self.model,
            "reasoning_effort": reasoning_effort,
            "messages": [{"role": "user", "content": content}],
        }
        last_err: Exception | None = None
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            r = self._client.post("/chat/completions", json=payload)
            dt = time.perf_counter() - t0
            if r.status_code == 429 or r.status_code >= 500:
                last_err = RuntimeError(f"HTTP {r.status_code}: {r.text[:400]}")
                time.sleep(min(2**attempt * 2, 15))
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:600]}")
            data = r.json()
            text = data["choices"][0]["message"]["content"] or ""
            usage = data.get("usage", {})
            rl = {k: v for k, v in r.headers.items() if "rate" in k.lower() or "limit" in k.lower() or "retry" in k.lower()}
            return ExtractionResult(
                text=text.strip(),
                model=data.get("model", self.model),
                reasoning_effort=reasoning_effort,
                latency_s=dt,
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                rate_limit_headers=rl,
                raw_usage=usage,
            )
        raise last_err or RuntimeError("Request failed after retries")
