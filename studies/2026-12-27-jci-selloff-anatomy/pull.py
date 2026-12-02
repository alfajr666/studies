"""Network step for 2026-12-27-jci-selloff-anatomy: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. KSEI monthly BalanceposEfekYYYYMMDD.zip (2025-12 through 2026-11; 12 months)
  2. KSEI monthly StatisEfekYYYYMMDD.txt.zip (2025-12 through 2026-11; 12 months)
  3. Yahoo Finance public chart API for IHSG benchmark (^JKSE, 2025-09-01 through 2026-11-30)
  4. Yahoo Finance public chart API for daily OHLCV ({CODE}.JK, 2025-09-01 through 2026-11-30)
     for the Top 200 IDX equities ranked by Dec 2025 KSEI implied market cap (sec_num * price).
  5. Frankfurter public FX API for USD/IDR daily spot (2025-09-01 through 2026-11-30).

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
import polars as pl
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_DIR = RAW / "yahoo"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
FX_DIR = RAW / "fx"

KSEI_OWNERSHIP_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
KSEI_STATIC_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek"
KSEI_STORAGE = "https://www.ksei.co.id/storage/Download"
YAHOO_CHART_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
YAHOO_JKSE_URL = f"{YAHOO_CHART_BASE}/%5EJKSE"
FRANKFURTER_URL = "https://api.frankfurter.app/2025-09-01..2026-11-30"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
TOP_N = 200

# 2025-09-01 UTC -> 2026-12-01 UTC (ensures full 2025-09-01..2026-11-30 WIB warmup + focus window)
DAILY_PERIOD1 = "1756684800"
DAILY_PERIOD2 = "1796083200"

# Target months: Dec 2025 baseline + Jan..Nov 2026 (12 month-ends)
TARGET_MONTHS: list[tuple[int, int]] = [(2025, 12)] + [(2026, m) for m in range(1, 12)]

BAL_COLS = [
    "date_str", "code", "type", "sec_num", "price",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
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
    """Discover exact month-end KSEI publication dates (YYYYMMDD) for 2025-12..2026-11."""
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

    for page in range(1, 5):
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


def _pull_jkse(client: httpx.Client) -> dict:
    """Pull IHSG (^JKSE) daily benchmark OHLCV from Yahoo Finance public chart endpoint."""
    dest = YAHOO_DIR / "jkse_daily.json"
    params = {
        "period1": DAILY_PERIOD1,
        "period2": DAILY_PERIOD2,
        "interval": "1d",
    }
    valid, n_bars, _, _ = _is_valid_yahoo_json(dest)
    if valid and n_bars > 200:
        return {
            "name": "Yahoo Finance IHSG (^JKSE) daily benchmark",
            "url": f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
            "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=UTC).isoformat(),
            "file": "yahoo/jkse_daily.json",
            "terms_note": "Public market data for non-commercial research; verify against IDX official index summary.",
        }

    resp = client.get(YAHOO_JKSE_URL, params=params)
    resp.raise_for_status()
    payload = resp.json()
    result = (payload.get("chart") or {}).get("result") or []
    if not result or not result[0].get("timestamp"):
        raise RuntimeError("Yahoo Finance ^JKSE returned empty result")
    dest.write_text(json.dumps(payload))
    return {
        "name": "Yahoo Finance IHSG (^JKSE) daily benchmark",
        "url": f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "file": "yahoo/jkse_daily.json",
        "terms_note": "Public market data for non-commercial research; verify against IDX official index summary.",
    }


def _pull_usdidr(client: httpx.Client) -> dict:
    """Pull daily USD/IDR spot from Frankfurter API (open S13 fallback)."""
    dest = FX_DIR / "usdidr_frankfurter.json"
    params = {"from": "USD", "to": "IDR"}
    if dest.exists():
        try:
            payload = json.loads(dest.read_text())
            if payload.get("rates"):
                return {
                    "name": "Frankfurter ECB-referenced USD/IDR daily series (S13 fallback)",
                    "url": f"{FRANKFURTER_URL}?from=USD&to=IDR",
                    "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=UTC).isoformat(),
                    "file": "fx/usdidr_frankfurter.json",
                    "terms_note": "Public open FX reference API (ECB rates) used as S13 fallback.",
                }
        except Exception:
            pass

    resp = client.get(FRANKFURTER_URL, params=params)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("rates"):
        raise RuntimeError("Frankfurter USD/IDR returned empty rates")
    dest.write_text(json.dumps(payload))
    return {
        "name": "Frankfurter ECB-referenced USD/IDR daily series (S13 fallback)",
        "url": f"{FRANKFURTER_URL}?from=USD&to=IDR",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "file": "fx/usdidr_frankfurter.json",
        "terms_note": "Public open FX reference API (ECB rates) used as S13 fallback.",
    }


def _extract_top200_dec2025_codes(dec2025_date_str: str) -> list[str]:
    """Identify the Top 200 IDX equities ranked by Dec 2025 KSEI implied market cap (sec_num * price)."""
    bal_zip = KSEI_DIR / f"BalanceposEfek{dec2025_date_str}.zip"
    stat_zip = KSEI_DIR / f"StatisEfek{dec2025_date_str}.txt.zip"
    if not bal_zip.exists() or not stat_zip.exists():
        raise FileNotFoundError(f"Missing Dec 2025 KSEI ZIPs: {bal_zip}, {stat_zip}")

    with zipfile.ZipFile(bal_zip) as zf:
        bal_raw = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")
    bal_df = pl.read_csv(
        io.StringIO(bal_raw),
        separator="|",
        has_header=True,
        new_columns=BAL_COLS,
        schema_overrides={c: pl.Utf8 for c in BAL_COLS},
        truncate_ragged_lines=True,
        quote_char=None,
    )
    bal_eq = (
        bal_df.filter(pl.col("type").str.strip_chars() == "EQUITY")
        .select(
            pl.col("code").str.strip_chars().str.to_uppercase().alias("code"),
            pl.col("sec_num").str.strip_chars().cast(pl.Float64, strict=False).alias("sec_num"),
            pl.col("price").str.strip_chars().cast(pl.Float64, strict=False).alias("price"),
        )
        .filter(pl.col("sec_num").is_not_null() & (pl.col("sec_num") > 0) & pl.col("price").is_not_null() & (pl.col("price") > 0))
        .with_columns((pl.col("sec_num") * pl.col("price")).alias("mcap_idr"))
    )

    with zipfile.ZipFile(stat_zip) as zf:
        stat_raw = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")
    stat_df = pl.read_csv(
        io.StringIO(stat_raw),
        separator="|",
        has_header=True,
        infer_schema_length=0,
        truncate_ragged_lines=True,
        quote_char=None,
    )
    stat_eq = (
        stat_df.filter(pl.col("Type").str.strip_chars() == "EQUITY")
        .select(
            pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
            pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
            pl.col("Sector").str.strip_chars().alias("sector"),
        )
        .filter((pl.col("exchange") == "IDX") & (pl.col("sector") != ""))
        .unique(subset=["code"], keep="last")
    )

    ranked = (
        bal_eq.join(stat_eq, on="code", how="inner")
        .sort("mcap_idr", descending=True)
        .head(TOP_N)
    )
    return ranked["code"].to_list()


def _pull_yahoo_daily_tickers(client: httpx.Client, codes: list[str]) -> tuple[int, list[dict]]:
    """Pull daily OHLCV JSON from Yahoo Finance chart API for every {CODE}.JK constituent."""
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
        "top_n_target": len(codes),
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
        print(f"Missing/unavailable tickers: {', '.join(summary['missing_codes'])}")
    return ok_count, log_rows


def main() -> None:
    KSEI_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DAILY_DIR.mkdir(parents=True, exist_ok=True)
    FX_DIR.mkdir(parents=True, exist_ok=True)

    pulled_at = datetime.now(UTC).isoformat()
    pulled_files: list[dict] = []

    with httpx.Client(headers={"User-Agent": UA}, timeout=30.0, follow_redirects=True) as client:
        month_dates = _discover_ksei_dates(client)
        missing = [ym for ym in TARGET_MONTHS if ym not in month_dates]
        if missing:
            raise RuntimeError(f"Missing KSEI month-end dates: {missing}")

        ordered = [month_dates[ym] for ym in TARGET_MONTHS]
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
                raise RuntimeError(f"Failed to download valid ZIP {bal_url}")

            stat_url = f"{KSEI_STORAGE}/StatisEfek{ds}.txt.zip"
            stat_dest = KSEI_DIR / f"StatisEfek{ds}.txt.zip"
            if _download_zip(client, stat_url, stat_dest):
                stat_ok += 1
                pulled_files.append({"kind": "statis", "date": ds, "url": stat_url, "file": f"ksei/{stat_dest.name}"})
            else:
                raise RuntimeError(f"Failed to download valid ZIP {stat_url}")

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
        sources.append(jkse_src)

        fx_src = _pull_usdidr(client)
        sources.append(fx_src)

        top_codes = _extract_top200_dec2025_codes(ordered[0])
        print(f"Identified Top {len(top_codes)} IDX equities by Dec 2025 KSEI market cap; pulling daily Yahoo OHLCV...")
        yahoo_ok, _ = _pull_yahoo_daily_tickers(client, top_codes)
        sources.append(
            {
                "name": f"Yahoo Finance Daily OHLCV ({yahoo_ok}/{len(top_codes)} Top-200 IDX equities, {{CODE}}.JK, 2025-09-01–2026-11-30)",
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
        f"{yahoo_ok}/{len(top_codes)} Yahoo daily JSONs, USD/IDR FX, and {len(sources)} source entries into {RAW}"
    )


if __name__ == "__main__":
    main()
