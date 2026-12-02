"""Offline step for 2026-12-23-funding-basis-bybit-binance: raw files -> frozen Parquet/CSV + manifest.json.

Must not use the network. Re-running on the same raw files produces identical output.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl
from PIL import Image, ImageDraw, ImageFont

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2026-12-23-funding-basis-bybit-binance"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2025, 12, 1)
WINDOW_END = CUTOFF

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

# Public VIP0 fee & slippage assumptions (on notional, per round-trip = 2 open legs + 2 close legs)
# Binance USD-M VIP0: taker 5.0 bps, maker 2.0 bps
# Bybit Linear Non-VIP (VIP0): taker 5.5 bps, maker 2.0 bps
VIP0_TAKER_RT_FEE_BPS = (5.5 + 5.0) * 2.0  # 21.0 bps per round-trip across both venues
VIP0_MAKER_RT_FEE_BPS = (2.0 + 2.0) * 2.0  # 8.0 bps per round-trip across both venues
TAKER_SLIPPAGE_RT_BPS = 2.0 * 4.0  # 2.0 bps per leg x 4 leg executions = 8.0 bps RT
MAKER_SLIPPAGE_RT_BPS = 0.0  # passive limit orders (no spread crossing; adverse selection noted in limitations)
MM_VIP9_RT_COST_BPS = 2.0  # institutional / market-maker effective RT friction benchmark
CAPITAL_SPLIT_FACTOR = 0.5  # 2x capital split across two venues (1x unlevered per leg => 0.5x hedged notional / equity)


def _snap_hour_ms(ts_ms: int) -> int:
    """Snap sub-second / ms venue jitter to the nearest exact UTC hour."""
    return int(round(ts_ms / 3_600_000) * 3_600_000)


def _ar1_halflife(values: np.ndarray, step_hours: float = 8.0, n_boot: int = 2000, seed: int = 42) -> dict[str, float]:
    """Compute AR(1) autocorrelation phi, half-life in hours, and block-bootstrap 95% CI."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    if x.size < 10:
        return {"phi": float("nan"), "hl_h": float("nan"), "hl_lo_h": float("nan"), "hl_hi_h": float("nan")}

    def _fit(arr: np.ndarray) -> tuple[float, float]:
        x0, x1 = arr[:-1], arr[1:]
        v0 = np.var(x0)
        if v0 <= 0:
            return float("nan"), float("nan")
        phi = float(np.cov(x0, x1, ddof=0)[0, 1] / v0)
        hl = -math.log(2.0) / math.log(phi) * step_hours if 0.0 < phi < 1.0 else float("nan")
        return phi, hl

    phi_pt, hl_pt = _fit(x)
    # Moving block bootstrap (block size = 9 periods = 3 days) to preserve serial dependence
    rng = np.random.default_rng(seed)
    block = 9
    n_blocks = int(math.ceil(x.size / block))
    max_start = x.size - block
    boot_hls: list[float] = []
    for _ in range(n_boot):
        starts = rng.integers(0, max_start + 1, size=n_blocks)
        sample = np.concatenate([x[s : s + block] for s in starts])[: x.size]
        _, hl_b = _fit(sample)
        if math.isfinite(hl_b):
            boot_hls.append(hl_b)
    if boot_hls:
        lo, hi = float(np.quantile(boot_hls, 0.025)), float(np.quantile(boot_hls, 0.975))
    else:
        lo, hi = float("nan"), float("nan")
    return {"phi": phi_pt, "hl_h": hl_pt, "hl_lo_h": lo, "hl_hi_h": hi}


def _episode_stats(abs_spread_ann: np.ndarray, threshold_ann: float, step_hours: float = 8.0) -> dict[str, float]:
    """Count fraction of periods, number of episodes, mean and max duration above threshold."""
    above = abs_spread_ann > threshold_ann
    runs: list[int] = []
    cur = 0
    for flag in above:
        if flag:
            cur += 1
        elif cur > 0:
            runs.append(cur)
            cur = 0
    if cur > 0:
        runs.append(cur)
    return {
        "pct": float(above.mean() * 100.0),
        "episodes": len(runs),
        "mean_h": float(np.mean(runs) * step_hours) if runs else 0.0,
        "max_h": float(np.max(runs) * step_hours) if runs else 0.0,
    }


