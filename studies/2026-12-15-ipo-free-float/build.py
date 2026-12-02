"""Offline step for 2026-12-15-ipo-free-float: raw files -> frozen Parquet/CSV + manifest.json.

Must not use the network. Re-running on the same raw files produces identical output.

Stage 1.5 (KSEI monthly + Yahoo Finance daily <CODE>.JK OHLCV + IHSG benchmark):
  - Parses all KSEI BalanceposEfek*.zip and StatisEfek*.txt.zip in data/raw/ksei/
  - Parses IHSG (^JKSE) daily benchmark in data/raw/yahoo/jkse_daily.json
  - Parses daily <CODE>.JK OHLCV JSONs in data/raw/yahoo_daily/
  - Computes real daily post-listing metrics (t = 0..180 trading days before 2026-11-30):
      * first_open, first_close, day1_intraday_ret_pct (close/open - 1; distinct from offer-price pop)
      * 30 / 90 / 180 trading-day BHAR vs IHSG (^JKSE) using split+dividend adjclose
      * Peak-to-180d drawdown and worst running peak-to-trough drawdown in [0, 180]
      * Post-day-30 liquidity (t = 31..180): median daily IDR value traded, daily Amihud illiquidity
        via qlib.stats.amihud (|r| / value_idr * 1e9), zero-volume day share %
      * IDX Auto-Rejection (ARA / ARB) regime-aware daily limit-hit proxy streaks from t = 1 onward
        (using split-unadjusted nominal prices for IDX price bands; Acceleration/FCA 10% caveat noted)
  - Freezes:
      * ksei_monthly_equities.{parquet,csv}
      * ksei_new_entrants.{parquet,csv} (enriched with daily Stage 1.5 metrics)
      * daily_bhar_paths.{parquet,csv} (aggregated by scripless bucket & trading day 0..180)
      * ksei_entrant_paths.{parquet,csv} (monthly m0..m12 paths)
      * ihsg_monthly.{parquet,csv}
  - Generates figures/hero.png (1200x630) directly from frozen daily BHAR & drawdown data
  - Writes editable template data/raw/manual_ipo_register_template.csv

Stage 2 (when manual drop-in CSVs are placed in data/raw/):
  - Automatically detects and merges data/raw/manual_ipo_register.csv (and
    optional data/raw/manual_events.csv) into ksei_new_entrants, computing true
    day-1 close-vs-offer-price pop and prospectus float buckets.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from PIL import Image, ImageDraw, ImageFont

from qlib.freeze import Freezer
from qlib.stats import amihud

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
MANUAL_REGISTER_PATH = RAW / "manual_ipo_register.csv"
MANUAL_EVENTS_PATH = RAW / "manual_events.csv"
MANUAL_TEMPLATE_PATH = RAW / "manual_ipo_register_template.csv"
HERO_PATH = HERE / "figures" / "hero.png"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2020, 12, 30)  # Dec 2020 baseline to detect Jan 2021 IPOs
WINDOW_END = CUTOFF
COHORT_START = date(2021, 1, 1)
COHORT_END = date(2026, 5, 31)     # >= 180 calendar days before 2026-11-30 cutoff
MAX_TRADING_DAY = 180

BUCKET_ORDER = [
    "<15%",
    "15–20%",
    "20–30%",
    "30–50%",
    "≥50% (incl. 100% scripless)",
]

BAL_COLS = [
    "date_str", "code", "type", "sec_num", "price",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]

INT_COLS = [
    "sec_num",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]


def _read_first_txt_from_zip(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")


def _load_balancepos_equities() -> pl.DataFrame:
    zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    if not zips:
        raise FileNotFoundError(f"No BalanceposEfek*.zip files found in {KSEI_DIR}. Run pull.py first.")

    frames: list[pl.DataFrame] = []
    for zp in zips:
        raw = _read_first_txt_from_zip(zp)
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            new_columns=BAL_COLS,
            schema_overrides={c: pl.Utf8 for c in BAL_COLS},
            truncate_ragged_lines=True,
            quote_char=None,
        )
        frames.append(df.filter(pl.col("type").str.strip_chars() == "EQUITY"))

    bal = pl.concat(frames).with_columns(
        pl.col("date_str").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("date"),
        pl.col("code").str.strip_chars().str.to_uppercase(),
        pl.col("price").str.strip_chars().cast(pl.Float64, strict=False),
        *[pl.col(c).str.strip_chars().cast(pl.Int64, strict=False).fill_null(0) for c in INT_COLS],
    )

    bal = (
        bal.filter(pl.col("date").is_not_null() & (pl.col("date") <= CUTOFF))
        .with_columns(
            (pl.col("local_total") + pl.col("foreign_total")).alias("total_scripless"),
        )
        .with_columns(
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("total_scripless") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("scripless_pct"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("local_id") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("local_id_pct"),
            pl.when(pl.col("total_scripless") > 0)
            .then(100.0 * pl.col("local_id") / pl.col("total_scripless"))
            .otherwise(None)
            .round(4)
            .alias("local_id_share_of_scripless"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("local_cp") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("local_cp_pct"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("foreign_total") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("foreign_pct"),
            (pl.col("price") * pl.col("sec_num").cast(pl.Float64)).alias("implied_mcap_idr"),
        )
        .select(
            "date", "code", "sec_num", "price", "implied_mcap_idr",
            "total_scripless", "local_total", "foreign_total",
            "local_id", "local_cp", "local_mf", "local_is", "local_pf", "local_ib", "local_sc",
            "foreign_id", "foreign_cp", "foreign_mf", "foreign_is", "foreign_pf", "foreign_ib", "foreign_sc",
            "scripless_pct", "local_id_pct", "local_id_share_of_scripless", "local_cp_pct", "foreign_pct",
        )
        .sort("code", "date")
    )
    return bal


def _load_statis_metadata() -> pl.DataFrame:
    zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not zips:
        raise FileNotFoundError(f"No StatisEfek*.zip files found in {KSEI_DIR}. Run pull.py first.")

    frames: list[pl.DataFrame] = []
    for zp in zips:
        raw = _read_first_txt_from_zip(zp)
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            infer_schema_length=0,
            truncate_ragged_lines=True,
            quote_char=None,
        )
        frames.append(
            df.filter(pl.col("Type").str.strip_chars() == "EQUITY").select(
                pl.col("Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("obs_date"),
                pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
                pl.col("Issuer").str.strip_chars().alias("issuer"),
                pl.col("Isin Code").str.strip_chars().alias("isin"),
                pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
                pl.col("Listing Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("listing_date"),
                pl.col("Sector").str.strip_chars().alias("sector"),
                pl.col("Nominal Value").str.strip_chars().cast(pl.Float64, strict=False).alias("nominal_value_idr"),
            )
        )

    stat = (
        pl.concat(frames)
        .filter(pl.col("obs_date").is_not_null() & (pl.col("obs_date") <= CUTOFF))
        .sort("obs_date")
        .group_by("code")
        .agg(
            pl.col("issuer").filter(pl.col("issuer") != "").last().alias("issuer"),
            pl.col("isin").filter(pl.col("isin") != "").last().alias("isin"),
            pl.col("exchange").filter(pl.col("exchange") != "").last().alias("exchange"),
            pl.col("listing_date").drop_nulls().first().alias("listing_date"),
            pl.col("sector").filter(pl.col("sector") != "").last().alias("sector"),
            pl.col("nominal_value_idr").drop_nulls().first().alias("nominal_value_idr"),
        )
        .sort("code")
    )
    return stat


def _load_ihsg_daily() -> pl.DataFrame:
    if not YAHOO_JKSE_PATH.exists():
        return pl.DataFrame(schema={"ihsg_trade_date": pl.Date, "ihsg_close": pl.Float64})

    payload = json.loads(YAHOO_JKSE_PATH.read_text())
    res = payload["chart"]["result"][0]
    timestamps = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]

    rows = []
    for ts, cl in zip(timestamps, closes, strict=True):
        if cl is None or cl <= 0:
            continue
        d = datetime.fromtimestamp(ts, tz=WIB).date()
        if d <= CUTOFF:
            rows.append({"ihsg_trade_date": d, "ihsg_close": round(float(cl), 4)})

    return pl.DataFrame(rows).unique(subset=["ihsg_trade_date"], keep="last").sort("ihsg_trade_date")


def _load_ihsg_monthly(ihsg_daily: pl.DataFrame, ksei_dates: list[date]) -> pl.DataFrame:
    if ihsg_daily.height == 0:
        return pl.DataFrame(schema={"date": pl.Date, "ihsg_close": pl.Float64, "ihsg_trade_date": pl.Date})
    grid = pl.DataFrame({"date": sorted(ksei_dates)}).sort("date")
    monthly = grid.join_asof(ihsg_daily, left_on="date", right_on="ihsg_trade_date", strategy="backward")
    return monthly.with_columns(pl.col("ihsg_close").round(2))


def _assign_scripless_bucket(expr: pl.Expr) -> pl.Expr:
    return (
        pl.when(expr < 15.0).then(pl.lit("<15%"))
        .when(expr < 20.0).then(pl.lit("15–20%"))
        .when(expr < 30.0).then(pl.lit("20–30%"))
        .when(expr < 50.0).then(pl.lit("30–50%"))
        .otherwise(pl.lit("≥50% (incl. 100% scripless)"))
    )


def _assign_prospectus_bucket(expr: pl.Expr) -> pl.Expr:
    return (
        pl.when(expr.is_null()).then(pl.lit(None, dtype=pl.Utf8))
        .when(expr < 15.0).then(pl.lit("<15%"))
        .when(expr < 20.0).then(pl.lit("15–20%"))
        .when(expr < 30.0).then(pl.lit("20–30%"))
        .otherwise(pl.lit(">30%"))
    )


def _idx_tick(price: float) -> float:
    if price < 200.0:
        return 1.0
    if price < 500.0:
        return 2.0
    if price < 2000.0:
        return 5.0
    if price < 5000.0:
        return 10.0
    return 25.0


def _idx_limit_bands(prev_nom_close: float, trade_date: date) -> tuple[float, float] | None:
    """Return (ara_pct, arb_pct) for IDX Main/Development board rules on trade_date.

    Note: Acceleration Board (10% symmetric) and Special Monitoring Board / FCA (10%)
    cannot be separated until Stage 2 board & surveillance metadata are merged.
    """
    if prev_nom_close < 50.0:
        return None
    if prev_nom_close < 200.0:
        ara_pct = 0.35
    elif prev_nom_close <= 5000.0:
        ara_pct = 0.25
    else:
        ara_pct = 0.20

    if trade_date < date(2023, 6, 5):
        arb_pct = 0.07  # COVID-era asymmetric 7% ARB
    elif trade_date < date(2023, 9, 4):
        arb_pct = 0.15  # Phase 1 normalization (15% ARB)
    elif trade_date < date(2025, 4, 8):
        arb_pct = ara_pct  # Phase 2 symmetric 35%/25%/20% ARB
    else:
        arb_pct = 0.15  # IDX April 8, 2025 15% ARB adjustment

    return ara_pct, arb_pct


def _is_ara_hit(prev_nom: float, cur_nom: float, trade_date: date, volume: float) -> bool:
    if volume <= 0 or prev_nom < 50.0:
        return False
    bands = _idx_limit_bands(prev_nom, trade_date)
    if bands is None:
        return False
    ara_pct, _ = bands
    raw_up = prev_nom * (1.0 + ara_pct)
    tick = _idx_tick(raw_up)
    ara_price = math.floor((raw_up + 1e-9) / tick) * tick
    ret = cur_nom / prev_nom - 1.0
    return cur_nom >= (ara_price - tick - 1e-6) and ret >= (ara_pct - 0.025)


def _is_arb_hit(prev_nom: float, cur_nom: float, trade_date: date, volume: float) -> bool:
    if volume <= 0 or prev_nom <= 50.0 or cur_nom >= prev_nom:
        return False
    bands = _idx_limit_bands(prev_nom, trade_date)
    if bands is None:
        return False
    _, arb_pct = bands
    raw_dn = max(50.0, prev_nom * (1.0 - arb_pct))
    tick = _idx_tick(raw_dn)
    arb_price = math.ceil((raw_dn - 1e-9) / tick) * tick
    ret = cur_nom / prev_nom - 1.0
    if raw_dn <= 50.0:
        return cur_nom <= 50.5 and ret <= -0.02
    return cur_nom <= (arb_price + tick + 1e-6) and ret <= -(arb_pct - 0.025)


def _compute_daily_metrics(
    entrants: pl.DataFrame,
    ihsg_daily: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Parse cached data/raw/yahoo_daily/{CODE}.json and compute Stage 1.5 daily metrics + aggregated BHAR paths."""
    if not YAHOO_DAILY_DIR.exists():
        return entrants, pl.DataFrame()

    # Build fast IHSG date -> close lookup using backward asof alignment
    ihsg_dates = ihsg_daily["ihsg_trade_date"].to_list()
    ihsg_closes = ihsg_daily["ihsg_close"].to_list()

    def _lookup_ihsg(d: date) -> float | None:
        if not ihsg_dates:
            return None
        lo, hi = 0, len(ihsg_dates) - 1
        ans = -1
        while lo <= hi:
            mid = (lo + hi) // 2
            if ihsg_dates[mid] <= d:
                ans = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return ihsg_closes[ans] if ans >= 0 else None

    metric_rows: list[dict] = []
    long_path_rows: list[dict] = []

    for erow in entrants.select("code", "listing_date", "scripless_bucket").iter_rows(named=True):
        code = erow["code"]
        ld = erow["listing_date"]
        bucket = erow["scripless_bucket"]
        jpath = YAHOO_DAILY_DIR / f"{code}.json"

        base = {
            "code": code,
            "has_yahoo_daily": False,
            "yahoo_first_trade_date": None,
            "yahoo_trading_days_obs": 0,
            "had_yahoo_split": False,
            "first_open": None,
            "first_close": None,
            "day1_intraday_ret_pct": None,
            "ret_30d_pct": None,
            "ret_90d_pct": None,
            "ret_180d_pct": None,
            "bhar_30d_pct": None,
            "bhar_90d_pct": None,
            "bhar_180d_pct": None,
            "peak_day_180d": None,
            "peak_gain_180d_pct": None,
            "peak_to_180d_drawdown_pct": None,
            "max_drawdown_180d_pct": None,
            "below_d0_close_at_180d": None,
            "median_daily_val_post30_idr": None,
            "median_daily_val_post30_m": None,
            "amihud_post30": None,
            "zero_vol_day_share_post30_pct": None,
            "consec_ara_from_t1": None,
            "ara_days_first_30": None,
            "ara_days_180d": None,
            "arb_days_180d": None,
            "max_consec_arb_180d": None,
        }

        if not jpath.exists():
            metric_rows.append(base)
            continue

        payload = json.loads(jpath.read_text())
        res_list = (payload.get("chart") or {}).get("result") or []
        if not res_list:
            metric_rows.append(base)
            continue

        res = res_list[0]
        ts_list = res.get("timestamp") or []
        quote = (res.get("indicators") or {}).get("quote", [{}])[0]
        adj_list = (res.get("indicators") or {}).get("adjclose", [{}])[0].get("adjclose")
        opens = quote.get("open") or []
        closes = quote.get("close") or []
        vols = quote.get("volume") or []
        if adj_list is None:
            adj_list = closes

        # Parse split events so we can recover exact historical nominal IDR prices for IDX ARA/ARB price bands.
        splits_raw = (res.get("events") or {}).get("splits") or {}
        splits: list[tuple[date, float]] = []
        for k, sp in splits_raw.items():
            num = float(sp.get("numerator") or 1.0)
            den = float(sp.get("denominator") or 1.0)
            if num > 0 and den > 0:
                sp_dt = datetime.fromtimestamp(int(k), tz=WIB).date()
                splits.append((sp_dt, num / den))

        # Extract valid post-listing daily bars up to CUTOFF, deduplicated by date.
        by_date: dict[date, tuple[float, float, float, float]] = {}
        for ts, op, cl, vl, aj in zip(ts_list, opens, closes, vols, adj_list, strict=True):
            if cl is None or cl <= 0:
                continue
            dt = datetime.fromtimestamp(ts, tz=WIB).date()
            if dt < ld or dt > CUTOFF:
                continue
            adj_val = float(aj) if (aj is not None and aj > 0) else float(cl)
            op_val = float(op) if (op is not None and op > 0) else float(cl)
            vol_val = float(vl) if (vl is not None and vl >= 0) else 0.0
            by_date[dt] = (op_val, float(cl), vol_val, adj_val)

        if not by_date:
            metric_rows.append(base)
            continue

        sorted_dates = sorted(by_date.keys())
        n_obs = len(sorted_dates)

        def _split_factor(d: date, ticker_splits: list[tuple[date, float]] = splits) -> float:
            f = 1.0
            for sp_dt, ratio in ticker_splits:
                if sp_dt > d:
                    f *= ratio
            return f

        # Build aligned daily arrays for t = 0 .. min(180, n_obs - 1)
        win_len = min(MAX_TRADING_DAY + 1, n_obs)
        win_dates = sorted_dates[:win_len]
        win_open = np.array([by_date[d][0] for d in win_dates], dtype=float)
        win_close = np.array([by_date[d][1] for d in win_dates], dtype=float)
        win_vol = np.array([by_date[d][2] for d in win_dates], dtype=float)
        win_adj = np.array([by_date[d][3] for d in win_dates], dtype=float)
        win_nom_close = np.array([by_date[d][1] * _split_factor(d) for d in win_dates], dtype=float)
        win_nom_open = np.array([by_date[d][0] * _split_factor(d) for d in win_dates], dtype=float)
        # Yahoo split-adjusts close and volume inversely, so close * volume equals true IDR traded value.
        win_val_idr = win_close * win_vol
        win_ihsg = np.array([_lookup_ihsg(d) or np.nan for d in win_dates], dtype=float)

        adj0 = win_adj[0]
        ihsg0 = win_ihsg[0]
        stock_cum_ret = (win_adj / adj0) - 1.0
        ihsg_cum_ret = (win_ihsg / ihsg0) - 1.0 if not np.isnan(ihsg0) and ihsg0 > 0 else np.full(win_len, np.nan)
        bhar_pct = (stock_cum_ret - ihsg_cum_ret) * 100.0
        rel_price = (win_adj / adj0) * 100.0
        ihsg_rel = (win_ihsg / ihsg0) * 100.0 if not np.isnan(ihsg0) and ihsg0 > 0 else np.full(win_len, np.nan)
        running_peak = np.maximum.accumulate(win_adj)
        running_dd_pct = (win_adj / running_peak - 1.0) * 100.0

        # Emit per-day observations for aggregated daily_bhar_paths
        for t in range(win_len):
            long_path_rows.append(
                {
                    "scripless_bucket": bucket,
                    "t": t,
                    "bhar_pct": float(bhar_pct[t]) if not np.isnan(bhar_pct[t]) else None,
                    "rel_price": float(rel_price[t]),
                    "ihsg_rel": float(ihsg_rel[t]) if not np.isnan(ihsg_rel[t]) else None,
                    "dd_pct": float(running_dd_pct[t]),
                }
            )

        # Day-0 intraday return (open -> close; distinct from close-vs-offer-price pop)
        d1_intraday = 100.0 * (win_close[0] / win_open[0] - 1.0)

        # 30 / 90 / 180 trading-day returns & BHAR (null if censored before horizon)
        def _at_t(arr: np.ndarray, idx: int) -> float | None:
            if idx >= len(arr) or np.isnan(arr[idx]):
                return None
            return round(float(arr[idx]), 2)

        ret_30 = _at_t(stock_cum_ret * 100.0, 30)
        ret_90 = _at_t(stock_cum_ret * 100.0, 90)
        ret_180 = _at_t(stock_cum_ret * 100.0, 180)
        bhar_30 = _at_t(bhar_pct, 30)
        bhar_90 = _at_t(bhar_pct, 90)
        bhar_180 = _at_t(bhar_pct, 180)

        # Peak & drawdown metrics over [0, min(180, n_obs - 1)]
        peak_idx = int(np.argmax(win_adj))
        peak_adj = float(win_adj[peak_idx])
        peak_gain_pct = round(100.0 * (peak_adj / adj0 - 1.0), 2)
        max_dd_180 = round(float(np.min(running_dd_pct)), 2)
        if win_len > MAX_TRADING_DAY:
            peak_to_180_dd = round(100.0 * (float(win_adj[MAX_TRADING_DAY]) / peak_adj - 1.0), 2)
            below_d0_180: bool | None = bool(win_adj[MAX_TRADING_DAY] < adj0)
        else:
            peak_to_180_dd = None
            below_d0_180 = None

        # Post-day-30 liquidity (t = 31 .. min(180, n_obs - 1))
        if win_len > 31:
            post30_rets = (win_adj[31:] / win_adj[30:-1]) - 1.0
            post30_vals = win_val_idr[31:]
            post30_vols = win_vol[31:]
            med_val_idr = float(np.median(post30_vals))
            ami = amihud(pl.Series(post30_rets), pl.Series(post30_vals), scale=1e9)
            ami_clean = None if math.isnan(ami) else round(float(ami), 6)
            zero_vol_share = round(100.0 * float(np.mean(post30_vols <= 0)), 2)
        else:
            med_val_idr = None
            ami_clean = None
            zero_vol_share = None

        # IDX Auto-Rejection (ARA / ARB) daily limit-hit proxy streaks from t = 1 onward
        ara_flags = [
            _is_ara_hit(float(win_nom_close[t - 1]), float(win_nom_close[t]), win_dates[t], float(win_vol[t]))
            for t in range(1, win_len)
        ]
        arb_flags = [
            _is_arb_hit(float(win_nom_close[t - 1]), float(win_nom_close[t]), win_dates[t], float(win_vol[t]))
            for t in range(1, win_len)
        ]

        consec_ara_t1 = 0
        for hit in ara_flags:
            if hit:
                consec_ara_t1 += 1
            else:
                break

        ara_first_30 = sum(ara_flags[:30])
        ara_180 = sum(ara_flags)
        arb_180 = sum(arb_flags)

        max_consec_arb = 0
        cur_arb = 0
        for hit in arb_flags:
            if hit:
                cur_arb += 1
                if cur_arb > max_consec_arb:
                    max_consec_arb = cur_arb
            else:
                cur_arb = 0

        base.update(
            {
                "has_yahoo_daily": True,
                "yahoo_first_trade_date": win_dates[0],
                "yahoo_trading_days_obs": n_obs,
                "had_yahoo_split": len(splits) > 0,
                "first_open": round(float(win_nom_open[0]), 2),
                "first_close": round(float(win_nom_close[0]), 2),
                "day1_intraday_ret_pct": round(float(d1_intraday), 2),
                "ret_30d_pct": ret_30,
                "ret_90d_pct": ret_90,
                "ret_180d_pct": ret_180,
                "bhar_30d_pct": bhar_30,
                "bhar_90d_pct": bhar_90,
                "bhar_180d_pct": bhar_180,
                "peak_day_180d": peak_idx,
                "peak_gain_180d_pct": peak_gain_pct,
                "peak_to_180d_drawdown_pct": peak_to_180_dd,
                "max_drawdown_180d_pct": max_dd_180,
                "below_d0_close_at_180d": below_d0_180,
                "median_daily_val_post30_idr": round(med_val_idr, 2) if med_val_idr is not None else None,
                "median_daily_val_post30_m": round(med_val_idr / 1e6, 2) if med_val_idr is not None else None,
                "amihud_post30": ami_clean,
                "zero_vol_day_share_post30_pct": zero_vol_share,
                "consec_ara_from_t1": consec_ara_t1,
                "ara_days_first_30": ara_first_30,
                "ara_days_180d": ara_180,
                "arb_days_180d": arb_180,
                "max_consec_arb_180d": max_consec_arb,
            }
        )
        metric_rows.append(base)

    daily_df = pl.DataFrame(metric_rows)
    enriched = entrants.join(daily_df, on="code", how="left")

    # Aggregate daily BHAR paths by scripless_bucket + "All buckets" across t = 0..180
    long_df = pl.DataFrame(long_path_rows)
    by_bucket = long_df.group_by("scripless_bucket", "t").agg(
        pl.len().alias("n"),
        pl.col("bhar_pct").median().round(2).alias("bhar_median_pct"),
        pl.col("bhar_pct").mean().round(2).alias("bhar_mean_pct"),
        pl.col("bhar_pct").quantile(0.25).round(2).alias("bhar_p25_pct"),
        pl.col("bhar_pct").quantile(0.75).round(2).alias("bhar_p75_pct"),
        pl.col("rel_price").median().round(2).alias("rel_price_median"),
        pl.col("ihsg_rel").median().round(2).alias("ihsg_rel_median"),
        pl.col("dd_pct").median().round(2).alias("dd_median_pct"),
    )
    all_bucket = long_df.group_by("t").agg(
        pl.len().alias("n"),
        pl.col("bhar_pct").median().round(2).alias("bhar_median_pct"),
        pl.col("bhar_pct").mean().round(2).alias("bhar_mean_pct"),
        pl.col("bhar_pct").quantile(0.25).round(2).alias("bhar_p25_pct"),
        pl.col("bhar_pct").quantile(0.75).round(2).alias("bhar_p75_pct"),
        pl.col("rel_price").median().round(2).alias("rel_price_median"),
        pl.col("ihsg_rel").median().round(2).alias("ihsg_rel_median"),
        pl.col("dd_pct").median().round(2).alias("dd_median_pct"),
    ).with_columns(pl.lit("All buckets").alias("scripless_bucket")).select(by_bucket.columns)

    all_order = ["All buckets"] + BUCKET_ORDER
    daily_bhar_paths = (
        pl.concat([all_bucket, by_bucket])
        .with_columns(pl.col("scripless_bucket").cast(pl.Enum(all_order)).alias("_ord"))
        .sort("_ord", "t")
        .drop("_ord")
    )
    return enriched, daily_bhar_paths


