"""Portal adapters for elibrary.sansad.in (DSpace 7) and sansad.in (Rajya Sabha)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import httpx

ELIBRARY_API = "https://elibrary.sansad.in/server/api"
RS_DATEWISE_API = "https://sansad.in/api_rs/debate/date-wise-debate"

# High-value English, Hindi & historical collections on elibrary.sansad.in
PRIORITY_ELIBRARY_COLLECTIONS: dict[str, str] = {
    # Group 1: Founding & Pre-Independence (1854-1952)
    "indian_legislative_council_1854_1920": "765ef265-e166-40b6-b96d-80bc4a5c5250",
    "legislative_assembly_1921_1947": "8a84a754-b580-4c2e-a048-25c29bd13699",
    "council_of_states_1921_1946": "03f8bb6e-d5fc-4375-bb09-868f07f57cd6",
    "constituent_assembly_draft_1946_1950": "586ed2c7-8d3b-4a75-a371-c342117c731d",
    "constituent_assembly_legislative_1947_1949": "2ed20617-04a0-4634-80c4-3cfc351fb155",
    "provisional_parliament_1950_1952": "5682601f-dead-479f-8711-6ee52738ab13",
    # Core Lok Sabha Full-Day Debates
    "lok_sabha_debates_text": "b2770639-c57b-4ba3-a9f1-57761c60d195",
    "lok_sabha_debates_english": "bba0ba48-e063-4938-94bb-f98e5a14b939",
    "lok_sabha_debates_hindi": "2f438c44-92ca-4078-bea8-dd88c228c074",
    # Group 2: High-Impact, Low-Volume Historical Gems
    "budget_speeches": "5463142f-9ff5-49b2-8c73-6c55e38f750a",
    "joint_select_committee_reports": "50a63200-7e39-404a-b89e-8f561ed4caad",
    "pm_speeches": "43f064d1-183b-4a50-8c06-07cb9eeeb053",
    "presidential_addresses": "1e2face2-6bd3-4a8b-bec6-355d015759cd",
    "books": "c5ba6e19-880d-4fae-accc-7c8851ede5d6",
    "books_eparlib": "74e06af1-00b0-41b8-be4d-4f9a8eeaa68b",
    "jpi_english": "c71cc595-352d-416f-9700-c926d329b408",
    "jpi_hindi": "a3332ba9-a2d7-4830-97ca-428bb656287e",
    "resume_of_work": "0357d08e-07c2-4ff0-b4be-799ac6b58610",
    # Group 3: Deep Policy & Legislative Scrutiny
    "parliamentary_committee_reports": "571cd23f-4973-410f-a639-dabb4cbd805b",
    "bills": "865c088e-f3e9-49ae-8c80-755e5f487a47",
    "reports": "5923c438-7e2a-4351-9ca9-2d188621ff08",
}


@dataclass
class DocumentRecord:
    doc_id: str
    source: str          # "elibrary" | "rajya_sabha"
    collection: str
    title: str
    date: str | None
    language: str | None
    pdf_url: str
    filename: str
    size_bytes: int | None
    metadata_json: dict


def iter_rajya_sabha_debates(
    start_session: int = 1,
    end_session: int = 270,
    versions: tuple[str, ...] = ("Floor", "English"),
    timeout: float = 20.0,
) -> Iterator[DocumentRecord]:
    """Enumerate Rajya Sabha official debates from sansad.in/api_rs/debate/date-wise-debate."""
    with httpx.Client(timeout=timeout, headers={"User-Agent": "SansadArchiver/0.1"}) as client:
        for session_no in range(start_session, end_session + 1):
            r = client.get(RS_DATEWISE_API, params={"sessionNo": session_no})
            if r.status_code != 200:
                continue
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                continue
            for row in rows:
                date_str = row.get("date")
                for fd in row.get("fileDetail", []):
                    ver = fd.get("fileVersion", "")
                    if versions and ver not in versions:
                        continue
                    url = (fd.get("fileUrl") or "").replace(" ", "%20")
                    if not url:
                        continue
                    lang = "hi" if "hindi" in ver.lower() else "en"
                    fname = url.rsplit("/", 1)[-1]
                    doc_id = f"rs:s{session_no}:{date_str}:{ver}".replace("/", "-").replace(" ", "_")
                    yield DocumentRecord(
                        doc_id=doc_id,
                        source="rajya_sabha",
                        collection=f"rajya_sabha_{ver.lower().replace(' ', '_')}",
                        title=f"Rajya Sabha Session {session_no} ({date_str}) - {ver}",
                        date=date_str,
                        language=lang,
                        pdf_url=url,
                        filename=fname,
                        size_bytes=None,
                        metadata_json={"session": session_no, "date": date_str, "version": ver},
                    )


def iter_elibrary_collection(
    collection_uuid: str,
    collection_name: str,
    max_items: int | None = None,
    page_size: int = 50,
    timeout: float = 30.0,
) -> Iterator[DocumentRecord]:
    """Enumerate items and ORIGINAL PDF bitstreams from an elibrary.sansad.in DSpace 7 collection."""
    yielded = 0
    page = 0
    with httpx.Client(timeout=timeout, headers={"Accept": "application/json", "User-Agent": "SansadArchiver/0.1"}) as client:
        while True:
            sr = client.get(
                f"{ELIBRARY_API}/discover/search/objects",
                params={"scope": collection_uuid, "dsoType": "ITEM", "page": page, "size": page_size},
            )
            sr.raise_for_status()
            payload = sr.json()["_embedded"]["searchResult"]
            objs = payload.get("_embedded", {}).get("objects", [])
            if not objs:
                break
            for obj in objs:
                item = obj["_embedded"]["indexableObject"]
                iid = item["id"]
                meta = item.get("metadata", {})
                date_vals = meta.get("dc.date.issued") or meta.get("dc.date.accessioned") or []
                date_str = date_vals[0]["value"] if date_vals else None
                lang_vals = meta.get("dc.language.iso") or []
                lang = lang_vals[0]["value"] if lang_vals else None

                bundles_r = client.get(f"{ELIBRARY_API}/core/items/{iid}/bundles")
                if bundles_r.status_code != 200:
                    continue
                orig = [
                    b for b in bundles_r.json().get("_embedded", {}).get("bundles", [])
                    if b.get("name") == "ORIGINAL"
                ]
                if not orig:
                    continue
                bs_r = client.get(orig[0]["_links"]["bitstreams"]["href"])
                if bs_r.status_code != 200:
                    continue
                for bs in bs_r.json().get("_embedded", {}).get("bitstreams", []):
                    if not bs.get("name", "").lower().endswith(".pdf"):
                        continue
                    yield DocumentRecord(
                        doc_id=f"elib:{iid}:{bs['id']}",
                        source="elibrary",
                        collection=collection_name,
                        title=item.get("name") or bs["name"],
                        date=date_str,
                        language=lang,
                        pdf_url=bs["_links"]["content"]["href"],
                        filename=bs["name"],
                        size_bytes=bs.get("sizeBytes"),
                        metadata_json={"item_id": iid, "handle": item.get("handle"), "metadata": meta},
                    )
                    yielded += 1
                    if max_items and yielded >= max_items:
                        return
            page_info = payload.get("page", {})
            if page + 1 >= page_info.get("totalPages", 0):
                break
            page += 1
