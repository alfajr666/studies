"""Offline step for 2027-01-28-idx-index-rebalancing: raw files -> frozen Parquet/CSV + manifest.json + hero.png.

Must NOT use the network. Re-running on the same raw files produces identical output.

Reads data/raw/:
  - rebalance_events_verified.csv (219 verified LQ45, IDX30, MSCI Standard events, 2021-01 .. 2026-11)
  - yahoo/jkse_daily.json (^JKSE daily OHLCV, 2020-01-02 .. 2026-11-30 WIB)
  - yahoo_daily/{CODE}.json ({CODE}.JK daily OHLCV, 74/76 matched tickers)
  - sources.json (URLs + UTC retrieval timestamps)

Freezes into data/frozen/ (*.parquet + *.csv + manifest.json):
  1. events_panel
  2. car_paths
  3. abnormal_volume_paths
  4. window_summary
  5. regression_table
  6. event_daily_grid

Also exports figures/hero.png (1200x630) in the delomite.com palette.
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
import statsmodels.api as sm
from PIL import Image, ImageDraw, ImageFont
from scipy import stats as scipy_stats

from qlib.charts import BG, GOLD, GREEN, GREY, GRID, PANEL, RED, TEAL, TEXT
from qlib.freeze import Freezer
from qlib.stats import bootstrap_ci, event_study

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
EVENTS_CSV = RAW / "rebalance_events_verified.csv"
HERO_PATH = HERE / "figures" / "hero.png"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2021, 1, 1)
WINDOW_END = CUTOFF


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _parse_yahoo_json(path: Path) -> pl.DataFrame:
    obj = json.loads(path.read_text())["chart"]["result"][0]
    ts = obj.get("timestamp") or []
    quote = obj["indicators"]["quote"][0]
    adj_list = obj["indicators"].get("adjclose")
    adj = adj_list[0].get("adjclose") if adj_list else None

    rows: list[tuple[date, float, float, float]] = []
    for i, t in enumerate(ts):
        d = datetime.fromtimestamp(t, tz=WIB).date()
        if d > CUTOFF:
            continue
        c = quote["close"][i]
        ac = adj[i] if adj and adj[i] is not None else c
        v = quote["volume"][i]
        if c is None or ac is None or c <= 0 or ac <= 0:
            continue
        rows.append((d, float(c), float(ac), float(v or 0.0)))

    return (
        pl.DataFrame(rows, schema=["date", "close", "adjclose", "volume"], orient="row")
        .unique(subset=["date"], keep="last")
        .sort("date")
    )


def _load_market_data() -> tuple[pl.DataFrame, dict[str, pl.DataFrame]]:
    jkse = _parse_yahoo_json(YAHOO_JKSE_PATH).with_columns(
        (pl.col("adjclose") / pl.col("adjclose").shift(1) - 1.0).alias("bench_ret")
    )
    tickers: dict[str, pl.DataFrame] = {}
    for p in sorted(YAHOO_DAILY_DIR.glob("*.json")):
        df = _parse_yahoo_json(p)
        if df.height > 0:
            tickers[p.stem] = df
    return jkse, tickers


def _build_ticker_aligned(ticker_df: pl.DataFrame, jkse: pl.DataFrame) -> pl.DataFrame:
    """Align a stock onto IHSG trading days from its first observed trading bar."""
    min_d = ticker_df["date"].min()
    cal = jkse.filter(pl.col("date") >= min_d).select(["date", "bench_ret"])
    aligned = (
        cal.join(ticker_df, on="date", how="left")
        .sort("date")
        .with_columns(
            pl.col("adjclose").forward_fill(),
            pl.col("close").forward_fill(),
            pl.col("volume").fill_null(0.0),
        )
        .with_columns(
            (pl.col("adjclose") / pl.col("adjclose").shift(1) - 1.0).alias("ret"),
            (pl.col("close") * pl.col("volume") / 1e9).alias("value_idr_b"),
            pl.col("volume").rolling_median(window_size=60, min_samples=20).shift(1).alias("med60_vol"),
        )
        .with_columns(
            pl.when(pl.col("med60_vol") > 0)
            .then(pl.col("volume") / pl.col("med60_vol"))
            .otherwise(None)
            .alias("vol_ratio"),
            (pl.col("ret") - pl.col("bench_ret")).alias("ar"),
        )
    )
    return aligned


def _first_idx_ge(dates: list[date], target: date) -> int | None:
    for i, d in enumerate(dates):
        if d >= target:
            return i
    return None


def _vr_at(df: pl.DataFrame, idx: int, n_dates: int) -> float | None:
    if 0 <= idx < n_dates:
        v = df["vol_ratio"][idx]
        return float(v) if v is not None else None
    return None


def _build_panel_and_grid(
    raw_events: list[dict],
    jkse: pl.DataFrame,
    ticker_cache: dict[str, pl.DataFrame],
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Build events_panel, event_daily_grid, and long returns frame for qlib.stats.event_study."""
    aligned_map = {tkr: _build_ticker_aligned(df, jkse) for tkr, df in ticker_cache.items()}

    # Identify simultaneous LQ45 + IDX30 events on the same impl_close_date
    dom_keys: dict[tuple[str, str], list[str]] = {}
    for ev in raw_events:
        if ev["index_type"] == "Domestic":
            dom_keys.setdefault((ev["ticker"], ev["impl_close_date"]), []).append(ev["index_name"])

    panel_rows: list[dict] = []
    grid_rows: list[dict] = []
    es_return_frames: list[pl.DataFrame] = []

    for ev in raw_events:
        tkr = ev["ticker"]
        if tkr not in aligned_map:
            continue
        df = aligned_map[tkr]
        dates = df["date"].to_list()
        a_target = date.fromisoformat(ev["announce_date"])
        e_target = date.fromisoformat(ev["impl_close_date"])

        ia = _first_idx_ge(dates, a_target)
        ie = _first_idx_ge(dates, e_target)
        if ia is None or ie is None:
            continue

        # Pre-event ADV over 20 trading days before pre-announcement window [ia-25, ia-6]
        lo_adv = max(0, ia - 25)
        hi_adv = max(0, ia - 6)
        adv_slice = [
            df["value_idr_b"][k]
            for k in range(lo_adv, hi_adv + 1)
            if df["value_idr_b"][k] is not None and df["volume"][k] > 0
        ]
        # Fallback if newly listed (<25d prior): use available pre-announcement positive-vol days
        if len(adv_slice) < 5 and ia > 0:
            adv_slice = [
                df["value_idr_b"][k]
                for k in range(0, ia)
                if df["value_idr_b"][k] is not None and df["volume"][k] > 0
            ]
        pre_adv_b = float(np.mean(adv_slice)) if adv_slice else None
        log_pre_adv = float(np.log(pre_adv_b)) if pre_adv_b and pre_adv_b > 0 else None

        # Windows: [A-5, A+0], [A+1, E_close], [E_close+1, E_close+20]
        pre_ars = [df["ar"][k] for k in range(ia - 5, ia + 1) if 0 <= k < len(dates) and df["ar"][k] is not None]
        impl_ars = [df["ar"][k] for k in range(ia + 1, ie + 1) if 0 <= k < len(dates) and df["ar"][k] is not None]
        post_ars = [df["ar"][k] for k in range(ie + 1, ie + 21) if 0 <= k < len(dates) and df["ar"][k] is not None]

        car_pre_pct = float(sum(pre_ars) * 100.0) if len(pre_ars) == 6 else None
        car_impl_pct = float(sum(impl_ars) * 100.0) if len(impl_ars) >= 1 else None
        car_post_pct = float(sum(post_ars) * 100.0) if len(post_ars) == 20 else None

        rev_ratio = None
        if car_impl_pct is not None and car_post_pct is not None and abs(car_impl_pct) >= 1.0:
            rev_ratio = float(-car_post_pct / car_impl_pct)

        is_dual = ev["index_type"] == "Domestic" and len(dom_keys.get((tkr, ev["impl_close_date"]), [])) > 1

        panel_rows.append(
            {
                "event_id": ev["event_id"],
                "index_name": ev["index_name"],
                "index_type": ev["index_type"],
                "review_cycle": ev["review_cycle"],
                "review_kind": ev["review_kind"],
                "ticker": tkr,
                "action": ev["action"],
                "announce_date": ev["announce_date"],
                "effective_date": ev["effective_date"],
                "impl_close_date": ev["impl_close_date"],
                "announce_anchor_date": dates[ia].isoformat(),
                "impl_anchor_date": dates[ie].isoformat(),
                "event_year": int(ev["impl_close_date"][:4]),
                "impl_trading_days": int(ie - ia),
                "is_dual_domestic": bool(is_dual),
                "pre_adv20_idr_b": round(pre_adv_b, 3) if pre_adv_b is not None else None,
                "log_pre_adv": round(log_pre_adv, 4) if log_pre_adv is not None else None,
                "car_pre_pct": round(car_pre_pct, 3) if car_pre_pct is not None else None,
                "car_impl_pct": round(car_impl_pct, 3) if car_impl_pct is not None else None,
                "car_post_pct": round(car_post_pct, 3) if car_post_pct is not None else None,
                "reversal_ratio": round(rev_ratio, 3) if rev_ratio is not None else None,
                "vol_ratio_em1": round(v_em1, 3) if (v_em1 := _vr_at(df, ie - 1, len(dates))) is not None else None,
                "vol_ratio_e": round(v_e, 3) if (v_e := _vr_at(df, ie, len(dates))) is not None else None,
                "vol_ratio_ep1": round(v_ep1, 3) if (v_ep1 := _vr_at(df, ie + 1, len(dates))) is not None else None,
                "n_pre_days": len(pre_ars),
                "n_impl_days": len(impl_ars),
                "n_post_days": len(post_ars),
                "source_name": ev["source_name"],
                "source_url": ev["source_url"],
            }
        )

        # Event-daily grid for simulator.qmd (relative to A: -5..+25, and relative to E_close: -15..+20)
        for anchor_type, center, lo, hi in [("A", ia, -5, 25), ("E_close", ie, -15, 20)]:
            for t_off in range(lo, hi + 1):
                k = center + t_off
                if 0 <= k < len(dates) and df["ar"][k] is not None:
                    vr = df["vol_ratio"][k]
                    grid_rows.append(
                        {
                            "event_id": ev["event_id"],
                            "anchor_type": anchor_type,
                            "t": t_off,
                            "ar_pct": round(float(df["ar"][k]) * 100.0, 4),
                            "vol_ratio": round(float(vr), 3) if vr is not None else None,
                        }
                    )

        # Slice returns around [min(ia, ie)-20, max(ia, ie)+30] keyed by unique event_id
        s_lo = max(0, min(ia, ie) - 20)
        s_hi = min(len(dates) - 1, max(ia, ie) + 30)
        sub_ret = (
            df.slice(s_lo, s_hi - s_lo + 1)
            .filter(pl.col("ret").is_not_null() & pl.col("bench_ret").is_not_null())
            .select(
                pl.col("date"),
                pl.lit(ev["event_id"]).alias("id"),
                pl.col("ret"),
                pl.col("bench_ret"),
            )
        )
        es_return_frames.append(sub_ret)

    panel = pl.DataFrame(panel_rows).sort(["impl_close_date", "index_name", "action", "ticker"])
    grid = pl.DataFrame(grid_rows).sort(["event_id", "anchor_type", "t"])
    es_returns = pl.concat(es_return_frames, how="vertical")
    return panel, grid, es_returns