def _build_entrants_and_paths(
    monthly: pl.DataFrame,
    ihsg_monthly: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Derive 2021-01..2026-05 IDX new-entrant register and m0..m12 paths."""
    ksei_bounds = monthly.group_by("code").agg(
        pl.col("date").min().alias("first_ksei_date"),
        pl.col("date").max().alias("last_ksei_date"),
    )

    post = (
        monthly.filter(
            (pl.col("exchange") == "IDX")
            & (pl.col("listing_date") >= COHORT_START)
            & (pl.col("listing_date") <= COHORT_END)
            & (pl.col("date") >= pl.col("listing_date"))
        )
        .sort("code", "date")
        .with_columns((pl.cum_count("date").over("code") - 1).alias("month_idx"))
        .join(ihsg_monthly.select("date", "ihsg_close"), on="date", how="left")
    )

    m0 = post.filter(pl.col("month_idx") == 0).select(
        "code",
        "issuer",
        "isin",
        "sector",
        "exchange",
        "listing_date",
        pl.col("listing_date").dt.year().alias("listing_year"),
        pl.col("date").alias("first_post_listing_date"),
        pl.col("price").alias("price_m0"),
        pl.col("sec_num").alias("sec_num_m0"),
        pl.col("total_scripless").alias("total_scripless_m0"),
        pl.col("implied_mcap_idr").alias("implied_mcap_m0_idr"),
        (pl.col("implied_mcap_idr") / 1e12).round(4).alias("implied_mcap_m0_t"),
        ((pl.col("price") * pl.col("total_scripless").cast(pl.Float64)) / 1e9)
        .round(2)
        .alias("implied_scripless_val_m0_b"),
        pl.col("scripless_pct").alias("scripless_pct_m0"),
        _assign_scripless_bucket(pl.col("scripless_pct")).alias("scripless_bucket"),
        pl.col("local_id_pct").alias("local_id_pct_m0"),
        pl.col("local_id_share_of_scripless").alias("local_id_share_of_scripless_m0"),
        pl.col("local_cp_pct").alias("local_cp_pct_m0"),
        pl.col("foreign_pct").alias("foreign_pct_m0"),
        (pl.col("local_id_pct") + pl.col("foreign_pct")).round(4).alias("retail_plus_foreign_pct_m0"),
        pl.col("ihsg_close").alias("ihsg_m0"),
    )

    paths = (
        post.filter(pl.col("month_idx") <= 12)
        .join(
            m0.select("code", "listing_year", "scripless_bucket", "price_m0", "ihsg_m0"),
            on="code",
            how="inner",
        )
        .sort("code", "month_idx")
        .with_columns(
            (100.0 * pl.col("price") / pl.col("price_m0")).round(2).alias("rel_price"),
            pl.col("price").cum_max().over("code").alias("cum_peak_price"),
            pl.when(pl.col("ihsg_m0").is_not_null() & (pl.col("ihsg_m0") > 0))
            .then((100.0 * pl.col("ihsg_close") / pl.col("ihsg_m0")).round(2))
            .otherwise(None)
            .alias("ihsg_rel"),
        )
        .with_columns(
            (100.0 * (pl.col("price") / pl.col("cum_peak_price") - 1.0)).round(2).alias("drawdown_from_peak_pct"),
        )
        .select(
            "code", "listing_date", "listing_year", "scripless_bucket",
            "month_idx", "date", "price", "rel_price", "drawdown_from_peak_pct",
            "scripless_pct", "local_id_pct", "foreign_pct", "ihsg_rel",
        )
    )

    def _at_month(k: int, cols: dict[str, str]) -> pl.DataFrame:
        return post.filter(pl.col("month_idx") == k).select(
            "code",
            *[pl.col(src).alias(dst) for src, dst in cols.items()],
        )

    m1 = _at_month(1, {"price": "price_m1"})
    m3 = _at_month(3, {"price": "price_m3"})
    m6 = _at_month(6, {
        "date": "date_m6",
        "price": "price_m6",
        "scripless_pct": "scripless_pct_m6",
        "local_id_pct": "local_id_pct_m6",
        "foreign_pct": "foreign_pct_m6",
        "ihsg_close": "ihsg_m6",
    })
    m12 = _at_month(12, {"price": "price_m12"})

    dd6 = (
        paths.filter(pl.col("month_idx") <= 6)
        .group_by("code")
        .agg(
            pl.col("price").max().alias("peak_price_6m"),
            pl.col("price").min().alias("trough_price_6m"),
            pl.col("drawdown_from_peak_pct").min().alias("max_drawdown_6m_pct"),
        )
    )

    obs_counts = post.group_by("code").agg(pl.len().alias("months_observed_post"))

    entrants = (
        m0.join(ksei_bounds, on="code", how="left")
        .join(obs_counts, on="code", how="left")
        .join(m1, on="code", how="left")
        .join(m3, on="code", how="left")
        .join(m6, on="code", how="left")
        .join(m12, on="code", how="left")
        .join(dd6, on="code", how="left")
        .with_columns(
            (100.0 * (pl.col("price_m1") / pl.col("price_m0") - 1.0)).round(2).alias("ret_1m_pct"),
            (100.0 * (pl.col("price_m3") / pl.col("price_m0") - 1.0)).round(2).alias("ret_3m_pct"),
            (100.0 * (pl.col("price_m6") / pl.col("price_m0") - 1.0)).round(2).alias("ret_6m_pct"),
            (100.0 * (pl.col("price_m12") / pl.col("price_m0") - 1.0)).round(2).alias("ret_12m_pct"),
            (100.0 * (pl.col("price_m6") / pl.col("peak_price_6m") - 1.0)).round(2).alias("peak_to_m6_drawdown_pct"),
            (pl.col("scripless_pct_m6") - pl.col("scripless_pct_m0")).round(4).alias("delta_scripless_pct_6m"),
            (pl.col("local_id_pct_m6") - pl.col("local_id_pct_m0")).round(4).alias("delta_local_id_pct_6m"),
            pl.when(pl.col("ihsg_m0").is_not_null() & pl.col("ihsg_m6").is_not_null() & (pl.col("ihsg_m0") > 0))
            .then((100.0 * (pl.col("ihsg_m6") / pl.col("ihsg_m0") - 1.0)).round(2))
            .otherwise(None)
            .alias("ihsg_ret_6m_pct"),
            (pl.col("price_m6") < pl.col("price_m0")).alias("below_m0_at_6m"),
            (pl.col("first_ksei_date") < pl.col("listing_date")).alias("had_pre_listing_ksei_row"),
        )
        .with_columns(
            (pl.col("ret_6m_pct") - pl.col("ihsg_ret_6m_pct")).round(2).alias("excess_ret_6m_vs_ihsg_pct"),
        )
        .sort("listing_date", "code")
    )

    return entrants, paths


def _write_manual_template(entrants: pl.DataFrame) -> None:
    """Write editable manual drop-in CSV template into data/raw/."""
    template = entrants.select(
        "code",
        "listing_date",
        "issuer",
        "isin",
        "sector",
        "first_open",
        "first_close",
        "price_m0",
        "sec_num_m0",
        "scripless_pct_m0",
        "local_id_pct_m0",
        "foreign_pct_m0",
        "bhar_30d_pct",
        "bhar_90d_pct",
        "bhar_180d_pct",
        "peak_to_180d_drawdown_pct",
        "consec_ara_from_t1",
    ).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("offer_price_idr"),
        pl.lit(None, dtype=pl.Int64).alias("shares_offered"),
        pl.lit(None, dtype=pl.Int64).alias("total_shares_post_ipo"),
        pl.lit(None, dtype=pl.Float64).alias("prospectus_float_pct"),
        pl.lit(None, dtype=pl.Float64).alias("offer_size_idr"),
        pl.lit("", dtype=pl.Utf8).alias("board"),
        pl.lit(None, dtype=pl.Float64).alias("oversubscription_x"),
        pl.lit("", dtype=pl.Utf8).alias("lead_underwriter"),
        pl.lit("", dtype=pl.Utf8).alias("lockup_expiry_date"),
        pl.lit(None, dtype=pl.Float64).alias("lockup_shares_pct"),
        pl.lit(False, dtype=pl.Boolean).alias("exclude_flag"),
        pl.lit("", dtype=pl.Utf8).alias("exclude_reason"),
        pl.lit("", dtype=pl.Utf8).alias("source_url"),
    )
    template.write_csv(MANUAL_TEMPLATE_PATH)


def _merge_manual_if_present(entrants: pl.DataFrame, fz: Freezer) -> tuple[pl.DataFrame, bool]:
    """Merge data/raw/manual_ipo_register.csv (and manual_events.csv if present)."""
    if not MANUAL_REGISTER_PATH.exists():
        return entrants.with_columns(
            pl.lit(False).alias("manual_register_merged"),
            pl.lit(None, dtype=pl.Float64).alias("offer_price_idr"),
            pl.lit(None, dtype=pl.Float64).alias("prospectus_float_pct"),
            pl.lit(None, dtype=pl.Utf8).alias("prospectus_float_bucket"),
            pl.lit(None, dtype=pl.Float64).alias("day1_offer_pop_pct"),
        ), False

    manual = pl.read_csv(MANUAL_REGISTER_PATH, try_parse_dates=True).with_columns(
        pl.col("code").cast(pl.Utf8).str.strip_chars().str.to_uppercase()
    )
    keep_cols = [c for c in manual.columns if c not in entrants.columns or c == "code"]
    merged = entrants.join(manual.select(keep_cols), on="code", how="left").with_columns(
        pl.lit(True).alias("manual_register_merged"),
    )

    if "offer_price_idr" in merged.columns:
        merged = merged.with_columns(
            pl.when(
                pl.col("offer_price_idr").is_not_null()
                & (pl.col("offer_price_idr") > 0)
                & pl.col("first_close").is_not_null()
            )
            .then((100.0 * (pl.col("first_close") / pl.col("offer_price_idr") - 1.0)).round(2))
            .otherwise(None)
            .alias("day1_offer_pop_pct")
        )
    else:
        merged = merged.with_columns(pl.lit(None, dtype=pl.Float64).alias("day1_offer_pop_pct"))

    if "prospectus_float_pct" in merged.columns:
        merged = merged.with_columns(
            _assign_prospectus_bucket(pl.col("prospectus_float_pct")).alias("prospectus_float_bucket")
        )
    else:
        merged = merged.with_columns(pl.lit(None, dtype=pl.Utf8).alias("prospectus_float_bucket"))

    fz.add_source(
        "Manual IDX / e-IPO / Prospectus IPO Register",
        "local://data/raw/manual_ipo_register.csv",
        datetime.fromtimestamp(MANUAL_REGISTER_PATH.stat().st_mtime, tz=UTC),
        terms_note="Manually extracted from IDX New Listings, e-IPO, and official IPO prospectuses.",
    )
    if MANUAL_EVENTS_PATH.exists():
        fz.add_source(
            "Manual IDX Surveillance Events (UMA / Suspensions / Special Monitoring Board)",
            "local://data/raw/manual_events.csv",
            datetime.fromtimestamp(MANUAL_EVENTS_PATH.stat().st_mtime, tz=UTC),
            terms_note="Manually collected IDX UMA, suspension, and Papan Pemantauan Khusus announcements.",
        )
    return merged, True


def _load_mono_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/noto/NotoSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        ]
    )
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def _render_hero_png(entrants: pl.DataFrame, daily_bhar_paths: pl.DataFrame) -> None:
    """Render 1200x630 hero.png (2x supersampled) from real frozen daily BHAR & drawdown data."""
    HERO_PATH.parent.mkdir(parents=True, exist_ok=True)
    scale = 2
    w, h = 1200 * scale, 630 * scale

    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid_c = (38, 38, 46)
    text_c = (232, 232, 236)
    muted_c = (138, 138, 147)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    red = (217, 83, 79)
    purple = (176, 124, 198)
    green = (127, 176, 105)

    img = Image.new("RGBA", (w, h), bg + (255,))
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _load_mono_font(34 * scale, bold=True)
    f_sub = _load_mono_font(16 * scale, bold=False)
    f_tag = _load_mono_font(13 * scale, bold=True)
    f_axis = _load_mono_font(13 * scale, bold=False)
    f_label = _load_mono_font(13 * scale, bold=True)
    f_kpi_v = _load_mono_font(22 * scale, bold=True)
    f_kpi_l = _load_mono_font(12 * scale, bold=False)
    f_foot = _load_mono_font(11 * scale, bold=False)

    # Top accent bar & header
    draw.rectangle([0, 0, w, 5 * scale], fill=gold + (255,))
    draw.text((52 * scale, 28 * scale), "DELOMITE RESEARCH · STUDY 1 · STAGE 1.5", fill=gold + (255,), font=f_tag)
    draw.text((52 * scale, 52 * scale), "Free Float at IPO: 180-Day Post-Listing BHAR", fill=text_c + (255,), font=f_title)

    n_daily = int(entrants["has_yahoo_daily"].sum())
    n_tot = entrants.height
    draw.text(
        (52 * scale, 98 * scale),
        f"{n_daily}/{n_tot} IDX equity entrants (2021–2026) · Daily median BHAR vs IHSG (^JKSE) by KSEI scripless proxy",
        fill=muted_c + (255,),
        font=f_sub,
    )

    # Plot bounding box
    px0, py0 = 88 * scale, 142 * scale
    px1, py1 = 970 * scale, 472 * scale
    draw.rounded_rectangle([px0 - 16 * scale, py0 - 12 * scale, px1 + 195 * scale, py1 + 38 * scale], radius=10 * scale, fill=panel + (255,), outline=grid_c + (255,), width=scale)

    # Compute y-axis bounds from plotted series (All buckets IQR + bucket medians)
    series_specs = [
        ("<15%", red, 2.5, "<15% scripless"),
        ("15–20%", purple, 2.2, "15–20%"),
        ("20–30%", teal, 2.2, "20–30%"),
        ("30–50%", green, 2.2, "30–50%"),
        ("≥50% (incl. 100% scripless)", muted_c, 2.0, "≥50% (incl. 100%)"),
    ]
    all_df = daily_bhar_paths.filter(pl.col("scripless_bucket") == "All buckets").sort("t")
    all_t = all_df["t"].to_list()
    all_med = all_df["bhar_median_pct"].to_list()
    all_p25 = all_df["bhar_p25_pct"].to_list()
    all_p75 = all_df["bhar_p75_pct"].to_list()

    y_vals = [v for v in (all_med + all_p25 + all_p75) if v is not None]
    for bkt, _, _, _ in series_specs:
        sub = daily_bhar_paths.filter(pl.col("scripless_bucket") == bkt)
        y_vals.extend([v for v in sub["bhar_median_pct"].to_list() if v is not None])

    y_min = math.floor(min(min(y_vals), -40.0) / 10.0) * 10.0
    y_max = math.ceil(max(max(y_vals), 25.0) / 10.0) * 10.0

    def _x(t: float) -> float:
        return px0 + (t / MAX_TRADING_DAY) * (px1 - px0)

    def _y(val: float) -> float:
        return py1 - ((val - y_min) / (y_max - y_min)) * (py1 - py0)

    # Horizontal gridlines & y-ticks
    step = 20 if (y_max - y_min) >= 80 else 10
    tick_start = int(math.ceil(y_min / step) * step)
    for yv in range(tick_start, int(y_max) + 1, step):
        yy = _y(yv)
        is_zero = yv == 0
        line_c = (110, 110, 122, 220) if is_zero else grid_c + (255,)
        draw.line([(px0, yy), (px1, yy)], fill=line_c, width=(2 if is_zero else 1) * scale)
        lbl = f"{yv:+d}%" if yv != 0 else "0%"
        draw.text((px0 - 58 * scale, yy - 8 * scale), lbl, fill=(text_c if is_zero else muted_c) + (255,), font=f_axis)

    # Vertical gridlines & x-ticks
    for tv in [0, 30, 60, 90, 120, 150, 180]:
        xx = _x(tv)
        draw.line([(xx, py0), (xx, py1)], fill=grid_c + (180,), width=scale)
        draw.text((xx - 16 * scale, py1 + 10 * scale), f"t+{tv}", fill=muted_c + (255,), font=f_axis)

    # Draw IQR shaded band for All buckets on an alpha overlay so gridlines & lines show through cleanly
    poly_top = [(_x(t), _y(v)) for t, v in zip(all_t, all_p75, strict=True) if v is not None]
    poly_bot = [(_x(t), _y(v)) for t, v in zip(all_t, all_p25, strict=True) if v is not None]
    if poly_top and poly_bot:
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        odraw.polygon(poly_top + list(reversed(poly_bot)), fill=gold + (38,))
        img = Image.alpha_composite(img, overlay)
        draw = ImageDraw.Draw(img, "RGBA")

    # Draw each scripless bucket median line + collect end labels
    end_labels: list[tuple[float, str, tuple[int, int, int]]] = []
    for bkt, col, lw, short_lbl in series_specs:
        sub = daily_bhar_paths.filter(pl.col("scripless_bucket") == bkt).sort("t")
        pts = [(_x(t), _y(v)) for t, v in zip(sub["t"].to_list(), sub["bhar_median_pct"].to_list(), strict=True) if v is not None]
        if len(pts) >= 2:
            draw.line(pts, fill=col + (225,), width=int(lw * scale), joint="curve")
            last_v = sub["bhar_median_pct"].drop_nulls().last()
            end_labels.append((pts[-1][1], f"{short_lbl}: {last_v:+.1f}%", col))

    # Draw All buckets bold gold median line on top
    all_pts = [(_x(t), _y(v)) for t, v in zip(all_t, all_med, strict=True) if v is not None]
    if len(all_pts) >= 2:
        draw.line(all_pts, fill=gold + (255,), width=int(3.8 * scale), joint="curve")
        last_all = all_med[-1]
        end_labels.append((all_pts[-1][1], f"All (IQR): {last_all:+.1f}%", gold))

    # Place non-overlapping right-edge direct labels (forward + backward clamping pass)
    end_labels.sort(key=lambda item: item[0])
    min_gap = 24 * scale
    ys = [max(py0 + 10 * scale, min(py1 - 10 * scale, item[0])) for item in end_labels]
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap
    if ys and ys[-1] > py1 - 10 * scale:
        ys[-1] = py1 - 10 * scale
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap
    for (raw_y, lbl, col), ly in zip(end_labels, ys, strict=True):
        draw.line([(px1 + 4 * scale, raw_y), (px1 + 14 * scale, ly)], fill=col + (190,), width=scale)
        draw.text((px1 + 18 * scale, ly - 8 * scale), lbl, fill=col + (255,), font=f_label)

    # Bottom KPI cards from real frozen daily stats
    med_bhar_180 = float(entrants["bhar_180d_pct"].drop_nulls().median())
    med_dd_180 = float(entrants["peak_to_180d_drawdown_pct"].drop_nulls().median())
    pct_below_d0 = float(entrants["below_d0_close_at_180d"].drop_nulls().mean()) * 100.0
    pct_ara_t1 = float((entrants["consec_ara_from_t1"].drop_nulls() >= 1).mean()) * 100.0

    kpis = [
        (f"{med_bhar_180:+.1f}%", "Median 180d BHAR vs IHSG", red if med_bhar_180 < 0 else teal),
        (f"{med_dd_180:.1f}%", "Median peak-to-180d drawdown", red),
        (f"{pct_below_d0:.1f}%", "Below Day-0 close at t+180", gold),
        (f"{pct_ara_t1:.1f}%", "Hit ARA proxy on Day t+1", teal),
    ]
    card_y0, card_y1 = 524 * scale, 594 * scale
    card_w = 264 * scale
    gap = 14 * scale
    for i, (val_s, desc_s, col) in enumerate(kpis):
        cx0 = 52 * scale + i * (card_w + gap)
        cx1 = cx0 + card_w
        draw.rounded_rectangle([cx0, card_y0, cx1, card_y1], radius=8 * scale, fill=panel + (255,), outline=grid_c + (255,), width=scale)
        draw.text((cx0 + 16 * scale, card_y0 + 10 * scale), val_s, fill=col + (255,), font=f_kpi_v)
        draw.text((cx0 + 16 * scale, card_y0 + 44 * scale), desc_s, fill=muted_c + (255,), font=f_kpi_l)

    draw.text(
        (52 * scale, 606 * scale),
        f"Source: PT KSEI (2020-12 → 2026-11) & Yahoo Finance daily .JK OHLCV · Data as of {CUTOFF.isoformat()} · Scripless % is Stage 1.5 proxy pending prospectus float %",
        fill=muted_c + (255,),
        font=f_foot,
    )

    out = img.convert("RGB").resize((1200, 630), Image.Resampling.LANCZOS)
    out.save(HERO_PATH, format="PNG", optimize=True)


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull 2026-12-15-ipo-free-float` first.")

    bal = _load_balancepos_equities()
    stat = _load_statis_metadata()
    monthly = bal.join(stat, on="code", how="left").sort("code", "date")

    ksei_dates = sorted(monthly["date"].unique().to_list())
    ihsg_daily = _load_ihsg_daily()
    ihsg_monthly = _load_ihsg_monthly(ihsg_daily, ksei_dates)
    entrants, paths = _build_entrants_and_paths(monthly, ihsg_monthly)
    entrants, daily_bhar_paths = _compute_daily_metrics(entrants, ihsg_daily)

    n_daily = int(entrants["has_yahoo_daily"].sum()) if "has_yahoo_daily" in entrants.columns else 0

    # Always generate/refresh the editable template in data/raw/
    _write_manual_template(entrants)

    stage_note = (
        f"Stage 2: KSEI monthly ownership/static backfill + {n_daily}/{entrants.height} Yahoo Finance daily OHLCV "
        "merged with manual IDX/prospectus register."
        if MANUAL_REGISTER_PATH.exists()
        else (
            f"Stage 1.5 (KSEI monthly + Yahoo Finance daily OHLCV backfill): 72 monthly KSEI BalanceposEfek & StatisEfek "
            f"archives (2020-12-30 to 2026-11-30) + daily Yahoo Finance {{CODE}}.JK OHLCV ({n_daily}/{entrants.height} "
            f"entrants, 2021-01-01 to 2026-11-30) + IHSG (^JKSE) benchmark. Provides real daily 30/90/180-trading-day "
            "BHAR vs ^JKSE, peak-to-180d drawdown, post-30d Amihud illiquidity, zero-volume day share, and regime-aware "
            "IDX ARA/ARB proxy streaks from t=1. Awaiting manual drop-in (data/raw/manual_ipo_register.csv & "
            "manual_events.csv) for exact IPO offer price, prospectus public float %, board, lock-up expiry, and UMA/PPK flags."
        )
    )

    fz = Freezer(
        HERE,
        slug="2026-12-15-ipo-free-float",
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        synthetic=False,
        notes=stage_note,
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    entrants, merged_flag = _merge_manual_if_present(entrants, fz)

    monthly_export = monthly.select(
        "date", "code", "listing_date", "exchange",
        "sec_num", "price", "implied_mcap_idr",
        "total_scripless", "local_total", "foreign_total",
        "local_id", "local_cp", "local_mf",
        "scripless_pct", "local_id_pct", "foreign_pct",
    )
    fz.write(monthly_export, "ksei_monthly_equities", csv=True)
    fz.write(entrants, "ksei_new_entrants", csv=True)
    if daily_bhar_paths.height > 0:
        fz.write(daily_bhar_paths, "daily_bhar_paths", csv=True)
    fz.write(paths, "ksei_entrant_paths", csv=True)
    if ihsg_monthly.height > 0:
        fz.write(ihsg_monthly, "ihsg_monthly", csv=True)

    manifest_path = fz.finalize()

    if daily_bhar_paths.height > 0:
        _render_hero_png(entrants, daily_bhar_paths)

    print(
        f"Built {manifest_path}: "
        f"monthly={monthly.height:,} rows ({monthly['code'].n_unique()} equities, {len(ksei_dates)} months), "
        f"entrants={entrants.height} (daily OHLCV={n_daily}/{entrants.height}), "
        f"daily_bhar_paths={daily_bhar_paths.height:,} rows, "
        f"monthly_paths={paths.height:,} rows, manual_merged={merged_flag}"
    )
    print(f"Generated hero figure -> {HERO_PATH}")
    print(f"Wrote editable manual drop-in template -> {MANUAL_TEMPLATE_PATH}")


if __name__ == "__main__":
    main()
