"""Network step for 2027-01-08-idx-foreign-flow-regimes: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. KSEI monthly BalanceposEfekYYYYMMDD.zip (2020-12 through 2026-11; 72 months)
  2. KSEI monthly StatisEfekYYYYMMDD.txt.zip (2020-12 through 2026-11; 72 months)
  3. DJPPR SBN Ownership daily files (2020-2024 annual XLSX + Jan 2025-Nov 2026 monthly PDFs)
  4. Bank Indonesia Monetary Operations Position ZIP (2021-2026 daily SRBI & RR SBN)
     and BI SEKI Table V.7 PDF (quarterly BOP portfolio debt & equity flows)
  5. Yahoo Finance public chart API for IHSG (^JKSE, 2020-12-01 through 2026-11-30)
  6. Frankfurter public FX API for USD/IDR daily spot (2020-12-01 through 2026-11-30)

Never touches Cloudflare-gated idx.co.id.
"""

from __future__ import annotations

import calendar
import io
import json
import re
import time
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA, download, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
DJPPR_DIR = RAW / "djppr"
BI_DIR = RAW / "bi"
YAHOO_DIR = RAW / "yahoo"
FX_DIR = RAW / "fx"

KSEI_OWNERSHIP_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
KSEI_STATIC_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek"
KSEI_STORAGE = "https://www.ksei.co.id/storage/Download"

DJPPR_OWNERSHIP_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=kepemilikansbndomestikyangdapatdiperdagangkan"
)

BI_MONOPS_ZIP_URL = (
    "https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/"
    "Posisi-Operasi-Moneter%20-%2001122026.zip"
)
SEKI_BOP_PORTFOLIO_URL = "https://www.bi.go.id/SEKI/tabel/TABEL5_7.pdf"

YAHOO_JKSE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE"
FRANKFURTER_USDIDR_URL = "https://api.frankfurter.app/2020-12-01..2026-11-30?from=USD&to=IDR"

WIB = ZoneInfo("Asia/Jakarta")

# Target months: Dec 2020 baseline + Jan 2021..Nov 2026 (72 month-ends -> 71 monthly flows)
TARGET_MONTHS: list[tuple[int, int]] = [(2020, 12)] + [
    (y, m) for y in range(2021, 2027) for m in range(1, 13) if not (y == 2026 and m > 11)
]

SOURCES: list[dict] = []


def _record_source(name: str, url: str, terms_note: str = "", retrieved_at: str | None = None) -> None:
    SOURCES.append(
        {
            "name": name,
            "url": url,
            "retrieved_at": retrieved_at or datetime.now(UTC).isoformat(),
            "terms_note": terms_note,
        }
    )


def _is_valid_zip_bytes(data: bytes) -> bool:
    if len(data) < 20_000 or not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return len(zf.namelist()) > 0
    except zipfile.BadZipFile:
        return False


def _is_real_zip_head(resp: httpx.Response) -> bool:
    if resp.status_code != 200:
        return False
    ct = (resp.headers.get("content-type") or "").lower()
    if "html" in ct:
        return False
    cl = resp.headers.get("content-length")
    return cl is not None and int(cl) > 20_000


def _discover_ksei_dates(client: httpx.Client) -> dict[tuple[int, int], str]:
    """Discover exact month-end KSEI publication dates (YYYYMMDD) for 2020-12..2026-11."""
    found: dict[tuple[int, int], str] = {}

    for zp in sorted(KSEI_DIR.glob("BalanceposEfek*.zip")):
        m = re.search(r"BalanceposEfek(\d{8})\.zip$", zp.name)
        if m and _is_valid_zip_bytes(zp.read_bytes()):
            ds = m.group(1)
            ym = (int(ds[:4]), int(ds[4:6]))
            if ym in TARGET_MONTHS:
                found[ym] = ds

    if len(found) == len(TARGET_MONTHS):
        return found

    for page in range(1, 8):
        resp = client.get(KSEI_OWNERSHIP_URL, params={"page": page})
        if resp.status_code != 200:
            break
        tree = LexborHTMLParser(resp.text)
        hits = 0
        for a in tree.css("a[href]"):
            href = a.attributes.get("href", "")
            m = re.search(r"BalanceposEfek(\d{8})\.zip", href)
            if m:
                ds = m.group(1)
                ym = (int(ds[:4]), int(ds[4:6]))
                if ym in TARGET_MONTHS:
                    found[ym] = ds
                hits += 1
        if hits == 0 or len(found) == len(TARGET_MONTHS):
            break
        time.sleep(0.15)

    for y, m in TARGET_MONTHS:
        if (y, m) in found:
            continue
        last_day = calendar.monthrange(y, m)[1]
        for d in range(last_day, 15, -1):
            dt = date(y, m, d)
            if dt.weekday() >= 5:
                continue
            ds = dt.strftime("%Y%m%d")
            head = client.head(f"{KSEI_STORAGE}/BalanceposEfek{ds}.zip")
            if _is_real_zip_head(head):
                found[(y, m)] = ds
                break
            time.sleep(0.05)

    return found