def _simulate_carry(
    spread_dec: np.ndarray,
    *,
    threshold_ann: float,
    fee_rt_bps: float,
    slip_rt_bps: float,
    capital_factor: float = CAPITAL_SPLIT_FACTOR,
    hysteresis: bool = True,
    lag: int = 0,
    settlements_per_year: float = 1095.0,
) -> dict[str, float]:
    """Simulate a cross-venue funding carry rule on 8h decimal spreads (bybit - binance).

    Position +1: short Bybit / long Binance (collects +spread_dec).
    Position -1: long Bybit / short Binance (collects -spread_dec).
    With hysteresis=True, enter when |signal| >= threshold and hold until signal crosses 0.
    With lag=0, the trader acts on the accruing/known-before-settlement spread (upper bound).
    With lag=1, the trader acts strictly on the prior settled spread (causal lag-1).
    """
    thresh = (threshold_ann / 100.0) / settlements_per_year
    pos = 0
    gross_notional = 0.0
    round_trips = 0.0
    active_periods = 0

    for i in range(len(spread_dec)):
        sig = spread_dec[i - lag] if i >= lag else 0.0
        target = pos
        if not hysteresis:
            if sig >= thresh:
                target = 1
            elif sig <= -thresh:
                target = -1
            else:
                target = 0
        else:
            if pos == 0:
                if sig >= thresh:
                    target = 1
                elif sig <= -thresh:
                    target = -1
            elif pos == 1:
                if sig <= -thresh:
                    target = -1
                elif sig < 0.0:
                    target = 0
            elif pos == -1:
                if sig >= thresh:
                    target = 1
                elif sig > 0.0:
                    target = 0

        if target != pos:
            round_trips += abs(target - pos) / 2.0
            pos = target
        if pos != 0:
            active_periods += 1
            gross_notional += pos * spread_dec[i]

    # Mark-to-flat closing cost if still open on cutoff settlement
    if pos != 0:
        round_trips += 0.5

    gross_notional_pct = gross_notional * 100.0
    gross_equity_pct = gross_notional_pct * capital_factor
    capital_split_drag_pct = gross_notional_pct - gross_equity_pct
    fee_drag_pct = round_trips * (fee_rt_bps / 100.0) * capital_factor
    slippage_drag_pct = round_trips * (slip_rt_bps / 100.0) * capital_factor
    net_equity_pct = gross_equity_pct - fee_drag_pct - slippage_drag_pct

    return {
        "gross_notional_pct": gross_notional_pct,
        "capital_split_drag_pct": capital_split_drag_pct,
        "gross_equity_pct": gross_equity_pct,
        "fee_drag_pct": fee_drag_pct,
        "slippage_drag_pct": slippage_drag_pct,
        "net_equity_pct": net_equity_pct,
        "active_pct": active_periods / len(spread_dec) * 100.0,
        "round_trips": round_trips,
    }


def _simulate_static_hold(
    spread_dec: np.ndarray,
    *,
    fee_rt_bps: float,
    slip_rt_bps: float,
    capital_factor: float = CAPITAL_SPLIT_FACTOR,
) -> dict[str, float]:
    """Static 1-year hold in the ex-post richer direction (1 round-trip all year)."""
    gross_notional_pct = abs(float(spread_dec.sum())) * 100.0
    gross_equity_pct = gross_notional_pct * capital_factor
    capital_split_drag_pct = gross_notional_pct - gross_equity_pct
    fee_drag_pct = 1.0 * (fee_rt_bps / 100.0) * capital_factor
    slippage_drag_pct = 1.0 * (slip_rt_bps / 100.0) * capital_factor
    net_equity_pct = gross_equity_pct - fee_drag_pct - slippage_drag_pct
    return {
        "gross_notional_pct": gross_notional_pct,
        "capital_split_drag_pct": capital_split_drag_pct,
        "gross_equity_pct": gross_equity_pct,
        "fee_drag_pct": fee_drag_pct,
        "slippage_drag_pct": slippage_drag_pct,
        "net_equity_pct": net_equity_pct,
        "active_pct": 100.0,
        "round_trips": 1.0,
    }


