"""Network step for 2027-01-20-idx-liquidity-scorecard: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. KSEI monthly BalanceposEfekYYYYMMDD.zip (2025-12 & 2026-11)
  2. KSEI monthly StatisEfekYYYYMMDD.txt.zip (2025-12 & 2026-11)
  3. Yahoo Finance public chart API for IHSG benchmark (^JKSE, 2025-12-15 -> 2026-11-30)
  4. Yahoo Finance public chart API for daily OHLCV ({CODE}.JK, 2025-12-15 -> 2026-11-30)
     for ALL active IDX equity tickers in KSEI (2026-11-30) using bounded concurrency
     (ThreadPoolExecutor(max_workers=6)) and polite DelomiteResearch/0.1 UA.

Never touches Cloudflare-gated idx.co.id.
"""

from __future__ import annotations

import calendar
import io
import json
import random
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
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

# 2025-12-15 UTC -> 2026-12-01 UTC (ensures late-Dec 2025 prior close + full 2026-01-02..2026-11-30 WIB)
DAILY_PERIOD1 = "1765756800"
DAILY_PERIOD2 = "1796083200"

TARGET_MONTHS: list[tuple[int, int]] = [(2025, 12), (2026, 11)]

BAL_COLS = [
    "date_str", "code", "type", "sec_num", "price",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]

_THREAD_LOCAL = threading.local()


def _get_thread_client() -> httpx.Client:
    client = getattr(_THREAD_LOCAL, "client", None)
    if client is None:
        client = httpx.Client(headers={"User-Agent": UA}, timeout=25.0, follow_redirects=True)
        _THREAD_LOCAL.client = client
    return client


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
    """Discover exact month-end KSEI publication dates (YYYYMMDD) for 2025-12 and 2026-11."""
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
    if valid and n_bars > 180:
        return {
            "name": "Yahoo Finance IHSG (^JKSE) daily benchmark",
            "url": f"{YAHOO_JKSE_URL}?period1={params['period1']}&period2={params['period2']}&interval=1d",
            "retrieved_at": datetime.fromtimestamp(dest.stat().st_mtime, tz=UTC).isoformat(),
            "file": "yahoo/jkse_daily.json",
            "terms_note": "Public market data for non-commercial research; used for the 2026 IDX trading calendar.",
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
        "terms_note": "Public market data for non-commercial research; used for the 2026 IDX trading calendar.",
    }