def _download_zip(client: httpx.Client, url: str, dest: Path) -> bool:
    if dest.exists() and _is_valid_zip_bytes(dest.read_bytes()):
        return True
    resp = client.get(url)
    if resp.status_code == 200 and _is_valid_zip_bytes(resp.content):
        dest.write_bytes(resp.content)
        time.sleep(0.12)
        return True
    return False


def _pull_ksei(client: httpx.Client) -> None:
    """Download 72 monthly BalanceposEfek + StatisEfek ZIPs (2020-12..2026-11)."""
    KSEI_DIR.mkdir(parents=True, exist_ok=True)
    month_dates = _discover_ksei_dates(client)
    missing = [ym for ym in TARGET_MONTHS if ym not in month_dates]
    if missing:
        raise RuntimeError(f"Missing KSEI months: {missing}")

    ordered = [month_dates[ym] for ym in TARGET_MONTHS]
    print(f"Found {len(ordered)}/{len(TARGET_MONTHS)} KSEI month-end dates ({ordered[0]} .. {ordered[-1]})")

    bal_ok = 0
    stat_ok = 0
    pulled_files: list[dict] = []
    for ds in ordered:
        bal_url = f"{KSEI_STORAGE}/BalanceposEfek{ds}.zip"
        bal_dest = KSEI_DIR / f"BalanceposEfek{ds}.zip"
        if _download_zip(client, bal_url, bal_dest):
            bal_ok += 1
            pulled_files.append({"kind": "balancepos", "date": ds, "url": bal_url, "file": f"ksei/{bal_dest.name}"})
        else:
            raise RuntimeError(f"Failed to download valid ZIP: {bal_url}")

        stat_url = f"{KSEI_STORAGE}/StatisEfek{ds}.txt.zip"
        stat_dest = KSEI_DIR / f"StatisEfek{ds}.txt.zip"
        if _download_zip(client, stat_url, stat_dest):
            stat_ok += 1
            pulled_files.append({"kind": "statis", "date": ds, "url": stat_url, "file": f"ksei/{stat_dest.name}"})
        else:
            print(f"WARN: StatisEfek missing for {ds}: {stat_url}")

    (KSEI_DIR / "pulled_files.json").write_text(json.dumps(pulled_files, indent=2))
    _record_source(
        f"KSEI Monthly Securities Ownership (BalanceposEfek, {bal_ok} monthly ZIPs: {ordered[0]}–{ordered[-1]})",
        KSEI_OWNERSHIP_URL,
        terms_note="Public statistical download from PT KSEI (BalanceposEfekYYYYMMDD.zip); attribution to PT KSEI.",
    )
    _record_source(
        f"KSEI Monthly Static Securities Data (StatisEfek, {stat_ok} monthly ZIPs: {ordered[0]}–{ordered[-1]})",
        KSEI_STATIC_URL,
        terms_note="Public statistical download from PT KSEI (StatisEfekYYYYMMDD.txt.zip); attribution to PT KSEI.",
    )
    print(f"KSEI complete: {bal_ok} BalanceposEfek ZIPs, {stat_ok} StatisEfek ZIPs")