def _build_funding_and_vol() -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    byb_raw = json.loads((RAW / "bybit_funding.json").read_text())
    bn_raw = json.loads((RAW / "binance_funding.json").read_text())
    bn_daily = json.loads((RAW / "binance_daily.json").read_text())

    # 1. BTC daily OHLCV and 7-day realized volatility terciles
    btc_rows = [
        (int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
        for r in bn_daily["BTCUSDT"]["perp"]
    ]
    btc_daily = (
        pl.DataFrame(
            btc_rows,
            schema=["ts_ms", "open", "high", "low", "btc_close", "volume"],
            orient="row",
        )
        .sort("ts_ms")
        .with_columns(
            pl.from_epoch("ts_ms", time_unit="ms").dt.replace_time_zone("UTC").dt.date().alias("date"),
            (pl.col("btc_close") / pl.col("btc_close").shift(1)).log().alias("btc_log_ret"),
        )
        .with_columns((pl.col("btc_log_ret").rolling_std(7) * math.sqrt(365.0) * 100.0).alias("btc_rv7_pct"))
        .filter((pl.col("date") >= WINDOW_START) & (pl.col("date") <= WINDOW_END))
    )

    q1 = float(btc_daily["btc_rv7_pct"].quantile(1.0 / 3.0))
    q2 = float(btc_daily["btc_rv7_pct"].quantile(2.0 / 3.0))
    p90 = float(btc_daily["btc_rv7_pct"].quantile(0.90))

    btc_daily = btc_daily.with_columns(
        pl.when(pl.col("btc_rv7_pct") <= q1)
        .then(pl.lit("Low"))
        .when(pl.col("btc_rv7_pct") <= q2)
        .then(pl.lit("Mid"))
        .otherwise(pl.lit("High"))
        .alias("vol_regime"),
        (pl.col("btc_rv7_pct") >= p90).alias("top10_vol"),
    )

    # 2. Align funding rates across Bybit and Binance for all 8 symbols
    # Handle any potential 4h intervals cleanly: snap to nearest hour, detect interval_hours,
    # and if an intra-8h settlement ever appears, aggregate into its enclosing 8h UTC bucket.
    aligned_frames: list[pl.DataFrame] = []
    interval_notes: list[str] = []

    for sym in SYMBOLS:
        b_df = (
            pl.DataFrame(
                [
                    {
                        "ts_snap_ms": _snap_hour_ms(int(x["fundingRateTimestamp"])),
                        "bybit_rate": float(x["fundingRate"]),
                    }
                    for x in byb_raw[sym]
                ]
            )
            .sort("ts_snap_ms")
            .with_columns(
                pl.from_epoch("ts_snap_ms", time_unit="ms").dt.replace_time_zone("UTC").alias("ts_dt"),
            )
            .filter(
                (pl.col("ts_dt").dt.date() >= WINDOW_START) & (pl.col("ts_dt").dt.date() <= WINDOW_END)
            )
        )
        n_df = (
            pl.DataFrame(
                [
                    {
                        "ts_snap_ms": _snap_hour_ms(int(x["fundingTime"])),
                        "binance_rate": float(x["fundingRate"]),
                    }
                    for x in bn_raw[sym]
                ]
            )
            .sort("ts_snap_ms")
            .with_columns(
                pl.from_epoch("ts_snap_ms", time_unit="ms").dt.replace_time_zone("UTC").alias("ts_dt"),
            )
            .filter(
                (pl.col("ts_dt").dt.date() >= WINDOW_START) & (pl.col("ts_dt").dt.date() <= WINDOW_END)
            )
        )

        # Verify actual settlement cadence
        b_diffs = sorted({int(d // 3_600_000) for d in np.diff(b_df["ts_snap_ms"].to_numpy())})
        n_diffs = sorted({int(d // 3_600_000) for d in np.diff(n_df["ts_snap_ms"].to_numpy())})
        if b_diffs != [8] or n_diffs != [8]:
            interval_notes.append(f"{sym}: non-8h intervals detected (Bybit={b_diffs}h, Binance={n_diffs}h)")
            # Roll up any 4h/1h settlements onto the 8h UTC grid (00:00, 08:00, 16:00) by summing rate
            b_df = (
                b_df.with_columns(((pl.col("ts_snap_ms") // 28_800_000) * 28_800_000).alias("ts_8h_ms"))
                .group_by("ts_8h_ms")
                .agg(pl.col("bybit_rate").sum(), pl.len().alias("byb_cnt"))
                .rename({"ts_8h_ms": "ts_snap_ms"})
            )
            n_df = (
                n_df.with_columns(((pl.col("ts_snap_ms") // 28_800_000) * 28_800_000).alias("ts_8h_ms"))
                .group_by("ts_8h_ms")
                .agg(pl.col("binance_rate").sum(), pl.len().alias("bn_cnt"))
                .rename({"ts_8h_ms": "ts_snap_ms"})
            )

        joined = (
            b_df.select(["ts_snap_ms", "bybit_rate"])
            .join(n_df.select(["ts_snap_ms", "binance_rate"]), on="ts_snap_ms", how="inner")
            .sort("ts_snap_ms")
            .with_columns(
                pl.from_epoch("ts_snap_ms", time_unit="ms").dt.replace_time_zone("UTC").alias("ts_dt"),
                pl.lit(sym).alias("symbol"),
                pl.lit(8).alias("interval_hours"),
            )
            .with_columns(
                pl.col("ts_dt").dt.strftime("%Y-%m-%dT%H:%M:%SZ").alias("ts_utc"),
                pl.col("ts_dt").dt.date().alias("date"),
                (pl.col("bybit_rate") * 3.0 * 365.0 * 100.0).alias("bybit_ann"),
                (pl.col("binance_rate") * 3.0 * 365.0 * 100.0).alias("binance_ann"),
            )
            .with_columns(
                (pl.col("bybit_ann") - pl.col("binance_ann")).alias("spread_ann"),
                (pl.col("bybit_ann") - pl.col("binance_ann")).abs().alias("abs_spread_ann"),
                ((pl.col("bybit_rate") - pl.col("binance_rate")) * 1e4).alias("spread_bps"),
            )
        )
        aligned_frames.append(joined)

    if interval_notes:
        print("Interval notes:", "; ".join(interval_notes))
    else:
        print("Verified: all 8 symbols settled strictly on an 8-hour UTC schedule (00:00/08:00/16:00) on both venues.")

    panel = (
        pl.concat(aligned_frames)
        .join(btc_daily.select(["date", "btc_rv7_pct", "vol_regime"]), on="date", how="left")
        .select(
            [
                "ts_utc",
                "date",
                "symbol",
                "interval_hours",
                pl.col("bybit_rate").round(8),
                pl.col("binance_rate").round(8),
                pl.col("bybit_ann").round(4),
                pl.col("binance_ann").round(4),
                pl.col("spread_ann").round(4),
                pl.col("abs_spread_ann").round(4),
                pl.col("spread_bps").round(4),
                pl.col("btc_rv7_pct").round(2),
                "vol_regime",
            ]
        )
        .sort(["symbol", "ts_utc"])
    )

    # 3. Daily BTC vol regime table with pooled spread summary
    daily_pool = (
        panel.group_by("date")
        .agg(
            pl.col("abs_spread_ann").mean().round(4).alias("pool_mean_abs_spread_ann"),
            pl.col("abs_spread_ann").max().round(4).alias("pool_max_abs_spread_ann"),
        )
    )
    btc_sp_daily = (
        panel.filter(pl.col("symbol") == "BTCUSDT")
        .group_by("date")
        .agg(pl.col("spread_ann").mean().round(4).alias("btc_spread_ann"))
    )
    eth_sp_daily = (
        panel.filter(pl.col("symbol") == "ETHUSDT")
        .group_by("date")
        .agg(pl.col("spread_ann").mean().round(4).alias("eth_spread_ann"))
    )
    vol_regimes = (
        btc_daily.select(
            [
                "date",
                pl.col("btc_close").round(2),
                pl.col("btc_log_ret").round(6),
                pl.col("btc_rv7_pct").round(2),
                "vol_regime",
                "top10_vol",
            ]
        )
        .join(daily_pool, on="date", how="left")
        .join(btc_sp_daily, on="date", how="left")
        .join(eth_sp_daily, on="date", how="left")
        .sort("date")
    )

    # 4. Regime summary table (Low / Mid / High)
    regime_order = {"Low": 0, "Mid": 1, "High": 2}
    vol_regime_summary = (
        panel.group_by("vol_regime")
        .agg(
            pl.col("btc_rv7_pct").min().round(1).alias("rv7_min_pct"),
            pl.col("btc_rv7_pct").max().round(1).alias("rv7_max_pct"),
            pl.col("date").n_unique().alias("n_days"),
            pl.len().alias("n_obs"),
            pl.col("abs_spread_ann").mean().round(2).alias("mean_abs_spread_ann"),
            pl.col("abs_spread_ann").median().round(2).alias("median_abs_spread_ann"),
            pl.col("abs_spread_ann").quantile(0.95).round(2).alias("p95_abs_spread_ann"),
            pl.col("abs_spread_ann").quantile(0.99).round(2).alias("p99_abs_spread_ann"),
            pl.col("spread_ann").std().round(2).alias("std_spread_ann"),
            ((pl.col("abs_spread_ann") > 10.0).mean() * 100.0).round(2).alias("pct_gt_10pct"),
            ((pl.col("abs_spread_ann") > 20.0).mean() * 100.0).round(2).alias("pct_gt_20pct"),
        )
        .with_columns(pl.col("vol_regime").replace_strict(regime_order).alias("_ord"))
        .sort("_ord")
        .drop("_ord")
    )

    # 5. Summary metrics per symbol
    summary_rows: list[dict] = []
    for idx, sym in enumerate(SYMBOLS):
        sub = panel.filter(pl.col("symbol") == sym).sort("ts_utc")
        r_byb = sub["bybit_ann"].to_numpy()
        r_bn = sub["binance_ann"].to_numpy()
        sp = sub["spread_ann"].to_numpy()
        abs_sp = sub["abs_spread_ann"].to_numpy()

        ar_byb = _ar1_halflife(r_byb, step_hours=8.0, seed=100 + idx)
        ar_bn = _ar1_halflife(r_bn, step_hours=8.0, seed=200 + idx)
        ar_sp = _ar1_halflife(sp, step_hours=8.0, seed=300 + idx)

        # Daily averaged funding AR(1) to test multi-day regime persistence (H1)
        daily_sub = (
            sub.group_by("date")
            .agg(pl.col("bybit_ann").mean().alias("byb_d"), pl.col("binance_ann").mean().alias("bn_d"))
            .sort("date")
        )
        ar_byb_d = _ar1_halflife(daily_sub["byb_d"].to_numpy(), step_hours=24.0, n_boot=500, seed=400 + idx)
        ar_bn_d = _ar1_halflife(daily_sub["bn_d"].to_numpy(), step_hours=24.0, n_boot=500, seed=500 + idx)

        ep10 = _episode_stats(abs_sp, 10.0)
        ep20 = _episode_stats(abs_sp, 20.0)

        summary_rows.append(
            {
                "symbol": sym,
                "n_obs": sub.height,
                "interval_hours": 8,
                "bybit_mean_ann": round(float(r_byb.mean()), 2),
                "binance_mean_ann": round(float(r_bn.mean()), 2),
                "bybit_med_ann": round(float(np.median(r_byb)), 2),
                "binance_med_ann": round(float(np.median(r_bn)), 2),
                "spread_mean_ann": round(float(sp.mean()), 2),
                "spread_med_ann": round(float(np.median(sp)), 2),
                "spread_std_ann": round(float(sp.std(ddof=1)), 2),
                "abs_spread_mean_ann": round(float(abs_sp.mean()), 2),
                "spread_p5_ann": round(float(np.quantile(sp, 0.05)), 2),
                "spread_p95_ann": round(float(np.quantile(sp, 0.95)), 2),
                "abs_spread_p95_ann": round(float(np.quantile(abs_sp, 0.95)), 2),
                "max_abs_spread_ann": round(float(abs_sp.max()), 2),
                "pct_bybit_higher": round(float((sp > 0).mean() * 100.0), 1),
                "bybit_ar1_phi": round(ar_byb["phi"], 3),
                "bybit_halflife_h": round(ar_byb["hl_h"], 1),
                "binance_ar1_phi": round(ar_bn["phi"], 3),
                "binance_halflife_h": round(ar_bn["hl_h"], 1),
                "spread_ar1_phi": round(ar_sp["phi"], 3),
                "spread_halflife_h": round(ar_sp["hl_h"], 1),
                "spread_halflife_lo_h": round(ar_sp["hl_lo_h"], 1),
                "spread_halflife_hi_h": round(ar_sp["hl_hi_h"], 1),
                "daily_bybit_ar1_phi": round(ar_byb_d["phi"], 3),
                "daily_bybit_halflife_d": round(ar_byb_d["hl_h"] / 24.0, 2),
                "daily_binance_ar1_phi": round(ar_bn_d["phi"], 3),
                "daily_binance_halflife_d": round(ar_bn_d["hl_h"] / 24.0, 2),
                "pct_gt_10pct": round(ep10["pct"], 2),
                "episodes_gt_10pct": ep10["episodes"],
                "mean_ep_gt_10pct_h": round(ep10["mean_h"], 1),
                "max_ep_gt_10pct_h": round(ep10["max_h"], 1),
                "pct_gt_20pct": round(ep20["pct"], 2),
                "episodes_gt_20pct": ep20["episodes"],
                "mean_ep_gt_20pct_h": round(ep20["mean_h"], 1),
            }
        )

    summary_metrics = pl.DataFrame(summary_rows)
    return panel, summary_metrics, vol_regimes, vol_regime_summary


def _build_basis_daily(panel: pl.DataFrame) -> pl.DataFrame:
    byb_daily = json.loads((RAW / "bybit_daily.json").read_text())
    bn_daily = json.loads((RAW / "binance_daily.json").read_text())

    frames: list[pl.DataFrame] = []
    for sym in BASIS_SYMBOLS:
        byb_p = pl.DataFrame(
            [(int(r[0]), float(r[4])) for r in byb_daily[sym]["perp"]],
            schema=["ts_ms", "bybit_perp_close"],
            orient="row",
        )
        byb_i = pl.DataFrame(
            [(int(r[0]), float(r[4])) for r in byb_daily[sym]["index"]],
            schema=["ts_ms", "bybit_index_close"],
            orient="row",
        )
        byb_pr = pl.DataFrame(
            [(int(r[0]), float(r[4]) * 1e4) for r in byb_daily[sym]["premium"]],
            schema=["ts_ms", "bybit_prem_bps"],
            orient="row",
        )
        bn_p = pl.DataFrame(
            [(int(r[0]), float(r[4])) for r in bn_daily[sym]["perp"]],
            schema=["ts_ms", "binance_perp_close"],
            orient="row",
        )
        bn_i = pl.DataFrame(
            [(int(r[0]), float(r[4])) for r in bn_daily[sym]["index"]],
            schema=["ts_ms", "binance_index_close"],
            orient="row",
        )
        bn_pr = pl.DataFrame(
            [(int(r[0]), float(r[4]) * 1e4) for r in bn_daily[sym]["premium"]],
            schema=["ts_ms", "binance_prem_bps"],
            orient="row",
        )

        fund_daily = (
            panel.filter(pl.col("symbol") == sym)
            .group_by("date")
            .agg(
                pl.col("bybit_ann").mean().alias("bybit_fund_daily_ann"),
                pl.col("binance_ann").mean().alias("binance_fund_daily_ann"),
                pl.col("spread_ann").mean().alias("spread_daily_ann"),
            )
        )

        df = (
            byb_p.join(byb_i, on="ts_ms")
            .join(byb_pr, on="ts_ms")
            .join(bn_p, on="ts_ms")
            .join(bn_i, on="ts_ms")
            .join(bn_pr, on="ts_ms")
            .with_columns(
                pl.from_epoch("ts_ms", time_unit="ms").dt.replace_time_zone("UTC").dt.date().alias("date"),
                pl.lit(sym).alias("symbol"),
            )
            .filter((pl.col("date") >= WINDOW_START) & (pl.col("date") <= WINDOW_END))
            .with_columns(
                ((pl.col("bybit_perp_close") - pl.col("bybit_index_close")) / pl.col("bybit_index_close") * 1e4).alias(
                    "bybit_basis_bps"
                ),
                (
                    (pl.col("binance_perp_close") - pl.col("binance_index_close"))
                    / pl.col("binance_index_close")
                    * 1e4
                ).alias("binance_basis_bps"),
            )
            .with_columns(
                (pl.col("bybit_basis_bps") - pl.col("binance_basis_bps")).alias("basis_diff_bps"),
                (pl.col("bybit_prem_bps") - pl.col("binance_prem_bps")).alias("prem_diff_bps"),
            )
            .join(fund_daily, on="date", how="left")
            .select(
                [
                    "date",
                    "symbol",
                    pl.col("bybit_perp_close").round(2),
                    pl.col("bybit_index_close").round(2),
                    pl.col("binance_perp_close").round(2),
                    pl.col("binance_index_close").round(2),
                    pl.col("bybit_basis_bps").round(2),
                    pl.col("binance_basis_bps").round(2),
                    pl.col("basis_diff_bps").round(2),
                    pl.col("bybit_prem_bps").round(2),
                    pl.col("binance_prem_bps").round(2),
                    pl.col("prem_diff_bps").round(2),
                    pl.col("bybit_fund_daily_ann").round(3),
                    pl.col("binance_fund_daily_ann").round(3),
                    pl.col("spread_daily_ann").round(3),
                ]
            )
            .sort("date")
        )
        frames.append(df)

    return pl.concat(frames).sort(["symbol", "date"])


def _build_carry_waterfall(panel: pl.DataFrame) -> pl.DataFrame:
    strategies = [
        ("hyst_10pct_vip0_taker", 10.0, VIP0_TAKER_RT_FEE_BPS, TAKER_SLIPPAGE_RT_BPS, True, 0),
        ("hyst_10pct_vip0_taker_lag1", 10.0, VIP0_TAKER_RT_FEE_BPS, TAKER_SLIPPAGE_RT_BPS, True, 1),
        ("hyst_10pct_vip0_maker", 10.0, VIP0_MAKER_RT_FEE_BPS, MAKER_SLIPPAGE_RT_BPS, True, 0),
        ("hyst_10pct_mm_2bp", 10.0, MM_VIP9_RT_COST_BPS, 0.0, True, 0),
        ("hyst_20pct_vip0_taker", 20.0, VIP0_TAKER_RT_FEE_BPS, TAKER_SLIPPAGE_RT_BPS, True, 0),
        ("hyst_20pct_vip0_maker", 20.0, VIP0_MAKER_RT_FEE_BPS, MAKER_SLIPPAGE_RT_BPS, True, 0),
        ("hyst_20pct_mm_2bp", 20.0, MM_VIP9_RT_COST_BPS, 0.0, True, 0),
        ("always_on_vip0_taker", 0.0, VIP0_TAKER_RT_FEE_BPS, TAKER_SLIPPAGE_RT_BPS, False, 0),
    ]

    rows: list[dict] = []
    for sym in SYMBOLS:
        sub = panel.filter(pl.col("symbol") == sym).sort("ts_utc")
        sp_dec = (sub["bybit_rate"] - sub["binance_rate"]).to_numpy()
        for strat_name, th, fee_bps, slip_bps, hyst, lag in strategies:
            res = _simulate_carry(
                sp_dec,
                threshold_ann=th,
                fee_rt_bps=fee_bps,
                slip_rt_bps=slip_bps,
                hysteresis=hyst,
                lag=lag,
            )
            rows.append(
                {
                    "symbol": sym,
                    "strategy": strat_name,
                    **{k: round(v, 3) for k, v in res.items()},
                }
            )
        static_res = _simulate_static_hold(sp_dec, fee_rt_bps=VIP0_TAKER_RT_FEE_BPS, slip_rt_bps=TAKER_SLIPPAGE_RT_BPS)
        rows.append(
            {
                "symbol": sym,
                "strategy": "static_1y_vip0_taker",
                **{k: round(v, 3) for k, v in static_res.items()},
            }
        )

    df = pl.DataFrame(rows)

    # Append equal-weight 8-symbol average rows for each strategy
    ew = (
        df.group_by("strategy")
        .agg(
            pl.lit("EQUAL_WEIGHT_8").alias("symbol"),
            pl.col("gross_notional_pct").mean().round(3),
            pl.col("capital_split_drag_pct").mean().round(3),
            pl.col("gross_equity_pct").mean().round(3),
            pl.col("fee_drag_pct").mean().round(3),
            pl.col("slippage_drag_pct").mean().round(3),
            pl.col("net_equity_pct").mean().round(3),
            pl.col("active_pct").mean().round(3),
            pl.col("round_trips").mean().round(3),
        )
        .select(df.columns)
    )
    return pl.concat([df, ew]).sort(["strategy", "symbol"])


def _generate_hero_png(panel: pl.DataFrame, summary: pl.DataFrame) -> Path:
    """Render a crisp 1200x630 Delomite dark-theme OG hero card from frozen data."""
    w, h = 1200, 630
    bg = (14, 14, 16)
    panel_bg = (22, 22, 26)
    grid_c = (38, 38, 44)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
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
    f_title = _font(38, bold=True)
    f_sub = _font(20, bold=False)
    f_axis = _font(15, bold=False)
    f_lbl = _font(16, bold=True)

    # Header
    draw.rectangle([60, 42, 340, 74], outline=gold, width=2)
    draw.text((74, 48), "DELOMITE RESEARCH · STUDY 3", fill=gold, font=f_tag)
    draw.text((60, 92), "Funding & Basis: Bybit vs Binance", fill=text_c, font=f_title)
    draw.text(
        (60, 144),
        "8 USDT Perps · 2025-12-01 to 2026-11-30 UTC · Annualized 7d Rolling BTC Funding",
        fill=grey,
        font=f_sub,
    )

    # Chart panel
    x0, y0, x1, y1 = 60, 195, 1140, 520
    draw.rectangle([x0, y0, x1, y1], fill=panel_bg, outline=grid_c, width=1)

    btc = (
        panel.filter(pl.col("symbol") == "BTCUSDT")
        .sort("ts_utc")
        .with_columns(
            pl.col("bybit_ann").rolling_mean(21).alias("byb_7d"),
            pl.col("binance_ann").rolling_mean(21).alias("bn_7d"),
        )
        .drop_nulls(["byb_7d", "bn_7d"])
    )
    byb_vals = btc["byb_7d"].to_numpy()
    bn_vals = btc["bn_7d"].to_numpy()
    ymin = min(float(byb_vals.min()), float(bn_vals.min()), -4.0)
    ymax = max(float(byb_vals.max()), float(bn_vals.max()), 12.0)
    pad = (ymax - ymin) * 0.12
    ymin, ymax = math.floor(ymin - pad), math.ceil(ymax + pad)

    cx0, cy0, cx1, cy1 = x0 + 68, y0 + 28, x1 - 28, y1 - 38

    def _xy(i: int, n: int, val: float) -> tuple[float, float]:
        px = cx0 + (cx1 - cx0) * (i / max(n - 1, 1))
        py = cy1 - (cy1 - cy0) * ((val - ymin) / (ymax - ymin))
        return px, py

    # Horizontal gridlines
    for tick in range(int(ymin // 4) * 4, int(ymax) + 1, 4):
        if tick < ymin or tick > ymax:
            continue
        _, py = _xy(0, 2, float(tick))
        line_c = (70, 70, 80) if tick == 0 else grid_c
        draw.line([(cx0, py), (cx1, py)], fill=line_c, width=2 if tick == 0 else 1)
        draw.text((x0 + 12, py - 8), f"{tick:+.0f}%", fill=grey, font=f_axis)

    # Series polylines
    n_pts = len(byb_vals)
    pts_bn = [_xy(i, n_pts, float(v)) for i, v in enumerate(bn_vals)]
    pts_byb = [_xy(i, n_pts, float(v)) for i, v in enumerate(byb_vals)]
    draw.line(pts_bn, fill=teal, width=3)
    draw.line(pts_byb, fill=gold, width=3)

    # Legend inside chart
    draw.line([(cx0 + 14, cy0 + 12), (cx0 + 46, cy0 + 12)], fill=gold, width=4)
    draw.text((cx0 + 56, cy0 + 3), "Bybit BTCUSDT (7d avg)", fill=text_c, font=f_lbl)
    draw.line([(cx0 + 310, cy0 + 12), (cx0 + 342, cy0 + 12)], fill=teal, width=4)
    draw.text((cx0 + 352, cy0 + 3), "Binance BTCUSDT (7d avg)", fill=text_c, font=f_lbl)

    # Footer KPI strip
    btc_row = summary.filter(pl.col("symbol") == "BTCUSDT").to_dicts()[0]
    med_hl = float(summary["spread_halflife_h"].median())
    kpi = (
        f"BTC spread std: {btc_row['spread_std_ann']:.1f}% ann   ·   "
        f"Median cross-venue half-life: {med_hl:.1f}h   ·   "
        f"Data cutoff: {CUTOFF.isoformat()} UTC"
    )
    draw.text((60, 558), kpi, fill=gold, font=f_sub)
    draw.text((60, 590), "Source: Bybit v5 & Binance USD-M public APIs · research.delomite.com", fill=grey, font=f_axis)

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="UTC",
        notes=(
            "12-month aligned 8h funding panel across 8 major USDT perps on Bybit and Binance, "
            "BTC 7-day realized volatility terciles, BTC/ETH daily perp-vs-index basis & premium, "
            "and cross-venue carry cost-waterfall decompositions. All timestamps in UTC."
        ),
    )

    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    panel, summary_metrics, vol_regimes, vol_regime_summary = _build_funding_and_vol()
    basis_daily = _build_basis_daily(panel)
    carry_waterfall = _build_carry_waterfall(panel)

    fz.write(panel, "funding_spreads", csv=True)
    fz.write(summary_metrics, "summary_metrics", csv=True)
    fz.write(vol_regimes, "vol_regimes", csv=True)
    fz.write(vol_regime_summary, "vol_regime_summary", csv=True)
    fz.write(basis_daily, "basis_daily", csv=True)
    fz.write(carry_waterfall, "carry_waterfall", csv=True)

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(panel, summary_metrics)
    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"Panel rows: {panel.height}, Summary rows: {summary_metrics.height}, Waterfall rows: {carry_waterfall.height}")


if __name__ == "__main__":
    main()
