"""Offline transformation step for 2027-01-04-listing-readiness-scorecard.

Reads ONLY local files from data/raw/ (zero network calls), computes 14-day
orderbook liquidity, piecewise-linear market-order slippage, UTC session depth
profiles, shock resilience (|1h return| >= 1%), composite Listing Readiness
Scores, and 4 alternative weight-scheme sensitivities.

Outputs frozen Parquet + CSV tables, data/frozen/manifest.json, and
figures/hero.png (1200x630).
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
from PIL import Image, ImageDraw, ImageFont

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
BOOK_DIR = RAW / "bookDepth"
KLINE_DIR = RAW / "klines"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-01-04-listing-readiness-scorecard"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2026, 11, 17)
WINDOW_END = date(2026, 11, 30)
DATES = [WINDOW_START + timedelta(days=i) for i in range((WINDOW_END - WINDOW_START).days + 1)]
KLINE_MONTH = "2026-11"

BANDS_PCT = (0.2, 1.0, 2.0, 3.0, 4.0, 5.0)
BANDS_BPS = np.array([0.0, 20.0, 100.0, 200.0, 300.0, 400.0, 500.0], dtype=np.float64)
ORDER_SIZES_USD = (50_000, 250_000, 1_000_000, 5_000_000)
SHOCK_RET_THRESH = 0.01  # |1h return| >= 1.0%

# Published baseline weights & 4 sensitivity schemes
WEIGHT_SCHEMES: dict[str, dict[str, float]] = {
    "Baseline": {
        "depth": 0.30,
        "execution": 0.25,
        "stability": 0.20,
        "resilience": 0.15,
        "vol_depth": 0.10,
    },
    "Equal": {
        "depth": 0.20,
        "execution": 0.20,
        "stability": 0.20,
        "resilience": 0.20,
        "vol_depth": 0.20,
    },
    "Depth-Heavy": {
        "depth": 0.50,
        "execution": 0.20,
        "stability": 0.10,
        "resilience": 0.10,
        "vol_depth": 0.10,
    },
    "Resilience-Heavy": {
        "depth": 0.15,
        "execution": 0.15,
        "stability": 0.30,
        "resilience": 0.30,
        "vol_depth": 0.10,
    },
    "Execution-Heavy": {
        "depth": 0.20,
        "execution": 0.45,
        "stability": 0.15,
        "resilience": 0.10,
        "vol_depth": 0.10,
    },
}

# Published listing committee tier thresholds (applied to Baseline score + hard depth/slippage guardrails)
READY_SCORE_MIN = 60.0                 # >= +0.50 SD composite z-score
READY_THINNER_DEPTH_MIN = 1_500_000.0  # $1.5M thinner-side +/-2% depth
READY_SLIP_250K_MAX = 25.0             # <= 25 bps VWAP slippage on a $250k market order

COND_SCORE_MIN = 42.0                  # >= -0.40 SD composite z-score
COND_THINNER_DEPTH_MIN = 400_000.0     # $400k thinner-side +/-2% depth
COND_SLIP_250K_MAX = 75.0              # <= 75 bps VWAP slippage on a $250k market order


def _vectorized_slippage_bps(cum_notional: np.ndarray, order_size_usd: float) -> tuple[np.ndarray, np.ndarray]:
    """Piecewise-linear VWAP market-order slippage (bps from mid) across cumulative depth shells.

    Parameters
    ----------
    cum_notional : ndarray of shape (N, 6)
        Cumulative resting USD notional at [20, 100, 200, 300, 400, 500] bps from mid.
    order_size_usd : float
        Notional USD size of the market order on one side of the book.

    Returns
    -------
    slip_bps : ndarray of shape (N,)
        VWAP slippage in bps (capped at 1000 bps if order overflows +/-5%).
    exhausted : ndarray of shape (N,), bool
        True where order_size_usd > cumulative notional within +/-5%.
    """
    n = cum_notional.shape[0]
    # Ensure non-negative and monotonically non-decreasing cumulative notional across shells
    c = np.maximum(np.nan_to_num(cum_notional, nan=0.0), 0.0)
    c = np.maximum.accumulate(c, axis=1)

    c_pad = np.zeros((n, 7), dtype=np.float64)
    c_pad[:, 1:] = c
    dc = np.diff(c_pad, axis=1)  # (N, 6) incremental liquidity in each shell

    rem = np.full(n, float(order_size_usd), dtype=np.float64)
    weighted_bps = np.zeros(n, dtype=np.float64)

    for k in range(6):
        p_lo = BANDS_BPS[k]
        p_hi = BANDS_BPS[k + 1]
        cap = dc[:, k]
        fill = np.minimum(rem, cap)
        # Uniform density within shell [p_lo, p_hi]: average distance = p_lo + 0.5*(p_hi - p_lo)*(fill / cap)
        frac = np.divide(fill, cap, out=np.zeros_like(fill), where=cap > 0.0)
        avg_p = p_lo + 0.5 * (p_hi - p_lo) * frac
        weighted_bps += fill * avg_p
        rem -= fill

    exhausted = rem > 1e-6
    if np.any(exhausted):
        # Extrapolate unfilled overflow linearly at outer-band marginal density (3%-5% or overall 0%-5%),
        # capped conservatively at 1,000 bps (10%) to avoid unbounded infinities on near-empty tails.
        outer_density = np.maximum.reduce(
            [
                (c[:, 5] - c[:, 3]) / 200.0,
                c[:, 5] / 500.0,
                np.ones(n, dtype=np.float64),
            ]
        )
        over_avg = np.minimum(500.0 + 0.5 * (rem / outer_density), 1000.0)
        weighted_bps += np.where(exhausted, rem * over_avg, 0.0)

    slip_bps = np.minimum(weighted_bps / float(order_size_usd), 1000.0)
    return slip_bps, exhausted


def _load_symbol_klines(sym: str) -> pl.DataFrame:
    """Read 2026-11 monthly 1h klines ZIP and slice exact 14-day UTC window."""
    kz = KLINE_DIR / f"{sym}-1h-{KLINE_MONTH}.zip"
    with zipfile.ZipFile(kz) as zf:
        raw_bytes = zf.read(zf.namelist()[0])
    df = pl.read_csv(io.BytesIO(raw_bytes))
    start_ms = int(datetime(2026, 11, 17, 0, 0, 0).timestamp() * 1000)
    # Use UTC epoch explicitly via Polars datetime to avoid host timezone ambiguity
    df = (
        df.with_columns(
            pl.from_epoch(pl.col("open_time"), time_unit="ms").dt.replace_time_zone("UTC").alias("ts_hour"),
            pl.col("open").cast(pl.Float64),
            pl.col("high").cast(pl.Float64),
            pl.col("low").cast(pl.Float64),
            pl.col("close").cast(pl.Float64),
            pl.col("quote_volume").cast(pl.Float64),
        )
        .filter(
            (pl.col("ts_hour").dt.date() >= WINDOW_START) & (pl.col("ts_hour").dt.date() <= WINDOW_END)
        )
        .sort("ts_hour")
        .with_columns(
            ((pl.col("close") - pl.col("open")) / pl.col("open")).alias("ret_1h"),
            ((pl.col("high") - pl.col("low")) / pl.col("open")).alias("range_1h"),
            (pl.col("close") / pl.col("close").shift(1)).log().alias("log_ret_1h"),
        )
        .with_columns(
            (pl.col("ret_1h").abs() >= SHOCK_RET_THRESH).alias("is_shock"),
            pl.col("ts_hour").dt.date().alias("date"),
            pl.col("ts_hour").dt.hour().alias("utc_hour"),
        )
    )
    _ = start_ms
    return df


def _process_symbol(args: tuple[str, str]) -> dict:
    """Parse all 14 daily bookDepth ZIPs + 1h klines for one symbol and compute all metrics."""
    sym, sector = args

    # 1. Load 14 daily bookDepth ZIPs
    frames: list[pl.DataFrame] = []
    days_loaded = 0
    for d in DATES:
        bz = BOOK_DIR / sym / f"{sym}-bookDepth-{d.isoformat()}.zip"
        if not bz.exists():
            continue
        with zipfile.ZipFile(bz) as zf:
            raw_bytes = zf.read(zf.namelist()[0])
        day_df = pl.read_csv(
            io.BytesIO(raw_bytes),
            schema_overrides={"timestamp": pl.Utf8, "percentage": pl.Float64, "depth": pl.Float64, "notional": pl.Float64},
        )
        frames.append(day_df)
        days_loaded += 1

    book_long = pl.concat(frames, rechunk=True)
    # Standardize percentage band key and pivot to 1 row per snapshot timestamp
    band_map = {
        -5.0: "b5",
        -4.0: "b4",
        -3.0: "b3",
        -2.0: "b2",
        -1.0: "b1",
        -0.2: "b02",
        0.2: "a02",
        1.0: "a1",
        2.0: "a2",
        3.0: "a3",
        4.0: "a4",
        5.0: "a5",
    }
    book_long = book_long.with_columns(
        pl.col("percentage").round(2).replace_strict(band_map, default=None).alias("band")
    ).filter(pl.col("band").is_not_null())

    wide = (
        book_long.pivot(on="band", index="timestamp", values="notional", aggregate_function="first")
        .with_columns(
            pl.col("timestamp").str.to_datetime("%Y-%m-%d %H:%M:%S", time_zone="UTC").alias("ts")
        )
        .sort("ts")
    )

    expected_cols = ["b02", "b1", "b2", "b3", "b4", "b5", "a02", "a1", "a2", "a3", "a4", "a5"]
    for c in expected_cols:
        if c not in wide.columns:
            wide = wide.with_columns(pl.lit(0.0).alias(c))
    wide = wide.with_columns([pl.col(c).fill_null(0.0).cast(pl.Float64) for c in expected_cols])

    wide = wide.with_columns(
        (pl.col("b02") + pl.col("a02")).alias("d02"),
        (pl.col("b1") + pl.col("a1")).alias("d1"),
        (pl.col("b2") + pl.col("a2")).alias("d2"),
        (pl.col("b5") + pl.col("a5")).alias("d5"),
        pl.min_horizontal("b1", "a1").alias("d1_min"),
        pl.min_horizontal("b2", "a2").alias("d2_min"),
        pl.min_horizontal("b5", "a5").alias("d5_min"),
        ((pl.col("b2") - pl.col("a2")).abs() / pl.max_horizontal(pl.col("b2") + pl.col("a2"), pl.lit(1.0))).alias(
            "imbalance_2pct"
        ),
        pl.col("ts").dt.truncate("1h").alias("ts_hour"),
        pl.col("ts").dt.date().alias("date"),
        pl.col("ts").dt.hour().alias("utc_hour"),
    )

    n_snapshots = wide.height
    expected_snapshots = 14 * 2880  # 40,320 at 30-second cadence
    coverage_pct = min(100.0 * n_snapshots / expected_snapshots, 100.0)

    # 2. Vectorized market-order slippage across all snapshots (bid side + ask side)
    bid_mat = wide.select(["b02", "b1", "b2", "b3", "b4", "b5"]).to_numpy()
    ask_mat = wide.select(["a02", "a1", "a2", "a3", "a4", "a5"]).to_numpy()

    slip_stats: dict[int, dict[str, float]] = {}
    for q in ORDER_SIZES_USD:
        s_sell, ex_sell = _vectorized_slippage_bps(bid_mat, float(q))
        s_buy, ex_buy = _vectorized_slippage_bps(ask_mat, float(q))
        s_sym = 0.5 * (s_sell + s_buy)
        s_worst = np.maximum(s_sell, s_buy)
        ex_any = ex_sell | ex_buy
        slip_stats[q] = {
            "median_bps": float(np.median(s_sym)),
            "p95_bps": float(np.quantile(s_sym, 0.95)),
            "worst_side_median_bps": float(np.median(s_worst)),
            "exhaust_5pct_share": float(np.mean(ex_any) * 100.0),
        }

    # 3. Depth summary & stability metrics
    d2_arr = wide["d2"].to_numpy()
    d2_median = float(np.median(d2_arr))
    d2_mean = float(np.mean(d2_arr))
    d2_std = float(np.std(d2_arr, ddof=1))
    d2_cv = float(d2_std / d2_mean) if d2_mean > 0 else float("nan")
    d2_p05 = float(np.quantile(d2_arr, 0.05))
    d2_p95 = float(np.quantile(d2_arr, 0.95))
    d2_p05_ratio = float(d2_p05 / d2_median) if d2_median > 0 else float("nan")

    # 4. Hourly klines, volume, realized volatility, Amihud, and shock resilience (H3)
    kl = _load_symbol_klines(sym)
    hourly_book = wide.group_by("ts_hour").agg(
        pl.col("d2").median().alias("hour_d2_med"),
        pl.col("d2").quantile(0.10).alias("hour_d2_p10"),
        pl.col("d2_min").median().alias("hour_d2_min_med"),
    )
    hourly = kl.join(hourly_book, on="ts_hour", how="inner").sort("ts_hour")

    calm = hourly.filter(~pl.col("is_shock"))
    shock = hourly.filter(pl.col("is_shock"))
    n_hours_total = hourly.height
    n_shock_hours = shock.height

    calm_d2_med = float(calm["hour_d2_med"].median()) if calm.height > 0 else d2_median
    shock_d2_med = float(shock["hour_d2_med"].median()) if shock.height > 0 else calm_d2_med
    shock_d2_p10 = float(shock["hour_d2_p10"].median()) if shock.height > 0 else calm_d2_med

    shock_depth_change_pct = 100.0 * (shock_d2_med / calm_d2_med - 1.0) if calm_d2_med > 0 else 0.0
    shock_trough_change_pct = 100.0 * (shock_d2_p10 / calm_d2_med - 1.0) if calm_d2_med > 0 else 0.0

    # Post-shock recovery: compare hour h+1 (when h was a shock and h+1 is calm) to calm median
    hourly_rec = hourly.with_columns(pl.col("is_shock").shift(1).fill_null(False).alias("prev_was_shock"))
    rec_rows = hourly_rec.filter(pl.col("prev_was_shock") & (~pl.col("is_shock")))
    post_shock_change_pct = (
        100.0 * (float(rec_rows["hour_d2_med"].median()) / calm_d2_med - 1.0)
        if rec_rows.height > 0 and calm_d2_med > 0
        else 0.0
    )

    total_vol_14d = float(kl["quote_volume"].sum())
    mean_daily_vol_usd = total_vol_14d / 14.0
    vol_to_depth_2pct = mean_daily_vol_usd / d2_median if d2_median > 0 else float("nan")

    log_rets = kl["log_ret_1h"].drop_nulls().to_numpy()
    rv_ann_pct = float(np.std(log_rets, ddof=1) * math.sqrt(24.0 * 365.0) * 100.0) if len(log_rets) > 10 else 0.0

    # Daily Amihud illiquidity: mean(|daily_ret| / (daily_quote_vol / $1M)) in bps per $1M
    daily_kl = (
        kl.group_by("date")
        .agg(
            pl.col("open").first().alias("d_open"),
            pl.col("close").last().alias("d_close"),
            pl.col("quote_volume").sum().alias("daily_vol_usd"),
            pl.col("is_shock").sum().alias("shock_hours"),
        )
        .sort("date")
        .with_columns(
            ((pl.col("d_close") - pl.col("d_open")) / pl.col("d_open")).alias("daily_ret"),
        )
        .with_columns(
            (pl.col("daily_ret").abs() * 1e4 / (pl.col("daily_vol_usd") / 1e6)).alias("amihud_bps_per_1m")
        )
    )
    amihud_bps_per_1m = float(daily_kl["amihud_bps_per_1m"].median())

    # 5. UTC hour profile (H2)
    hour_prof = (
        wide.group_by("utc_hour")
        .agg(
            pl.col("d2").median().alias("depth_2pct_median_usd"),
            pl.col("d2_min").median().alias("depth_2pct_thinner_usd"),
            pl.len().alias("snapshots"),
        )
        .sort("utc_hour")
        .with_columns(
            pl.lit(sym).alias("symbol"),
            pl.lit(sector).alias("sector"),
            (100.0 * (pl.col("depth_2pct_median_usd") / d2_median - 1.0)).alias("rel_depth_pct"),
        )
    )
    peak_hour = int(hour_prof.sort("rel_depth_pct", descending=True)["utc_hour"][0])
    trough_hour = int(hour_prof.sort("rel_depth_pct")["utc_hour"][0])
    session_swing_pct = float(hour_prof["rel_depth_pct"].max() - hour_prof["rel_depth_pct"].min())

    # 6. Daily panel
    daily_book = (
        wide.group_by("date")
        .agg(
            pl.col("d2").median().alias("depth_2pct_median_usd"),
            pl.col("d2_min").median().alias("depth_2pct_thinner_usd"),
            pl.col("d1").median().alias("depth_1pct_median_usd"),
            pl.col("d2").std().alias("d2_std"),
            pl.col("d2").mean().alias("d2_mean"),
            pl.len().alias("snapshots"),
        )
        .with_columns((pl.col("d2_std") / pl.col("d2_mean")).alias("depth_2pct_cv"))
        .drop(["d2_std", "d2_mean"])
    )
    daily_panel = (
        daily_book.join(daily_kl.select(["date", "daily_vol_usd", "daily_ret", "shock_hours"]), on="date", how="left")
        .with_columns(
            pl.lit(sym).alias("symbol"),
            pl.lit(sector).alias("sector"),
            (pl.col("daily_vol_usd") / pl.col("depth_2pct_median_usd")).alias("vol_to_depth_2pct"),
        )
        .sort("date")
    )

    return {
        "score_row": {
            "symbol": sym,
            "sector": sector,
            "days_loaded": days_loaded,
            "snapshots": n_snapshots,
            "coverage_pct": round(coverage_pct, 2),
            "mean_daily_vol_usd": round(mean_daily_vol_usd, 2),
            "realized_vol_ann_pct": round(rv_ann_pct, 2),
            "amihud_bps_per_1m": round(amihud_bps_per_1m, 4),
            "depth_02pct_median_usd": round(float(wide["d02"].median()), 2),
            "depth_1pct_median_usd": round(float(wide["d1"].median()), 2),
            "depth_2pct_median_usd": round(d2_median, 2),
            "depth_5pct_median_usd": round(float(wide["d5"].median()), 2),
            "depth_1pct_thinner_usd": round(float(wide["d1_min"].median()), 2),
            "depth_2pct_thinner_usd": round(float(wide["d2_min"].median()), 2),
            "depth_2pct_p05_usd": round(d2_p05, 2),
            "depth_2pct_p95_usd": round(d2_p95, 2),
            "depth_2pct_cv": round(d2_cv, 4),
            "depth_2pct_p05_ratio": round(d2_p05_ratio, 4),
            "imbalance_2pct_median": round(float(wide["imbalance_2pct"].median()), 4),
            "vol_to_depth_2pct": round(vol_to_depth_2pct, 2),
            "slip_50k_bps": round(slip_stats[50_000]["median_bps"], 2),
            "slip_250k_bps": round(slip_stats[250_000]["median_bps"], 2),
            "slip_1m_bps": round(slip_stats[1_000_000]["median_bps"], 2),
            "slip_5m_bps": round(slip_stats[5_000_000]["median_bps"], 2),
            "slip_250k_p95_bps": round(slip_stats[250_000]["p95_bps"], 2),
            "slip_1m_p95_bps": round(slip_stats[1_000_000]["p95_bps"], 2),
            "exhaust_5pct_at_1m_pct": round(slip_stats[1_000_000]["exhaust_5pct_share"], 2),
            "exhaust_5pct_at_5m_pct": round(slip_stats[5_000_000]["exhaust_5pct_share"], 2),
            "n_hours_total": n_hours_total,
            "n_shock_hours": n_shock_hours,
            "calm_depth_2pct_usd": round(calm_d2_med, 2),
            "shock_depth_2pct_usd": round(shock_d2_med, 2),
            "shock_depth_change_pct": round(shock_depth_change_pct, 2),
            "shock_trough_change_pct": round(shock_trough_change_pct, 2),
            "post_shock_change_pct": round(post_shock_change_pct, 2),
            "peak_utc_hour": peak_hour,
            "trough_utc_hour": trough_hour,
            "session_swing_pct": round(session_swing_pct, 2),
        },
        "slip_rows": [
            {
                "symbol": sym,
                "sector": sector,
                "order_size_usd": q,
                "median_slip_bps": round(slip_stats[q]["median_bps"], 2),
                "p95_slip_bps": round(slip_stats[q]["p95_bps"], 2),
                "worst_side_median_bps": round(slip_stats[q]["worst_side_median_bps"], 2),
                "exhaust_5pct_share": round(slip_stats[q]["exhaust_5pct_share"], 2),
            }
            for q in ORDER_SIZES_USD
        ],
        "hour_prof": hour_prof.to_dicts(),
        "daily_panel": daily_panel.to_dicts(),
    }


def _winsorized_z(vals: np.ndarray, higher_is_better: bool = True) -> np.ndarray:
    """Standardize to zero mean, unit SD, then winsorize at +/-3.0 SD."""
    arr = vals.astype(np.float64)
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    z = (arr - mu) / sd if sd > 0 else np.zeros_like(arr)
    z = np.clip(z, -3.0, 3.0)
    return z if higher_is_better else -z


def _assign_tier(score: float, thinner_depth: float, slip_250k: float) -> str:
    if (
        score >= READY_SCORE_MIN
        and thinner_depth >= READY_THINNER_DEPTH_MIN
        and slip_250k <= READY_SLIP_250K_MAX
    ):
        return "Ready"
    if (
        score >= COND_SCORE_MIN
        and thinner_depth >= COND_THINNER_DEPTH_MIN
        and slip_250k <= COND_SLIP_250K_MAX
    ):
        return "Conditional"
    return "Not ready"


def _add_bybit_context(scorecard: pl.DataFrame) -> pl.DataFrame:
    """Attach point-in-time Bybit v5 & Binance 24h ticker snapshot context (offline)."""
    byb_path = RAW / "bybit_tickers_24h.json"
    bn_path = RAW / "binance_tickers_24h.json"
    byb = json.loads(byb_path.read_text()) if byb_path.exists() else {}
    bn = json.loads(bn_path.read_text()) if bn_path.exists() else {}

    rows = []
    for sym in scorecard["symbol"].to_list():
        bt = byb.get(sym)
        nt = bn.get(sym)
        byb_vol = float(bt["turnover24h"]) if bt and bt.get("turnover24h") else None
        bn_snap_vol = float(nt["quoteVolume"]) if nt and nt.get("quoteVolume") else None
        bbo_bps = None
        if bt and bt.get("bid1Price") and bt.get("ask1Price"):
            b1, a1 = float(bt["bid1Price"]), float(bt["ask1Price"])
            if b1 > 0 and a1 >= b1:
                bbo_bps = round(((a1 - b1) / (0.5 * (a1 + b1))) * 1e4, 2)
        ratio = round(byb_vol / bn_snap_vol, 3) if (byb_vol is not None and bn_snap_vol and bn_snap_vol > 0) else None
        rows.append(
            {
                "symbol": sym,
                "bybit_vol_24h_snap_usd": round(byb_vol, 2) if byb_vol is not None else None,
                "bybit_bbo_spread_bps": bbo_bps,
                "bybit_to_binance_vol_ratio": ratio,
            }
        )
    ctx = pl.DataFrame(rows)
    return scorecard.join(ctx, on="symbol", how="left")


def _score_and_sensitivity(scorecard: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Compute winsorized component z-scores, Baseline score/tiers, and 5-scheme sensitivity."""
    z_depth = _winsorized_z(np.log10(np.maximum(scorecard["depth_2pct_thinner_usd"].to_numpy(), 1.0)), True)
    z_exec_50k = _winsorized_z(np.log10(np.maximum(scorecard["slip_50k_bps"].to_numpy(), 0.1)), False)
    z_exec_250k = _winsorized_z(np.log10(np.maximum(scorecard["slip_250k_bps"].to_numpy(), 0.1)), False)
    z_exec_1m = _winsorized_z(np.log10(np.maximum(scorecard["slip_1m_bps"].to_numpy(), 0.1)), False)
    z_exec_5m = _winsorized_z(np.log10(np.maximum(scorecard["slip_5m_bps"].to_numpy(), 0.1)), False)
    z_stability = _winsorized_z(scorecard["depth_2pct_cv"].to_numpy(), False)
    z_resilience = _winsorized_z(scorecard["shock_depth_change_pct"].to_numpy(), True)
    z_vol_depth = _winsorized_z(np.log10(np.maximum(scorecard["vol_to_depth_2pct"].to_numpy(), 0.1)), False)

    sc = scorecard.with_columns(
        pl.Series("z_depth", np.round(z_depth, 4)),
        pl.Series("z_exec_50k", np.round(z_exec_50k, 4)),
        pl.Series("z_exec_250k", np.round(z_exec_250k, 4)),
        pl.Series("z_exec_1m", np.round(z_exec_1m, 4)),
        pl.Series("z_exec_5m", np.round(z_exec_5m, 4)),
        pl.Series("z_stability", np.round(z_stability, 4)),
        pl.Series("z_resilience", np.round(z_resilience, 4)),
        pl.Series("z_vol_depth", np.round(z_vol_depth, 4)),
    )

    # Compute scores & ranks for Baseline and all 4 alternative weighting schemes
    syms = sc["symbol"].to_list()
    thinner = sc["depth_2pct_thinner_usd"].to_numpy()
    slip250 = sc["slip_250k_bps"].to_numpy()

    scheme_rows: list[dict] = []
    baseline_z = None
    baseline_score = None
    baseline_tiers = None

    for scheme_name, w in WEIGHT_SCHEMES.items():
        comp_z = (
            w["depth"] * z_depth
            + w["execution"] * z_exec_250k
            + w["stability"] * z_stability
            + w["resilience"] * z_resilience
            + w["vol_depth"] * z_vol_depth
        )
        score = np.clip(50.0 + 20.0 * comp_z, 0.0, 100.0)
        order = np.argsort(-score)
        ranks = np.empty_like(order)
        ranks[order] = np.arange(1, len(syms) + 1)
        tiers = [_assign_tier(float(score[i]), float(thinner[i]), float(slip250[i])) for i in range(len(syms))]

        if scheme_name == "Baseline":
            baseline_z = comp_z
            baseline_score = score
            baseline_tiers = tiers

        for i, sym in enumerate(syms):
            scheme_rows.append(
                {
                    "scheme": scheme_name,
                    "symbol": sym,
                    "composite_z": round(float(comp_z[i]), 4),
                    "readiness_score": round(float(score[i]), 2),
                    "rank": int(ranks[i]),
                    "tier": tiers[i],
                }
            )

    sc = (
        sc.with_columns(
            pl.Series("composite_z", np.round(baseline_z, 4)),
            pl.Series("readiness_score", np.round(baseline_score, 2)),
            pl.Series("tier", baseline_tiers),
        )
        .sort("readiness_score", descending=True)
        .with_row_index("rank", offset=1)
    )

    sens_df = pl.DataFrame(scheme_rows)
    base_ranks = sc.select(["symbol", pl.col("rank").alias("baseline_rank"), pl.col("tier").alias("baseline_tier")])
    sens_df = (
        sens_df.join(base_ranks, on="symbol", how="left")
        .with_columns(
            (pl.col("rank").cast(pl.Int64) - pl.col("baseline_rank").cast(pl.Int64)).alias("rank_delta"),
            (pl.col("tier") != pl.col("baseline_tier")).alias("tier_changed"),
        )
        .sort(["scheme", "rank"])
    )
    return sc, sens_df


