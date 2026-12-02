"""Network step for 2027-01-04-listing-readiness-scorecard: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads 14 full UTC days (2026-11-17 -> 2026-11-30) of Binance Vision USD-M
`bookDepth` snapshots (~25s cadence, +/-1% to +/-5% bands) and monthly 1h klines
for 50 active USDT perpetuals, plus Binance/Bybit ticker snapshots for cross-venue
volume and spread context.
"""

from __future__ import annotations

import json
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from qlib.io_sources import UA, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
BOOK_DIR = RAW / "bookDepth"
KLINE_DIR = RAW / "klines"
RAW.mkdir(parents=True, exist_ok=True)
BOOK_DIR.mkdir(parents=True, exist_ok=True)
KLINE_DIR.mkdir(parents=True, exist_ok=True)

VISION = "https://data.binance.vision/data/futures/um"
BINANCE_FAPI = "https://fapi.binance.com"
BYBIT_API = "https://api.bybit.com"

WINDOW_START = date(2026, 11, 17)
WINDOW_END = date(2026, 11, 30)
DATES = [WINDOW_START + timedelta(days=i) for i in range((WINDOW_END - WINDOW_START).days + 1)]
KLINE_MONTH = "2026-11"
TARGET_UNIVERSE = 50
MAX_WORKERS = 8

# Curated 62-symbol candidate pool spanning mega caps, large/mid L1s, DeFi/L2, AI/infra, and memes/high-beta alts.
CANDIDATES: list[tuple[str, str]] = [
    # Mega caps / Majors (6)
    ("BTCUSDT", "Major"),
    ("ETHUSDT", "Major"),
    ("SOLUSDT", "Major"),
    ("XRPUSDT", "Major"),
    ("BNBUSDT", "Major"),
    ("DOGEUSDT", "Meme"),
    # L1 / Infra (18)
    ("ADAUSDT", "L1/Infra"),
    ("AVAXUSDT", "L1/Infra"),
    ("SUIUSDT", "L1/Infra"),
    ("TRXUSDT", "L1/Infra"),
    ("LTCUSDT", "L1/Infra"),
    ("TONUSDT", "L1/Infra"),
    ("DOTUSDT", "L1/Infra"),
    ("NEARUSDT", "L1/Infra"),
    ("HBARUSDT", "L1/Infra"),
    ("BCHUSDT", "L1/Infra"),
    ("XLMUSDT", "L1/Infra"),
    ("ETCUSDT", "L1/Infra"),
    ("ICPUSDT", "L1/Infra"),
    ("APTUSDT", "L1/Infra"),
    ("ATOMUSDT", "L1/Infra"),
    ("ALGOUSDT", "L1/Infra"),
    ("SEIUSDT", "L1/Infra"),
    ("INJUSDT", "L1/Infra"),
    # DeFi / L2 (14)
    ("LINKUSDT", "DeFi/L2"),
    ("UNIUSDT", "DeFi/L2"),
    ("AAVEUSDT", "DeFi/L2"),
    ("ARBUSDT", "DeFi/L2"),
    ("OPUSDT", "DeFi/L2"),
    ("ENAUSDT", "DeFi/L2"),
    ("PENDLEUSDT", "DeFi/L2"),
    ("ONDOUSDT", "DeFi/L2"),
    ("LDOUSDT", "DeFi/L2"),
    ("CRVUSDT", "DeFi/L2"),
    ("JUPUSDT", "DeFi/L2"),
    ("DYDXUSDT", "DeFi/L2"),
    ("ENSUSDT", "DeFi/L2"),
    ("CAKEUSDT", "DeFi/L2"),
    # AI / Compute / Modular (8)
    ("TAOUSDT", "AI/Modular"),
    ("RENDERUSDT", "AI/Modular"),
    ("TIAUSDT", "AI/Modular"),
    ("FETUSDT", "AI/Modular"),
    ("WLDUSDT", "AI/Modular"),
    ("PYTHUSDT", "AI/Modular"),
    ("STRKUSDT", "AI/Modular"),
    ("GRTUSDT", "AI/Modular"),
    # Memes / High-Beta / Gaming (14)
    ("1000PEPEUSDT", "Meme"),
    ("1000SHIBUSDT", "Meme"),
    ("WIFUSDT", "Meme"),
    ("1000BONKUSDT", "Meme"),
    ("1000FLOKIUSDT", "Meme"),
    ("PENGUUSDT", "Meme"),
    ("ORDIUSDT", "Meme"),
    ("GALAUSDT", "Gaming/Alt"),
    ("SANDUSDT", "Gaming/Alt"),
    ("AXSUSDT", "Gaming/Alt"),
    ("FILUSDT", "L1/Infra"),
    ("STXUSDT", "L1/Infra"),
    ("ZECUSDT", "L1/Infra"),
    ("CHZUSDT", "Gaming/Alt"),
    ("IMXUSDT", "Gaming/Alt"),
    ("RUNEUSDT", "DeFi/L2"),
]


