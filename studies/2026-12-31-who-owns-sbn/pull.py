"""Network step for 2026-12-31-who-owns-sbn: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL fetched in data/raw/sources.json so build.py can write them to manifest.json.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from qlib.io_sources import download, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

DJPPR_OWNERSHIP_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=kepemilikansbndomestikyangdapatdiperdagangkan"
)
DJPPR_INVESTOR_UPDATE_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=updateinvestorsbn"
)
FRANKFURTER_USDIDR_URL = (
    "https://api.frankfurter.app/2019-01-01..2026-11-30?from=USD&to=IDR"
)
BI_MONOPS_ZIP_URL = (
    "https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/"
    "Posisi-Operasi-Moneter%20-%2001122026.zip"
)

SOURCES: list[dict] = []


def _walk_djppr_items(obj: object, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if "@judul" in obj and "@link" in obj:
            out.append(obj)
        for v in obj.values():
            _walk_djppr_items(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _walk_djppr_items(x, out)


def _fetch_file(
    name: str,
    url: str,
    dest: str,
    *,
    terms_note: str = "",
    pause: float = 0.6,
) -> Path:
    path = RAW / dest
    download(url, path, cache=True, timeout=60.0, pause=pause)
    SOURCES.append(
        {
            "name": name,
            "url": url,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "file": dest,
            "terms_note": terms_note,
        }
    )
    return path


def _pull_djppr_ownership() -> None:
    """Download 2019-2024 annual XLSX files and Jan 2025-Nov 2026 monthly PDFs."""
    raw_json = get(DJPPR_OWNERSHIP_PAGE, cache=True, timeout=45.0, pause=0.5)
    (RAW / "djppr_ownership_catalog.json").write_bytes(raw_json)
    payload = json.loads(raw_json)
    live = json.loads(payload["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_items(live, items)

    month_map = {
        "januari": 1,
        "februari": 2,
        "maret": 3,
        "april": 4,
        "mei": 5,
        "juni": 6,
        "juli": 7,
        "agustus": 8,
        "september": 9,
        "oktober": 10,
        "november": 11,
        "desember": 12,
    }

    selected: list[tuple[str, str, str]] = []
    for it in items:
        title = str(it.get("@judul", "")).strip()
        desc = str(it.get("@deskripsi", "")).strip()
        url = str(it.get("@link", "")).strip()
        if not url:
            continue

        # 1. Annual Excel files for 2019..2024
        m_xlsx = re.search(r"Diperdagangkan\s+(2019|2020|2021|2022|2023|2024)\b", title)
        if m_xlsx and "excel" in title.lower():
            yr = m_xlsx.group(1)
            selected.append((f"DJPPR SBN Ownership Daily {yr} (XLSX)", url, f"djppr/sbn_ownership_{yr}.xlsx"))
            continue

        # 2. Monthly PDF files for 2025 and 2026 (through Nov 2026)
        m_pdf = re.search(r"Diperdagangkan\s+(2025|2026)\b", title)
        if m_pdf and "excel" not in title.lower():
            yr = int(m_pdf.group(1))
            desc_low = desc.lower()
            mo = None
            for m_name, m_num in month_map.items():
                if m_name in desc_low:
                    mo = m_num
                    break
            if mo is None:
                continue
            if yr == 2026 and mo > 11:
                continue
            fname = f"djppr/sbn_ownership_{yr}_{mo:02d}.pdf"
            selected.append((f"DJPPR SBN Ownership Daily {yr}-{mo:02d} (PDF)", url, fname))

    # Deduplicate by destination path, sort chronologically
    seen: set[str] = set()
    unique_selected = []
    for name, url, dest in sorted(selected, key=lambda x: x[2]):
        if dest not in seen:
            seen.add(dest)
            unique_selected.append((name, url, dest))

    print(f"Fetching {len(unique_selected)} DJPPR SBN ownership files...")
    for name, url, dest in unique_selected:
        _fetch_file(
            name,
            url,
            dest,
            terms_note="Public data published by DJPPR, Ministry of Finance of the Republic of Indonesia.",
            pause=0.5,
        )


def _pull_djppr_investor_updates() -> None:
    """Download selected bi-weekly DJPPR investor update PDFs for foreign maturity mix."""
    raw_json = get(DJPPR_INVESTOR_UPDATE_PAGE, cache=True, timeout=45.0, pause=0.5)
    (RAW / "djppr_updateinvestorsbn_catalog.json").write_bytes(raw_json)
    payload = json.loads(raw_json)
    live = json.loads(payload["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_items(live, items)

    # Pick latest update in 2026 (<= Nov 30), Dec 2024, and Dec 2023 to span monthly foreign tenor mix
    targets = [
        ("2026_11", lambda t: "2026" in t and "nov" in t.lower()),
        ("2024_12", lambda t: "2024" in t and "dec" in t.lower()),
        ("2023_12", lambda t: "2023" in t and ("dec" in t.lower() or "des" in t.lower())),
    ]
    for tag, pred in targets:
        match = next((it for it in items if pred(str(it.get("@judul", "")))), None)
        if match is None:
            print(f"Warning: no updateinvestorsbn PDF found for {tag}")
            continue
        title = str(match["@judul"]).strip()
        url = str(match["@link"]).strip()
        _fetch_file(
            f"DJPPR Investor Update ({title})",
            url,
            f"djppr/investor_update_{tag}.pdf",
            terms_note="Public investor presentation published by DJPPR (BI-SSSS foreign maturity breakdown).",
            pause=0.6,
        )


def _pull_fx_and_monops() -> None:
    """Download USD/IDR daily reference rates (Frankfurter/ECB fallback) and BI Monetary Operations ZIP."""
    _fetch_file(
        "USD/IDR daily reference rate (ECB via Frankfurter API, open fallback for BI JISDOR)",
        FRANKFURTER_USDIDR_URL,
        "fx/usdidr_frankfurter_2019_2026.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app (CC0 / open public data).",
        pause=0.4,
    )
    _fetch_file(
        "Bank Indonesia Monetary Operations Position (daily SRBI & Reverse Repo SBN, 2021-2026)",
        BI_MONOPS_ZIP_URL,
        "bi/posisi_operasi_moneter_20261201.zip",
        terms_note="Public statistical data published by Bank Indonesia (Operasi Moneter).",
        pause=0.5,
    )


def main() -> None:
    _pull_djppr_ownership()
    _pull_djppr_investor_updates()
    _pull_fx_and_monops()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"pulled {len(SOURCES)} files into {RAW}")


if __name__ == "__main__":
    main()
