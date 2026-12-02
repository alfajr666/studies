"""Offline build step for 2027-01-24-indogb-curve-lab.

Reads raw files from data/raw/ ONLY (zero network calls) and writes:
- data/frozen/curve_daily.{parquet,csv}
- data/frozen/ns_factors_daily.{parquet,csv}
- data/frozen/pca_summary.{parquet,csv}
- data/frozen/curve_snapshots.{parquet,csv}
- data/frozen/real_yield_monthly.{parquet,csv}
- data/frozen/bi_rate.{parquet,csv}
- data/frozen/manifest.json
- figures/hero.png (1200x630)
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import openpyxl
import pdfplumber
import polars as pl
from PIL import Image, ImageDraw, ImageFont
from selectolax.lexbor import LexborHTMLParser

from qlib.freeze import Freezer
from qlib.stats import nelson_siegel, nelson_siegel_fit

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-01-24-indogb-curve-lab"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2019, 1, 2)
WINDOW_END = date(2026, 11, 27)  # Last DJPPR benchmark quote day prior to 2026-11-30

DL_LAMBDA = 2.0  # Textbook Diebold-Li fixed decay parameter (max curvature loading at ~3.59Y)
TENORS_7 = np.array([2.0, 4.0, 5.0, 10.0, 15.0, 20.0, 25.0])
COLS_7 = ["y_2y", "y_4y", "y_5y", "y_10y", "y_15y", "y_20y", "y_25y"]

MONTH_MAP = {
    "januari": 1, "january": 1, "jan": 1,
    "februari": 2, "february": 2, "feb": 2,
    "maret": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "agustus": 8, "august": 8, "aug": 8, "agu": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "october": 10, "oct": 10, "okt": 10,
    "november": 11, "nov": 11, "nopember": 11,
    "desember": 12, "december": 12, "dec": 12, "des": 12,
}


def _parse_id_date(text: str) -> date | None:
    if not text:
        return None
    part = text.split("/")[0].strip()
    part = re.sub(r"\([^)]*\)", "", part).strip()
    m1 = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", part)
    if m1:
        mon = MONTH_MAP.get(m1.group(2).lower())
        if mon:
            return date(int(m1.group(3)), mon, int(m1.group(1)))
    m2 = re.search(r"(\d{1,2})[-/]([A-Za-z]+)[-/](\d{2,4})", part)
    if m2:
        y = int(m2.group(3)) + (2000 if len(m2.group(3)) == 2 else 0)
        mon = MONTH_MAP.get(m2.group(2).lower())
        if mon:
            return date(y, mon, int(m2.group(1)))
    return None


def _parse_num(text: str | None) -> float | None:
    if text is None:
        return None
    s = re.sub(r"\s+", "", str(text)).replace("%", "").strip()
    if not s or s in {"-", "—", "N/A", "#N/A", "NA", "na"}:
        return None
    if "." in s and "," in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.match(r"^-?\d{1,3}(,\d{3})+$", s) else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _sane_yield(val: float | None) -> float | None:
    """Reject out-of-range yield entries (e.g. DJPPR 2023-09-25..29 20Y price-in-yield typo ~100%)."""
    if val is None or not (2.0 <= val <= 15.0):
        return None
    return round(val, 4)


def _parse_sun_xlsx(yr: int) -> pl.DataFrame:
    wb = openpyxl.load_workbook(RAW / "benchmarks" / f"djppr_sun_{yr}.xlsx", read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = []
    for r in ws.iter_rows(values_only=True):
        if r and isinstance(r[0], datetime):
            d = r[0].date()
            if d < WINDOW_START or d > CUTOFF:
                continue

            def _y(v: object) -> float | None:
                if v is None or isinstance(v, str):
                    return None
                fv = float(v)
                return _sane_yield(fv * 100.0 if fv < 1.0 else fv)

            rows.append(
                {
                    "date": d,
                    "y_5y": _y(r[2]),
                    "y_10y": _y(r[4]),
                    "y_15y": _y(r[6]),
                    "y_20y": _y(r[8]),
                }
            )
    return pl.DataFrame(rows)


def _parse_djppr_pdf(yr: int, kind: str) -> pl.DataFrame:
    rows = []
    with pdfplumber.open(RAW / "benchmarks" / f"djppr_{kind}_{yr}.pdf") as pdf:
        for pg in pdf.pages:
            for tbl in pg.extract_tables():
                for r in tbl:
                    if not r or not r[0]:
                        continue
                    d = _parse_id_date(str(r[0]))
                    if d is None or d < WINDOW_START or d > CUTOFF:
                        continue
                    y1 = _sane_yield(_parse_num(r[2])) if len(r) > 2 else None
                    y2 = _sane_yield(_parse_num(r[4])) if len(r) > 4 else None
                    y3 = _sane_yield(_parse_num(r[6])) if len(r) > 6 else None
                    y4 = _sane_yield(_parse_num(r[8])) if len(r) > 8 else None
                    if kind == "sun":
                        rows.append({"date": d, "y_5y": y1, "y_10y": y2, "y_15y": y3, "y_20y": y4})
                    else:
                        rows.append({"date": d, "y_2y": y1, "y_4y": y2, "y_12_13y": y3, "y_25y": y4})
    return pl.DataFrame(rows).unique(subset=["date"]).sort("date")


def _parse_indogb_curves() -> pl.DataFrame:
    sun = (
        pl.concat([_parse_sun_xlsx(y) for y in range(2019, 2025)] + [_parse_djppr_pdf(y, "sun") for y in (2025, 2026)])
        .unique(subset=["date"])
        .sort("date")
    )
    sbsn = (
        pl.concat([_parse_djppr_pdf(y, "sbsn") for y in range(2022, 2027)])
        .unique(subset=["date"])
        .sort("date")
    )
    return sun.join(sbsn, on="date", how="full", coalesce=True).sort("date")


def _parse_bi_rate() -> pl.DataFrame:
    html = (RAW / "bi" / "bi_rate.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    raw_json = None
    for inp in doc.css("input"):
        if "HiddenFieldChartData" in (inp.attributes.get("name") or ""):
            raw_json = inp.attributes.get("value")
            break
    if not raw_json:
        raise ValueError("HiddenFieldChartData not found in bi_rate.html")

    arr = json.loads(raw_json)
    recs = []
    for ts_ms, rate_val, _label in arr:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if date(2018, 1, 1) <= dt <= CUTOFF:
            recs.append({"date": dt, "bi_rate_pct": round(float(rate_val), 2)})

    df = pl.DataFrame(recs).unique(subset=["date"]).sort("date")
    df = (
        df.with_columns(pl.col("bi_rate_pct").shift(1).alias("prev_rate_pct"))
        .with_columns(((pl.col("bi_rate_pct") - pl.col("prev_rate_pct")) * 100.0).round(0).alias("change_bps"))
        .with_columns((pl.col("change_bps").fill_null(0) != 0).alias("is_decision_change"))
        .filter(pl.col("date") >= date(2019, 1, 1))
    )
    return df


def _parse_bi_cpi() -> pl.DataFrame:
    recs: list[dict] = []
    for p in sorted((RAW / "bi" / "cpi_pages").glob("cpi_page_*.html")):
        doc = LexborHTMLParser(p.read_text(errors="replace"))
        for tbl in doc.css("table"):
            if "Inflation" not in tbl.text():
                continue
            for tr in tbl.css("tr")[1:]:
                cells = [td.text(strip=True) for td in tr.css("td")]
                if len(cells) < 2:
                    continue
                m = re.match(r"([A-Za-z]+)\s+(\d{4})", cells[0])
                if not m:
                    continue
                mon = MONTH_MAP.get(m.group(1).lower())
                if not mon:
                    continue
                yr = int(m.group(2))
                val = _parse_num(cells[1])
                if val is not None:
                    recs.append({"year_month": f"{yr:04d}-{mon:02d}", "cpi_yoy_pct": round(val, 2)})
    return (
        pl.DataFrame(recs)
        .unique(subset=["year_month"])
        .filter((pl.col("year_month") >= "2019-01") & (pl.col("year_month") <= "2026-11"))
        .sort("year_month")
    )


def _parse_yahoo_series(filename: str, col_name: str) -> pl.DataFrame:
    payload = json.loads((RAW / "ust" / filename).read_text())["chart"]["result"][0]
    ts = payload["timestamp"]
    closes = payload["indicators"]["quote"][0]["close"]
    rows = []
    for t, c in zip(ts, closes, strict=True):
        if c is None:
            continue
        d = datetime.fromtimestamp(t, UTC).date()
        if WINDOW_START <= d <= CUTOFF:
            rows.append({"date": d, col_name: round(float(c), 4)})
    return pl.DataFrame(rows).unique(subset=["date"]).sort("date")


def _parse_ust() -> pl.DataFrame:
    s10 = _parse_yahoo_series("tnx_10y.json", "ust_10y_pct")
    s5 = _parse_yahoo_series("fvx_5y.json", "ust_5y_pct")
    s30 = _parse_yahoo_series("tyx_30y.json", "ust_30y_pct")
    s3m = _parse_yahoo_series("irx_13w.json", "ust_3m_pct")
    s2 = _parse_yahoo_series("ust_2yyf.json", "ust_2y_proxy_pct")
    return (
        s10.join(s5, on="date", how="full", coalesce=True)
        .join(s30, on="date", how="full", coalesce=True)
        .join(s3m, on="date", how="full", coalesce=True)
        .join(s2, on="date", how="full", coalesce=True)
        .sort("date")
    )


def _parse_usdidr() -> pl.DataFrame:
    raw = json.loads((RAW / "fx" / "usdidr_frankfurter.json").read_text())
    rows = []
    for dt_s, obj in sorted(raw["rates"].items()):
        d = date.fromisoformat(dt_s)
        if WINDOW_START <= d <= CUTOFF:
            rows.append({"date": d, "usdidr": round(float(obj["IDR"]), 2)})
    return pl.DataFrame(rows).sort("date")


def _parse_phei_snapshot() -> dict[float, float]:
    html = (RAW / "benchmarks" / "phei_igsyc_snapshot.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    out: dict[float, float] = {}
    for tbl in doc.css("table")[:2]:
        for tr in tbl.css("tr")[1:]:
            cells = [td.text(strip=True) for td in tr.css("td")]
            if len(cells) >= 2:
                t = _parse_num(cells[0])
                y = _parse_num(cells[1])
                if t is not None and y is not None:
                    out[float(t)] = round(y, 4)
    return out


def _build_curve_daily(
    curve: pl.DataFrame,
    ust: pl.DataFrame,
    bi_rate: pl.DataFrame,
    cpi: pl.DataFrame,
    usdidr: pl.DataFrame,
) -> pl.DataFrame:
    df = (
        curve.sort("date")
        .join_asof(ust, on="date", strategy="backward", tolerance="5d")
        .join_asof(bi_rate.select(["date", "bi_rate_pct"]), on="date", strategy="backward")
        .join_asof(usdidr, on="date", strategy="backward", tolerance="5d")
        .with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .join(cpi, on="year_month", how="left")
        .with_columns(
            ((pl.col("y_10y") - pl.col("y_2y")) * 100.0).round(1).alias("slope_2s10s_bps"),
            ((pl.col("y_20y") - pl.col("y_5y")) * 100.0).round(1).alias("slope_5s20s_bps"),
            ((pl.col("y_2y") - pl.col("ust_2y_proxy_pct")) * 100.0).round(1).alias("spread_2y_bps"),
            ((pl.col("y_5y") - pl.col("ust_5y_pct")) * 100.0).round(1).alias("spread_5y_bps"),
            ((pl.col("y_10y") - pl.col("ust_10y_pct")) * 100.0).round(1).alias("spread_10y_bps"),
            (pl.col("y_10y") - pl.col("cpi_yoy_pct")).round(4).alias("real_10y_pct"),
            (pl.col("bi_rate_pct") - pl.col("cpi_yoy_pct")).round(4).alias("real_bi_rate_pct"),
        )
    )
    return df


def _fit_diebold_li(tenors: np.ndarray, yields: np.ndarray, lam: float = DL_LAMBDA) -> dict[str, float]:
    x = tenors / lam
    f1 = (1.0 - np.exp(-x)) / x
    f2 = f1 - np.exp(-x)
    X = np.column_stack([np.ones_like(tenors), f1, f2])
    beta, *_ = np.linalg.lstsq(X, yields, rcond=None)
    fitted = X @ beta
    rmse = float(np.sqrt(np.mean((fitted - yields) ** 2)))
    return {"b0": float(beta[0]), "b1": float(beta[1]), "b2": float(beta[2]), "lam": lam, "rmse": rmse}


def _build_ns_factors_daily(curve_daily: pl.DataFrame) -> pl.DataFrame:
    sub = curve_daily.filter(pl.col("date") >= date(2022, 1, 1)).sort("date")
    rows = []
    for r in sub.iter_rows(named=True):
        avail_t = []
        avail_y = []
        for t, col in zip(TENORS_7, COLS_7, strict=True):
            v = r[col]
            if v is not None:
                avail_t.append(t)
                avail_y.append(float(v))
        if len(avail_t) < 6:
            continue
        t_arr = np.array(avail_t, float)
        y_arr = np.array(avail_y, float)
        dl = _fit_diebold_li(t_arr, y_arr, lam=DL_LAMBDA)
        free = nelson_siegel_fit(t_arr, y_arr, lam0=DL_LAMBDA)
        ns_2y, ns_10y = nelson_siegel(np.array([2.0, 10.0]), dl["b0"], dl["b1"], dl["b2"], DL_LAMBDA)
        rows.append(
            {
                "date": r["date"],
                "n_tenors": len(avail_t),
                "b0": round(dl["b0"], 4),
                "b1": round(dl["b1"], 4),
                "b2": round(dl["b2"], 4),
                "lam": DL_LAMBDA,
                "rmse_bps": round(dl["rmse"] * 100.0, 2),
                "b0_free": round(free["b0"], 4),
                "b1_free": round(free["b1"], 4),
                "b2_free": round(free["b2"], 4),
                "lam_free": round(free["lam"], 4),
                "rmse_free_bps": round(free["rmse"] * 100.0, 2),
                "actual_2s10s_bps": r["slope_2s10s_bps"],
                "ns_2s10s_bps": round(float((ns_10y - ns_2y) * 100.0), 1),
                "bi_rate_pct": r["bi_rate_pct"],
                "usdidr": r["usdidr"],
                "ust_10y_pct": r["ust_10y_pct"],
                "y_10y": r["y_10y"],
            }
        )
    return pl.DataFrame(rows).sort("date")


def _build_pca_summary(curve_daily: pl.DataFrame, ns_daily: pl.DataFrame) -> pl.DataFrame:
    joined = (
        curve_daily.filter(pl.col("date") >= date(2022, 1, 1))
        .drop_nulls(subset=COLS_7)
        .join(ns_daily.select(["date", "b0", "b1", "b2"]), on="date", how="inner")
        .sort("date")
    )

    out_rows = []
    for sample_label, df_s in [
        ("2022-2026 Full", joined),
        ("2026 YTD", joined.filter(pl.col("date") >= date(2026, 1, 1))),
    ]:
        Y = df_s.select(COLS_7).to_numpy()
        dY = np.diff(Y, axis=0) * 100.0  # daily changes in bps
        B = df_s.select(["b0", "b1", "b2"]).to_numpy()
        dB = np.diff(B, axis=0) * 100.0  # factor changes in bps

        cov = np.cov(dY, rowvar=False)
        evals, evecs = np.linalg.eigh(cov)
        idx = np.argsort(evals)[::-1]
        evals = evals[idx]
        evecs = evecs[:, idx]

        # Canonical sign conventions: PC1 sum>0 (level up), PC2 10Y>2Y or long>short (steepener), PC3 belly>wings
        if evecs[:, 0].sum() < 0:
            evecs[:, 0] *= -1.0
        if evecs[3, 1] - evecs[0, 1] < 0:
            evecs[:, 1] *= -1.0
        if evecs[2, 2] - 0.5 * (evecs[0, 2] + evecs[6, 2]) < 0:
            evecs[:, 2] *= -1.0

        dY_centered = dY - dY.mean(axis=0)
        scores = dY_centered @ evecs
        tot_var = float(evals.sum())
        cum = 0.0
        for k in range(len(COLS_7)):
            vp = float(evals[k] / tot_var * 100.0)
            cum += vp
            sc_k = scores[:, k]
            c_b0 = float(np.corrcoef(sc_k, dB[:, 0])[0, 1])
            c_b1 = float(np.corrcoef(sc_k, dB[:, 1])[0, 1])
            c_b2 = float(np.corrcoef(sc_k, dB[:, 2])[0, 1])
            out_rows.append(
                {
                    "sample": sample_label,
                    "pc": f"PC{k + 1}",
                    "pc_num": k + 1,
                    "n_diffs": int(dY.shape[0]),
                    "eigenvalue": round(float(evals[k]), 4),
                    "var_explained_pct": round(vp, 2),
                    "cum_var_pct": round(cum, 2),
                    "load_2y": round(float(evecs[0, k]), 4),
                    "load_4y": round(float(evecs[1, k]), 4),
                    "load_5y": round(float(evecs[2, k]), 4),
                    "load_10y": round(float(evecs[3, k]), 4),
                    "load_15y": round(float(evecs[4, k]), 4),
                    "load_20y": round(float(evecs[5, k]), 4),
                    "load_25y": round(float(evecs[6, k]), 4),
                    "corr_d_b0": round(c_b0, 3),
                    "corr_d_b1": round(c_b1, 3),
                    "corr_d_b2": round(c_b2, 3),
                }
            )
    return pl.DataFrame(out_rows)


def _build_curve_snapshots(
    curve_daily: pl.DataFrame,
    ns_daily: pl.DataFrame,
    phei_snap: dict[float, float],
) -> pl.DataFrame:
    # Identify milestone dates dynamically from frozen data
    c26 = curve_daily.filter(pl.col("date") >= date(2026, 1, 1)).drop_nulls(subset=COLS_7)
    end25_dt = curve_daily.filter(pl.col("date") <= date(2025, 12, 31)).drop_nulls(subset=COLS_7).tail(1)["date"][0]
    inv26_dt = c26.sort("slope_2s10s_bps").head(1)["date"][0]
    jun_sp_dt = c26.filter(pl.col("date") <= date(2026, 7, 31)).sort("spread_10y_bps", descending=True).head(1)["date"][0]
    oct_sell_dt = c26.filter((pl.col("date") >= date(2026, 10, 1)) & (pl.col("date") <= date(2026, 11, 5))).sort("y_10y", descending=True).head(1)["date"][0]
    peak26_dt = c26.sort("y_10y", descending=True).head(1)["date"][0]
    cutoff_dt = c26.tail(1)["date"][0]
    start22_dt = curve_daily.filter(pl.col("date") >= date(2022, 1, 1)).drop_nulls(subset=COLS_7).head(1)["date"][0]

    milestones = [
        ("2022 Start", start22_dt),
        ("End-2025 (Pre-Shock)", end25_dt),
        ("Jun 2026 Spread Peak", jun_sp_dt),
        ("Jun 2026 Inversion", inv26_dt),
        ("Oct-Nov Sell-off", oct_sell_dt),
        ("2026 Peak 10Y", peak26_dt),
        ("Nov 2026 Cutoff", cutoff_dt),
    ]

    rows = []
    for label, dt in milestones:
        cr = curve_daily.filter(pl.col("date") == dt).row(0, named=True)
        nr = ns_daily.filter(pl.col("date") == dt).row(0, named=True)
        for t, col in zip(TENORS_7, COLS_7, strict=True):
            act = float(cr[col])
            ns_y = float(nelson_siegel(np.array([t]), nr["b0"], nr["b1"], nr["b2"], DL_LAMBDA)[0])
            rows.append(
                {
                    "snapshot_label": label,
                    "snapshot_date": dt,
                    "source": "DJPPR Benchmark",
                    "tenor_y": t,
                    "actual_yield_pct": round(act, 4),
                    "ns_yield_pct": round(ns_y, 4),
                    "ns_residual_bps": round((act - ns_y) * 100.0, 1),
                    "b0": nr["b0"],
                    "b1": nr["b1"],
                    "b2": nr["b2"],
                    "lam": nr["lam"],
                    "rmse_bps": nr["rmse_bps"],
                }
            )

    # Add PHEI IGSYC snapshot cross-check at standard tenors
    for t in [1.0, 2.0, 4.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0]:
        if t in phei_snap:
            rows.append(
                {
                    "snapshot_label": "PHEI IGSYC Snapshot (Dec 2026)",
                    "snapshot_date": CUTOFF,
                    "source": "PHEI IGSYC",
                    "tenor_y": t,
                    "actual_yield_pct": phei_snap[t],
                    "ns_yield_pct": None,
                    "ns_residual_bps": None,
                    "b0": None,
                    "b1": None,
                    "b2": None,
                    "lam": None,
                    "rmse_bps": None,
                }
            )
    return pl.DataFrame(rows)


def _build_real_yield_monthly(curve_daily: pl.DataFrame, cpi: pl.DataFrame) -> pl.DataFrame:
    m = (
        curve_daily.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(
            pl.col("date").max().alias("month_end_date"),
            pl.col("y_2y").mean().round(4).alias("indogb_2y_pct"),
            pl.col("y_5y").mean().round(4).alias("indogb_5y_pct"),
            pl.col("y_10y").mean().round(4).alias("indogb_10y_pct"),
            pl.col("y_20y").mean().round(4).alias("indogb_20y_pct"),
            pl.col("ust_5y_pct").mean().round(4).alias("ust_5y_pct"),
            pl.col("ust_10y_pct").mean().round(4).alias("ust_10y_pct"),
            pl.col("spread_5y_bps").mean().round(1).alias("spread_5y_bps"),
            pl.col("spread_10y_bps").mean().round(1).alias("spread_10y_bps"),
            pl.col("slope_2s10s_bps").mean().round(1).alias("slope_2s10s_bps"),
            pl.col("bi_rate_pct").last().round(2).alias("bi_rate_pct"),
            pl.col("usdidr").last().round(2).alias("usdidr_end"),
        )
        .sort("year_month")
        .join(cpi, on="year_month", how="left")
        .with_columns(
            (pl.col("indogb_10y_pct") - pl.col("cpi_yoy_pct")).round(4).alias("real_10y_pct"),
            (pl.col("bi_rate_pct") - pl.col("cpi_yoy_pct")).round(4).alias("real_bi_rate_pct"),
        )
    )
    return m


def _generate_hero_png(snapshots: pl.DataFrame, ns_daily: pl.DataFrame) -> Path:
    """Render 1200x630 Delomite dark-themed hero chart: 2026 INDOGB Yield Curve Regimes."""
    W, H = 1200, 630
    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid = (36, 36, 42)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    red = (217, 83, 79)
    grey = (138, 138, 147)
    white = (230, 230, 230)

    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ]
    font_path = next((fp for fp in font_candidates if Path(fp).exists()), None)
    if font_path:
        f_title = ImageFont.truetype(font_path, 26)
        f_sub = ImageFont.truetype(font_path, 16)
        f_axis = ImageFont.truetype(font_path, 13)
        f_lbl = ImageFont.truetype(font_path, 15)
    else:
        f_title = f_sub = f_axis = f_lbl = ImageFont.load_default()

    draw.text((56, 32), "INDOGB Curve Lab: Level, Slope, Curvature & Real Yields", fill=white, font=f_title)
    draw.text(
        (56, 68),
        "DJPPR sovereign benchmark yields & Nelson-Siegel curve across 2026 regimes (2Y–25Y)",
        fill=grey,
        font=f_sub,
    )

    cx0, cy0, cx1, cy1 = 80, 118, 1140, 505
    draw.rectangle([cx0, cy0, cx1, cy1], fill=panel, outline=grid)

    y_min, y_max = 4.5, 8.5
    for tick in [5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0]:
        yy = cy1 - (tick - y_min) / (y_max - y_min) * (cy1 - cy0)
        draw.line([(cx0, yy), (cx1, yy)], fill=grid, width=1)
        draw.text((34, yy - 8), f"{tick:.1f}%", fill=grey, font=f_axis)

    t_min, t_max = 1.5, 25.5

    def _xy(t: float, y: float) -> tuple[float, float]:
        xx = cx0 + (t - t_min) / (t_max - t_min) * (cx1 - cx0)
        yy = cy1 - (y - y_min) / (y_max - y_min) * (cy1 - cy0)
        return xx, yy

    for tt in [2, 5, 10, 15, 20, 25]:
        xd, _ = _xy(float(tt), y_min)
        draw.line([(xd, cy0), (xd, cy1)], fill=grid, width=1)
        draw.text((xd - 10, cy1 + 10), f"{tt}Y", fill=grey, font=f_axis)

    t_grid = np.linspace(2.0, 25.0, 100)
    styles = [
        ("End-2025 (Pre-Shock)", teal),
        ("Jun 2026 Inversion", red),
        ("Nov 2026 Cutoff", gold),
    ]
    snap_info: dict[str, tuple[date, float, float]] = {}
    for idx_s, (lbl, col) in enumerate(styles):
        sub = snapshots.filter(pl.col("snapshot_label") == lbl).sort("tenor_y")
        row0 = sub.row(0, named=True)
        dt = row0["snapshot_date"]
        y_ns = nelson_siegel(t_grid, row0["b0"], row0["b1"], row0["b2"], row0["lam"])
        pts = [_xy(float(t), float(y)) for t, y in zip(t_grid, y_ns, strict=True)]
        draw.line(pts, fill=col, width=3)
        for r in sub.iter_rows(named=True):
            px, py = _xy(r["tenor_y"], r["actual_yield_pct"])
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=col)
        y2 = float(sub.filter(pl.col("tenor_y") == 2.0)["actual_yield_pct"][0])
        y10 = float(sub.filter(pl.col("tenor_y") == 10.0)["actual_yield_pct"][0])
        snap_info[lbl] = (dt, y2, y10)

        lx = cx0 + 20 + idx_s * 345
        draw.line([(lx, cy0 + 20), (lx + 28, cy0 + 20)], fill=col, width=4)
        draw.text((lx + 36, cy0 + 11), f"{lbl} ({dt.strftime('%d %b %y')})", fill=white, font=f_lbl)

    end_info = snap_info["End-2025 (Pre-Shock)"]
    inv_info = snap_info["Jun 2026 Inversion"]
    cut_info = snap_info["Nov 2026 Cutoff"]
    med_rmse = float(ns_daily["rmse_bps"].median())
    kpi = (
        f"10Y: {end_info[2]:.2f}% -> {inv_info[2]:.2f}% (Jun) -> {cut_info[2]:.2f}% (Nov)   ·   "
        f"2s10s: +{(end_info[2]-end_info[1])*100:.0f} -> {(inv_info[2]-inv_info[1])*100:+.0f} -> +{(cut_info[2]-cut_info[1])*100:.0f} bps   ·   "
        f"NS med RMSE: {med_rmse:.1f} bps"
    )
    draw.text((56, 550), kpi, fill=gold, font=f_sub)
    draw.text(
        (56, 584),
        f"Source: DJPPR Ministry of Finance & Bank Indonesia · Cutoff {CUTOFF.isoformat()} · research.delomite.com",
        fill=grey,
        font=f_axis,
    )

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    curve_raw = _parse_indogb_curves()
    bi_rate = _parse_bi_rate()
    cpi = _parse_bi_cpi()
    ust = _parse_ust()
    usdidr = _parse_usdidr()
    phei_snap = _parse_phei_snapshot()

    curve_daily = _build_curve_daily(curve_raw, ust, bi_rate, cpi, usdidr)
    ns_daily = _build_ns_factors_daily(curve_daily)
    pca_summary = _build_pca_summary(curve_daily, ns_daily)
    curve_snapshots = _build_curve_snapshots(curve_daily, ns_daily, phei_snap)
    real_yield_monthly = _build_real_yield_monthly(curve_daily, cpi)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            "DJPPR daily primary-dealer sovereign benchmark quotes: SUN 5Y/10Y/15Y/20Y (2019-01-02 to 2026-11-27) "
            "and SBSN 2Y/4Y/12-13Y/25Y (2022-01-03 to 2026-11-27) as documented fallback for multi-year PHEI IGSYC "
            "history, supplemented by PHEI IGSYC cutoff snapshot, BI Rate, BI monthly CPI YoY (2019-01 to 2026-09), "
            "Yahoo Finance daily US Treasury proxies (^IRX/2YY=F/^FVX/^TNX/^TYX verified against Treasury yield.xml), "
            "and ECB/Frankfurter USD/IDR daily reference rates. Four 20Y price-in-yield cells on 2023-09-25..29 (~100%) "
            "in DJPPR's 2023 workbook are filtered out via [2%, 15%] range validation."
        ),
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(curve_daily, "curve_daily")
    fz.write(ns_daily, "ns_factors_daily")
    fz.write(pca_summary, "pca_summary")
    fz.write(curve_snapshots, "curve_snapshots")
    fz.write(real_yield_monthly, "real_yield_monthly")
    fz.write(bi_rate, "bi_rate")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(curve_snapshots, ns_daily)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"curve_daily: {curve_daily.height} rows ({curve_daily['date'].min()} -> {curve_daily['date'].max()})")
    print(
        f"ns_factors_daily: {ns_daily.height} rows ({ns_daily['date'].min()} -> {ns_daily['date'].max()}) | "
        f"DL med RMSE={ns_daily['rmse_bps'].median():.2f} bps (mean={ns_daily['rmse_bps'].mean():.2f} bps) | "
        f"Free NS med RMSE={ns_daily['rmse_free_bps'].median():.2f} bps"
    )
    print(f"pca_summary: {pca_summary.height} rows")
    print(f"curve_snapshots: {curve_snapshots.height} rows")
    print(f"real_yield_monthly: {real_yield_monthly.height} rows")
    print(f"bi_rate: {bi_rate.height} rows")


if __name__ == "__main__":
    main()