def _book_url(sym: str, d: date) -> str:
    ds = d.isoformat()
    return f"{VISION}/daily/bookDepth/{sym}/{sym}-bookDepth-{ds}.zip"


def _kline_url(sym: str) -> str:
    return f"{VISION}/monthly/klines/{sym}/1h/{sym}-1h-{KLINE_MONTH}.zip"


def _head_ok(client: httpx.Client, url: str) -> bool:
    for attempt in range(3):
        try:
            r = client.head(url, timeout=15.0)
            if r.status_code == 200:
                return True
            if r.status_code == 404:
                return False
        except httpx.HTTPError:
            pass
        time.sleep(0.5 * (attempt + 1))
    return False


def _download_zip(client: httpx.Client, url: str, dest: Path) -> tuple[str, bool, str]:
    """Download a ZIP file with retries if not already cached and valid on disk."""
    if dest.exists() and dest.stat().st_size > 100 and zipfile.is_zipfile(dest):
        return (dest.name, True, "cached")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".zip.tmp")
    last_err = ""
    for attempt in range(4):
        try:
            r = client.get(url, timeout=45.0)
            if r.status_code == 404:
                return (dest.name, False, "404")
            r.raise_for_status()
            tmp.write_bytes(r.content)
            if zipfile.is_zipfile(tmp):
                tmp.replace(dest)
                return (dest.name, True, "downloaded")
            last_err = "invalid zip"
        except httpx.HTTPError as e:
            last_err = str(e)
        time.sleep(0.75 * (attempt + 1))
    if tmp.exists():
        tmp.unlink()
    return (dest.name, False, last_err)