def _compute_car_paths(panel: pl.DataFrame, es_returns: pl.DataFrame) -> pl.DataFrame:
    """Compute mean/median/bootstrap-CI CAR paths via qlib.stats.event_study & bootstrap_ci."""
    groups_spec = [
        ("All", None),
        ("Domestic", pl.col("index_type") == "Domestic"),
        ("LQ45", pl.col("index_name") == "LQ45"),
        ("IDX30", pl.col("index_name") == "IDX30"),
        ("MSCI", pl.col("index_name") == "MSCI"),
    ]
    out_rows: list[dict] = []

    for anchor_type, date_col, window in [
        ("A", "announce_date", (-5, 25)),
        ("E_close", "impl_close_date", (-15, 20)),
    ]:
        ev_input = panel.select(
            pl.col("event_id").alias("id"),
            pl.col(date_col).str.to_date("%Y-%m-%d").alias("event_date"),
            pl.col("action").alias("group"),
        )
        es_raw = event_study(es_returns, ev_input, window=window)
        # Rebase CAR at t=0 (A+0 or E_close) so CAR(t=0)=0, alongside full cumulative CAR from t=lo
        t0_vals = es_raw.filter(pl.col("t") == 0).select(["id", "event_date", pl.col("car").alias("car_t0")])
        es_full = (
            es_raw.join(t0_vals, on=["id", "event_date"], how="left")
            .with_columns(((pl.col("car") - pl.col("car_t0")) * 100.0).alias("car_from_t0_pct"))
            .with_columns((pl.col("car") * 100.0).alias("car_from_lo_pct"))
            .join(panel.select(["event_id", "index_name", "index_type", "action"]), left_on="id", right_on="event_id")
        )

        for gname, gfilter in groups_spec:
            sub_g = es_full if gfilter is None else es_full.filter(gfilter)
            for act in ["ADD", "DEL"]:
                sub_a = sub_g.filter(pl.col("action") == act)
                for t_val in range(window[0], window[1] + 1):
                    slice_t = sub_a.filter(pl.col("t") == t_val)
                    vals_t0 = slice_t["car_from_t0_pct"].drop_nulls().to_numpy()
                    vals_lo = slice_t["car_from_lo_pct"].drop_nulls().to_numpy()
                    if len(vals_t0) < 3:
                        continue
                    mean_t0, ci_lo_t0, ci_hi_t0 = bootstrap_ci(vals_t0, stat=np.mean, n=5000, seed=7)
                    mean_lo, ci_lo_lo, ci_hi_lo = bootstrap_ci(vals_lo, stat=np.mean, n=5000, seed=7)
                    sd_t0 = float(np.std(vals_t0, ddof=1)) if len(vals_t0) > 1 else 0.0
                    t_stat = float(mean_t0 / (sd_t0 / np.sqrt(len(vals_t0)))) if sd_t0 > 0 else 0.0
                    out_rows.append(
                        {
                            "anchor_type": anchor_type,
                            "group_name": gname,
                            "action": act,
                            "t": int(t_val),
                            "n": int(len(vals_t0)),
                            "car_from_t0_mean_pct": round(mean_t0, 4),
                            "car_from_t0_median_pct": round(float(np.median(vals_t0)), 4),
                            "car_from_t0_ci_lo_pct": round(ci_lo_t0, 4),
                            "car_from_t0_ci_hi_pct": round(ci_hi_t0, 4),
                            "car_from_lo_mean_pct": round(mean_lo, 4),
                            "car_from_lo_median_pct": round(float(np.median(vals_lo)), 4),
                            "car_from_lo_ci_lo_pct": round(ci_lo_lo, 4),
                            "car_from_lo_ci_hi_pct": round(ci_hi_lo, 4),
                            "t_stat": round(t_stat, 3),
                        }
                    )

    return pl.DataFrame(out_rows).sort(["anchor_type", "group_name", "action", "t"])