def _generate_hero_png(scorecard: pl.DataFrame) -> Path:
    """Render a crisp 1200x630 Delomite dark-theme OG hero card from frozen scorecard data."""
    w, h = 1200, 630
    bg = (14, 14, 16)
    panel_bg = (22, 22, 26)
    grid_c = (38, 38, 44)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    red = (217, 83, 79)
    text_c = (230, 230, 230)
    grey = (138, 138, 147)

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        candidates = (
            [
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
            ]
            if bold
            else [
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
            ]
        )
        for p in candidates:
            if Path(p).exists():
                return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    f_tag = _font(18, bold=True)
    f_title = _font(36, bold=True)
    f_sub = _font(19, bold=False)
    f_axis = _font(14, bold=False)
    f_lbl = _font(13, bold=True)

    # Header
    draw.rectangle([60, 38, 355, 70], outline=gold, width=2)
    draw.text((74, 44), "DELOMITE RESEARCH · STUDY 6", fill=gold, font=f_tag)
    draw.text((60, 86), "Listing Readiness Scorecard", fill=text_c, font=f_title)
    draw.text(
        (60, 134),
        "50 Binance USD-M Perps · 2026-11-17 to 2026-11-30 UTC · 24h Volume vs +/-2% Book Depth (Log-Log)",
        fill=grey,
        font=f_sub,
    )

    # Scatter plot panel
    x0, y0, x1, y1 = 60, 182, 1140, 522
    draw.rectangle([x0, y0, x1, y1], fill=panel_bg, outline=grid_c, width=1)
    cx0, cy0, cx1, cy1 = x0 + 82, y0 + 28, x1 - 36, y1 - 44

    vols = np.log10(scorecard["mean_daily_vol_usd"].to_numpy())
    deps = np.log10(scorecard["depth_2pct_median_usd"].to_numpy())
    xmin = math.floor(float(vols.min()) * 2) / 2.0
    xmax = math.ceil(float(vols.max()) * 2) / 2.0
    ymin = math.floor(float(deps.min()) * 2) / 2.0
    ymax = math.ceil(float(deps.max()) * 2) / 2.0

    def _xy(lx: float, ly: float) -> tuple[float, float]:
        px = cx0 + (cx1 - cx0) * ((lx - xmin) / max(xmax - xmin, 1e-6))
        py = cy1 - (cy1 - cy0) * ((ly - ymin) / max(ymax - ymin, 1e-6))
        return px, py

    # Gridlines & log labels
    def _fmt_pow(p: int) -> str:
        val = 10**p
        if val >= 1e9:
            return f"${val/1e9:.0f}B"
        if val >= 1e6:
            return f"${val/1e6:.0f}M"
        return f"${val/1e3:.0f}k"

    for p in range(int(math.ceil(xmin)), int(math.floor(xmax)) + 1):
        px, _ = _xy(float(p), ymin)
        draw.line([(px, cy0), (px, cy1)], fill=grid_c, width=1)
        draw.text((px - 22, cy1 + 10), _fmt_pow(p), fill=grey, font=f_axis)

    for p in range(int(math.ceil(ymin)), int(math.floor(ymax)) + 1):
        _, py = _xy(xmin, float(p))
        draw.line([(cx0, py), (cx1, py)], fill=grid_c, width=1)
        draw.text((x0 + 12, py - 8), _fmt_pow(p), fill=grey, font=f_axis)

    # Diagonal reference line: 100x volume-to-depth ratio (vol = 100 * depth -> log_dep = log_vol - 2)
    ref_x0 = max(xmin, ymin + 2.0)
    ref_x1 = min(xmax, ymax + 2.0)
    if ref_x1 > ref_x0:
        p0 = _xy(ref_x0, ref_x0 - 2.0)
        p1 = _xy(ref_x1, ref_x1 - 2.0)
        draw.line([p0, p1], fill=(80, 80, 92), width=2)
        draw.text((p1[0] - 135, p1[1] + 6), "100x Vol/Depth", fill=grey, font=f_lbl)

    tier_colors = {"Ready": gold, "Conditional": teal, "Not ready": red}
    label_syms = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "DOGEUSDT", "1000PEPEUSDT", "SUIUSDT", "LINKUSDT"}

    # Also label highest Vol/Depth ratio outlier
    top_vtd = scorecard.sort("vol_to_depth_2pct", descending=True)["symbol"][0]
    bot_dep = scorecard.sort("depth_2pct_median_usd")["symbol"][0]
    label_syms.update({top_vtd, bot_dep})

    for row in scorecard.iter_rows(named=True):
        px, py = _xy(math.log10(row["mean_daily_vol_usd"]), math.log10(row["depth_2pct_median_usd"]))
        col = tier_colors.get(row["tier"], grey)
        r = 7 if row["symbol"] in {"BTCUSDT", "ETHUSDT", "SOLUSDT"} else 5
        draw.ellipse([px - r, py - r, px + r, py + r], fill=col, outline=bg, width=1)
        if row["symbol"] in label_syms:
            lbl = row["symbol"].replace("USDT", "")
            tx = px + 9 if px < cx1 - 95 else px - 72
            ty = py - 8
            draw.text((tx, ty), lbl, fill=text_c, font=f_lbl)

    # Legend inside panel top-left
    lx = cx0 + 12
    ly = cy0 + 8
    for tname, col in [("Ready", gold), ("Conditional", teal), ("Not ready", red)]:
        n_t = scorecard.filter(pl.col("tier") == tname).height
        draw.ellipse([lx, ly + 3, lx + 12, ly + 15], fill=col)
        draw.text((lx + 18, ly), f"{tname} ({n_t})", fill=text_c, font=f_axis)
        lx += 155

    # Footer KPI strip
    n_ready = scorecard.filter(pl.col("tier") == "Ready").height
    n_cond = scorecard.filter(pl.col("tier") == "Conditional").height
    n_not = scorecard.filter(pl.col("tier") == "Not ready").height
    med_vtd = float(scorecard["vol_to_depth_2pct"].median())
    med_shock = float(scorecard["shock_depth_change_pct"].median())

    kpi = (
        f"Tiers: {n_ready} Ready · {n_cond} Conditional · {n_not} Not ready   |   "
        f"Median Vol/Depth: {med_vtd:.0f}x   |   Shock depth Δ: {med_shock:+.1f}%"
    )
    draw.text((60, 554), kpi, fill=gold, font=f_sub)
    draw.text(
        (60, 588),
        f"Source: Binance Vision bookDepth & 1h klines (~2.02M snapshots) · Cutoff: {CUTOFF.isoformat()} UTC · research.delomite.com",
        fill=grey,
        font=f_axis,
    )

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    universe_path = RAW / "universe.json"
    if not sources_path.exists() or not universe_path.exists():
        raise FileNotFoundError(f"Missing raw metadata in {RAW}. Run `just pull {SLUG}` first.")

    universe = json.loads(universe_path.read_text())
    tasks = [(u["symbol"], u["sector"]) for u in universe]
    print(f"Building Study 6 offline from {len(tasks)} symbols ({WINDOW_START} -> {WINDOW_END} UTC)...")

    results: list[dict] = []
    with ProcessPoolExecutor(max_workers=min(8, len(tasks))) as pool:
        for res in pool.map(_process_symbol, tasks):
            results.append(res)

    scorecard_raw = pl.DataFrame([r["score_row"] for r in results])
    scorecard_ctx = _add_bybit_context(scorecard_raw)
    token_scorecard, weight_sensitivity = _score_and_sensitivity(scorecard_ctx)

    slippage_curves = pl.DataFrame([row for r in results for row in r["slip_rows"]]).sort(["symbol", "order_size_usd"])
    hourly_depth_heatmap = pl.DataFrame([row for r in results for row in r["hour_prof"]]).sort(["symbol", "utc_hour"])
    daily_depth_panel = pl.DataFrame([row for r in results for row in r["daily_panel"]]).sort(["symbol", "date"])

    # Freeze all tables + manifest
    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="UTC",
        notes=(
            "14-day historical orderbook liquidity panel across 50 Binance USD-M USDT perpetuals "
            "(2026-11-17 to 2026-11-30 UTC, ~30s bookDepth snapshots across +/-0.2% to +/-5% bands "
            "plus 1h klines), with piecewise-linear slippage estimates ($50k/$250k/$1M/$5M), "
            "UTC hourly depth profiles, |1h ret|>=1% shock resilience, composite Listing Readiness "
            "Scores, 5-scheme weight sensitivity, and point-in-time Bybit cross-venue volume/spread context."
        ),
    )

    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(token_scorecard, "token_scorecard", csv=True)
    fz.write(hourly_depth_heatmap, "hourly_depth_heatmap", csv=True)
    fz.write(slippage_curves, "slippage_curves", csv=True)
    fz.write(weight_sensitivity, "weight_sensitivity", csv=True)
    fz.write(daily_depth_panel, "daily_depth_panel", csv=True)

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(token_scorecard)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(
        f"Rows -> scorecard: {token_scorecard.height}, hourly_heatmap: {hourly_depth_heatmap.height}, "
        f"slippage: {slippage_curves.height}, sensitivity: {weight_sensitivity.height}, "
        f"daily_panel: {daily_depth_panel.height}"
    )
    print("\nTier breakdown:")
    print(token_scorecard.group_by("tier").agg(pl.len().alias("n"), pl.col("readiness_score").median().round(1).alias("med_score")))
    print("\nTop 10 tokens:")
    print(
        token_scorecard.select(
            [
                "rank",
                "symbol",
                "tier",
                "readiness_score",
                "depth_2pct_median_usd",
                "depth_2pct_thinner_usd",
                "slip_250k_bps",
                "vol_to_depth_2pct",
                "shock_depth_change_pct",
            ]
        ).head(10)
    )
    print("\nBottom 10 tokens:")
    print(
        token_scorecard.select(
            [
                "rank",
                "symbol",
                "tier",
                "readiness_score",
                "depth_2pct_median_usd",
                "depth_2pct_thinner_usd",
                "slip_250k_bps",
                "vol_to_depth_2pct",
                "shock_depth_change_pct",
            ]
        ).tail(10)
    )


if __name__ == "__main__":
    main()