def main() -> None:
    sources: list[dict] = []

    # 1. Fetch Binance exchangeInfo + 24h ticker snapshot and Bybit linear tickers
    print("Fetching Binance exchangeInfo & 24h tickers...")
    ex_info = json.loads(get(f"{BINANCE_FAPI}/fapi/v1/exchangeInfo", cache=True, pause=0.2))
    active_perps = {
        s["symbol"]: s
        for s in ex_info["symbols"]
        if s.get("contractType") == "PERPETUAL" and s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT"
    }
    bn_tickers_raw = json.loads(get(f"{BINANCE_FAPI}/fapi/v1/ticker/24hr", cache=True, pause=0.2))
    bn_tickers = {t["symbol"]: t for t in bn_tickers_raw if t["symbol"] in active_perps}

    print("Fetching Bybit v5 linear tickers for cross-venue volume/spread context...")
    bybit_raw = json.loads(
        get(f"{BYBIT_API}/v5/market/tickers", {"category": "linear"}, cache=True, pause=0.2)
    )
    if bybit_raw.get("retCode") != 0:
        raise RuntimeError(f"Bybit tickers error: {bybit_raw}")
    bybit_tickers = {t["symbol"]: t for t in bybit_raw["result"]["list"]}

    # 2. Screen candidate symbols against Binance Vision availability (start, mid, end bookDepth + 1h klines)
    active_candidates = [(sym, sector) for sym, sector in CANDIDATES if sym in active_perps]
    print(f"Screening {len(active_candidates)} active perpetual candidates on data.binance.vision...")

    check_dates = [WINDOW_START, WINDOW_START + timedelta(days=7), WINDOW_END]
    available: dict[str, bool] = {}

    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True) as client:
        def _probe(sym: str) -> tuple[str, bool]:
            if not _head_ok(client, _kline_url(sym)):
                return sym, False
            for d in check_dates:
                if not _head_ok(client, _book_url(sym, d)):
                    return sym, False
            return sym, True

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futs = [pool.submit(_probe, sym) for sym, _ in active_candidates]
            for fut in as_completed(futs):
                sym, ok = fut.result()
                available[sym] = ok

    selected = [(sym, sector) for sym, sector in active_candidates if available.get(sym)][:TARGET_UNIVERSE]
    skipped = [sym for sym, _ in active_candidates if not available.get(sym)]
    print(f"Selected {len(selected)} symbols (skipped {len(skipped)}: {skipped[:10]})")

    if len(selected) < 40:
        raise RuntimeError(f"Too few verified symbols ({len(selected)}); aborting.")

    # Save filtered Binance & Bybit ticker snapshots for the selected universe
    selected_syms = [s for s, _ in selected]
    (RAW / "binance_tickers_24h.json").write_text(
        json.dumps({s: bn_tickers[s] for s in selected_syms if s in bn_tickers}, indent=2)
    )
    (RAW / "bybit_tickers_24h.json").write_text(
        json.dumps({s: bybit_tickers[s] for s in selected_syms if s in bybit_tickers}, indent=2)
    )

    # 3. Concurrent download of all 14 daily bookDepth ZIPs + monthly 1h klines ZIP per selected symbol
    jobs: list[tuple[str, str, Path]] = []
    for sym, _ in selected:
        jobs.append((sym, _kline_url(sym), KLINE_DIR / f"{sym}-1h-{KLINE_MONTH}.zip"))
        for d in DATES:
            jobs.append((sym, _book_url(sym, d), BOOK_DIR / sym / f"{sym}-bookDepth-{d.isoformat()}.zip"))

    print(f"Downloading {len(jobs)} ZIP archives ({len(selected)} symbols x 14 bookDepth + 1 klines) with {MAX_WORKERS} workers...")
    ok_count = 0
    cached_count = 0
    failures: list[tuple[str, str, str]] = []

    t0 = time.monotonic()
    with httpx.Client(
        headers={"User-Agent": UA},
        follow_redirects=True,
        limits=httpx.Limits(max_connections=MAX_WORKERS + 4, max_keepalive_connections=MAX_WORKERS),
    ) as client:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            fut_map = {pool.submit(_download_zip, client, url, dest): (sym, url, dest) for sym, url, dest in jobs}
            for i, fut in enumerate(as_completed(fut_map), start=1):
                sym, url, dest = fut_map[fut]
                _, ok, status = fut.result()
                if ok:
                    ok_count += 1
                    if status == "cached":
                        cached_count += 1
                else:
                    failures.append((sym, dest.name, status))
                if i % 100 == 0 or i == len(jobs):
                    elapsed = time.monotonic() - t0
                    print(f"  Progress: {i}/{len(jobs)} ({ok_count} ok, {len(failures)} failed) in {elapsed:.1f}s")

    if failures:
        print(f"WARNING: {len(failures)} files failed to download:")
        for sym, fname, st in failures[:20]:
            print(f"  {sym} {fname}: {st}")

    # Record per-symbol file coverage so build.py can verify completeness transparently
    universe_meta = []
    for sym, sector in selected:
        days_present = sum(
            1 for d in DATES if (BOOK_DIR / sym / f"{sym}-bookDepth-{d.isoformat()}.zip").exists()
        )
        kline_present = (KLINE_DIR / f"{sym}-1h-{KLINE_MONTH}.zip").exists()
        universe_meta.append(
            {
                "symbol": sym,
                "sector": sector,
                "book_days_downloaded": days_present,
                "book_days_expected": len(DATES),
                "kline_present": kline_present,
                "has_bybit_ticker": sym in bybit_tickers,
            }
        )

    (RAW / "universe.json").write_text(json.dumps(universe_meta, indent=2))

    now_iso = datetime.now(UTC).isoformat()
    sources.extend(
        [
            {
                "name": f"Binance Vision USD-M Daily bookDepth ({len(selected)} USDT perps, 2026-11-17 to 2026-11-30)",
                "url": f"{VISION}/daily/bookDepth/",
                "retrieved_at": now_iso,
                "terms_note": "Public Binance Vision historical market data archive (ZIP CSV, +/-1% to +/-5% cumulative book depth).",
            },
            {
                "name": f"Binance Vision USD-M Monthly 1h Klines ({len(selected)} USDT perps, 2026-11)",
                "url": f"{VISION}/monthly/klines/",
                "retrieved_at": now_iso,
                "terms_note": "Public Binance Vision historical 1h OHLCV & quote volume archive.",
            },
            {
                "name": "Binance USD-M Futures Exchange Info & 24h Ticker Snapshot",
                "url": f"{BINANCE_FAPI}/fapi/v1/ticker/24hr",
                "retrieved_at": now_iso,
                "terms_note": "Public Binance USD-M Futures REST API; used for active perpetual contract verification.",
            },
            {
                "name": "Bybit v5 Linear Perpetual Ticker Snapshot (cross-venue volume & BBO spread context)",
                "url": f"{BYBIT_API}/v5/market/tickers?category=linear",
                "retrieved_at": now_iso,
                "terms_note": "Public Bybit v5 market data API; point-in-time cross-venue volume and top-of-book spread context.",
            },
        ]
    )
    (RAW / "sources.json").write_text(json.dumps(sources, indent=2))
    print(
        f"Done in {time.monotonic() - t0:.1f}s. "
        f"Downloaded/verified {ok_count}/{len(jobs)} ZIPs ({cached_count} cached), "
        f"Bybit overlap: {sum(1 for u in universe_meta if u['has_bybit_ticker'])}/{len(universe_meta)}."
    )


if __name__ == "__main__":
    main()
