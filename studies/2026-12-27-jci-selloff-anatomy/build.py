"""Offline step for 2026-12-27-jci-selloff-anatomy: raw files -> frozen Parquet/CSV + manifest.json + hero.png.

Must NOT use the network. Re-running on the same raw files produces identical output.

Reads data/raw/:
  - ksei/BalanceposEfek*.zip (2025-12-30 .. 2026-11-30)
  - ksei/StatisEfek*.txt.zip (2025-12-30 .. 2026-11-30)
  - yahoo/jkse_daily.json (^JKSE daily OHLCV, 2025-09-01 .. 2026-11-30)
  - yahoo_daily/{CODE}.json (Top 200 IDX equities by Dec 2025 KSEI market cap)
  - fx/usdidr_frankfurter.json (USD/IDR daily spot, 2025-09-01 .. 2026-11-30)

Freezes into data/frozen/ (*.parquet + *.csv + manifest.json):
  1. ihsg_daily
  2. sector_paths
  3. size_bucket_paths
  4. drawdown_summary
  5. breadth_daily
  6. liquidity_regimes
  7. sector_foreign_flows
  8. volatility_arb_stats

Also exports figures/hero.png (1200x630).
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from PIL import Image, ImageDraw, ImageFont
from scipy import stats as scipy_stats
from scipy.optimize import minimize
from statsmodels.stats.diagnostic import acorr_ljungbox

from qlib.freeze import Freezer
from qlib.stats import amihud

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
FX_PATH = RAW / "fx" / "usdidr_frankfurter.json"
HERO_PATH = HERE / "figures" / "hero.png"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
WARMUP_START = date(2025, 9, 1)
WINDOW_START = date(2026, 1, 1)
WINDOW_END = CUTOFF
TOP_N = 200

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

# Deterministic mapping from KSEI StatisEfek sub-sectors to 11 macro sectors
# (keeping Banks isolated so H3 can test large-cap bank foreign outflows cleanly).
KSEI_TO_MACRO_SECTOR: dict[str, str] = {
    "BANK": "Banks",
    "OTHERS - FINANCE": "Non-Bank Financials",
    "FINANCIAL INSTITUTION": "Non-Bank Financials",
    "INSURANCE": "Non-Bank Financials",
    "INVESTMENT COMPANY": "Non-Bank Financials",
    "COAL MINING": "Energy & Coal",
    "CRUDE PETROLEUM & NATURAL GAS PROD.": "Energy & Coal",
    "ENERGY": "Energy & Coal",
    "CHEMICALS": "Basic Materials",
    "METAL AND MINERAL MINING": "Basic Materials",
    "LAND/STONE QUARRYING": "Basic Materials",
    "OTHER - BASIC INDUSTRY AND CHEMICALS": "Basic Materials",
    "PLASTICS & PACKAGING": "Basic Materials",
    "PULP & PAPER": "Basic Materials",
    "METAL AND ALLIED PRODUCTS": "Basic Materials",
    "CEMENT": "Basic Materials",
    "TELECOMUNICATION": "Infrastructure & Telecom",
    "NON BUILDING CONSTRUCTION": "Infrastructure & Telecom",
    "TOLL ROAD, AIRPORT, HARBOR & ALLIED PROD.": "Infrastructure & Telecom",
    "OTHERS - INFRASTRUCTURE, UTILITIES & TRANSPORTATIO": "Infrastructure & Telecom",
    "CONSTRUCTION": "Infrastructure & Telecom",
    "BUILDING CONSTRUCTION": "Infrastructure & Telecom",
    "PROPERTY AND REAL ESTATE": "Properties & Real Estate",
    "FOOD & BEVERAGES": "Consumer Staples & Agri",
    "PLANTATION": "Consumer Staples & Agri",
    "TOBACCO MANUFACTURERS": "Consumer Staples & Agri",
    "COSMETICS AND HOUSEHOLD": "Consumer Staples & Agri",
    "ANIMAL FEED": "Consumer Staples & Agri",
    "CROPS": "Consumer Staples & Agri",
    "FISHERY": "Consumer Staples & Agri",
    "RETAIL TRADE": "Consumer Cyclicals",
    "AUTOMOTIVE AND COMPONENTS": "Consumer Cyclicals",
    "ADVERTISING,PRINTING and MEDIA": "Consumer Cyclicals",
    "RESTAURANT, HOTEL & TOURISM": "Consumer Cyclicals",
    "TEXTILE, GARMENT": "Consumer Cyclicals",
    "OTHERS - CONSUMER GOODS INDUSTRY": "Consumer Cyclicals",
    "COMPUTER AND SERVICES": "Technology",
    "HEALTH CARE": "Healthcare",
    "PHARMACEUTICALS": "Healthcare",
    "TRANSPORTATION": "Industrials & Transport",
    "WHOLESALE (DURABLE & NON DURABLE GOODS)": "Industrials & Transport",
    "MACHINERY AND HEAVY EQUIPMENT": "Industrials & Transport",
}


def _read_first_txt_from_zip(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")


def _load_ksei_monthly() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Load all 12 KSEI BalanceposEfek + StatisEfek archives (2025-12 .. 2026-11)."""
    bal_zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    stat_zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not bal_zips or not stat_zips:
        raise FileNotFoundError(f"Missing KSEI ZIPs in {KSEI_DIR}")

    bal_frames: list[pl.DataFrame] = []
    for zp in bal_zips:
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
        bal_frames.append(df.filter(pl.col("type").str.strip_chars() == "EQUITY"))

    bal = (
        pl.concat(bal_frames)
        .with_columns(
            pl.col("date_str").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("date"),
            pl.col("code").str.strip_chars().str.to_uppercase(),
            pl.col("price").str.strip_chars().cast(pl.Float64, strict=False),
            *[pl.col(c).str.strip_chars().cast(pl.Int64, strict=False).fill_null(0) for c in INT_COLS],
        )
        .filter(pl.col("date").is_not_null() & (pl.col("date") <= CUTOFF))
        .with_columns(
            (pl.col("price") * pl.col("sec_num").cast(pl.Float64)).alias("mcap_idr"),
            (pl.col("local_total") + pl.col("foreign_total")).alias("total_scripless"),
        )
        .sort("code", "date")
    )

    stat_frames: list[pl.DataFrame] = []
    for zp in stat_zips:
        raw = _read_first_txt_from_zip(zp)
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
                pl.col("Issuer").str.strip_chars().alias("issuer"),
                pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
                pl.col("Sector").str.strip_chars().alias("ksei_sector"),
            )
        )

    stat = (
        pl.concat(stat_frames)
        .filter(pl.col("obs_date").is_not_null() & (pl.col("obs_date") <= CUTOFF))
        .sort("obs_date")
        .group_by("code")
        .agg(
            pl.col("issuer").filter(pl.col("issuer") != "").last().alias("issuer"),
            pl.col("exchange").filter(pl.col("exchange") != "").last().alias("exchange"),
            pl.col("ksei_sector").filter(pl.col("ksei_sector") != "").last().alias("ksei_sector"),
        )
        .sort("code")
    )
    return bal, stat


