"""Public crypto venue endpoints (no keys). For pull.py and tools/ only.

NOTE: endpoints follow Bybit v5 and Binance USDⓈ-M public REST docs. Untested from
this scaffold's build environment — verify during data recon (plan section 3).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import polars as pl

from .io_sources import get

BYBIT = "https://api.bybit.com"
BINANCE_FAPI = "https://fapi.binance.com"


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=dt.tzinfo or UTC).timestamp() * 1000)


def bybit_funding(symbol: str, start: datetime, end: datetime, category: str = "linear") -> pl.DataFrame:
    """Funding history, paging backwards from `end` (Bybit returns newest first, max 200)."""
    rows, cursor_end = [], _ms(end)
    while True:
        raw = get(f"{BYBIT}/v5/market/funding/history",
                  {"category": category, "symbol": symbol, "endTime": cursor_end, "limit": 200}, cache=False)
        lst = json.loads(raw)["result"]["list"]
        if not lst:
            break
        rows += lst
        oldest = min(int(x["fundingRateTimestamp"]) for x in lst)
        if oldest <= _ms(start) or len(lst) < 200:
            break
        cursor_end = oldest - 1
    df = pl.DataFrame(rows).select(
        pl.col("fundingRateTimestamp").cast(pl.Int64).alias("ts_ms"),
        pl.col("fundingRate").cast(pl.Float64).alias("rate"),
    )
    return _finish(df, "bybit", symbol, start, end)


def binance_funding(symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
    """Funding history, paging forwards from `start` (max 1000 per call)."""
    rows, cursor = [], _ms(start)
    while cursor < _ms(end):
        raw = get(f"{BINANCE_FAPI}/fapi/v1/fundingRate",
                  {"symbol": symbol, "startTime": cursor, "endTime": _ms(end), "limit": 1000}, cache=False)
        lst = json.loads(raw)
        if not lst:
            break
        rows += lst
        cursor = max(int(x["fundingTime"]) for x in lst) + 1
        if len(lst) < 1000:
            break
    df = pl.DataFrame(rows).select(
        pl.col("fundingTime").cast(pl.Int64).alias("ts_ms"),
        pl.col("fundingRate").cast(pl.Float64).alias("rate"),
    )
    return _finish(df, "binance", symbol, start, end)


def _finish(df: pl.DataFrame, venue: str, symbol: str, start: datetime, end: datetime) -> pl.DataFrame:
    return (
        df.with_columns(
            pl.from_epoch("ts_ms", time_unit="ms").dt.replace_time_zone("UTC").alias("ts"),
            pl.lit(venue).alias("venue"),
            pl.lit(symbol).alias("symbol"),
        )
        .filter(pl.col("ts").is_between(start.replace(tzinfo=UTC), end.replace(tzinfo=UTC)))
        .unique("ts_ms")
        .sort("ts")
        .select(["ts", "venue", "symbol", "rate"])
    )


_BINANCE_LIMITS = (5, 10, 20, 50, 100, 500, 1000)


def _binance_limit(depth: int) -> int:
    for lim in _BINANCE_LIMITS:
        if lim >= depth:
            return lim
    return 1000


def orderbook_snapshot(venue: str, symbol: str, depth: int = 500) -> dict:
    """One L2 snapshot: {'ts','venue','symbol','bids':[[p,q]...],'asks':[[p,q]...]}."""
    now = datetime.now(UTC)
    if venue == "bybit":
        raw = json.loads(get(f"{BYBIT}/v5/market/orderbook",
                             {"category": "linear", "symbol": symbol, "limit": min(depth, 500)}, cache=False, pause=0.1))
        r = raw["result"]
        bids, asks = r["b"], r["a"]
    elif venue == "binance":
        raw = json.loads(get(f"{BINANCE_FAPI}/fapi/v1/depth",
                             {"symbol": symbol, "limit": _binance_limit(depth)}, cache=False, pause=0.1))
        bids, asks = raw["bids"], raw["asks"]
    else:
        raise ValueError(venue)
    return {
        "ts": now.isoformat(),
        "venue": venue,
        "symbol": symbol,
        "bids": [[float(p), float(q)] for p, q in bids],
        "asks": [[float(p), float(q)] for p, q in asks],
    }


BANDS_BPS = (10, 25, 50, 100, 200)


def summarize_book(snap: dict, bands_bps=BANDS_BPS) -> dict:
    """Compress a snapshot into mid, spread and USD depth per side within each band."""
    bb, ba = snap["bids"][0][0], snap["asks"][0][0]
    mid = (bb + ba) / 2
    out = {"ts": snap["ts"], "venue": snap["venue"], "symbol": snap["symbol"],
           "mid": mid, "spread_bps": (ba - bb) / mid * 1e4}
    for b in bands_bps:
        lo, hi = mid * (1 - b / 1e4), mid * (1 + b / 1e4)
        out[f"bid_usd_{b}"] = sum(p * q for p, q in snap["bids"] if p >= lo)
        out[f"ask_usd_{b}"] = sum(p * q for p, q in snap["asks"] if p <= hi)
    return out


def walk_book(prices: list[float], qtys: list[float], order_usd: float, mid: float) -> dict:
    """Fill a market order of `order_usd` against levels sorted best-first.

    Returns vwap, slippage_bps vs mid (always positive = cost), levels used, and
    filled_usd (< order_usd if the book runs out).
    """
    remaining, cost, qty_filled, used = order_usd, 0.0, 0.0, 0
    for p, q in zip(prices, qtys, strict=False):
        if remaining <= 0:
            break
        take_usd = min(remaining, p * q)
        qty_filled += take_usd / p
        cost += take_usd
        remaining -= take_usd
        used += 1
    if qty_filled == 0:
        return {"vwap": float("nan"), "slippage_bps": float("nan"), "levels": 0, "filled_usd": 0.0}
    vwap = cost / qty_filled
    return {"vwap": vwap, "slippage_bps": abs(vwap - mid) / mid * 1e4, "levels": used, "filled_usd": cost}