def _compute_abnormal_volume_paths(panel: pl.DataFrame, grid: pl.DataFrame) -> pl.DataFrame:
    """Compute abnormal volume (vol_t / trailing_60d_median) over [-5, +5] around E_close."""
    vol_e = (
        grid.filter((pl.col("anchor_type") == "E_close") & (pl.col("t").is_between(-5, 5)))
        .join(panel.select(["event_id", "index_name", "index_type", "action"]), on="event_id")
    )
    groups_spec = [
        ("All", None),
        ("Domestic", pl.col("index_type") == "Domestic"),
        ("LQ45", pl.col("index_name") == "LQ45"),
        ("IDX30", pl.col("index_name") == "IDX30"),
        ("MSCI", pl.col("index_name") == "MSCI"),
    ]
    rows: list[dict] = []
    for gname, gfilter in groups_spec:
        sub_g = vol_e if gfilter is None else vol_e.filter(gfilter)
        for act in ["ALL", "ADD", "DEL"]:
            sub_a = sub_g if act == "ALL" else sub_g.filter(pl.col("action") == act)
            for t_val in range(-5, 6):
                vals = sub_a.filter(pl.col("t") == t_val)["vol_ratio"].drop_nulls().to_numpy()
                if len(vals) < 3:
                    continue
                med, ci_lo, ci_hi = bootstrap_ci(vals, stat=np.median, n=5000, seed=7)
                rows.append(
                    {
                        "group_name": gname,
                        "action": act,
                        "t": int(t_val),
                        "n": int(len(vals)),
                        "vol_median": round(med, 3),
                        "vol_mean": round(float(np.mean(vals)), 3),
                        "vol_p25": round(float(np.quantile(vals, 0.25)), 3),
                        "vol_p75": round(float(np.quantile(vals, 0.75)), 3),
                        "vol_p90": round(float(np.quantile(vals, 0.90)), 3),
                        "boot_med_lo": round(ci_lo, 3),
                        "boot_med_hi": round(ci_hi, 3),
                    }
                )
    return pl.DataFrame(rows).sort(["group_name", "action", "t"])


