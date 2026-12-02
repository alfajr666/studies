"""Network step for 2026-12-23-funding-basis-bybit-binance: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL you fetch in SOURCES so build.py can write them to the manifest.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from qlib.io_sources import get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

BYBIT = "https://api.bybit.com"
BINANCE_FAPI = "https://fapi.binance.com"

SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "BNBUSDT",
    "AVAXUSDT",
    "LINKUSDT",
]
BASIS_SYMBOLS = ["BTCUSDT", "ETHUSDT"]

# 12-month study window (UTC): 2025-12-01 00:00:00 -> 2026-11-30 23:59:59
WINDOW_START = datetime(2025, 12, 1, 0, 0, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)
# Pull 10 extra days prior to WINDOW_START for daily klines so 7-day rolling vol is warm on day 1.
KLINE_START = datetime(2025, 11, 21, 0, 0, 0, tzinfo=UTC)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def pull_bybit_funding(symbol: str, start: datetime, end: datetime) -> list[dict]:
    """Page backwards through Bybit v5 funding history (max 200 rows per call)."""
    rows: list[dict] = []
    start_ms = _ms(start)
    cursor_end = _ms(end)
    url = f"{BYBIT}/v5/market/funding/history"
    while True:
        raw = get(
            url,
            {"category": "linear", "symbol": symbol, "endTime": cursor_end, "limit": 200},
            cache=True,
            pause=0.15,
        )
        payload = json.loads(raw)
        if payload.get("retCode") != 0:
            raise RuntimeError(f"Bybit funding error for {symbol}: {payload}")
        lst = payload["result"]["list"]
        if not lst:
            break
        rows.extend(lst)
        oldest = min(int(x["fundingRateTimestamp"]) for x in lst)
        if oldest <= start_ms or len(lst) < 200:
            break
        cursor_end = oldest - 1
    # Deduplicate and sort ascending by timestamp
    dedup = {int(x["fundingRateTimestamp"]): x for x in rows if start_ms <= int(x["fundingRateTimestamp"]) <= _ms(end)}
    return [dedup[k] for k in sorted(dedup)]


def pull_binance_funding(symbol: str, start: datetime, end: datetime) -> list[dict]:
    """Page forwards through Binance USD-M funding rate history (max 1000 rows per call)."""
    rows: list[dict] = []
    cursor = _ms(start)
    end_ms = _ms(end)
    url = f"{BINANCE_FAPI}/fapi/v1/fundingRate"
    while cursor <= end_ms:
        raw = get(
            url,
            {"symbol": symbol, "startTime": cursor, "endTime": end_ms, "limit": 1000},
            cache=True,
            pause=0.15,
        )
        lst = json.loads(raw)
        if not isinstance(lst, list):
            raise RuntimeError(f"Binance funding error for {symbol}: {lst}")
        if not lst:
            break
        rows.extend(lst)
        newest = max(int(x["fundingTime"]) for x in lst)
        if len(lst) < 1000 or newest >= end_ms:
            break
        cursor = newest + 1
    # Keep within [start - 60s, end + 60s] to avoid clipping boundary settlements with ms jitter
    lo, hi = _ms(start) - 60_000, end_ms + 60_000
    dedup = {int(x["fundingTime"]): x for x in rows if lo <= int(x["fundingTime"]) <= hi}
    return [dedup[k] for k in sorted(dedup)]


def pull_bybit_daily(endpoint: str, symbol: str, start: datetime, end: datetime) -> list[list]:
    """Pull daily kline-style array from Bybit v5 (kline, index-price-kline, premium-index-price-kline)."""
    url = f"{BYBIT}/v5/market/{endpoint}"
    raw = get(
        url,
        {
            "category": "linear",
            "symbol": symbol,
            "interval": "D",
            "start": _ms(start),
            "end": _ms(end),
            "limit": 1000,
        },
        cache=True,
        pause=0.15,
    )
    payload = json.loads(raw)
    if payload.get("retCode") != 0:
        raise RuntimeError(f"Bybit {endpoint} error for {symbol}: {payload}")
    lst = payload["result"]["list"]
    return sorted(lst, key=lambda r: int(r[0]))


def pull_binance_daily(endpoint: str, symbol: str, start: datetime, end: datetime, *, use_pair: bool = False) -> list[list]:
    """Pull daily kline-style array from Binance USD-M (klines, indexPriceKlines, premiumIndexKlines)."""
    url = f"{BINANCE_FAPI}/fapi/v1/{endpoint}"
    key = "pair" if use_pair else "symbol"
    raw = get(
        url,
        {
            key: symbol,
            "interval": "1d",
            "startTime": _ms(start),
            "endTime": _ms(end),
            "limit": 1000,
        },
        cache=True,
        pause=0.15,
    )
    lst = json.loads(raw)
    if not isinstance(lst, list):
        raise RuntimeError(f"Binance {endpoint} error for {symbol}: {lst}")
    return sorted(lst, key=lambda r: int(r[0]))


def main() -> None:
    sources: list[dict] = []

    # 1. Funding rate histories for all 8 symbols on Bybit and Binance
    bybit_funding_all: dict[str, list[dict]] = {}
    binance_funding_all: dict[str, list[dict]] = {}

    for sym in SYMBOLS:
        print(f"Pulling funding: {sym} ...")
        bybit_funding_all[sym] = pull_bybit_funding(sym, WINDOW_START, WINDOW_END)
        binance_funding_all[sym] = pull_binance_funding(sym, WINDOW_START, WINDOW_END)
        print(f"  {sym}: Bybit={len(bybit_funding_all[sym])}, Binance={len(binance_funding_all[sym])}")

    (RAW / "bybit_funding.json").write_text(json.dumps(bybit_funding_all))
    sources.append(
        {
            "name": "Bybit v5 Linear Perpetual Funding Rate History (8 USDT perps)",
            "url": f"{BYBIT}/v5/market/funding/history",
            "retrieved_at": datetime.now(UTC).isoformat(),
            "terms_note": "Public Bybit v5 market data API; no authentication required.",
        }
    )

    (RAW / "binance_funding.json").write_text(json.dumps(binance_funding_all))
    sources.append(
        {
            "name": "Binance USD-M Futures Funding Rate History (8 USDT perps)",
            "url": f"{BINANCE_FAPI}/fapi/v1/fundingRate",
            "retrieved_at": datetime.now(UTC).isoformat(),
            "terms_note": "Public Binance USD-M Futures REST API; no authentication required.",
        }
    )

    # 2. Instrument / funding interval metadata snapshot
    bybit_inst = json.loads(
        get(f"{BYBIT}/v5/market/instruments-info", {"category": "linear", "limit": 1000}, cache=True, pause=0.15)
    )
    bybit_meta = {x["symbol"]: x for x in bybit_inst["result"]["list"] if x["symbol"] in SYMBOLS}
    (RAW / "bybit_instruments.json").write_text(json.dumps(bybit_meta, indent=2))

    binance_fi = json.loads(get(f"{BINANCE_FAPI}/fapi/v1/fundingInfo", cache=True, pause=0.15))
    binance_meta = {x["symbol"]: x for x in binance_fi if x["symbol"] in SYMBOLS}
    (RAW / "binance_funding_info.json").write_text(json.dumps(binance_meta, indent=2))

    # 3. Daily perp OHLCV, index price klines, and premium index klines for BTC & ETH
    bybit_daily: dict[str, dict[str, list[list]]] = {}
    binance_daily: dict[str, dict[str, list[list]]] = {}
    for sym in BASIS_SYMBOLS:
        print(f"Pulling daily klines & basis: {sym} ...")
        bybit_daily[sym] = {
            "perp": pull_bybit_daily("kline", sym, KLINE_START, WINDOW_END),
            "index": pull_bybit_daily("index-price-kline", sym, KLINE_START, WINDOW_END),
            "premium": pull_bybit_daily("premium-index-price-kline", sym, KLINE_START, WINDOW_END),
        }
        binance_daily[sym] = {
            "perp": pull_binance_daily("klines", sym, KLINE_START, WINDOW_END),
            "index": pull_binance_daily("indexPriceKlines", sym, KLINE_START, WINDOW_END, use_pair=True),
            "premium": pull_binance_daily("premiumIndexKlines", sym, KLINE_START, WINDOW_END),
        }
        print(
            f"  {sym}: Bybit daily={len(bybit_daily[sym]['perp'])}, "
            f"Binance daily={len(binance_daily[sym]['perp'])}"
        )

    (RAW / "bybit_daily.json").write_text(json.dumps(bybit_daily))
    sources.append(
        {
            "name": "Bybit v5 Daily Perp, Index & Premium Index Klines (BTCUSDT, ETHUSDT)",
            "url": f"{BYBIT}/v5/market/kline",
            "retrieved_at": datetime.now(UTC).isoformat(),
            "terms_note": "Public Bybit v5 market data API (kline, index-price-kline, premium-index-price-kline).",
        }
    )

    (RAW / "binance_daily.json").write_text(json.dumps(binance_daily))
    sources.append(
        {
            "name": "Binance USD-M Daily Perp, Index & Premium Index Klines (BTCUSDT, ETHUSDT)",
            "url": f"{BINANCE_FAPI}/fapi/v1/klines",
            "retrieved_at": datetime.now(UTC).isoformat(),
            "terms_note": "Public Binance USD-M Futures API (klines, indexPriceKlines, premiumIndexKlines).",
        }
    )

    (RAW / "sources.json").write_text(json.dumps(sources, indent=2))
    print(f"Done. Recorded {len(sources)} source entries in {RAW / 'sources.json'}")


if __name__ == "__main__":
    main()
