"""Offline transformation step for 2027-01-20-idx-liquidity-scorecard.

Reads ONLY local files from data/raw/ (zero network calls), computes 2026
per-stock liquidity & market-microstructure metrics across the KSEI-to-Yahoo
matched IDX equity universe (>= 120 trading days in 2026-01-02 -> 2026-11-30),
Lorenz curve & Gini coefficient, winsorized z-score Composite Liquidity &
Tradability Scores (0-100) and deciles (D1-D10), and distress-flag overlays.

Freezes into data/frozen/ (*.parquet + *.csv + manifest.json):
  1. idx_scorecard
  2. lorenz_curve
  3. decile_summary
  4. sector_liquidity

Also exports figures/hero.png (1200x630) in the delomite.com palette.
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

from qlib.freeze import Freezer
from qlib.stats import amihud, corwin_schultz_spread

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
HERO_PATH = HERE / "figures" / "hero.png"

SLUG = "2027-01-20-idx-liquidity-scorecard"
WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
WARMUP_START = date(2025, 12, 15)
WINDOW_START = date(2026, 1, 2)
WINDOW_END = CUTOFF
MIN_TRADING_DAYS = 120

# Published composite weights (sum = 1.00)
SCORE_WEIGHTS: dict[str, float] = {
    "adv": 0.30,
    "amihud": 0.25,
    "turnover": 0.20,
    "zero_vol": 0.15,
    "cs_spread": 0.10,
}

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

KSEI_TO_MACRO_SECTOR: dict[str, str] = {
    "BANK": "Banks",
    "OTHERS - FINANCE": "Non-Bank Financials",
    "FINANCIAL INSTITUTION": "Non-Bank Financials",
    "INSURANCE": "Non-Bank Financials",
    "INVESTMENT COMPANY": "Non-Bank Financials",
    "SECURITIES COMPANY": "Non-Bank Financials",
    "COAL MINING": "Energy & Coal",
    "CRUDE PETROLEUM & NATURAL GAS PROD.": "Energy & Coal",
    "ENERGY": "Energy & Coal",
    "OTHERS - MINING": "Energy & Coal",
    "CHEMICALS": "Basic Materials",
    "METAL AND MINERAL MINING": "Basic Materials",
    "LAND/STONE QUARRYING": "Basic Materials",
    "OTHER - BASIC INDUSTRY AND CHEMICALS": "Basic Materials",
    "PLASTICS & PACKAGING": "Basic Materials",
    "PULP & PAPER": "Basic Materials",
    "METAL AND ALLIED PRODUCTS": "Basic Materials",
    "CEMENT": "Basic Materials",
    "CERAMICS, GLASS, PORCELAIN": "Basic Materials",
    "WOOD INDUSTRIES": "Basic Materials",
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
    "ANIMAL HUSBANDRY": "Consumer Staples & Agri",
    "CROPS": "Consumer Staples & Agri",
    "FISHERY": "Consumer Staples & Agri",
    "FORESTRY": "Consumer Staples & Agri",
    "OTHERS - AGRICULTURE": "Consumer Staples & Agri",
    "RETAIL TRADE": "Consumer Cyclicals",
    "AUTOMOTIVE AND COMPONENTS": "Consumer Cyclicals",
    "ADVERTISING,PRINTING and MEDIA": "Consumer Cyclicals",
    "RESTAURANT, HOTEL & TOURISM": "Consumer Cyclicals",
    "TEXTILE, GARMENT": "Consumer Cyclicals",
    "OTHERS - CONSUMER GOODS INDUSTRY": "Consumer Cyclicals",
    "FOOTWEAR": "Consumer Cyclicals",
    "HOUSEWARE": "Consumer Cyclicals",
    "COMPUTER AND SERVICES": "Technology",
    "ELECTRONICS": "Technology",
    "HEALTH CARE": "Healthcare",
    "PHARMACEUTICALS": "Healthcare",
    "TRANSPORTATION": "Industrials & Transport",
    "WHOLESALE (DURABLE & NON DURABLE GOODS)": "Industrials & Transport",
    "MACHINERY AND HEAVY EQUIPMENT": "Industrials & Transport",
    "CABLE": "Industrials & Transport",
    "OTHERS - MISCELLANENEOUS INDUSTRY": "Industrials & Transport",
    "OTHERS - TRADE, SERVICES & INVESTMENT": "Industrials & Transport",
    "OTHER SECTORS": "Industrials & Transport",
}


def _read_first_txt_from_zip(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")


def _load_ksei_universe() -> tuple[pl.DataFrame, dict[str, int]]:
    """Load KSEI 2026-11-30 (and 2025-12-30 baseline) equities metadata."""
    bal_zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    stat_zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not bal_zips or not stat_zips:
        raise FileNotFoundError(f"Missing KSEI ZIPs in {KSEI_DIR}")

    bal_26_path = bal_zips[-1]
    bal_25_path = bal_zips[0]
    stat_26_path = stat_zips[-1]

    def _parse_bal(path: Path) -> pl.DataFrame:
        raw = _read_first_txt_from_zip(path)
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            new_columns=BAL_COLS,
            schema_overrides={c: pl.Utf8 for c in BAL_COLS},
            truncate_ragged_lines=True,
            quote_char=None,
        )
        return (
            df.filter(pl.col("type").str.strip_chars() == "EQUITY")
            .with_columns(
                pl.col("date_str").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("ksei_date"),
                pl.col("code").str.strip_chars().str.to_uppercase().alias("code"),
                pl.col("price").str.strip_chars().cast(pl.Float64, strict=False).alias("ksei_price"),
                *[pl.col(c).str.strip_chars().cast(pl.Int64, strict=False).fill_null(0) for c in INT_COLS],
            )
            .filter(pl.col("sec_num") > 0)
            .unique(subset=["code"], keep="last")
        )

    bal26 = _parse_bal(bal_26_path)
    bal25 = _parse_bal(bal_25_path).select(
        "code",
        pl.col("sec_num").alias("sec_num_dec2025"),
        pl.col("ksei_price").alias("ksei_price_dec2025"),
    )

    stat_raw = _read_first_txt_from_zip(stat_26_path)
    stat_df = pl.read_csv(
        io.StringIO(stat_raw),
        separator="|",
        has_header=True,
        infer_schema_length=0,
        truncate_ragged_lines=True,
        quote_char=None,
    )
    stat26 = (
        stat_df.filter((pl.col("Type").str.strip_chars() == "EQUITY") & (pl.col("Stock Exchange").str.strip_chars() == "IDX"))
        .select(
            pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
            pl.col("Issuer").str.strip_chars().alias("issuer"),
            pl.col("Sector").str.strip_chars().alias("ksei_sector"),
            pl.col("Listing Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("listing_date"),
        )
        .unique(subset=["code"], keep="last")
    )

    univ = (
        bal26.join(stat26, on="code", how="inner")
        .join(bal25, on="code", how="left")
        .with_columns(
            pl.col("ksei_sector").replace_strict(KSEI_TO_MACRO_SECTOR, default="Industrials & Transport").alias("sector"),
            (100.0 * pl.col("foreign_total").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("foreign_own_pct"),
            (100.0 * (pl.col("local_total") + pl.col("foreign_total")).cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("scripless_pct"),
            pl.col("sec_num_dec2025").is_not_null().alias("listed_by_dec2025"),
        )
        .sort("code")
    )

    meta_counts = {
        "ksei_bal26_equities": bal26.height,
        "ksei_stat26_idx_equities": stat26.height,
        "ksei_active_idx_equities": univ.height,
    }
    return univ, meta_counts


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


def _winsorized_z(vals: np.ndarray, higher_is_better: bool = True) -> np.ndarray:
    """Standardize to zero mean, unit SD, then winsorize at +/-3.0 SD."""
    arr = vals.astype(np.float64)
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    z = (arr - mu) / sd if sd > 0 else np.zeros_like(arr)
    z = np.clip(z, -3.0, 3.0)
    return z if higher_is_better else -z


def _compute_stock_metrics(univ: pl.DataFrame) -> tuple[pl.DataFrame, dict[str, int]]:
    """Parse Yahoo Finance daily OHLCV JSONs offline and compute per-stock metrics."""
    rows: list[dict] = []
    yahoo_matched = 0
    excluded_lt_120 = 0

    for u in univ.iter_rows(named=True):
        code = u["code"]
        jpath = YAHOO_DAILY_DIR / f"{code}.json"
        if not jpath.exists():
            continue

        payload = json.loads(jpath.read_text())
        res_list = (payload.get("chart") or {}).get("result") or []
        if not res_list:
            continue
        res = res_list[0]
        ts_list = res.get("timestamp") or []
        quote = (res.get("indicators") or {}).get("quote", [{}])[0]
        adj_list = (res.get("indicators") or {}).get("adjclose", [{}])[0].get("adjclose")
        highs = quote.get("high") or []
        lows = quote.get("low") or []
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
                splits.append((datetime.fromtimestamp(int(k), tz=WIB).date(), num / den))

        def _split_factor(d: date, sp_list: list[tuple[date, float]] = splits) -> float:
            f = 1.0
            for sp_dt, ratio in sp_list:
                if sp_dt > d:
                    f *= ratio
            return f

        by_date: dict[date, tuple[float, float, float, float, float]] = {}
        for ts, hi, lo, cl, vl, aj in zip(ts_list, highs, lows, closes, vols, adj_list, strict=True):
            if cl is None or cl <= 0:
                continue
            d = datetime.fromtimestamp(ts, tz=WIB).date()
            if WARMUP_START <= d <= CUTOFF:
                cl_v = float(cl)
                hi_v = float(hi) if (hi is not None and hi > 0) else cl_v
                lo_v = float(lo) if (lo is not None and lo > 0) else cl_v
                if hi_v < lo_v:
                    hi_v, lo_v = lo_v, hi_v
                vl_v = float(vl) if (vl is not None and vl >= 0) else 0.0
                aj_v = float(aj) if (aj is not None and aj > 0) else cl_v
                by_date[d] = (hi_v, lo_v, cl_v, vl_v, aj_v)

        if not by_date:
            continue

        sorted_dates = sorted(by_date.keys())
        dates_2026 = [d for d in sorted_dates if d >= WINDOW_START]
        yahoo_matched += 1
        if len(dates_2026) < MIN_TRADING_DAYS:
            excluded_lt_120 += 1
            continue

        idx0 = sorted_dates.index(dates_2026[0])
        rets: list[float | None] = []
        vals_idr: list[float] = []
        vols_2026: list[float] = []
        noms_2026: list[float] = []
        highs_act: list[float] = []
        lows_act: list[float] = []
        ara_hits = 0
        arb_hits = 0

        for i in range(idx0, len(sorted_dates)):
            d = sorted_dates[i]
            hi_v, lo_v, cl_v, vl_v, aj_v = by_date[d]
            nom = cl_v * _split_factor(d)
            val = cl_v * vl_v
            vals_idr.append(val)
            vols_2026.append(vl_v)
            noms_2026.append(nom)
            if vl_v > 0:
                highs_act.append(hi_v)
                lows_act.append(lo_v)

            if i > 0:
                prev_d = sorted_dates[i - 1]
                _, _, prev_cl, _, prev_aj = by_date[prev_d]
                prev_nom = prev_cl * _split_factor(prev_d)
                ret = (aj_v / prev_aj - 1.0) if prev_aj > 0 else 0.0
                rets.append(ret)
                if _is_ara_hit(prev_nom, nom, vl_v):
                    ara_hits += 1
                if _is_arb_hit(prev_nom, nom, vl_v):
                    arb_hits += 1
            else:
                rets.append(None)

        n_days = len(dates_2026)
        vals_arr = np.array(vals_idr, dtype=np.float64)
        vols_arr = np.array(vols_2026, dtype=np.float64)
        noms_arr = np.array(noms_2026, dtype=np.float64)
        sec_num = float(u["sec_num"])

        med_adv_b = float(np.median(vals_arr)) / 1e9
        mean_adv_b = float(np.mean(vals_arr)) / 1e9
        total_val_t = float(np.sum(vals_arr)) / 1e12
        daily_turnover_pct = 100.0 * float(np.median(vols_arr)) / sec_num
        mean_turnover_pct = 100.0 * float(np.mean(vols_arr)) / sec_num
        zero_vol_pct = 100.0 * float(np.mean(vols_arr <= 0))
        floor_days_pct = 100.0 * float(np.mean(noms_arr <= 50.0))

        active_pairs = [(r, v) for r, v in zip(rets, vals_idr, strict=True) if r is not None and v > 0]
        if active_pairs:
            am_mean = amihud(
                pl.Series([p[0] for p in active_pairs]),
                pl.Series([p[1] for p in active_pairs]),
                scale=1e9,
            )
            am_med = float(np.median([abs(p[0]) / p[1] for p in active_pairs]) * 1e9)
        else:
            am_mean = float("nan")
            am_med = float("nan")

        if len(highs_act) >= 5:
            cs_arr = corwin_schultz_spread(np.array(highs_act), np.array(lows_act))
            cs_bps = float(np.mean(cs_arr) * 1e4) if len(cs_arr) > 0 else float("nan")
        else:
            cs_bps = float("nan")

        valid_rets = np.array([r for r in rets if r is not None], dtype=np.float64)
        daily_vol_pct = float(np.std(valid_rets, ddof=1) * 100.0) if len(valid_rets) > 10 else 0.0
        rv_ann_pct = daily_vol_pct * math.sqrt(252.0)

        last_nom = float(noms_arr[-1])
        ksei_px = u["ksei_price"]
        ref_px = float(ksei_px) if (ksei_px is not None and ksei_px > 0) else last_nom
        mcap_t = ref_px * sec_num / 1e12

        if mcap_t >= 10.0:
            cap_tier = "Large (>= Rp 10 T)"
        elif mcap_t >= 1.0:
            cap_tier = "Mid (Rp 1–10 T)"
        else:
            cap_tier = "Small (< Rp 1 T)"

        limit_hit_pct = 100.0 * (ara_hits + arb_hits) / n_days

        rows.append(
            {
                "code": code,
                "issuer": u["issuer"] or code,
                "sector": u["sector"],
                "ksei_sector": u["ksei_sector"] or "",
                "cap_tier": cap_tier,
                "n_days_2026": n_days,
                "n_active_days": int(np.sum(vols_arr > 0)),
                "last_close_idr": round(last_nom, 2),
                "sec_num": int(sec_num),
                "mcap_t": round(mcap_t, 4),
                "foreign_own_pct": round(float(u["foreign_own_pct"]), 2),
                "scripless_pct": round(float(u["scripless_pct"]), 2),
                "median_adv_b": round(med_adv_b, 6),
                "mean_adv_b": round(mean_adv_b, 6),
                "total_val_traded_t": round(total_val_t, 6),
                "daily_turnover_pct": round(daily_turnover_pct, 6),
                "mean_turnover_pct": round(mean_turnover_pct, 6),
                "amihud_illiquidity": None if math.isnan(am_mean) else round(am_mean, 6),
                "amihud_median": None if math.isnan(am_med) else round(am_med, 6),
                "zero_vol_pct": round(zero_vol_pct, 2),
                "ara_hits": ara_hits,
                "arb_hits": arb_hits,
                "limit_hit_pct": round(limit_hit_pct, 2),
                "cs_spread_bps": None if math.isnan(cs_bps) else round(cs_bps, 2),
                "realized_vol_ann_pct": round(rv_ann_pct, 2),
                "daily_vol_pct": round(daily_vol_pct, 4),
                "floor_price_days_pct": round(floor_days_pct, 2),
                "floor_price_flag": floor_days_pct >= 20.0,
                "dormant_flag": zero_vol_pct >= 20.0,
            }
        )

    funnel = {
        "yahoo_matched": yahoo_matched,
        "excluded_lt_120": excluded_lt_120,
        "final_universe": len(rows),
    }
    return pl.DataFrame(rows), funnel


def _score_and_flag(df: pl.DataFrame) -> tuple[pl.DataFrame, float]:
    """Compute winsorized z-scores, composite 0-100 score, deciles D1-D10, and limit_prone_flag."""
    adv_arr = df["median_adv_b"].to_numpy()
    turn_arr = df["daily_turnover_pct"].to_numpy()
    am_raw = np.array([float("nan") if v is None else float(v) for v in df["amihud_illiquidity"].to_list()], dtype=np.float64)
    zv_arr = df["zero_vol_pct"].to_numpy()
    cs_raw = np.array([float("nan") if v is None else float(v) for v in df["cs_spread_bps"].to_list()], dtype=np.float64)

    min_pos_adv = float(np.min(adv_arr[adv_arr > 0]))
    min_pos_turn = float(np.min(turn_arr[turn_arr > 0]))
    valid_am = am_raw[~np.isnan(am_raw)]
    min_pos_am = float(np.min(valid_am[valid_am > 0]))
    max_am = float(np.max(valid_am))
    valid_cs = cs_raw[~np.isnan(cs_raw)]
    max_cs = float(np.max(valid_cs))

    z_adv = _winsorized_z(np.log10(np.maximum(adv_arr, min_pos_adv * 0.5)), higher_is_better=True)
    z_turn = _winsorized_z(np.log10(np.maximum(turn_arr, min_pos_turn * 0.5)), higher_is_better=True)
    am_filled = np.where(np.isnan(am_raw), max_am * 1.1, np.maximum(am_raw, min_pos_am * 0.5))
    z_am = _winsorized_z(np.log10(am_filled), higher_is_better=False)
    z_zv = _winsorized_z(zv_arr, higher_is_better=False)
    cs_filled = np.where(np.isnan(cs_raw), max_cs * 1.1, cs_raw)
    z_cs = _winsorized_z(cs_filled, higher_is_better=False)

    comp_z = (
        SCORE_WEIGHTS["adv"] * z_adv
        + SCORE_WEIGHTS["amihud"] * z_am
        + SCORE_WEIGHTS["turnover"] * z_turn
        + SCORE_WEIGHTS["zero_vol"] * z_zv
        + SCORE_WEIGHTS["cs_spread"] * z_cs
    )
    score = np.clip(50.0 + 20.0 * comp_z, 0.0, 100.0)
    eq_z = 0.20 * (z_adv + z_am + z_turn + z_zv + z_cs)
    score_eq = np.clip(50.0 + 20.0 * eq_z, 0.0, 100.0)

    q90_lim = float(np.quantile(df["limit_hit_pct"].to_numpy(), 0.90))

    scored = (
        df.with_columns(
            pl.Series("z_adv", np.round(z_adv, 4)),
            pl.Series("z_turnover", np.round(z_turn, 4)),
            pl.Series("z_amihud", np.round(z_am, 4)),
            pl.Series("z_zero_vol", np.round(z_zv, 4)),
            pl.Series("z_cs_spread", np.round(z_cs, 4)),
            pl.Series("score", np.round(score, 2)),
            pl.Series("score_equal_wt", np.round(score_eq, 2)),
            (pl.col("limit_hit_pct") >= q90_lim).alias("limit_prone_flag"),
        )
        .with_columns(
            (pl.col("floor_price_flag") | pl.col("dormant_flag") | pl.col("limit_prone_flag")).alias("any_distress_flag"),
        )
        .sort(["score", "median_adv_b"], descending=[True, True])
        .with_row_index("rank", offset=1)
    )

    n = scored.height
    deciles = [f"D{min(10, int(i * 10 // n) + 1)}" for i in range(n)]
    scored = scored.with_columns(pl.Series("decile", deciles))
    return scored, q90_lim


def _build_lorenz(scorecard: pl.DataFrame) -> tuple[pl.DataFrame, dict[str, float]]:
    """Build Lorenz curve sorted ascending by 2026 total value traded + Gini & concentration metrics."""
    asc = scorecard.sort("total_val_traded_t", descending=False)
    n = asc.height
    vals = asc["total_val_traded_t"].to_numpy()
    mcaps = asc["mcap_t"].to_numpy()
    tot_val = float(np.sum(vals))
    tot_mcap = float(np.sum(mcaps))

    gini = float((2.0 * np.sum(np.arange(1, n + 1) * vals) / (n * tot_val)) - (n + 1) / n)
    cum_val_pct = np.concatenate([[0.0], np.cumsum(vals) / tot_val * 100.0])
    cum_mcap_pct = np.concatenate([[0.0], np.cumsum(mcaps) / tot_mcap * 100.0])
    cum_stock_pct = np.linspace(0.0, 100.0, n + 1)

    codes = [""] + asc["code"].to_list()
    deciles = [""] + asc["decile"].to_list()
    row_vals = [0.0] + [round(float(v), 6) for v in vals]

    lorenz_df = pl.DataFrame(
        {
            "rank_asc": list(range(n + 1)),
            "code": codes,
            "decile": deciles,
            "cum_stock_pct": np.round(cum_stock_pct, 4),
            "cum_val_pct": np.round(cum_val_pct, 4),
            "cum_mcap_pct": np.round(cum_mcap_pct, 4),
            "total_val_traded_t": row_vals,
        }
    )

    desc = scorecard.sort("total_val_traded_t", descending=True)
    conc = {
        "total_val_t": tot_val,
        "gini": gini,
        "top10_pct": 100.0 * float(desc.head(10)["total_val_traded_t"].sum()) / tot_val,
        "top50_pct": 100.0 * float(desc.head(50)["total_val_traded_t"].sum()) / tot_val,
        "top100_pct": 100.0 * float(desc.head(100)["total_val_traded_t"].sum()) / tot_val,
    }
    return lorenz_df, conc


def _build_decile_summary(scorecard: pl.DataFrame) -> pl.DataFrame:
    """Aggregate liquidity, microstructure, and distress-flag metrics across D1..D10."""
    tot_val = float(scorecard["total_val_traded_t"].sum())
    rows: list[dict] = []
    for k in range(1, 11):
        dec = f"D{k}"
        sub = scorecard.filter(pl.col("decile") == dec)
        am_vals = sub["amihud_illiquidity"].drop_nulls()
        cs_vals = sub["cs_spread_bps"].drop_nulls()
        d_val = float(sub["total_val_traded_t"].sum())
        med_adv = float(sub["median_adv_b"].median())
        # Median days to exit a Rp 25 B clip at 10% ADV participation (cap display if median ADV = 0)
        exit_25b = (25.0 / (0.10 * med_adv)) if med_adv > 0 else None
        share_le_5d = 100.0 * float(sub.filter((0.10 * pl.col("median_adv_b") * 5.0) >= 25.0).height) / sub.height
        rows.append(
            {
                "decile": dec,
                "n_stocks": sub.height,
                "median_score": round(float(sub["score"].median()), 1),
                "min_score": round(float(sub["score"].min()), 1),
                "max_score": round(float(sub["score"].max()), 1),
                "median_adv_b": round(med_adv, 3),
                "mean_adv_b": round(float(sub["mean_adv_b"].mean()), 2),
                "total_val_t": round(d_val, 2),
                "share_of_total_val_pct": round(100.0 * d_val / tot_val, 2),
                "median_turnover_pct": round(float(sub["daily_turnover_pct"].median()), 4),
                "median_amihud": round(float(am_vals.median()), 5) if am_vals.len() > 0 else None,
                "median_cs_spread_bps": round(float(cs_vals.median()), 1) if cs_vals.len() > 0 else None,
                "median_rv_ann_pct": round(float(sub["realized_vol_ann_pct"].median()), 1),
                "avg_zero_vol_pct": round(float(sub["zero_vol_pct"].mean()), 1),
                "avg_limit_hit_pct": round(float(sub["limit_hit_pct"].mean()), 2),
                "median_mcap_t": round(float(sub["mcap_t"].median()), 2),
                "median_foreign_own_pct": round(float(sub["foreign_own_pct"].median()), 2),
                "floor_flag_pct": round(100.0 * float(sub["floor_price_flag"].mean()), 1),
                "dormant_flag_pct": round(100.0 * float(sub["dormant_flag"].mean()), 1),
                "limit_prone_flag_pct": round(100.0 * float(sub["limit_prone_flag"].mean()), 1),
                "any_flag_pct": round(100.0 * float(sub["any_distress_flag"].mean()), 1),
                "days_to_exit_25b_10pct": round(exit_25b, 1) if exit_25b is not None else None,
                "pct_exit_25b_in_5d": round(share_le_5d, 1),
            }
        )
    return pl.DataFrame(rows)


def _build_sector_liquidity(scorecard: pl.DataFrame) -> pl.DataFrame:
    """Aggregate zero-volume share, median ADV, score, and flag incidence by sector & cap tier."""
    tot_val = float(scorecard["total_val_traded_t"].sum())
    rows: list[dict] = []

    def _summarize(group_type: str, group_name: str, sub: pl.DataFrame) -> dict:
        am_vals = sub["amihud_illiquidity"].drop_nulls()
        cs_vals = sub["cs_spread_bps"].drop_nulls()
        g_val = float(sub["total_val_traded_t"].sum())
        return {
            "group_type": group_type,
            "group": group_name,
            "n_stocks": sub.height,
            "median_score": round(float(sub["score"].median()), 1),
            "median_adv_b": round(float(sub["median_adv_b"].median()), 3),
            "total_val_t": round(g_val, 2),
            "share_of_total_val_pct": round(100.0 * g_val / tot_val, 2),
            "avg_zero_vol_pct": round(float(sub["zero_vol_pct"].mean()), 1),
            "median_zero_vol_pct": round(float(sub["zero_vol_pct"].median()), 1),
            "median_amihud": round(float(am_vals.median()), 5) if am_vals.len() > 0 else None,
            "median_cs_spread_bps": round(float(cs_vals.median()), 1) if cs_vals.len() > 0 else None,
            "dormant_flag_pct": round(100.0 * float(sub["dormant_flag"].mean()), 1),
            "floor_flag_pct": round(100.0 * float(sub["floor_price_flag"].mean()), 1),
            "limit_prone_flag_pct": round(100.0 * float(sub["limit_prone_flag"].mean()), 1),
        }

    for sec in sorted(scorecard["sector"].unique().to_list()):
        rows.append(_summarize("Sector", sec, scorecard.filter(pl.col("sector") == sec)))

    for tier in ["Large (>= Rp 10 T)", "Mid (Rp 1–10 T)", "Small (< Rp 1 T)"]:
        sub = scorecard.filter(pl.col("cap_tier") == tier)
        if sub.height > 0:
            rows.append(_summarize("Cap Tier", tier, sub))

    return pl.DataFrame(rows).sort(["group_type", "avg_zero_vol_pct"], descending=[False, True])


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def _render_hero_png(
    scorecard: pl.DataFrame,
    lorenz: pl.DataFrame,
    decile_df: pl.DataFrame,
    conc: dict[str, float],
) -> Path:
    """Render 1200x630 Delomite dark-slate social/OG hero PNG (Lorenz curve + Decile ADV)."""
    HERO_PATH.parent.mkdir(parents=True, exist_ok=True)
    s = 2
    w, h = 1200 * s, 630 * s

    # delomite.com dark palette (matching qlib.charts constants)
    bg = (16, 23, 28)       # #10171c
    panel = (24, 33, 40)    # #182128
    grid_c = (51, 64, 71)   # #334047
    gold = (245, 166, 35)   # #f5a623
    teal = (104, 168, 158)  # #68a89e
    red = (224, 108, 96)    # #e06c60
    text_c = (230, 236, 235)  # #e6eceb
    grey = (160, 173, 177)  # #a0adb1

    img = Image.new("RGBA", (w, h), bg + (255,))
    draw = ImageDraw.Draw(img, "RGBA")

    f_tag = _load_font(13 * s, bold=True)
    f_title = _load_font(31 * s, bold=True)
    f_sub = _load_font(14 * s, bold=False)
    f_h = _load_font(14 * s, bold=True)
    f_ax = _load_font(11 * s, bold=False)
    f_lbl = _load_font(12 * s, bold=True)
    f_kpi_v = _load_font(21 * s, bold=True)
    f_kpi_l = _load_font(11 * s, bold=False)
    f_foot = _load_font(11 * s, bold=False)

    draw.rectangle([0, 0, w, 5 * s], fill=gold + (255,))
    draw.text((48 * s, 22 * s), "DELOMITE RESEARCH · STUDY 10 · IDX EQUITIES", fill=gold + (255,), font=f_tag)
    draw.text((48 * s, 46 * s), "IDX Liquidity & Tradability Scorecard", fill=text_c + (255,), font=f_title)
    draw.text(
        (48 * s, 88 * s),
        f"{scorecard.height} active IDX equities (>=120d in 2026) · Rp {conc['total_val_t']:,.0f} T traded · Cutoff {CUTOFF.isoformat()}",
        fill=grey + (255,),
        font=f_sub,
    )

    # Left Panel: Lorenz Curve (0..100% stocks vs 0..100% value traded)
    lp_x0, lp_y0, lp_x1, lp_y1 = 48 * s, 128 * s, 575 * s, 488 * s
    draw.rectangle([lp_x0, lp_y0, lp_x1, lp_y1], fill=panel + (255,), outline=grid_c + (255,), width=s)
    draw.text((lp_x0 + 18 * s, lp_y0 + 14 * s), "Lorenz Concentration of 2026 Value Traded", fill=text_c + (255,), font=f_h)

    cx0, cy0, cx1, cy1 = lp_x0 + 54 * s, lp_y0 + 48 * s, lp_x1 - 26 * s, lp_y1 - 42 * s

    def _lxy(px: float, py: float) -> tuple[float, float]:
        return cx0 + (px / 100.0) * (cx1 - cx0), cy1 - (py / 100.0) * (cy1 - cy0)

    for pct in [0, 25, 50, 75, 100]:
        gx, gy = _lxy(pct, pct)
        draw.line([(cx0, gy), (cx1, gy)], fill=grid_c + (255,), width=s)
        draw.line([(gx, cy0), (gx, cy1)], fill=grid_c + (255,), width=s)
        draw.text((lp_x0 + 14 * s, gy - 7 * s), f"{pct:3d}%", fill=grey + (255,), font=f_ax)
        draw.text((gx - 12 * s, cy1 + 8 * s), f"{pct}%", fill=grey + (255,), font=f_ax)

    # Equality line
    draw.line([_lxy(0, 0), _lxy(100, 100)], fill=grey + (180,), width=int(1.6 * s))

    # Shaded area under equality vs Lorenz
    lx_pts = [_lxy(r["cum_stock_pct"], r["cum_val_pct"]) for r in lorenz.iter_rows(named=True)]
    poly_pts = [_lxy(0, 0)] + lx_pts + [_lxy(100, 100)]
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.polygon(poly_pts, fill=gold + (36,))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    draw.line(lx_pts, fill=gold + (255,), width=int(3.2 * s), joint="curve")

    # Mark Top 50 cutoff on Lorenz curve
    n_tot = scorecard.height
    t50_x_pct = 100.0 * (n_tot - 50) / n_tot
    t50_y_pct = 100.0 - conc["top50_pct"]
    p50 = _lxy(t50_x_pct, t50_y_pct)
    draw.ellipse([p50[0] - 5 * s, p50[1] - 5 * s, p50[0] + 5 * s, p50[1] + 5 * s], fill=red + (255,))
    draw.text((p50[0] - 185 * s, p50[1] - 28 * s), f"Top 50 = {conc['top50_pct']:.1f}% of value", fill=gold + (255,), font=f_lbl)
    draw.text((cx0 + 12 * s, cy0 + 16 * s), f"Gini = {conc['gini']:.3f}", fill=teal + (255,), font=f_lbl)
    draw.text((cx0 + 12 * s, cy0 + 36 * s), f"Top 100 = {conc['top100_pct']:.1f}%", fill=grey + (255,), font=f_ax)

    # Right Panel: Median ADV (Rp B, log scale) by Liquidity Decile D1..D10
    rp_x0, rp_y0, rp_x1, rp_y1 = 602 * s, 128 * s, 1152 * s, 488 * s
    draw.rectangle([rp_x0, rp_y0, rp_x1, rp_y1], fill=panel + (255,), outline=grid_c + (255,), width=s)
    draw.text((rp_x0 + 18 * s, rp_y0 + 14 * s), "Median Daily Value Traded (Rp B) by Decile", fill=text_c + (255,), font=f_h)

    bx0, by0, bx1, by1 = rp_x0 + 78 * s, rp_y0 + 48 * s, rp_x1 - 24 * s, rp_y1 - 42 * s
    # Log scale from 0.005 Rp B (Rp 5M) to 100 Rp B
    lmin, lmax = math.log10(0.005), math.log10(100.0)
    for tick_v, lbl in [(0.01, "0.01B"), (0.1, "0.1B"), (1.0, "1.0B"), (10.0, "10B"), (100.0, "100B")]:
        tx = bx0 + ((math.log10(tick_v) - lmin) / (lmax - lmin)) * (bx1 - bx0)
        draw.line([(tx, by0), (tx, by1)], fill=grid_c + (255,), width=s)
        draw.text((tx - 14 * s, by1 + 8 * s), lbl, fill=grey + (255,), font=f_ax)

    n_dec = decile_df.height
    row_h = (by1 - by0) / n_dec
    for idx, r in enumerate(decile_df.iter_rows(named=True)):
        yc = by0 + (idx + 0.5) * row_h
        bh = row_h * 0.62
        adv = max(r["median_adv_b"], 0.005)
        tx = bx0 + ((math.log10(adv) - lmin) / (lmax - lmin)) * (bx1 - bx0)
        col = gold if idx < 2 else (teal if idx < 7 else red)
        if r["median_adv_b"] > 0:
            draw.rectangle([bx0, yc - bh / 2, tx, yc + bh / 2], fill=col + (235,))
        val_txt = f"Rp {r['median_adv_b']:.2f}B" if r["median_adv_b"] >= 0.01 else ("Rp 0 (dormant)" if r["median_adv_b"] == 0 else f"Rp {r['median_adv_b']:.3f}B")
        draw.text((rp_x0 + 18 * s, yc - 7 * s), f"{r['decile']}", fill=text_c + (255,), font=f_lbl)
        txt_x = min(tx + 8 * s, bx1 - 95 * s)
        draw.text((txt_x, yc - 7 * s), val_txt, fill=text_c + (255,), font=f_ax)

    # Bottom KPI strip
    n_dormant = scorecard.filter(pl.col("dormant_flag")).height
    n_floor = scorecard.filter(pl.col("floor_price_flag")).height
    d1_adv = float(decile_df.filter(pl.col("decile") == "D1")["median_adv_b"][0])
    d10_dorm = float(decile_df.filter(pl.col("decile") == "D10")["dormant_flag_pct"][0])

    kpis = [
        (f"{conc['gini']:.3f}", f"Gini coeff (Top 50 = {conc['top50_pct']:.1f}%)", gold),
        (f"Rp {d1_adv:.1f} B", "D1 median ADV vs Rp 0 in D10", teal),
        (f"{n_dormant} ({100*n_dormant/n_tot:.1f}%)", f"Dormant >=20% 0-vol ({d10_dorm:.0f}% D10)", red),
        (f"{n_floor} ({100*n_floor/n_tot:.1f}%)", "Floor-price <= Rp 50 (>=20% days)", gold),
    ]
    ky0, ky1 = 510 * s, 582 * s
    cw, gap = 264 * s, 16 * s
    for i, (kv, kl, col) in enumerate(kpis):
        kx0 = 48 * s + i * (cw + gap)
        kx1 = kx0 + cw
        draw.rounded_rectangle([kx0, ky0, kx1, ky1], radius=6 * s, fill=panel + (255,), outline=grid_c + (255,), width=s)
        draw.text((kx0 + 14 * s, ky0 + 10 * s), kv, fill=col + (255,), font=f_kpi_v)
        draw.text((kx0 + 14 * s, ky0 + 42 * s), kl, fill=grey + (255,), font=f_kpi_l)

    draw.text(
        (48 * s, 598 * s),
        f"Source: PT KSEI BalanceposEfek & StatisEfek (2026-11-30) + Yahoo Finance ({scorecard.height} .JK equities) · Data as of {CUTOFF.isoformat()} · research.delomite.com",
        fill=grey + (255,),
        font=f_foot,
    )

    out = img.convert("RGB").resize((1200, 630), Image.Resampling.LANCZOS)
    out.save(HERO_PATH, format="PNG", optimize=True)
    return HERO_PATH


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    univ, ksei_meta = _load_ksei_universe()
    raw_df, funnel = _compute_stock_metrics(univ)
    scorecard, q90_lim = _score_and_flag(raw_df)
    lorenz_curve, conc = _build_lorenz(scorecard)
    decile_summary = _build_decile_summary(scorecard)
    sector_liquidity = _build_sector_liquidity(scorecard)

    # Diagnostic H2 & H3 console output for verification
    act = scorecard.filter(pl.col("amihud_illiquidity").is_not_null())
    r_am, p_am = scipy_stats.spearmanr(act["limit_hit_pct"].to_numpy(), act["amihud_illiquidity"].to_numpy())
    act_cs = act.filter(pl.col("cs_spread_bps").is_not_null())
    r_cs, p_cs = scipy_stats.spearmanr(act_cs["limit_hit_pct"].to_numpy(), act_cs["cs_spread_bps"].to_numpy())

    notes = (
        f"Universe funnel: {ksei_meta['ksei_active_idx_equities']} active KSEI IDX equities (2026-11-30) -> "
        f"{funnel['yahoo_matched']} matched on Yahoo Finance -> {funnel['final_universe']} with >= {MIN_TRADING_DAYS} trading days "
        f"(excluded {funnel['excluded_lt_120']} with <120 days). "
        f"Total 2026 value traded: Rp {conc['total_val_t']:.2f} T; Gini: {conc['gini']:.4f}; "
        f"Top-10/50/100 shares: {conc['top10_pct']:.1f}% / {conc['top50_pct']:.1f}% / {conc['top100_pct']:.1f}%. "
        f"Limit-prone threshold (90th pct): {q90_lim:.2f}%. "
        "Note: idx.co.id S1/S4 UMA & Papan Pemantauan Khusus announcements are Cloudflare-blocked (403); "
        "distress overlays use verifiable OHLCV microstructure flags (floor_price_flag, dormant_flag, limit_prone_flag)."
    )

    fz = Freezer(
        HERE,
        slug=SLUG,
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

    fz.write(scorecard, "idx_scorecard", csv=True)
    fz.write(lorenz_curve, "lorenz_curve", csv=True)
    fz.write(decile_summary, "decile_summary", csv=True)
    fz.write(sector_liquidity, "sector_liquidity", csv=True)

    manifest_path = fz.finalize()
    hero_path = _render_hero_png(scorecard, lorenz_curve, decile_summary, conc)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"Funnel: {ksei_meta} | {funnel}")
    print(f"Concentration: Gini={conc['gini']:.4f}, Top10={conc['top10_pct']:.2f}%, Top50={conc['top50_pct']:.2f}%, Top100={conc['top100_pct']:.2f}%")
    print(f"H2 (active n={act.height}): rho(limit, amihud)={r_am:+.4f} (p={p_am:.4g}), rho(limit, CS_spread)={r_cs:+.4f} (p={p_cs:.4g})")
    print("\nDecile summary:")
    print(decile_summary.select(["decile", "n_stocks", "median_score", "median_adv_b", "share_of_total_val_pct", "avg_zero_vol_pct", "floor_flag_pct", "dormant_flag_pct", "limit_prone_flag_pct"]))


if __name__ == "__main__":
    main()