def _compute_window_summary(panel: pl.DataFrame) -> pl.DataFrame:
    """Compute window summary stats + 5000-rep bootstrap CIs + t-tests for H1–H4."""
    dedup_filter = ~((pl.col("index_name") == "IDX30") & (pl.col("is_dual_domestic")))
    groups_spec = [
        ("All", None),
        ("Domestic", pl.col("index_type") == "Domestic"),
        ("Domestic_Dedup", (pl.col("index_type") == "Domestic") & dedup_filter),
        ("LQ45", pl.col("index_name") == "LQ45"),
        ("IDX30", pl.col("index_name") == "IDX30"),
        ("MSCI", pl.col("index_name") == "MSCI"),
    ]
    metrics = [
        ("car_pre_pct", "CAR [A-5, A+0] (%)"),
        ("car_impl_pct", "CAR [A+1, E_close] (%)"),
        ("car_post_pct", "CAR [E_close+1, E_close+20] (%)"),
        ("vol_ratio_e", "Abnormal Volume at E_close (x)"),
    ]
    rows: list[dict] = []
    for gname, gfilter in groups_spec:
        sub_g = panel if gfilter is None else panel.filter(gfilter)
        for act in ["ADD", "DEL"]:
            sub_a = sub_g.filter(pl.col("action") == act)
            for col, label in metrics:
                vals = sub_a[col].drop_nulls().to_numpy()
                if len(vals) < 2:
                    continue
                stat_fn = np.median if col == "vol_ratio_e" else np.mean
                pt, lo, hi = bootstrap_ci(vals, stat=stat_fn, n=5000, seed=7)
                mean_v = float(np.mean(vals))
                med_v = float(np.median(vals))
                sd_v = float(np.std(vals, ddof=1))
                null_mu = 1.0 if col == "vol_ratio_e" else 0.0
                t_res = scipy_stats.ttest_1samp(vals, popmean=null_mu)
                win_rate = float(np.mean(vals > 0.0) * 100.0) if col != "vol_ratio_e" else float(np.mean(vals > 2.0) * 100.0)
                rows.append(
                    {
                        "group_name": gname,
                        "action": act,
                        "metric": col,
                        "metric_label": label,
                        "n": int(len(vals)),
                        "mean": round(mean_v, 3),
                        "median": round(med_v, 3),
                        "sd": round(sd_v, 3),
                        "win_rate_pct": round(win_rate, 1),
                        "boot_point": round(pt, 3),
                        "boot_ci_lo": round(lo, 3),
                        "boot_ci_hi": round(hi, 3),
                        "t_stat": round(float(t_res.statistic), 3),
                        "p_val": round(float(t_res.pvalue), 6),
                    }
                )
    return pl.DataFrame(rows)