def _build_universe(bal: pl.DataFrame, stat: pl.DataFrame) -> pl.DataFrame:
    """Rank IDX equities by Dec 2025 KSEI market cap, pick Top 200, assign sector + size bucket."""
    dec_date = bal["date"].min()
    dec = (
        bal.filter(pl.col("date") == dec_date)
        .filter(pl.col("sec_num") > 0)
        .filter(pl.col("price").is_not_null() & (pl.col("price") > 0))
        .join(stat, on="code", how="inner")
        .filter((pl.col("exchange") == "IDX") & pl.col("ksei_sector").is_not_null() & (pl.col("ksei_sector") != ""))
        .sort("mcap_idr", descending=True)
        .head(TOP_N)
        .with_row_index("rank", offset=1)
        .with_columns(
            pl.col("ksei_sector")
            .replace_strict(KSEI_TO_MACRO_SECTOR, default="Other")
            .alias("sector"),
            pl.when(pl.col("rank") <= 45)
            .then(pl.lit("Top 45 (Mega-Large)"))
            .when(pl.col("rank") <= 120)
            .then(pl.lit("Mid Cap (#46–120)"))
            .otherwise(pl.lit("Small Cap (#121–200)"))
            .alias("size_bucket"),
            (pl.col("mcap_idr") / 1e12).alias("dec2025_mcap_t"),
        )
    )
    return dec.select("rank", "code", "issuer", "ksei_sector", "sector", "size_bucket", "dec2025_mcap_t", "mcap_idr")


def _load_fx_daily() -> pl.DataFrame:
    payload = json.loads(FX_PATH.read_text())
    rows = [
        {"fx_date": date.fromisoformat(d_str), "usdidr": float(vals["IDR"])}
        for d_str, vals in payload["rates"].items()
        if "IDR" in vals and vals["IDR"] is not None
    ]
    return pl.DataFrame(rows).filter(pl.col("fx_date") <= CUTOFF).sort("fx_date")


