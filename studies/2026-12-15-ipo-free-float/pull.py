"""Network step for 2026-12-15-ipo-free-float: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. KSEI monthly BalanceposEfekYYYYMMDD.zip (2020-12 through 2026-11; 72 months)
  2. KSEI monthly StatisEfekYYYYMMDD.txt.zip (2020-12 through 2026-11; 72 months)
  3. Yahoo Finance public chart API for IHSG benchmark (^JKSE, 2020-12 through 2026-11)
  4. Yahoo Finance public chart API for daily OHLCV ({CODE}.JK, 2021-01-01 through 2026-11-30)
     across all IDX equity new entrants identified in KSEI (2021-01-01 through 2026-05-31).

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
from zoneinfo import ZoneInfo

import httpx
import polars as pl
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_DIR = RAW / "yahoo"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"

KSEI_OWNERSHIP_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
KSEI_STATIC_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek"
KSEI_STORAGE = "https://www.ksei.co.id/storage/Download"
YAHOO_CHART_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
YAHOO_JKSE_URL = f"{YAHOO_CHART_BASE}/%5EJKSE"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
COHORT_START = date(2021, 1, 1)
COHORT_END = date(2026, 5, 31)

# 2020-12-31 UTC -> 2026-12-01 UTC (ensures full 2021-01-01 .. 2026-11-30 WIB coverage)
DAILY_PERIOD1 = "1609372800"
DAILY_PERIOD2 = "1796083200"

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


def _is_valid_yahoo_json(path: Path) -> tuple[bool, int, str | None, str | None]:
    if not path.exists():
        return False, 0, None, None
    try:
        payload = json.loads(path.read_text())
        res = (payload.get("chart") or {}).get("result") or []
        if not res:
            return False, 0, None, None
        ts = res[0].get("timestamp") or []
        if not ts:
            return False, 0, None, None
        d0 = datetime.fromtimestamp(ts[0], tz=WIB).date().isoformat()
        d1 = datetime.fromtimestamp(ts[-1], tz=WIB).date().isoformat()
        return True, len(ts), d0, d1
    except Exception:
        return False, 0, None, None


def _pull_jkse(client: httpx.Client) -> dict | None:
    """Pull IHSG (^JKSE) daily benchmark OHLCV from Yahoo Finance public chart endpoint."""
    dest = YAHOO_DIR / "jkse_daily.json"
    params = {
        "period1": "1606780800",  # 2020-12-01 UTC
        "period2": "1796169600",  # 2026-12-02 UTC
        "interval": "1d",
    }
    valid, n_bars, _, _ = _is_valid_yahoo_json(dest)
    if valid and n_bars > 1000:
        return {
            "name": "Yahoo Finance IHSG (^JKSE) daily benchmark",
            "url": f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
            "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=UTC).isoformat(),
            "file": "yahoo/jkse_daily.json",
            "terms_note": "Public market data for non-commercial research; verify against IDX official index summary.",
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


def _extract_ksei_entrant_codes() -> list[str]:
    """Identify the 2021-01-01..2026-05-31 IDX equity new entrants directly from KSEI ZIPs."""
    bal_zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    stat_zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not bal_zips or not stat_zips:
        raise FileNotFoundError(f"Missing KSEI ZIPs in {KSEI_DIR}.")

    bal_codes: set[str] = set()
    for zp in bal_zips:
        with zipfile.ZipFile(zp) as zf:
            raw = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            columns=[0, 1, 2],
            infer_schema_length=0,
            truncate_ragged_lines=True,
            quote_char=None,
        )
        col_code, col_type = df.columns[1], df.columns[2]
        eq = df.filter(pl.col(col_type).str.strip_chars() == "EQUITY")
        bal_codes.update(eq[col_code].str.strip_chars().str.to_uppercase().drop_nulls().to_list())

    stat_frames: list[pl.DataFrame] = []
    for zp in stat_zips:
        with zipfile.ZipFile(zp) as zf:
            raw = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            infer_schema_length=0,
            truncate_ragged_lines=True,
            quote_char=None,
        )
        stat_frames.append(
            df.filter(pl.col("Type").str.strip_chars() == "EQUITY").select(
                pl.col("Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("obs_date"),
                pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
                pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
                pl.col("Listing Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("listing_date"),
            )
        )

    stat = (
        pl.concat(stat_frames)
        .filter(pl.col("obs_date").is_not_null() & (pl.col("obs_date") <= CUTOFF))
        .sort("obs_date")
        .group_by("code")
        .agg(
            pl.col("exchange").filter(pl.col("exchange") != "").last().alias("exchange"),
            pl.col("listing_date").drop_nulls().first().alias("listing_date"),
        )
        .filter(
            (pl.col("exchange") == "IDX")
            & (pl.col("listing_date") >= COHORT_START)
            & (pl.col("listing_date") <= COHORT_END)
            & pl.col("code").is_in(sorted(bal_codes))
        )
        .sort("listing_date", "code")
    )
    return stat["code"].to_list()


def _pull_yahoo_daily_tickers(client: httpx.Client, codes: list[str]) -> tuple[int, list[dict]]:
    """Pull daily OHLCV JSON from Yahoo Finance chart API for every {CODE}.JK entrant."""
    YAHOO_DAILY_DIR.mkdir(parents=True, exist_ok=True)
    params = {
        "period1": DAILY_PERIOD1,
        "period2": DAILY_PERIOD2,
        "interval": "1d",
        "events": "div,splits",
    }

    log_rows: list[dict] = []
    ok_count = 0
    fetched_new = 0
    cached_count = 0

    for idx, code in enumerate(codes, start=1):
        symbol = f"{code}.JK"
        dest = YAHOO_DAILY_DIR / f"{code}.json"

        valid, n_bars, d0, d1 = _is_valid_yahoo_json(dest)
        if valid:
            ok_count += 1
            cached_count += 1
            log_rows.append(
                {
                    "code": code,
                    "symbol": symbol,
                    "status": "cached",
                    "n_bars": n_bars,
                    "first_date": d0,
                    "last_date": d1,
                }
            )
            continue

        status = "error"
        err_msg: str | None = None
        bar_count = 0
        first_d: str | None = None
        last_d: str | None = None

        for attempt in range(4):
            host = "query1.finance.yahoo.com" if attempt % 2 == 0 else "query2.finance.yahoo.com"
            url = f"https://{host}/v8/finance/chart/{symbol}"
            try:
                resp = client.get(url, params=params)
                if resp.status_code == 429:
                    wait = 2.5 * (2**attempt)
                    print(f"  [{idx}/{len(codes)}] {symbol}: HTTP 429 rate-limited, backing off {wait:.1f}s...")
                    time.sleep(wait)
                    err_msg = "HTTP 429"
                    continue
                if resp.status_code >= 500:
                    wait = 1.5 * (2**attempt)
                    time.sleep(wait)
                    err_msg = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code == 404:
                    status = "not_found"
                    err_msg = "HTTP 404"
                    break
                if resp.status_code != 200:
                    status = "http_error"
                    err_msg = f"HTTP {resp.status_code}"
                    break

                payload = resp.json()
                chart = payload.get("chart") or {}
                if chart.get("error"):
                    status = "yahoo_error"
                    err_msg = str(chart["error"])
                    break
                res = chart.get("result") or []
                ts = res[0].get("timestamp") if res else None
                if not res or not ts:
                    status = "empty"
                    err_msg = "No daily timestamps returned"
                    break

                dest.write_text(json.dumps(payload))
                bar_count = len(ts)
                first_d = datetime.fromtimestamp(ts[0], tz=WIB).date().isoformat()
                last_d = datetime.fromtimestamp(ts[-1], tz=WIB).date().isoformat()
                status = "ok"
                err_msg = None
                ok_count += 1
                fetched_new += 1
                break
            except httpx.HTTPError as exc:
                err_msg = str(exc)
                time.sleep(1.5 * (2**attempt))

        log_rows.append(
            {
                "code": code,
                "symbol": symbol,
                "status": status,
                "n_bars": bar_count,
                "first_date": first_d,
                "last_date": last_d,
                "error": err_msg,
            }
        )
        if status != "ok":
            print(f"  [{idx}/{len(codes)}] MISS {symbol}: {status} ({err_msg})")
        elif idx % 25 == 0 or idx == len(codes):
            print(f"  [{idx}/{len(codes)}] progress: {ok_count}/{idx} ok ({fetched_new} newly pulled)")

        time.sleep(0.18)

    summary = {
        "pulled_at": datetime.now(UTC).isoformat(),
        "total_entrants": len(codes),
        "succeeded": ok_count,
        "cached": cached_count,
        "newly_pulled": fetched_new,
        "missing_codes": [r["code"] for r in log_rows if r["status"] not in ("ok", "cached")],
        "tickers": log_rows,
    }
    (YAHOO_DAILY_DIR / "pull_log.json").write_text(json.dumps(summary, indent=2))
    print(
        f"Yahoo daily OHLCV complete: {ok_count}/{len(codes)} tickers succeeded "
        f"({cached_count} cached, {fetched_new} newly pulled, {len(summary['missing_codes'])} missing)"
    )
    if summary["missing_codes"]:
        print(f"Missing/delisted tickers: {', '.join(summary['missing_codes'])}")
    return ok_count, log_rows


def main() -> None:
    KSEI_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DAILY_DIR.mkdir(parents=True, exist_ok=True)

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

        entrant_codes = _extract_ksei_entrant_codes()
        print(f"Pulling daily Yahoo Finance OHLCV (.JK) for {len(entrant_codes)} KSEI entrants (2021-01-01 .. 2026-11-30)...")
        yahoo_ok, _ = _pull_yahoo_daily_tickers(client, entrant_codes)
        sources.append(
            {
                "name": f"Yahoo Finance Daily OHLCV ({yahoo_ok}/{len(entrant_codes)} IDX entrants, {{CODE}}.JK, 2021-01-01–2026-11-30)",
                "url": f"{YAHOO_CHART_BASE}/{{CODE}}.JK?period1={DAILY_PERIOD1}&period2={DAILY_PERIOD2}&interval=1d",
                "retrieved_at": datetime.now(UTC).isoformat(),
                "terms_note": (
                    "Public Yahoo Finance chart endpoint (query1.finance.yahoo.com/v8/finance/chart) "
                    "for non-commercial research. Includes split/dividend adjusted close and raw OHLCV."
                ),
            }
        )

    (KSEI_DIR / "pulled_files.json").write_text(json.dumps(pulled_files, indent=2))
    (RAW / "sources.json").write_text(json.dumps(sources, indent=2))
    print(
        f"Pulled {bal_ok} BalanceposEfek ZIPs, {stat_ok} StatisEfek ZIPs, "
        f"{yahoo_ok}/{len(entrant_codes)} Yahoo daily JSONs, and {len(sources)} source entries into {RAW}"
    )


if __name__ == "__main__":
    main()