def _fit_ols_hc3(df_pd, dep_var: str, terms: list[str], model_name: str) -> list[dict]:
    X = sm.add_constant(df_pd[terms].astype(float), has_constant="add")
    y = df_pd[dep_var].astype(float)
    fit = sm.OLS(y, X).fit(cov_type="HC3")
    ci = fit.conf_int()
    rows: list[dict] = []
    for name in fit.params.index:
        rows.append(
            {
                "model_name": model_name,
                "dep_var": dep_var,
                "term": str(name),
                "coef": round(float(fit.params[name]), 4),
                "se_hc3": round(float(fit.bse[name]), 4),
                "t_stat": round(float(fit.tvalues[name]), 3),
                "p_val": round(float(fit.pvalues[name]), 6),
                "ci_lo": round(float(ci.loc[name, 0]), 4),
                "ci_hi": round(float(ci.loc[name, 1]), 4),
                "n_obs": int(fit.nobs),
                "r2": round(float(fit.rsquared), 4),
                "adj_r2": round(float(fit.rsquared_adj), 4),
            }
        )
    return rows


def _compute_regressions(panel: pl.DataFrame) -> pl.DataFrame:
    """Cross-sectional HC3 OLS regressions on CAR[A+1, E_close] and CAR[E+1, E+20]."""
    base = (
        panel.filter(
            pl.col("car_impl_pct").is_not_null() & pl.col("log_pre_adv").is_not_null()
        )
        .with_columns(
            (pl.col("index_type") == "MSCI").cast(pl.Int8).alias("is_msci"),
            (pl.col("action") == "DEL").cast(pl.Int8).alias("is_del"),
            pl.when(pl.col("action") == "ADD")
            .then(pl.col("car_impl_pct"))
            .otherwise(-pl.col("car_impl_pct"))
            .alias("signed_car_impl_pct"),
            (
                (pl.col("index_type") == "MSCI").cast(pl.Int8)
                * (pl.col("action") == "DEL").cast(pl.Int8)
            ).alias("msci_x_del"),
        )
    )
    years = sorted(base["event_year"].unique().to_list())
    year_cols: list[str] = []
    for yr in years[1:]:
        yc = f"yr_{yr}"
        base = base.with_columns((pl.col("event_year") == yr).cast(pl.Int8).alias(yc))
        year_cols.append(yc)

    pd_all = base.to_pandas()
    pd_dedup = base.filter(~((pl.col("index_name") == "IDX30") & (pl.col("is_dual_domestic")))).to_pandas()
    pd_post = base.filter(pl.col("car_post_pct").is_not_null()).to_pandas()

    rows: list[dict] = []
    rows.extend(_fit_ols_hc3(pd_all, "car_impl_pct", ["is_msci", "is_del", "log_pre_adv"] + year_cols, "M1_Impl_Base"))
    rows.extend(
        _fit_ols_hc3(
            pd_all,
            "car_impl_pct",
            ["is_msci", "is_del", "msci_x_del", "log_pre_adv"] + year_cols,
            "M2_Impl_Interaction",
        )
    )
    rows.extend(
        _fit_ols_hc3(
            pd_dedup,
            "car_impl_pct",
            ["is_msci", "is_del", "msci_x_del", "log_pre_adv"] + year_cols,
            "M3_Impl_Dedup_Robust",
        )
    )
    rows.extend(
        _fit_ols_hc3(
            pd_post,
            "car_post_pct",
            ["is_msci", "is_del", "msci_x_del", "log_pre_adv"] + year_cols,
            "M4_Post_Reversal",
        )
    )
    rows.extend(
        _fit_ols_hc3(
            pd_all,
            "signed_car_impl_pct",
            ["is_msci", "is_del", "log_pre_adv"] + year_cols,
            "M5_Signed_Impact_Mag",
        )
    )
    return pl.DataFrame(rows)