def _load_ihsg_raw() -> pl.DataFrame:
    payload = json.loads(YAHOO_JKSE_PATH.read_text())
    res = payload["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    rows = []
    for t, op, hi, lo, cl, vl in zip(ts, q["open"], q["high"], q["low"], q["close"], q["volume"], strict=True):
        if cl is None or cl <= 0:
            continue
        d = datetime.fromtimestamp(t, tz=WIB).date()
        if WARMUP_START <= d <= CUTOFF:
            rows.append(
                {
                    "date": d,
                    "open": float(op) if op and op > 0 else float(cl),
                    "high": float(hi) if hi and hi > 0 else float(cl),
                    "low": float(lo) if lo and lo > 0 else float(cl),
                    "close": float(cl),
                    "volume": float(vl) if vl and vl >= 0 else 0.0,
                }
            )
    return pl.DataFrame(rows).unique(subset=["date"], keep="last").sort("date")


def _build_ihsg_daily(ihsg_raw: pl.DataFrame, fx_df: pl.DataFrame) -> tuple[pl.DataFrame, dict]:
    """Compute IHSG daily returns, 50d MA, drawdown geometry, and objective regimes."""
    df = (
        ihsg_raw.sort("date")
        .with_columns(
            (pl.col("close") / pl.col("close").shift(1) - 1.0).alias("ret"),
            pl.col("close").rolling_mean(window_size=50).alias("ma50"),
        )
        .with_columns(
            (pl.col("ret") * 100.0).alias("ret_pct"),
            (pl.col("ret").rolling_std(window_size=20) * math.sqrt(252.0) * 100.0).alias("vol_20d_ann_pct"),
            (pl.col("close") > pl.col("ma50")).alias("above_ma50"),
        )
        .filter(pl.col("date") >= WINDOW_START)
        .join_asof(fx_df, left_on="date", right_on="fx_date", strategy="backward")
        .drop("fx_date")
    )

    # Objective peak -> trough -> 50% recovery within 2026-01-01..2026-11-30
    dates = df["date"].to_list()
    closes = df["close"].to_list()
    running_peaks = []
    dd_pcts = []
    cur_peak = -1.0
    cur_peak_d = dates[0]
    max_dd = 0.0
    peak_d = dates[0]
    peak_v = closes[0]
    trough_d = dates[0]
    trough_v = closes[0]

    for d, c in zip(dates, closes, strict=True):
        if c > cur_peak:
            cur_peak = c
            cur_peak_d = d
        running_peaks.append(cur_peak)
        dd = c / cur_peak - 1.0
        dd_pcts.append(dd * 100.0)
        if dd < max_dd:
            max_dd = dd
            peak_d = cur_peak_d
            peak_v = cur_peak
            trough_d = d
            trough_v = c

    rec50_target = trough_v + 0.5 * (peak_v - trough_v)
    rec50_d = next((d for d, c in zip(dates, closes, strict=True) if d > trough_d and c >= rec50_target), None)

    regimes = []
    regime_labels = []
    for d in dates:
        if d < peak_d:
            regimes.append("pre_drawdown")
            regime_labels.append("Pre-peak (Jan 2–19)")
        elif d <= trough_d:
            regimes.append("selloff")
            regime_labels.append(f"Sell-off ({peak_d.strftime('%b %d')}–{trough_d.strftime('%b %d')})")
        else:
            regimes.append("rebound")
            regime_labels.append(f"Rebound ({trough_d.strftime('%b %d')}–Nov 30)")

    df = df.with_columns(
        pl.Series("running_peak", [round(v, 2) for v in running_peaks]),
        pl.Series("drawdown_pct", [round(v, 3) for v in dd_pcts]),
        pl.Series("regime", regimes),
        pl.Series("regime_label", regime_labels),
        pl.col("ret_pct").round(4),
        pl.col("ma50").round(2),
        pl.col("vol_20d_ann_pct").round(2),
        pl.col("close").round(2),
        pl.col("open").round(2),
        pl.col("high").round(2),
        pl.col("low").round(2),
        pl.col("usdidr").round(2),
    ).select(
        "date", "open", "high", "low", "close", "volume",
        "ret_pct", "running_peak", "drawdown_pct", "ma50", "above_ma50",
        "vol_20d_ann_pct", "usdidr", "regime", "regime_label",
    )

    peak_idx = dates.index(peak_d)
    trough_idx = dates.index(trough_d)
    meta = {
        "peak_date": peak_d,
        "peak_val": round(peak_v, 2),
        "trough_date": trough_d,
        "trough_val": round(trough_v, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "trading_days_to_trough": trough_idx - peak_idx,
        "calendar_days_to_trough": (trough_d - peak_d).days,
        "weeks_to_trough": round((trough_d - peak_d).days / 7.0, 1),
        "rec50_target": round(rec50_target, 2),
        "rec50_date": rec50_d,
        "cutoff_val": round(closes[-1], 2),
        "recovery_pct_by_cutoff": round(100.0 * (closes[-1] - trough_v) / (peak_v - trough_v), 1),
        "rebound_from_trough_pct": round(100.0 * (closes[-1] / trough_v - 1.0), 2),
        "ytd_return_pct": round(100.0 * (closes[-1] / closes[0] - 1.0), 2),
    }
    return df, meta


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


def _is_ara_hit(prev_nom: float, cur_nom: float, volume: float) -> bool:
    """2026 IDX Main/Dev ARA rule (35%/25%/20% by price tier)."""
    if volume <= 0 or prev_nom < 50.0:
        return False
    ara_pct = 0.35 if prev_nom < 200.0 else (0.25 if prev_nom <= 5000.0 else 0.20)
    raw_up = prev_nom * (1.0 + ara_pct)
    tick = _idx_tick(raw_up)
    ara_price = math.floor((raw_up + 1e-9) / tick) * tick
    ret = cur_nom / prev_nom - 1.0
    return cur_nom >= (ara_price - tick - 1e-6) and ret >= (ara_pct - 0.025)


def _is_arb_hit(prev_nom: float, cur_nom: float, volume: float) -> bool:
    """2026 IDX asymmetric 15% ARB rule (effective 8 Apr 2025 onward; Rp 50 floor)."""
    if volume <= 0 or prev_nom <= 50.0 or cur_nom >= prev_nom:
        return False
    arb_pct = 0.15
    raw_dn = max(50.0, prev_nom * (1.0 - arb_pct))
    tick = _idx_tick(raw_dn)
    arb_price = math.ceil((raw_dn - 1e-9) / tick) * tick
    ret = cur_nom / prev_nom - 1.0
    if raw_dn <= 50.0:
        return cur_nom <= 50.5 and ret <= -0.02
    return cur_nom <= (arb_price + tick + 1e-6) and ret <= -(arb_pct - 0.025)


def _load_constituent_panel(universe: pl.DataFrame, ihsg_dates: list[date]) -> tuple[pl.DataFrame, list[str]]:
    """Build an aligned daily panel (2025-09-01..2026-11-30) for matched Top-200 constituents."""
    # Map warmup+focus IHSG dates so rolling MA50 works accurately on 2026-01-02
    ihsg_raw = _load_ihsg_raw()
    all_trade_dates = ihsg_raw["date"].to_list()
    date_to_idx = {d: i for i, d in enumerate(all_trade_dates)}

    rows: list[dict] = []
    missing_codes: list[str] = []

    for u in universe.iter_rows(named=True):
        code = u["code"]
        jpath = YAHOO_DAILY_DIR / f"{code}.json"
        if not jpath.exists():
            missing_codes.append(code)
            continue

        payload = json.loads(jpath.read_text())
        res_list = (payload.get("chart") or {}).get("result") or []
        if not res_list:
            missing_codes.append(code)
            continue

        res = res_list[0]
        ts_list = res.get("timestamp") or []
        quote = (res.get("indicators") or {}).get("quote", [{}])[0]
        adj_list = (res.get("indicators") or {}).get("adjclose", [{}])[0].get("adjclose")
        closes = quote.get("close") or []
        vols = quote.get("volume") or []
        if adj_list is None:
            adj_list = closes

        splits_raw = (res.get("events") or {}).get("splits") or {}
        splits: list[tuple[date, float]] = []
        for k, sp in splits_raw.items():
            num = float(sp.get("numerator") or 1.0)
            den = float(sp.get("denominator") or 1.0)
            if num > 0 and den > 0:
                sp_dt = datetime.fromtimestamp(int(k), tz=WIB).date()
                splits.append((sp_dt, num / den))

        by_date: dict[date, tuple[float, float, float]] = {}
        for ts, cl, vl, aj in zip(ts_list, closes, vols, adj_list, strict=True):
            if cl is None or cl <= 0:
                continue
            dt = datetime.fromtimestamp(ts, tz=WIB).date()
            if dt < WARMUP_START or dt > CUTOFF or dt not in date_to_idx:
                continue
            adj_val = float(aj) if (aj is not None and aj > 0) else float(cl)
            vol_val = float(vl) if (vl is not None and vl >= 0) else 0.0
            by_date[dt] = (float(cl), vol_val, adj_val)

        if not by_date:
            missing_codes.append(code)
            continue

        def _split_factor(d: date, ticker_splits: list[tuple[date, float]] = splits) -> float:
            f = 1.0
            for sp_dt, ratio in ticker_splits:
                if sp_dt > d:
                    f *= ratio
            return f

        # Align onto the full trading calendar using last-known price carry-forward for suspensions/gaps
        sorted_obs = sorted(by_date.keys())
        first_obs_d = sorted_obs[0]
        prev_adj: float | None = None
        prev_nom: float | None = None
        adj_history: list[float] = []

        # Base mcap on Dec 2025 KSEI snapshot, scaled forward from first 2026 trading day
        base_mcap_idr = float(u["mcap_idr"])
        base_adj_2026: float | None = None

        for d in all_trade_dates:
            if d < first_obs_d:
                continue
            if d in by_date:
                cl, vl, aj = by_date[d]
                nom_cl = cl * _split_factor(d)
                val_idr = cl * vl
            else:
                # Suspended or missing day: carry forward previous price with zero volume
                assert prev_adj is not None and prev_nom is not None
                aj = prev_adj
                nom_cl = prev_nom
                vl = 0.0
                val_idr = 0.0

            adj_history.append(aj)
            ma50 = float(np.mean(adj_history[-50:])) if len(adj_history) >= 50 else None
            ret = (aj / prev_adj - 1.0) if (prev_adj is not None and prev_adj > 0) else None
            ara_hit = _is_ara_hit(prev_nom, nom_cl, vl) if prev_nom is not None else False
            arb_hit = _is_arb_hit(prev_nom, nom_cl, vl) if prev_nom is not None else False

            if d >= WINDOW_START:
                if base_adj_2026 is None:
                    base_adj_2026 = aj
                dyn_mcap_idr = base_mcap_idr * (aj / base_adj_2026) if base_adj_2026 > 0 else base_mcap_idr
                rows.append(
                    {
                        "date": d,
                        "code": code,
                        "sector": u["sector"],
                        "size_bucket": u["size_bucket"],
                        "adj_close": aj,
                        "nom_close": nom_cl,
                        "volume": vl,
                        "val_idr": val_idr,
                        "ret": ret,
                        "above_ma50": (aj > ma50) if ma50 is not None else None,
                        "ara_hit": ara_hit,
                        "arb_hit": arb_hit,
                        "dyn_mcap_idr": dyn_mcap_idr,
                    }
                )

            prev_adj = aj
            prev_nom = nom_cl

    panel = pl.DataFrame(rows).sort("date", "code")
    return panel, missing_codes


def _compute_group_paths(panel: pl.DataFrame, ihsg_dates: list[date], group_col: str) -> pl.DataFrame:
    """Build cap-weighted and equal-weighted indices (2026-01-02 = 100) per group."""
    groups = sorted(panel[group_col].unique().to_list())
    out_rows: list[dict] = []

    for g in groups:
        sub = panel.filter(pl.col(group_col) == g)
        # Aggregate daily total dynamic mcap & average constituent daily return
        # Note: for day 0 (first date in focus window), index = 100.0
        agg = (
            sub.group_by("date")
            .agg(
                pl.len().alias("n_constituents"),
                pl.col("dyn_mcap_idr").sum().alias("tot_mcap_idr"),
                pl.col("ret").drop_nulls().mean().alias("eq_ret"),
            )
            .sort("date")
        )
        dates = agg["date"].to_list()
        mcaps = agg["tot_mcap_idr"].to_list()
        eq_rets = agg["eq_ret"].to_list()
        counts = agg["n_constituents"].to_list()

        # Reindex cap_index to 100 on first trading day of 2026
        mcap0 = mcaps[0]
        cap_idx = [100.0 * (m / mcap0) for m in mcaps]
        eq_idx = [100.0]
        for r in eq_rets[1:]:
            eq_idx.append(eq_idx[-1] * (1.0 + (r if r is not None else 0.0)))

        cap_peak = -1.0
        eq_peak = -1.0
        for d, n_c, m_idr, ci, ei in zip(dates, counts, mcaps, cap_idx, eq_idx, strict=True):
            cap_peak = max(cap_peak, ci)
            eq_peak = max(eq_peak, ei)
            out_rows.append(
                {
                    "date": d,
                    group_col: g,
                    "n_constituents": int(n_c),
                    "cap_index": round(ci, 3),
                    "eq_index": round(ei, 3),
                    "cap_ret_pct": round(ci - 100.0, 2),
                    "eq_ret_pct": round(ei - 100.0, 2),
                    "cap_dd_pct": round((ci / cap_peak - 1.0) * 100.0, 2),
                    "eq_dd_pct": round((ei / eq_peak - 1.0) * 100.0, 2),
                    "mcap_idr_t": round(m_idr / 1e12, 2),
                }
            )

    return pl.DataFrame(out_rows).sort(group_col, "date")


def _drawdown_stats_for_series(
    dates: list[date],
    vals: list[float],
    eq_vals: list[float] | None,
) -> dict:
    cur_peak = -1.0
    cur_peak_d = dates[0]
    cur_peak_i = 0
    max_dd = 0.0
    peak_d = dates[0]
    peak_i = 0
    peak_v = vals[0]
    trough_d = dates[0]
    trough_i = 0
    trough_v = vals[0]

    for i, (d, v) in enumerate(zip(dates, vals, strict=True)):
        if v > cur_peak:
            cur_peak = v
            cur_peak_d = d
            cur_peak_i = i
        dd = v / cur_peak - 1.0
        if dd < max_dd:
            max_dd = dd
            peak_d = cur_peak_d
            peak_i = cur_peak_i
            peak_v = cur_peak
            trough_d = d
            trough_i = i
            trough_v = v

    rec50_target = trough_v + 0.5 * (peak_v - trough_v)
    rec50_idx = next((i for i in range(trough_i + 1, len(vals)) if vals[i] >= rec50_target), None)
    rec50_d = dates[rec50_idx] if rec50_idx is not None else None
    days_to_50 = (rec50_idx - trough_i) if rec50_idx is not None else None
    rec_pct_cutoff = 100.0 * (vals[-1] - trough_v) / (peak_v - trough_v) if peak_v > trough_v else 0.0

    eq_mdd = None
    eq_ytd = None
    if eq_vals is not None:
        ep = -1.0
        emdd = 0.0
        for ev in eq_vals:
            ep = max(ep, ev)
            emdd = min(emdd, ev / ep - 1.0)
        eq_mdd = round(emdd * 100.0, 2)
        eq_ytd = round(100.0 * (eq_vals[-1] / eq_vals[0] - 1.0), 2)

    return {
        "peak_date": peak_d,
        "peak_val": round(peak_v, 2),
        "trough_date": trough_d,
        "trough_val": round(trough_v, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "days_to_trough": int(trough_i - peak_i),
        "weeks_to_trough": round((trough_d - peak_d).days / 7.0, 1),
        "recovery_50_date": rec50_d,
        "days_to_50_recovery": int(days_to_50) if days_to_50 is not None else None,
        "recovery_pct_by_cutoff": round(rec_pct_cutoff, 1),
        "ytd_return_pct": round(100.0 * (vals[-1] / vals[0] - 1.0), 2),
        "rebound_from_trough_pct": round(100.0 * (vals[-1] / trough_v - 1.0), 2),
        "eq_max_drawdown_pct": eq_mdd,
        "eq_ytd_return_pct": eq_ytd,
    }


def _build_drawdown_summary(
    ihsg_df: pl.DataFrame,
    sector_paths: pl.DataFrame,
    size_paths: pl.DataFrame,
    universe_matched: pl.DataFrame,
) -> pl.DataFrame:
    rows: list[dict] = []

    # 1. Headline IHSG
    ihsg_stats = _drawdown_stats_for_series(
        ihsg_df["date"].to_list(),
        ihsg_df["close"].to_list(),
        None,
    )
    rows.append(
        {
            "group_type": "Benchmark",
            "group": "IHSG (^JKSE)",
            "n_constituents": int(universe_matched.height),
            "dec2025_mcap_t": round(float(universe_matched["dec2025_mcap_t"].sum()), 1),
            **ihsg_stats,
        }
    )

    # 2. Size buckets
    bucket_order = ["Top 45 (Mega-Large)", "Mid Cap (#46–120)", "Small Cap (#121–200)"]
    for b in bucket_order:
        sub = size_paths.filter(pl.col("size_bucket") == b).sort("date")
        u_sub = universe_matched.filter(pl.col("size_bucket") == b)
        st = _drawdown_stats_for_series(sub["date"].to_list(), sub["cap_index"].to_list(), sub["eq_index"].to_list())
        rows.append(
            {
                "group_type": "Size Bucket",
                "group": b,
                "n_constituents": int(u_sub.height),
                "dec2025_mcap_t": round(float(u_sub["dec2025_mcap_t"].sum()), 1),
                **st,
            }
        )

    # 3. Sectors (sorted by Dec 2025 mcap descending)
    sec_order = (
        universe_matched.group_by("sector")
        .agg(pl.col("dec2025_mcap_t").sum().alias("m"))
        .sort("m", descending=True)["sector"]
        .to_list()
    )
    for s in sec_order:
        sub = sector_paths.filter(pl.col("sector") == s).sort("date")
        u_sub = universe_matched.filter(pl.col("sector") == s)
        st = _drawdown_stats_for_series(sub["date"].to_list(), sub["cap_index"].to_list(), sub["eq_index"].to_list())
        rows.append(
            {
                "group_type": "Sector",
                "group": s,
                "n_constituents": int(u_sub.height),
                "dec2025_mcap_t": round(float(u_sub["dec2025_mcap_t"].sum()), 1),
                **st,
            }
        )

    return pl.DataFrame(rows)


def _build_breadth_daily(panel: pl.DataFrame, ihsg_df: pl.DataFrame) -> pl.DataFrame:
    """Compute daily market breadth (% > MA50, A/D line, ARB & ARA hit counts)."""
    daily_breadth = (
        panel.group_by("date")
        .agg(
            pl.len().alias("n_stocks"),
            pl.col("above_ma50").drop_nulls().sum().cast(pl.Int64).alias("n_above_ma50"),
            pl.col("above_ma50").drop_nulls().len().cast(pl.Int64).alias("n_ma50_valid"),
            (pl.col("ret") > 0).sum().cast(pl.Int64).alias("advancers"),
            (pl.col("ret") < 0).sum().cast(pl.Int64).alias("decliners"),
            (pl.col("ret") == 0).sum().cast(pl.Int64).alias("unchanged"),
            pl.col("arb_hit").sum().cast(pl.Int64).alias("arb_hits"),
            pl.col("ara_hit").sum().cast(pl.Int64).alias("ara_hits"),
        )
        .sort("date")
        .with_columns(
            (100.0 * pl.col("n_above_ma50") / pl.col("n_ma50_valid")).round(2).alias("pct_above_ma50"),
            (pl.col("advancers") - pl.col("decliners")).alias("ad_net"),
            (100.0 * pl.col("arb_hits") / pl.col("n_stocks")).round(2).alias("arb_pct_of_universe"),
        )
        .with_columns(
            pl.col("ad_net").cum_sum().alias("cum_ad_line"),
        )
    )

    joined = (
        ihsg_df.select(
            "date",
            pl.col("close").alias("ihsg_close"),
            pl.col("ret_pct").alias("ihsg_ret_pct"),
            pl.col("drawdown_pct").alias("ihsg_dd_pct"),
            "regime",
        )
        .join(daily_breadth, on="date", how="inner")
        .sort("date")
        .with_columns(
            pl.col("ihsg_ret_pct").abs().round(4).alias("abs_ihsg_ret_pct"),
            pl.col("ihsg_ret_pct").abs().shift(-1).round(4).alias("next_day_abs_ihsg_ret_pct"),
        )
    )
    return joined


def _build_liquidity_regimes(panel: pl.DataFrame, ihsg_df: pl.DataFrame) -> pl.DataFrame:
    """Compute Amihud illiquidity, daily traded value, zero-vol share, and ARB hits by size bucket & regime."""
    reg_df = panel.join(ihsg_df.select("date", "regime", "regime_label"), on="date", how="inner")
    reg_order = [
        ("pre_drawdown", "Pre-peak (Jan 2–19)"),
        ("selloff", ihsg_df.filter(pl.col("regime") == "selloff")["regime_label"][0]),
        ("rebound", ihsg_df.filter(pl.col("regime") == "rebound")["regime_label"][0]),
        ("full_window", "Full 2026 window"),
    ]
    buckets = ["Top 45 (Mega-Large)", "Mid Cap (#46–120)", "Small Cap (#121–200)", "All Top-200"]

    out: list[dict] = []
    for reg_key, reg_lbl in reg_order:
        r_sub = reg_df if reg_key == "full_window" else reg_df.filter(pl.col("regime") == reg_key)
        n_days = r_sub["date"].n_unique()
        for bkt in buckets:
            b_sub = r_sub if bkt == "All Top-200" else r_sub.filter(pl.col("size_bucket") == bkt)
            # Per-stock Amihud across days in regime, then cross-sectional median & p75
            per_stock = []
            for _, grp in b_sub.group_by("code"):
                # Align ret & val_idr by dropping null ret first
                valid = grp.filter(pl.col("ret").is_not_null())
                am = amihud(valid["ret"], valid["val_idr"], scale=1e9)
                med_val = float(grp["val_idr"].median()) / 1e9  # Rp B
                zero_pct = 100.0 * float((grp["volume"] <= 0).mean())
                per_stock.append(
                    {
                        "amihud": am,
                        "med_val_b": med_val,
                        "zero_pct": zero_pct,
                    }
                )
            ams = [x["amihud"] for x in per_stock if not math.isnan(x["amihud"])]
            med_vals = [x["med_val_b"] for x in per_stock]
            zero_shares = [x["zero_pct"] for x in per_stock]

            daily_tot_t = float(b_sub.group_by("date").agg(pl.col("val_idr").sum())["val_idr"].mean()) / 1e12
            total_arb = int(b_sub["arb_hit"].sum())
            out.append(
                {
                    "size_bucket": bkt,
                    "regime": reg_key,
                    "regime_label": reg_lbl,
                    "n_days": int(n_days),
                    "n_stocks": int(b_sub["code"].n_unique()),
                    "stock_day_obs": int(b_sub.height),
                    "median_amihud": round(float(np.median(ams)), 5) if ams else None,
                    "p75_amihud": round(float(np.quantile(ams, 0.75)), 5) if ams else None,
                    "median_daily_val_b": round(float(np.median(med_vals)), 2),
                    "total_avg_daily_val_t": round(daily_tot_t, 2),
                    "zero_vol_share_pct": round(float(np.mean(zero_shares)), 2),
                    "total_arb_hits": total_arb,
                    "avg_arb_hits_per_day": round(total_arb / max(n_days, 1), 2),
                }
            )
    return pl.DataFrame(out)


def _build_sector_foreign_flows(bal: pl.DataFrame, universe_matched: pl.DataFrame) -> pl.DataFrame:
    """Compute monthly KSEI foreign holdings and split-adjusted implied foreign/local flows by sector.

    Uses change in ownership share of total issued securities:
        implied_flow = delta(holder_shares / sec_num) * (sec_num * price)
    so stock splits (which scale sec_num and holder_shares equally) produce zero spurious flow.
    """
    u_map = universe_matched.select("code", "sector")
    m = (
        bal.join(u_map, on="code", how="inner")
        .filter(pl.col("sec_num") > 0)
        .sort("code", "date")
        .with_columns(
            (pl.col("foreign_total").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("f_pct"),
            (pl.col("local_total").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("l_pct"),
            (pl.col("foreign_total").cast(pl.Float64) * pl.col("price")).alias("foreign_val_idr"),
            (pl.col("local_total").cast(pl.Float64) * pl.col("price")).alias("local_val_idr"),
        )
        .with_columns(
            (pl.col("f_pct").diff().over("code") * pl.col("mcap_idr")).alias("implied_foreign_flow_idr"),
            (pl.col("l_pct").diff().over("code") * pl.col("mcap_idr")).alias("implied_local_flow_idr"),
        )
    )

    sec_m = (
        m.group_by("date", "sector")
        .agg(
            pl.len().alias("n_stocks"),
            (pl.col("mcap_idr").sum() / 1e12).alias("mcap_idr_t"),
            (pl.col("foreign_val_idr").sum() / 1e12).alias("foreign_value_idr_t"),
            (pl.col("local_val_idr").sum() / 1e12).alias("local_value_idr_t"),
            (pl.col("foreign_total").sum().cast(pl.Float64) / pl.col("total_scripless").sum().cast(pl.Float64) * 100.0).alias("foreign_share_of_scripless_pct"),
            (pl.col("foreign_total").sum().cast(pl.Float64) / pl.col("sec_num").sum().cast(pl.Float64) * 100.0).alias("foreign_share_of_issued_pct"),
            (pl.col("implied_foreign_flow_idr").fill_null(0.0).sum() / 1e12).alias("implied_foreign_flow_idr_t"),
            (pl.col("implied_local_flow_idr").fill_null(0.0).sum() / 1e12).alias("implied_local_flow_idr_t"),
        )
        .sort("sector", "date")
        .with_columns(
            pl.col("implied_foreign_flow_idr_t").cum_sum().over("sector").alias("cum_foreign_flow_idr_t"),
            pl.col("implied_local_flow_idr_t").cum_sum().over("sector").alias("cum_local_flow_idr_t"),
        )
        .with_columns(
            pl.col("mcap_idr_t").round(2),
            pl.col("foreign_value_idr_t").round(2),
            pl.col("local_value_idr_t").round(2),
            pl.col("foreign_share_of_scripless_pct").round(2),
            pl.col("foreign_share_of_issued_pct").round(2),
            pl.col("implied_foreign_flow_idr_t").round(3),
            pl.col("implied_local_flow_idr_t").round(3),
            pl.col("cum_foreign_flow_idr_t").round(3),
            pl.col("cum_local_flow_idr_t").round(3),
        )
    )
    return sec_m


def _fit_garch11(returns_pct: np.ndarray) -> tuple[float, float, float, float]:
    """Simple Gaussian GARCH(1,1) MLE on demeaned daily % returns. Returns (omega, alpha, beta, persistence)."""
    r = returns_pct - np.mean(returns_pct)
    var0 = float(np.var(r))

    def neg_loglik(params: np.ndarray) -> float:
        omega, alpha, beta = params
        if omega <= 1e-8 or alpha < 0 or beta < 0 or (alpha + beta) >= 0.999:
            return 1e12
        n = len(r)
        h = np.empty(n)
        h[0] = var0
        for t in range(1, n):
            h[t] = omega + alpha * (r[t - 1] ** 2) + beta * h[t - 1]
        h = np.maximum(h, 1e-8)
        return 0.5 * float(np.sum(np.log(h) + (r**2) / h))

    res = minimize(
        neg_loglik,
        x0=np.array([0.05 * var0, 0.10, 0.85]),
        bounds=[(1e-6, 10.0), (1e-4, 0.5), (0.1, 0.995)],
        method="L-BFGS-B",
    )
    omega, alpha, beta = res.x
    return float(omega), float(alpha), float(beta), float(alpha + beta)


def _build_volatility_arb_stats(breadth_df: pl.DataFrame) -> pl.DataFrame:
    """Compute Ljung-Box, AR(1) on squared returns, GARCH(1,1), and ARB-day volatility clustering tests."""
    rets = breadth_df["ihsg_ret_pct"].drop_nulls().to_numpy()
    r2 = rets**2
    lb = acorr_ljungbox(r2, lags=[5, 10], return_df=True)
    lb5_q = float(lb.loc[5, "lb_stat"])
    lb5_p = float(lb.loc[5, "lb_pvalue"])
    lb10_q = float(lb.loc[10, "lb_stat"])
    lb10_p = float(lb.loc[10, "lb_pvalue"])

    # AR(1) on r^2: r2_t = a + b * r2_{t-1}
    ar_slope, _, ar_r, ar_p, _ = scipy_stats.linregress(r2[:-1], r2[1:])
    omega, alpha, beta, persistence = _fit_garch11(rets)

    # High-ARB days (>= 5 ARB hits in Top-200) vs quiet days (<= 1 ARB hit) -> next-day |IHSG return|
    valid_next = breadth_df.filter(pl.col("next_day_abs_ihsg_ret_pct").is_not_null())
    hi_arb = valid_next.filter(pl.col("arb_hits") >= 5)["next_day_abs_ihsg_ret_pct"].to_numpy()
    lo_arb = valid_next.filter(pl.col("arb_hits") <= 1)["next_day_abs_ihsg_ret_pct"].to_numpy()
    mid_arb = valid_next.filter((pl.col("arb_hits") >= 2) & (pl.col("arb_hits") <= 4))["next_day_abs_ihsg_ret_pct"].to_numpy()

    mw_stat, mw_p = scipy_stats.mannwhitneyu(hi_arb, lo_arb, alternative="greater") if len(hi_arb) > 0 and len(lo_arb) > 0 else (np.nan, np.nan)
    corr_arb_next, corr_p = scipy_stats.spearmanr(
        valid_next["arb_hits"].to_numpy(),
        valid_next["next_day_abs_ihsg_ret_pct"].to_numpy(),
    )

    rows = [
        {"metric": "Ljung-Box Q(5) on IHSG squared returns", "value": round(lb5_q, 3), "p_value": round(lb5_p, 6), "sample_n": int(len(r2))},
        {"metric": "Ljung-Box Q(10) on IHSG squared returns", "value": round(lb10_q, 3), "p_value": round(lb10_p, 6), "sample_n": int(len(r2))},
        {"metric": "AR(1) slope on IHSG squared returns", "value": round(float(ar_slope), 4), "p_value": round(float(ar_p), 6), "sample_n": int(len(r2) - 1)},
        {"metric": "GARCH(1,1) alpha (ARCH shock)", "value": round(alpha, 4), "p_value": None, "sample_n": int(len(rets))},
        {"metric": "GARCH(1,1) beta (GARCH persistence)", "value": round(beta, 4), "p_value": None, "sample_n": int(len(rets))},
        {"metric": "GARCH(1,1) alpha + beta", "value": round(persistence, 4), "p_value": None, "sample_n": int(len(rets))},
        {"metric": "Mean next-day |IHSG ret| (%) after >=5 ARB days", "value": round(float(np.mean(hi_arb)), 3), "p_value": round(float(mw_p), 6), "sample_n": int(len(hi_arb))},
        {"metric": "Mean next-day |IHSG ret| (%) after 2-4 ARB days", "value": round(float(np.mean(mid_arb)), 3), "p_value": None, "sample_n": int(len(mid_arb))},
        {"metric": "Mean next-day |IHSG ret| (%) after 0-1 ARB days", "value": round(float(np.mean(lo_arb)), 3), "p_value": None, "sample_n": int(len(lo_arb))},
        {"metric": "Spearman rho(ARB hits_t, |IHSG ret|_{t+1})", "value": round(float(corr_arb_next), 4), "p_value": round(float(corr_p), 6), "sample_n": int(valid_next.height)},
        {"metric": "Mann-Whitney U (>=5 ARB vs <=1 ARB next-day |ret|)", "value": round(float(mw_stat), 1), "p_value": round(float(mw_p), 6), "sample_n": int(len(hi_arb) + len(lo_arb))},
    ]
    return pl.DataFrame(rows)


def _load_mono_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _render_hero_png(
    ihsg_df: pl.DataFrame,
    breadth_df: pl.DataFrame,
    meta: dict,
    liq_df: pl.DataFrame,
) -> None:
    """Render 1200x630 social/OG hero PNG showing IHSG drawdown + % above MA50 + key KPIs."""
    HERO_PATH.parent.mkdir(parents=True, exist_ok=True)
    scale = 2
    w, h = 1200 * scale, 630 * scale

    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid_c = (42, 42, 48)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    red = (217, 83, 79)
    text_c = (230, 230, 230)
    muted_c = (138, 138, 147)

    img = Image.new("RGBA", (w, h), bg + (255,))
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _load_mono_font(33 * scale, bold=True)
    f_sub = _load_mono_font(15 * scale, bold=False)
    f_tag = _load_mono_font(13 * scale, bold=True)
    f_axis = _load_mono_font(12 * scale, bold=False)
    f_label = _load_mono_font(13 * scale, bold=True)
    f_kpi_v = _load_mono_font(22 * scale, bold=True)
    f_kpi_l = _load_mono_font(12 * scale, bold=False)
    f_foot = _load_mono_font(11 * scale, bold=False)

    draw.rectangle([0, 0, w, 5 * scale], fill=gold + (255,))
    draw.text((52 * scale, 26 * scale), "DELOMITE RESEARCH · STUDY 4 · IDX EQUITIES", fill=gold + (255,), font=f_tag)
    draw.text((52 * scale, 50 * scale), "Anatomy of the 2026 JCI Sell-off & Rebound", fill=text_c + (255,), font=f_title)
    draw.text(
        (52 * scale, 95 * scale),
        f"IHSG (^JKSE) fell {meta['max_dd_pct']:.1f}% from {meta['peak_date']} to {meta['trough_date']} · Top {meta['n_matched']} IDX equities (93% mcap)",
        fill=muted_c + (255,),
        font=f_sub,
    )

    px0, py0 = 88 * scale, 142 * scale
    px1, py1 = 1090 * scale, 468 * scale
    draw.rounded_rectangle(
        [px0 - 20 * scale, py0 - 14 * scale, px1 + 58 * scale, py1 + 38 * scale],
        radius=10 * scale,
        fill=panel + (255,),
        outline=grid_c + (255,),
        width=scale,
    )

    dates = breadth_df["date"].to_list()
    ihsg_vals = breadth_df["ihsg_close"].to_list()
    ma50_pcts = breadth_df["pct_above_ma50"].to_list()
    n_obs = len(dates)

    # Left axis: IHSG 4,500 .. 9,500; Right axis: % > MA50 0% .. 100%
    y_min_idx, y_max_idx = 4500.0, 9500.0

    def _x(i: int) -> float:
        return px0 + (i / max(n_obs - 1, 1)) * (px1 - px0)

    def _y_idx(v: float) -> float:
        return py1 - ((v - y_min_idx) / (y_max_idx - y_min_idx)) * (py1 - py0)

    def _y_pct(p: float) -> float:
        return py1 - (p / 100.0) * (py1 - py0)

    # Shade sell-off period
    peak_i = dates.index(meta["peak_date"])
    trough_i = dates.index(meta["trough_date"])
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rectangle([_x(peak_i), py0, _x(trough_i), py1], fill=red + (28,))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    # Gridlines & axis labels
    for yv in [5000, 6000, 7000, 8000, 9000]:
        yy = _y_idx(yv)
        draw.line([(px0, yy), (px1, yy)], fill=grid_c + (255,), width=scale)
        draw.text((px0 - 52 * scale, yy - 7 * scale), f"{yv:,}", fill=gold + (230,), font=f_axis)

    for pv in [0, 25, 50, 75, 100]:
        yy = _y_pct(pv)
        draw.text((px1 + 10 * scale, yy - 7 * scale), f"{pv}%", fill=teal + (220,), font=f_axis)

    # Month ticks
    seen_m: set[tuple[int, int]] = set()
    for i, d in enumerate(dates):
        ym = (d.year, d.month)
        if ym not in seen_m:
            seen_m.add(ym)
            xx = _x(i)
            draw.line([(xx, py0), (xx, py1)], fill=grid_c + (150,), width=scale)
            draw.text((xx - 14 * scale, py1 + 10 * scale), d.strftime("%b"), fill=muted_c + (255,), font=f_axis)

    # Plot % above MA50 (teal) and IHSG (gold)
    pts_breadth = [(_x(i), _y_pct(p)) for i, p in enumerate(ma50_pcts) if p is not None]
    pts_ihsg = [(_x(i), _y_idx(v)) for i, v in enumerate(ihsg_vals)]
    if len(pts_breadth) >= 2:
        draw.line(pts_breadth, fill=teal + (220,), width=int(2.2 * scale), joint="curve")
    if len(pts_ihsg) >= 2:
        draw.line(pts_ihsg, fill=gold + (255,), width=int(3.2 * scale), joint="curve")

    # Peak & trough markers
    draw.ellipse(
        [_x(peak_i) - 5 * scale, _y_idx(ihsg_vals[peak_i]) - 5 * scale, _x(peak_i) + 5 * scale, _y_idx(ihsg_vals[peak_i]) + 5 * scale],
        fill=gold + (255,),
    )
    draw.text((_x(peak_i) + 8 * scale, _y_idx(ihsg_vals[peak_i]) - 10 * scale), f"Peak {meta['peak_val']:,.0f} ({meta['peak_date'].strftime('%b %d')})", fill=gold + (255,), font=f_label)

    draw.ellipse(
        [_x(trough_i) - 5 * scale, _y_idx(ihsg_vals[trough_i]) - 5 * scale, _x(trough_i) + 5 * scale, _y_idx(ihsg_vals[trough_i]) + 5 * scale],
        fill=red + (255,),
    )
    draw.text((_x(trough_i) - 180 * scale, _y_idx(ihsg_vals[trough_i]) - 22 * scale), f"Trough {meta['trough_val']:,.0f} ({meta['trough_date'].strftime('%b %d')})", fill=red + (255,), font=f_label)

    # Legend top-right inside plot
    draw.text((px1 - 360 * scale, py0 + 8 * scale), "— IHSG (^JKSE, left)   — % > 50d MA (right)", fill=text_c + (230,), font=f_label)

    # Bottom KPI cards
    min_breadth = float(breadth_df["pct_above_ma50"].min())
    total_arb = int(breadth_df["arb_hits"].sum())
    selloff_all = liq_df.filter((pl.col("size_bucket") == "All Top-200") & (pl.col("regime") == "selloff")).row(0, named=True)
    pre_all = liq_df.filter((pl.col("size_bucket") == "All Top-200") & (pl.col("regime") == "pre_drawdown")).row(0, named=True)
    amihud_mult = selloff_all["median_amihud"] / pre_all["median_amihud"] if pre_all["median_amihud"] else 0.0

    kpis = [
        (f"{meta['max_dd_pct']:.1f}%", f"IHSG peak→trough ({meta['weeks_to_trough']:.0f} wks)", red),
        (f"{min_breadth:.1f}%", "Trough breadth (% > 50d MA)", teal),
        (f"{total_arb:,}", "Total 15% ARB hits (Top-200)", gold),
        (f"{amihud_mult:.1f}x", "Amihud illiquidity vs pre-peak", red),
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
        f"Source: Yahoo Finance (^JKSE & {meta['n_matched']}/200 .JK equities), PT KSEI (2025-12 → 2026-11), Frankfurter FX · Data as of {CUTOFF.isoformat()}",
        fill=muted_c + (255,),
        font=f_foot,
    )

    out = img.convert("RGB").resize((1200, 630), Image.Resampling.LANCZOS)
    out.save(HERO_PATH, format="PNG", optimize=True)


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull 2026-12-27-jci-selloff-anatomy` first.")

    bal, stat = _load_ksei_monthly()
    universe = _build_universe(bal, stat)
    fx_df = _load_fx_daily()
    ihsg_raw = _load_ihsg_raw()
    ihsg_df, meta = _build_ihsg_daily(ihsg_raw, fx_df)

    panel, missing_codes = _load_constituent_panel(universe, ihsg_df["date"].to_list())
    matched_codes = set(panel["code"].unique().to_list())
    universe_matched = universe.filter(pl.col("code").is_in(matched_codes))
    meta["n_matched"] = universe_matched.height
    meta["missing_codes"] = missing_codes

    sector_paths = _compute_group_paths(panel, ihsg_df["date"].to_list(), "sector")
    size_paths = _compute_group_paths(panel, ihsg_df["date"].to_list(), "size_bucket")
    drawdown_summary = _build_drawdown_summary(ihsg_df, sector_paths, size_paths, universe_matched)
    breadth_df = _build_breadth_daily(panel, ihsg_df)
    liquidity_regimes = _build_liquidity_regimes(panel, ihsg_df)
    sector_foreign_flows = _build_sector_foreign_flows(bal, universe_matched)
    vol_arb_stats = _build_volatility_arb_stats(breadth_df)

    # Sanity note for manifest
    notes = (
        f"Top {universe_matched.height}/200 IDX equities by Dec 2025 KSEI market cap "
        f"(missing: {', '.join(missing_codes) if missing_codes else 'none'}), covering "
        f"Rp {universe_matched['dec2025_mcap_t'].sum():,.1f} T. "
        f"IHSG 2026 drawdown: {meta['max_dd_pct']:.2f}% from {meta['peak_date']} ({meta['peak_val']:,.2f}) "
        f"to {meta['trough_date']} ({meta['trough_val']:,.2f}); cutoff {meta['cutoff_val']:,.2f} on {CUTOFF}. "
        "Daily IDX broker foreign flow (S1) is Cloudflare-blocked; foreign flows use KSEI monthly BalanceposEfek proxy."
    )

    fz = Freezer(
        HERE,
        slug="2026-12-27-jci-selloff-anatomy",
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        synthetic=False,
        notes=notes,
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(ihsg_df, "ihsg_daily", csv=True)
    fz.write(sector_paths, "sector_paths", csv=True)
    fz.write(size_paths, "size_bucket_paths", csv=True)
    fz.write(drawdown_summary, "drawdown_summary", csv=True)
    fz.write(breadth_df, "breadth_daily", csv=True)
    fz.write(liquidity_regimes, "liquidity_regimes", csv=True)
    fz.write(sector_foreign_flows, "sector_foreign_flows", csv=True)
    fz.write(vol_arb_stats, "volatility_arb_stats", csv=True)

    manifest_path = fz.finalize()
    _render_hero_png(ihsg_df, breadth_df, meta, liquidity_regimes)

    print(f"Built {manifest_path}")
    print(f"IHSG meta: {meta}")
    print(f"Generated hero -> {HERO_PATH}")


if __name__ == "__main__":
    main()