def _walk_djppr_items(obj: object, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if "@judul" in obj and "@link" in obj:
            out.append(obj)
        for v in obj.values():
            _walk_djppr_items(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _walk_djppr_items(x, out)


def _pull_djppr_ownership() -> None:
    """Download 2020-2024 annual XLSX files and Jan 2025-Nov 2026 monthly PDFs."""
    DJPPR_DIR.mkdir(parents=True, exist_ok=True)
    raw_json = get(DJPPR_OWNERSHIP_PAGE, cache=True, timeout=45.0, pause=0.4)
    (DJPPR_DIR / "djppr_ownership_catalog.json").write_bytes(raw_json)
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

        m_xlsx = re.search(r"Diperdagangkan\s+(2020|2021|2022|2023|2024)\b", title)
        if m_xlsx and "excel" in title.lower():
            yr = m_xlsx.group(1)
            selected.append((f"DJPPR SBN Ownership Daily {yr} (XLSX)", url, f"djppr/sbn_ownership_{yr}.xlsx"))
            continue

        m_pdf = re.search(r"Diperdagangkan\s+(2025|2026)\b", title)
        if m_pdf and "excel" not in title.lower():
            yr = int(m_pdf.group(1))
            desc_low = desc.lower()
            mo = next((m_num for m_name, m_num in month_map.items() if m_name in desc_low), None)
            if mo is None or (yr == 2026 and mo > 11):
                continue
            selected.append((f"DJPPR SBN Ownership Daily {yr}-{mo:02d} (PDF)", url, f"djppr/sbn_ownership_{yr}_{mo:02d}.pdf"))

    seen: set[str] = set()
    unique_selected = []
    for name, url, dest in sorted(selected, key=lambda x: x[2]):
        if dest not in seen:
            seen.add(dest)
            unique_selected.append((name, url, dest))

    print(f"Fetching {len(unique_selected)} DJPPR SBN ownership files (2020-2024 XLSX + 2025-2026 PDFs)...")
    for name, url, dest in unique_selected:
        path = RAW / dest
        if not path.exists():
            download(url, path, cache=True, timeout=60.0, pause=0.3)
        _record_source(
            name,
            url,
            terms_note="Public SBN ownership data published by DJPPR, Ministry of Finance of the Republic of Indonesia.",
        )


def _pull_bi_and_fx(client: httpx.Client) -> None:
    """Download BI MonOps ZIP, BI SEKI Table V.7 PDF, Yahoo ^JKSE daily, and Frankfurter USD/IDR."""
    BI_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DIR.mkdir(parents=True, exist_ok=True)
    FX_DIR.mkdir(parents=True, exist_ok=True)

    monops_path = BI_DIR / "posisi_operasi_moneter_20261201.zip"
    if not monops_path.exists():
        download(BI_MONOPS_ZIP_URL, monops_path, cache=True, timeout=60.0, pause=0.4)
    _record_source(
        "Bank Indonesia Monetary Operations Position (daily SRBI & Reverse Repo SBN, 2021-2026)",
        BI_MONOPS_ZIP_URL,
        terms_note="Public statistical data published by Bank Indonesia (Operasi Moneter).",
    )

    seki_path = BI_DIR / "seki_tabel5_7.pdf"
    if not seki_path.exists():
        download(SEKI_BOP_PORTFOLIO_URL, seki_path, cache=True, timeout=60.0, pause=0.4)
    _record_source(
        "BI SEKI Table V.7 Financial Account: Portfolio Investment (quarterly BOP debt & equity flows)",
        SEKI_BOP_PORTFOLIO_URL,
        terms_note="Indonesian Economic and Financial Statistics (SEKI), Bank Indonesia.",
    )

    jkse_path = YAHOO_DIR / "jkse_daily.json"
    params = {
        "period1": "1606780800",  # 2020-12-01 UTC
        "period2": "1796169600",  # 2026-12-02 UTC
        "interval": "1d",
    }
    if not jkse_path.exists():
        last_exc: Exception | None = None
        payload = None
        for attempt in range(4):
            host = "query1.finance.yahoo.com" if attempt % 2 == 0 else "query2.finance.yahoo.com"
            url = f"https://{host}/v8/finance/chart/%5EJKSE"
            try:
                raw_bytes = get(url, params=params, cache=True, timeout=35.0, pause=0.5)
                payload = json.loads(raw_bytes)
                break
            except Exception as exc:
                last_exc = exc
                time.sleep(1.5 * (2**attempt))
        if payload is None:
            raise RuntimeError(f"Yahoo Finance ^JKSE failed after retries: {last_exc}")
        res = (payload.get("chart") or {}).get("result") or []
        if not res or not res[0].get("timestamp"):
            raise RuntimeError("Yahoo Finance ^JKSE returned empty result")
        jkse_path.write_text(json.dumps(payload))
    _record_source(
        "Yahoo Finance IHSG (^JKSE) daily benchmark (2020-12-01–2026-11-30)",
        f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
        terms_note="Public market data for non-commercial research; cross-check against IDX official index summary.",
    )

    fx_path = FX_DIR / "usdidr_frankfurter.json"
    if not fx_path.exists():
        download(FRANKFURTER_USDIDR_URL, fx_path, cache=True, timeout=45.0, pause=0.3)
    _record_source(
        "USD/IDR daily reference rate (ECB via Frankfurter API, 2020-12-01–2026-11-30)",
        FRANKFURTER_USDIDR_URL,
        terms_note="European Central Bank reference rates via api.frankfurter.app (CC0 open fallback for BI JISDOR).",
    )


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
        _pull_ksei(client)
        _pull_djppr_ownership()
        _pull_bi_and_fx(client)

    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pull complete: {len(SOURCES)} source entries recorded in {RAW / 'sources.json'}")


if __name__ == "__main__":
    main()