def _load_sans_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _load_mono_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"]
        if bold
        else ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _render_hero_png(panel: pl.DataFrame, car_paths: pl.DataFrame, win_sum: pl.DataFrame) -> None:
    """Render 1200x630 social/OG hero PNG in the delomite.com palette."""
    HERO_PATH.parent.mkdir(parents=True, exist_ok=True)
    scale = 2
    w, h = 1200 * scale, 630 * scale

    bg = _hex_to_rgb(BG)
    panel_c = _hex_to_rgb(PANEL)
    grid_c = _hex_to_rgb(GRID)
    gold = _hex_to_rgb(GOLD)
    teal = _hex_to_rgb(TEAL)
    green = _hex_to_rgb(GREEN)
    red = _hex_to_rgb(RED)
    text_c = _hex_to_rgb(TEXT)
    muted_c = _hex_to_rgb(GREY)

    img = Image.new("RGBA", (w, h), bg + (255,))
    draw = ImageDraw.Draw(img, "RGBA")

    f_tag = _load_mono_font(12 * scale, bold=True)
    f_title = _load_sans_font(31 * scale, bold=True)
    f_sub = _load_sans_font(15 * scale, bold=False)
    f_axis = _load_mono_font(11 * scale, bold=False)
    f_label = _load_mono_font(12 * scale, bold=True)
    f_kpi_v = _load_mono_font(21 * scale, bold=True)
    f_kpi_l = _load_sans_font(12 * scale, bold=False)
    f_foot = _load_mono_font(10 * scale, bold=False)

    draw.rectangle([0, 0, w, 5 * scale], fill=gold + (255,))
    draw.text((52 * scale, 24 * scale), "DELOMITE RESEARCH · STUDY 12 · IDX EQUITIES", fill=gold + (255,), font=f_tag)
    draw.text((52 * scale, 48 * scale), "Index Rebalancing on the IDX: Is There a Free Lunch?", fill=text_c + (255,), font=f_title)
    draw.text(
        (52 * scale, 90 * scale),
        f"CAR relative to close-auction implementation E_close (n={panel.height} verified LQ45, IDX30 & MSCI events, 2021–2026)",
        fill=muted_c + (255,),
        font=f_sub,
    )

    px0, py0 = 86 * scale, 138 * scale
    px1, py1 = 1138 * scale, 468 * scale
    draw.rounded_rectangle(
        [px0 - 24 * scale, py0 - 12 * scale, px1 + 14 * scale, py1 + 36 * scale],
        radius=8 * scale,
        fill=panel_c + (255,),
        outline=grid_c + (255,),
        width=scale,
    )

    # Plot CAR paths anchored at E_close (t = -15..+20, cumulative from t=-15)
    e_paths = car_paths.filter(pl.col("anchor_type") == "E_close")
    y_min, y_max = -22.0, 14.0

    def _x(t_val: int) -> float:
        return px0 + ((t_val - (-15)) / 35.0) * (px1 - px0)

    def _y(v: float) -> float:
        return py1 - ((v - y_min) / (y_max - y_min)) * (py1 - py0)

    # Shade pre-implementation drift [-15, 0]
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rectangle([_x(-15), py0, _x(0), py1], fill=gold + (18,))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    for yv in [-20, -15, -10, -5, 0, 5, 10]:
        yy = _y(yv)
        w_line = 2 * scale if yv == 0 else scale
        col_line = muted_c + (160,) if yv == 0 else grid_c + (255,)
        draw.line([(px0, yy), (px1, yy)], fill=col_line, width=w_line)
        draw.text((px0 - 44 * scale, yy - 7 * scale), f"{yv:+d}%", fill=muted_c + (255,), font=f_axis)

    for tv in [-15, -10, -5, 0, 5, 10, 15, 20]:
        xx = _x(tv)
        draw.line([(xx, py0), (xx, py1)], fill=grid_c + (150,), width=scale)
        lbl = "E" if tv == 0 else f"{tv:+d}"
        draw.text((xx - 10 * scale, py1 + 10 * scale), lbl, fill=(gold if tv == 0 else muted_c) + (255,), font=f_axis)

    # Vertical E_close marker
    xe0 = _x(0)
    draw.line([(xe0, py0), (xe0, py1)], fill=gold + (220,), width=2 * scale)
    draw.text((xe0 + 6 * scale, py0 + 6 * scale), "E_close (close auction)", fill=gold + (255,), font=f_label)

    # Top-right clean legend inside open plot quadrant (t > +1)
    leg_items = [
        (gold, "Domestic ADD"),
        (teal, "Domestic DEL"),
        (green, "MSCI ADD"),
        (red, "MSCI DEL"),
    ]
    lx = xe0 + 185 * scale
    ly = py0 + 8 * scale
    for col, lbl in leg_items:
        draw.line([(lx, ly + 7 * scale), (lx + 16 * scale, ly + 7 * scale)], fill=col + (255,), width=3 * scale)
        draw.text((lx + 22 * scale, ly), lbl, fill=col + (255,), font=f_label)
        lx += 118 * scale

    series_cfg = [
        ("Domestic", "ADD", gold, 3.0, "Dom ADD", 14 * scale),
        ("Domestic", "DEL", teal, 3.0, "Dom DEL", 8 * scale),
        ("MSCI", "ADD", green, 3.2, "MSCI ADD", -24 * scale),
        ("MSCI", "DEL", red, 3.2, "MSCI DEL", 10 * scale),
    ]
    for gname, act, col, lw, lbl, dy in series_cfg:
        sub = e_paths.filter((pl.col("group_name") == gname) & (pl.col("action") == act)).sort("t")
        pts = [(_x(int(r["t"])), _y(float(r["car_from_lo_mean_pct"]))) for r in sub.iter_rows(named=True)]
        if len(pts) >= 2:
            draw.line(pts, fill=col + (255,), width=int(lw * scale), joint="curve")
            last_x, last_y = pts[-1]
            draw.ellipse([last_x - 4 * scale, last_y - 4 * scale, last_x + 4 * scale, last_y + 4 * scale], fill=col + (255,))
            val_end = float(sub["car_from_lo_mean_pct"][-1])
            draw.text((last_x - 115 * scale, last_y + dy), f"{lbl} ({val_end:+.1f}%)", fill=col + (255,), font=f_label)

    # Bottom KPI cards
    def _get_val(g: str, a: str, m: str, field: str = "mean") -> float:
        sub = win_sum.filter((pl.col("group_name") == g) & (pl.col("action") == a) & (pl.col("metric") == m))
        return float(sub[field][0])

    dom_add_impl = _get_val("Domestic", "ADD", "car_impl_pct")
    msci_del_impl = _get_val("MSCI", "DEL", "car_impl_pct")
    msci_vol_med = _get_val("MSCI", "DEL", "vol_ratio_e", "median")
    msci_del_post = _get_val("MSCI", "DEL", "car_post_pct")

    kpis = [
        (f"{dom_add_impl:+.1f}%", "Domestic ADD [A+1, E_close]", gold),
        (f"{msci_del_impl:+.1f}%", "MSCI DEL [A+1, E_close]", red),
        (f"{msci_vol_med:.1f}x", "MSCI DEL median vol at E_close", red),
        (f"{msci_del_post:+.1f}%", "MSCI DEL rebound [E+1, E+20]", green),
    ]
    card_y0, card_y1 = 522 * scale, 592 * scale
    card_w = 264 * scale
    gap = 14 * scale
    for i, (val_s, desc_s, col) in enumerate(kpis):
        cx0 = 52 * scale + i * (card_w + gap)
        cx1 = cx0 + card_w
        draw.rounded_rectangle([cx0, card_y0, cx1, card_y1], radius=6 * scale, fill=panel_c + (255,), outline=grid_c + (255,), width=scale)
        draw.text((cx0 + 16 * scale, card_y0 + 10 * scale), val_s, fill=col + (255,), font=f_kpi_v)
        draw.text((cx0 + 16 * scale, card_y0 + 44 * scale), desc_s, fill=muted_c + (255,), font=f_kpi_l)

    draw.text(
        (52 * scale, 605 * scale),
        f"Source: Yahoo Finance (^JKSE & 74/76 .JK equities), public IDX/MSCI rebalance announcements · Data as of {CUTOFF.isoformat()}",
        fill=muted_c + (255,),
        font=f_foot,
    )

    out = img.convert("RGB").resize((1200, 630), Image.Resampling.LANCZOS)
    out.save(HERO_PATH, format="PNG", optimize=True)


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull 2027-01-28-idx-index-rebalancing` first.")

    raw_events = list(csv.DictReader(open(EVENTS_CSV, encoding="utf-8")))
    jkse, ticker_cache = _load_market_data()
    panel, grid, es_returns = _build_panel_and_grid(raw_events, jkse, ticker_cache)
    car_paths = _compute_car_paths(panel, es_returns)
    abn_vol_paths = _compute_abnormal_volume_paths(panel, grid)
    win_summary = _compute_window_summary(panel)
    reg_table = _compute_regressions(panel)

    missing_tickers = sorted({e["ticker"] for e in raw_events} - set(ticker_cache.keys()))
    notes = (
        f"Verified {len(raw_events)} LQ45, IDX30, and MSCI Indonesia Global Standard rebalancing events "
        f"(2021-01-01 to 2026-11-30 WIB); matched {panel.height}/{len(raw_events)} events across "
        f"{len(ticker_cache)}/{len(ticker_cache) + len(missing_tickers)} Yahoo Finance .JK tickers "
        f"(unmatched delisted/suspended: {', '.join(missing_tickers)}). "
        "Implementation day E_close is the close-auction execution trading day before the official effective date "
        "(empirical close-auction volume spikes at E_close across all three indices)."
    )

    fz = Freezer(
        HERE,
        slug="2027-01-28-idx-index-rebalancing",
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

    fz.write(panel, "events_panel", csv=True)
    fz.write(car_paths, "car_paths", csv=True)
    fz.write(abn_vol_paths, "abnormal_volume_paths", csv=True)
    fz.write(win_summary, "window_summary", csv=True)
    fz.write(reg_table, "regression_table", csv=True)
    fz.write(grid, "event_daily_grid", csv=True)

    manifest_path = fz.finalize()
    _render_hero_png(panel, car_paths, win_summary)

    print(f"Built {manifest_path}")
    print(f"Matched events: {panel.height}/{len(raw_events)} | Grid rows: {grid.height}")
    print("\n--- Window Summary ---")
    print(win_summary.filter(pl.col("group_name").is_in(["Domestic", "LQ45", "IDX30", "MSCI"])))
    print("\n--- Regression M1 & M2 & M4 ---")
    print(reg_table.filter(pl.col("model_name").is_in(["M1_Impl_Base", "M2_Impl_Interaction", "M4_Post_Reversal"]) & (~pl.col("term").str.starts_with("yr_"))))
    print(f"Generated hero -> {HERO_PATH}")


if __name__ == "__main__":
    main()
