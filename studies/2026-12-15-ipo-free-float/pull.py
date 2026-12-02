"""Network step for 2026-12-15-ipo-free-float: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. KSEI monthly BalanceposEfekYYYYMMDD.zip (2020-12 through 2026-11; 72 months)
  2. KSEI monthly StatisEfekYYYYMMDD.txt.zip (2020-12 through 2026-11; 72 months)
  3. Yahoo Finance public chart API for IHSG benchmark (^JKSE, 2020-12 through 2026-11)

Never touches Cloudflare-gated idx.co.id or e-ipo.co.id; those fields use the
manual drop-in workflow documented in README.md.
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

import httpx
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_DIR = RAW / "yahoo"

KSEI_OWNERSHIP_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
KSEI_STATIC_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek"
KSEI_STORAGE = "https://www.ksei.co.id/storage/Download"
YAHOO_JKSE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE"

# Target months: 2020-12 baseline (to detect Jan 2021 entrants) through 2026-11 cutoff.
TARGET_MONTHS: list[tuple[int, int]] = [(2020, 12)] + [
    (y, m) for y in range(2021, 2027) for m in range(1, 13) if not (y == 2026 and m > 11)
]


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

    # 1. Check already-downloaded files in data/raw/ksei/ first for idempotency.
    for zp in sorted(KSEI_DIR.glob("BalanceposEfek*.zip")):
        m = re.search(r"BalanceposEfek(\d{8})\.zip$", zp.name)
        if m and _is_valid_zip_bytes(zp.read_bytes()):
            ds = m.group(1)
            found[(int(ds[:4]), int(ds[4:6]))] = ds

    if len(found) == len(TARGET_MONTHS):
        return found

    # 2. Scrape official paginated listing pages on ksei.co.id (recent ~36 months).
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
        if hits == 0:
            break
        time.sleep(0.15)

    # 3. For older archive months not listed on the paginated UI, check month-end
    #    business days via polite HEAD requests against KSEI's public storage path.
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
        time.sleep(0.15)
        return True
    return False


def _pull_jkse(client: httpx.Client) -> dict | None:
    """Pull IHSG (^JKSE) daily benchmark OHLCV from Yahoo Finance public chart endpoint."""
    dest = YAHOO_DIR / "jkse_daily.json"
    params = {
        "period1": "1606780800",  # 2020-12-01 UTC
        "period2": "1796169600",  # 2026-12-02 UTC
        "interval": "1d",
    }
    try:
        resp = client.get(YAHOO_JKSE_URL, params=params)
        if resp.status_code == 200:
            payload = resp.json()
            result = (payload.get("chart") or {}).get("result") or []
            if result and result[0].get("timestamp"):
                dest.write_text(json.dumps(payload))
                return {
                    "name": "Yahoo Finance IHSG (^JKSE) daily benchmark",
                    "url": f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
                    "retrieved_at": datetime.now(UTC).isoformat(),
                    "file": "yahoo/jkse_daily.json",
                    "terms_note": "Public market data for non-commercial research; verify against IDX official index summary.",
                }
        print(f"WARN: Yahoo Finance ^JKSE returned HTTP {resp.status_code}; skipping benchmark pull.")
    except httpx.HTTPError as exc:
        print(f"WARN: Yahoo Finance ^JKSE request failed ({exc}); skipping benchmark pull.")
    return None


def main() -> None:
    KSEI_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DIR.mkdir(parents=True, exist_ok=True)

    pulled_at = datetime.now(UTC).isoformat()
    pulled_files: list[dict] = []

    with httpx.Client(headers={"User-Agent": UA}, timeout=30.0, follow_redirects=True) as client:
        month_dates = _discover_ksei_dates(client)
        missing = [ym for ym in TARGET_MONTHS if ym not in month_dates]
        if missing:
            print(f"WARN: Missing KSEI months: {missing}")

        ordered = [month_dates[ym] for ym in TARGET_MONTHS if ym in month_dates]
        print(f"Found {len(ordered)}/{len(TARGET_MONTHS)} KSEI month-end dates ({ordered[0]} .. {ordered[-1]})")

        bal_ok = 0
        stat_ok = 0
        for ds in ordered:
            bal_url = f"{KSEI_STORAGE}/BalanceposEfek{ds}.zip"
            bal_dest = KSEI_DIR / f"BalanceposEfek{ds}.zip"
            if _download_zip(client, bal_url, bal_dest):
                bal_ok += 1
                pulled_files.append({"kind": "balancepos", "date": ds, "url": bal_url, "file": f"ksei/{bal_dest.name}"})
            else:
                print(f"WARN: Failed to download valid ZIP {bal_url}")

            stat_url = f"{KSEI_STORAGE}/StatisEfek{ds}.txt.zip"
            stat_dest = KSEI_DIR / f"StatisEfek{ds}.txt.zip"
            if _download_zip(client, stat_url, stat_dest):
                stat_ok += 1
                pulled_files.append({"kind": "statis", "date": ds, "url": stat_url, "file": f"ksei/{stat_dest.name}"})
            else:
                print(f"WARN: Failed to download valid ZIP {stat_url}")

        sources: list[dict] = [
            {
                "name": f"KSEI Monthly Securities Ownership (BalanceposEfek, {bal_ok} monthly ZIPs: {ordered[0]}–{ordered[-1]})",
                "url": KSEI_OWNERSHIP_URL,
                "retrieved_at": pulled_at,
                "terms_note": "Public KSEI statistical download (storage/Download/BalanceposEfekYYYYMMDD.zip). Attribution to PT KSEI.",
            },
            {
                "name": f"KSEI Monthly Static Securities Data (StatisEfek, {stat_ok} monthly ZIPs: {ordered[0]}–{ordered[-1]})",
                "url": KSEI_STATIC_URL,
                "retrieved_at": pulled_at,
                "terms_note": "Public KSEI statistical download (storage/Download/StatisEfekYYYYMMDD.txt.zip). Attribution to PT KSEI.",
            },
        ]

        jkse_src = _pull_jkse(client)
        if jkse_src is not None:
            sources.append(jkse_src)

    (KSEI_DIR / "pulled_files.json").write_text(json.dumps(pulled_files, indent=2))
    (RAW / "sources.json").write_text(json.dumps(sources, indent=2))
    print(f"Pulled {bal_ok} BalanceposEfek ZIPs, {stat_ok} StatisEfek ZIPs, and {len(sources)} source entries into {RAW}")


if __name__ == "__main__":
    main()