def _extract_active_idx_equities(nov2026_date_str: str) -> list[str]:
    """Identify ALL active IDX equities as of 2026-11-30 from KSEI BalanceposEfek + StatisEfek."""
    bal_zip = KSEI_DIR / f"BalanceposEfek{nov2026_date_str}.zip"
    stat_zip = KSEI_DIR / f"StatisEfek{nov2026_date_str}.txt.zip"
    if not bal_zip.exists() or not stat_zip.exists():
        raise FileNotFoundError(f"Missing Nov 2026 KSEI ZIPs: {bal_zip}, {stat_zip}")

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
    bal_codes = set(
        bal_df.filter(pl.col("type").str.strip_chars() == "EQUITY")
        .select(
            pl.col("code").str.strip_chars().str.to_uppercase().alias("code"),
            pl.col("sec_num").str.strip_chars().cast(pl.Float64, strict=False).alias("sec_num"),
        )
        .filter(pl.col("sec_num").is_not_null() & (pl.col("sec_num") > 0))["code"]
        .to_list()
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
    stat_codes = set(
        stat_df.filter(pl.col("Type").str.strip_chars() == "EQUITY")
        .select(
            pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
            pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
        )
        .filter(pl.col("exchange") == "IDX")["code"]
        .to_list()
    )

    active = sorted(bal_codes & stat_codes)
    return active


def _pull_one_yahoo(code: str, params: dict[str, str]) -> dict:
    """Pull or verify cached Yahoo Finance daily OHLCV JSON for one {CODE}.JK ticker."""
    symbol = f"{code}.JK"
    dest = YAHOO_DAILY_DIR / f"{code}.json"

    valid, n_bars, d0, d1 = _is_valid_yahoo_json(dest)
    if valid:
        return {
            "code": code,
            "symbol": symbol,
            "status": "cached",
            "n_bars": n_bars,
            "first_date": d0,
            "last_date": d1,
            "error": None,
        }

    client = _get_thread_client()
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
                wait = 2.0 * (2**attempt) + random.uniform(0.2, 0.8)
                time.sleep(wait)
                err_msg = "HTTP 429"
                continue
            if resp.status_code >= 500:
                time.sleep(1.5 * (2**attempt))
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
            break
        except httpx.HTTPError as exc:
            err_msg = str(exc)
            time.sleep(1.5 * (2**attempt))

    time.sleep(0.08 + random.uniform(0.0, 0.06))
    return {
        "code": code,
        "symbol": symbol,
        "status": status,
        "n_bars": bar_count,
        "first_date": first_d,
        "last_date": last_d,
        "error": err_msg,
    }


def _pull_all_yahoo_daily(codes: list[str]) -> tuple[int, list[dict]]:
    """Pull daily OHLCV JSONs across all active KSEI IDX equities with bounded concurrency."""
    YAHOO_DAILY_DIR.mkdir(parents=True, exist_ok=True)
    params = {
        "period1": DAILY_PERIOD1,
        "period2": DAILY_PERIOD2,
        "interval": "1d",
        "events": "div,splits",
    }

    log_rows: list[dict] = []
    ok_count = 0
    cached_count = 0
    fetched_new = 0

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_pull_one_yahoo, code, params): code for code in codes}
        done_n = 0
        for fut in as_completed(futures):
            row = fut.result()
            log_rows.append(row)
            done_n += 1
            if row["status"] in ("ok", "cached"):
                ok_count += 1
                if row["status"] == "cached":
                    cached_count += 1
                else:
                    fetched_new += 1
            if done_n % 100 == 0 or done_n == len(codes):
                print(
                    f"  [{done_n}/{len(codes)}] ok={ok_count} "
                    f"(cached={cached_count}, newly_pulled={fetched_new})"
                )

    log_rows.sort(key=lambda r: r["code"])
    missing = [r["code"] for r in log_rows if r["status"] not in ("ok", "cached")]
    summary = {
        "pulled_at": datetime.now(UTC).isoformat(),
        "universe_target": len(codes),
        "succeeded": ok_count,
        "cached": cached_count,
        "newly_pulled": fetched_new,
        "missing_count": len(missing),
        "missing_codes": missing,
        "tickers": log_rows,
    }
    (YAHOO_DAILY_DIR / "pull_log.json").write_text(json.dumps(summary, indent=2))
    print(
        f"Yahoo daily OHLCV complete: {ok_count}/{len(codes)} tickers succeeded "
        f"({cached_count} cached, {fetched_new} newly pulled, {len(missing)} missing)"
    )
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
            raise RuntimeError(f"Missing KSEI month-end dates: {missing}")

        ordered = [month_dates[ym] for ym in TARGET_MONTHS]
        print(f"Found KSEI month-end dates: {ordered}")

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
                "name": f"KSEI Monthly Securities Ownership (BalanceposEfek: {ordered[0]} & {ordered[-1]})",
                "url": KSEI_OWNERSHIP_URL,
                "retrieved_at": pulled_at,
                "terms_note": "Public KSEI statistical download (storage/Download/BalanceposEfekYYYYMMDD.zip). Attribution to PT KSEI.",
            },
            {
                "name": f"KSEI Monthly Static Securities Data (StatisEfek: {ordered[0]} & {ordered[-1]})",
                "url": KSEI_STATIC_URL,
                "retrieved_at": pulled_at,
                "terms_note": "Public KSEI statistical download (storage/Download/StatisEfekYYYYMMDD.txt.zip). Attribution to PT KSEI.",
            },
        ]

        jkse_src = _pull_jkse(client)
        sources.append(jkse_src)

    active_codes = _extract_active_idx_equities(ordered[-1])
    print(f"Identified {len(active_codes)} active IDX equities in KSEI ({ordered[-1]}); pulling Yahoo daily OHLCV...")
    yahoo_ok, _ = _pull_all_yahoo_daily(active_codes)
    sources.append(
        {
            "name": f"Yahoo Finance Daily OHLCV ({yahoo_ok}/{len(active_codes)} active IDX equities, {{CODE}}.JK, 2025-12-15–2026-11-30)",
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
        f"{yahoo_ok}/{len(active_codes)} Yahoo daily JSONs into {RAW}"
    )


if __name__ == "__main__":
    main()
