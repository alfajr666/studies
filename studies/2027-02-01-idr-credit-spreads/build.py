"""Offline build step for 2027-02-01-idr-credit-spreads.

Reads raw files from data/raw/ ONLY (zero network calls) and writes:
- data/frozen/credit_spread_matrix.{parquet,csv}
- data/frozen/breakeven_default_table.{parquet,csv}
- data/frozen/pefindo_default_rates.{parquet,csv}
- data/frozen/pefindo_transition_2025.{parquet,csv}
- data/frozen/indobex_rating_profile.{parquet,csv}
- data/frozen/indobex_daily.{parquet,csv}
- data/frozen/stress_betas.{parquet,csv}
- data/frozen/corp_bond_universe.{parquet,csv}
- data/frozen/holder_breakdown.{parquet,csv}
- data/frozen/manifest.json
- figures/hero.png (1200x630 in delomite.com palette)
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import openpyxl
import pdfplumber
import polars as pl
import statsmodels.api as sm
from PIL import Image, ImageDraw, ImageFont
from selectolax.lexbor import LexborHTMLParser

from qlib.charts import BG, GOLD, GREEN, GREY, GREY_DARK, PANEL, RED, TEAL, TEXT
from qlib.freeze import Freezer
from qlib.stats import nelson_siegel

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-02-01-idr-credit-spreads"
CUTOFF = date(2026, 12, 1)
WINDOW_START = date(2021, 1, 4)
WINDOW_END = CUTOFF

RATINGS_IG = ["AAA", "AA", "A", "BBB"]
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


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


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


def _parse_id_date(text: str) -> date | None:
    if not text:
        return None
    part = re.sub(r"\([^)]*\)", "", text.split("/")[0]).strip()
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


def _parse_ksei_date(text: str) -> date | None:
    s = text.strip().upper()
    m = re.match(r"^(\d{2})-([A-Z]{3})-(\d{4})$", s)
    if not m:
        return None
    mon = MONTH_MAP.get(m.group(2).lower())
    return date(int(m.group(3)), mon, int(m.group(1))) if mon else None


# ---------------------------------------------------------------------------
# 1. PHEI Credit Spread Matrix, HPW Curve, and INDOBeX Fact Sheet Profile
# ---------------------------------------------------------------------------
def _parse_phei_spreads_and_yields() -> tuple[date, pl.DataFrame]:
    """Parse PHEI Credit Spread Matrix and HPW Today/Yesterday curves."""
    csm_html = (RAW / "phei" / "credit_spread_matrix.html").read_text()
    csm_doc = LexborHTMLParser(csm_html)
    dt_el = csm_doc.css_first("#dnn_idWaktu_lblDate")
    snap_date = _parse_id_date(dt_el.text(strip=True)) if dt_el else date(2026, 12, 3)

    spread_map: dict[tuple[float, str], float] = {}
    for tbl in csm_doc.css("table"):
        rows = [[td.text(strip=True) for td in tr.css("th,td")] for tr in tbl.css("tr")]
        if not rows or "Tenor(Year)" not in rows[0]:
            continue
        for r in rows[1:]:
            cells = [c for c in r if c != ""]
            if len(cells) < 5:
                continue
            tenor = _parse_num(cells[0])
            if tenor is None:
                continue
            for idx_r, rtg in enumerate(RATINGS_IG):
                val = _parse_num(cells[1 + idx_r])
                if val is not None:
                    spread_map[(round(tenor, 2), rtg)] = round(val, 2)

    hpw_html = (RAW / "phei" / "hpw_imbal_hasil.html").read_text()
    hpw_doc = LexborHTMLParser(hpw_html)
    igsyc_today: dict[float, float] = {}
    igsyc_yest: dict[float, float] = {}
    corp_yield_map: dict[tuple[float, str], float] = {}

    for tbl in hpw_doc.css("table"):
        rows = [[td.text(strip=True) for td in tr.css("th,td")] for tr in tbl.css("tr")]
        if not rows:
            continue
        hdr = rows[0]
        if hdr == ["Tenor Year", "Today", "Yesterday"]:
            for r in rows[1:]:
                if len(r) >= 3:
                    t = _parse_num(r[0])
                    if t is not None:
                        t_key = round(t, 2)
                        yt = _parse_num(r[1])
                        yy = _parse_num(r[2])
                        if yt is not None:
                            igsyc_today[t_key] = round(yt, 4)
                        if yy is not None:
                            igsyc_yest[t_key] = round(yy, 4)
        elif "IGS" in hdr and "AAA" in hdr and "BBB" in hdr:
            for r in rows[1:]:
                cells = [c for c in r if c != ""]
                if len(cells) < 6:
                    continue
                t = _parse_num(cells[0])
                if t is None:
                    continue
                t_key = round(t, 2)
                for idx_r, rtg in enumerate(RATINGS_IG):
                    val = _parse_num(cells[2 + idx_r])
                    if val is not None:
                        corp_yield_map[(t_key, rtg)] = round(val, 4)

    out_rows = []
    tenors_sorted = sorted({k[0] for k in spread_map})
    for t in tenors_sorted:
        igs_t = igsyc_today.get(t)
        igs_y = igsyc_yest.get(t)
        for rtg in RATINGS_IG:
            sp = spread_map.get((t, rtg))
            cy = corp_yield_map.get((t, rtg))
            if sp is None:
                continue
            out_rows.append(
                {
                    "snapshot_date": snap_date,
                    "tenor_y": t,
                    "rating": rtg,
                    "spread_bps": sp,
                    "igsyc_yield_pct": igs_t,
                    "igsyc_yest_pct": igs_y,
                    "corp_yield_pct": cy,
                }
            )
    return snap_date, pl.DataFrame(out_rows)


def _parse_indobex_factsheet_profile() -> pl.DataFrame:
    """Extract portfolio characteristics from PHEI October 2026 INDOBeX Fact Sheet PDF."""
    fs_path = RAW / "phei" / "indeks" / "indobex_fs_2026_10.pdf"
    with pdfplumber.open(fs_path) as pdf:
        txt = pdf.pages[1].extract_text() or ""

    rows = []
    section = "Market"
    for raw_line in txt.splitlines():
        line = raw_line.strip()
        if line.startswith(">By Rating") or line.startswith("> By Rating"):
            section = "Rating"
            continue
        if line.startswith("> By Sector") or line.startswith(">By Sector"):
            section = "Sector"
            continue
        if line.startswith("Pembagian"):
            break
        # Match: Label NoOfBonds MarketValue Weight% Coupon% YTM% TenureDays Duration Convexity
        # Note: pdfplumber occasionally inserts a single space inside right-aligned numbers (e.g. "3 12,980.00")
        m = re.match(
            r"^([A-Za-z0-9\s\-\(\)<>]+?)\s+(\d+)\s+([\d,\s]+\.\d{2})\s+([\d.]+)%\s+([\d.]+)%\s+([\d.]+)%\s+([\d,\s]+?)\s+(\d+\.\d+)\s+(\d+\.\d+)$",
            line,
        )
        if not m:
            continue
        lbl = m.group(1).lstrip("> ").strip()
        if lbl in {"Composite", "Government", "Corporate", "AAA", "AA", "A", "BBB",
                   "Financials", "Infrastructures", "Basic Materials", "Consumer Non-Cyclicals", "Others"}:
            grp = "Rating" if lbl in RATINGS_IG else ("Sector" if section == "Sector" else "Headline")
            mv_rp_b = float(re.sub(r"[\s,]", "", m.group(3)))
            tenure_days = int(re.sub(r"[\s,]", "", m.group(7)))
            rows.append(
                {
                    "group_type": grp,
                    "segment": lbl,
                    "as_of_date": date(2026, 10, 30),
                    "n_bonds": int(m.group(2)),
                    "market_value_rp_b": round(mv_rp_b, 2),
                    "market_value_rp_t": round(mv_rp_b / 1000.0, 2),
                    "icbi_weight_pct": float(m.group(4)),
                    "avg_coupon_pct": float(m.group(5)),
                    "avg_ytm_pct": float(m.group(6)),
                    "avg_tenure_days": tenure_days,
                    "avg_tenure_y": round(tenure_days / 365.25, 2),
                    "avg_duration": float(m.group(8)),
                    "avg_convexity": float(m.group(9)),
                }
            )
    df = pl.DataFrame(rows)
    corp_mv = float(df.filter(pl.col("segment") == "Corporate")["market_value_rp_b"][0])
    df = df.with_columns(
        pl.when(pl.col("group_type").is_in(["Rating", "Sector"]))
        .then((pl.col("market_value_rp_b") / corp_mv * 100.0).round(2))
        .otherwise(None)
        .alias("corp_share_pct")
    )
    return df


# ---------------------------------------------------------------------------
# 2. PEFINDO Default Study (2007-2025) Empirical PD & Transition Matrix
# ---------------------------------------------------------------------------
def _parse_pefindo_default_study() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Parse Appendix 2 Cumulative Average Default Rates and 2025 One-Year Transition Matrix."""
    pdf_path = RAW / "pefindo" / "pefindo_default_study_2025.pdf"
    with pdfplumber.open(pdf_path) as pdf:
        # A. Cumulative Default Probabilities (Pages 21..25 -> AAA, AA, A, BBB, BB)
        page_ratings = [(20, "AAA"), (21, "AA"), (22, "A"), (23, "BBB"), (24, "BB")]
        pd_rows = []
        for pno, rtg in page_ratings:
            pg = pdf.pages[pno]
            if rtg == "AA":
                words = pg.extract_words(x_tolerance=2, y_tolerance=3)
                by_y: dict[int, list[tuple[float, str]]] = defaultdict(list)
                for w in words:
                    by_y[round(w["top"] / 3) * 3].append((w["x0"], w["text"]))
                lines = ["".join(t for _, t in sorted(by_y[y])) for y in sorted(by_y)]
            else:
                lines = (pg.extract_text(x_tolerance=2, y_tolerance=3) or "").splitlines()

            marg_vals: list[float] = []
            cum_vals: list[float] = []
            for ln in lines:
                compact = ln.replace(" ", "")
                if "MarginalDefaultProbabilities" in compact:
                    marg_vals = [float(x.replace(",", ".")) for x in re.findall(r"(\d+,\d+)%", compact)]
                elif "CumulativeDefaultProbabilities" in compact:
                    cum_vals = [float(x.replace(",", ".")) for x in re.findall(r"(\d+,\d+)%", compact)]
            if len(cum_vals) < 10:
                raise RuntimeError(f"Failed to parse PEFINDO Appendix 2 cumulative PDs for {rtg}: got {len(cum_vals)}")

            for h in range(1, 11):
                cpd = cum_vals[h - 1]
                mpd = marg_vals[h - 1] if h - 1 < len(marg_vals) else 0.0
                ann_pd = (1.0 - (1.0 - cpd / 100.0) ** (1.0 / h)) * 100.0 if cpd > 0 else 0.0
                pd_rows.append(
                    {
                        "rating": rtg,
                        "horizon_y": h,
                        "marginal_pd_pct": round(mpd, 2),
                        "cum_pd_pct": round(cpd, 2),
                        "ann_pd_pct": round(ann_pd, 3),
                        "source_sample": "PEFINDO 2007-2025 Debt Instrument Pool",
                    }
                )

        # B. 2025 & 2024 One-Year Transition Matrix (Page 13: Table 0 = Issuance Value, Table 1 = Issuers)
        tbls_p13 = pdf.pages[12].extract_tables()
        trans_rows = []
        to_cols = ["AAA", "AA", "A", "BBB", "BB", "B", "CCC", "D", "NR"]
        for basis, tbl in [("Issuance Value (IDR B)", tbls_p13[0]), ("Issuing Companies (Count)", tbls_p13[1])]:
            cur_year = 2025
            for row in tbl:
                cells = [c.strip() if c else "" for c in row if c and c.strip()]
                if not cells:
                    continue
                if cells[0] in ("2025", "2024"):
                    cur_year = int(cells[0])
                    continue
                if cells[0] not in ["AAA", "AA", "A", "BBB", "BB", "B", "CCC"]:
                    continue
                from_r = cells[0]
                pool_val = _parse_num(cells[1])
                pcts = [float(x.replace("%", "")) for x in cells[2:] if "%" in x]
                if len(pcts) != 9:
                    continue
                rec = {"study_year": cur_year, "basis": basis, "from_rating": from_r, "pool_size": pool_val}
                for tc, val in zip(to_cols, pcts, strict=True):
                    rec[f"to_{tc.lower()}_pct"] = val
                trans_rows.append(rec)

    return pl.DataFrame(pd_rows), pl.DataFrame(trans_rows)


# ---------------------------------------------------------------------------
# 3. PHEI Credit Spread Matrix + Breakeven Table
# ---------------------------------------------------------------------------
def _build_spread_and_breakeven(
    csm: pl.DataFrame,
    pef_pd: pl.DataFrame,
    ind_prof: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Combine PHEI cutoff spread matrix with PEFINDO empirical PD and INDOBeX profile."""
    rtg_prof = ind_prof.filter(pl.col("group_type") == "Rating").select(
        pl.col("segment").alias("rating"),
        pl.col("n_bonds").alias("indobex_n_bonds"),
        pl.col("market_value_rp_t").alias("indobex_mv_rp_t"),
        pl.col("corp_share_pct").alias("indobex_corp_share_pct"),
        pl.col("avg_duration").alias("indobex_avg_dur"),
        pl.col("avg_ytm_pct").alias("indobex_avg_ytm_pct"),
    )

    csm_enriched = (
        csm.with_columns(
            pl.when(pl.col("tenor_y") < 1.0)
            .then(1)
            .otherwise(pl.col("tenor_y").round(0).cast(pl.Int64))
            .alias("horizon_y")
        )
        .join(
            pef_pd.select(["rating", "horizon_y", "cum_pd_pct", "ann_pd_pct"]),
            on=["rating", "horizon_y"],
            how="left",
        )
        .rename({"cum_pd_pct": "pefindo_cum_pd_pct", "ann_pd_pct": "pefindo_ann_pd_pct"})
        .with_columns(
            ((pl.col("spread_bps") / 10000.0) / (1.0 - 0.40) * 100.0).round(3).alias("be_ann_pd_r40_pct")
        )
        .join(rtg_prof, on="rating", how="left")
        .sort(["rating", "tenor_y"])
    )

    # Breakeven grid across key tenors and recovery assumptions (for Simulator & Case Study)
    sim_tenors = [1.0, 2.0, 3.0, 5.0, 7.0, 10.0]
    recs = [20, 30, 40, 50, 60, 70]
    tax_rate = 0.10  # PP 91/2021 domestic corporate & sovereign bond interest final tax = 10%
    be_rows = []
    sub_csm = csm_enriched.filter(pl.col("tenor_y").is_in(sim_tenors))
    for row in sub_csm.iter_rows(named=True):
        t_int = int(row["tenor_y"])
        sp_bps = row["spread_bps"]
        igs = row["igsyc_yield_pct"]
        cy = row["corp_yield_pct"]
        emp_cum = row["pefindo_cum_pd_pct"] or 0.0
        emp_ann = row["pefindo_ann_pd_pct"] or 0.0
        for rec in recs:
            lgd = 1.0 - rec / 100.0
            be_ann = (sp_bps / 10000.0) / lgd * 100.0
            be_cum = (1.0 - (1.0 - be_ann / 100.0) ** t_int) * 100.0
            emp_el_bps = (emp_ann / 100.0) * lgd * 10000.0
            after_tax_pickup_bps = sp_bps * (1.0 - tax_rate)
            net_excess_over_el_bps = after_tax_pickup_bps - emp_el_bps
            be_rows.append(
                {
                    "rating": row["rating"],
                    "tenor_y": t_int,
                    "recovery_pct": rec,
                    "spread_bps": sp_bps,
                    "igsyc_yield_pct": igs,
                    "corp_yield_pct": cy,
                    "breakeven_ann_pd_pct": round(be_ann, 3),
                    "breakeven_cum_pd_pct": round(be_cum, 2),
                    "pefindo_ann_pd_pct": emp_ann,
                    "pefindo_cum_pd_pct": emp_cum,
                    "empirical_el_bps": round(emp_el_bps, 1),
                    "after_tax_pickup_bps": round(after_tax_pickup_bps, 1),
                    "net_spread_over_el_bps": round(net_excess_over_el_bps, 1),
                }
            )
    return csm_enriched, pl.DataFrame(be_rows)


# ---------------------------------------------------------------------------
# 4. DJPPR Daily Sovereign Curves (2021-2026) & Macro (^JKSE, USD/IDR, BI Rate)
# ---------------------------------------------------------------------------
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
                val = fv * 100.0 if fv < 1.0 else fv
                return round(val, 4) if 2.0 <= val <= 15.0 else None

            rows.append({"date": d, "y_5y": _y(r[2]), "y_10y": _y(r[4]), "y_15y": _y(r[6]), "y_20y": _y(r[8])})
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

                    def _s(idx: int, row: list = r) -> float | None:
                        if len(row) <= idx:
                            return None
                        v = _parse_num(row[idx])
                        return round(v, 4) if v is not None and 2.0 <= v <= 15.0 else None

                    if kind == "sun":
                        rows.append({"date": d, "y_5y": _s(2), "y_10y": _s(4), "y_15y": _s(6), "y_20y": _s(8)})
                    else:
                        rows.append({"date": d, "y_2y": _s(2), "y_4y": _s(4), "y_12_13y": _s(6), "y_25y": _s(8)})
    return pl.DataFrame(rows).unique(subset=["date"]).sort("date")


def _parse_djppr_curves() -> pl.DataFrame:
    sun = pl.concat([_parse_sun_xlsx(y) for y in range(2021, 2025)] + [_parse_djppr_pdf(y, "sun") for y in (2025, 2026)]).unique("date").sort("date")
    sbsn = pl.concat([_parse_djppr_pdf(y, "sbsn") for y in range(2022, 2027)]).unique("date").sort("date")
    merged = (
        sun.join(sbsn, on="date", how="full", coalesce=True)
        .sort("date")
        .with_columns(((pl.col("y_10y") - pl.col("y_2y")) * 100.0).round(1).alias("slope_2s10s_bps"))
        .select(["date", "y_2y", "y_4y", "y_5y", "y_10y", "y_12_13y", "y_15y", "y_20y", "y_25y", "slope_2s10s_bps"])
    )
    return merged


def _parse_jkse() -> pl.DataFrame:
    payload = json.loads((RAW / "macro" / "jkse_daily.json").read_text())["chart"]["result"][0]
    ts = payload["timestamp"]
    closes = payload["indicators"]["adjclose"][0]["adjclose"]
    rows = []
    for t, c in zip(ts, closes, strict=True):
        if c is None:
            continue
        d = datetime.fromtimestamp(t, tz=UTC).astimezone().date()
        # Yahoo timestamps for JKSE represent Jakarta session date in UTC+7
        if d < WINDOW_START or d > CUTOFF:
            continue
        rows.append({"date": d, "jkse_close": round(float(c), 2)})
    df = pl.DataFrame(rows).unique("date").sort("date")
    df = df.with_columns(
        (pl.col("jkse_close").pct_change() * 100.0).round(4).alias("jkse_ret_pct"),
        ((pl.col("jkse_close") / pl.col("jkse_close").cum_max() - 1.0) * 100.0).round(2).alias("jkse_dd_pct"),
    )
    return df


def _parse_usdidr() -> pl.DataFrame:
    rates = json.loads((RAW / "macro" / "usdidr_frankfurter.json").read_text())["rates"]
    rows = [
        {"date": date.fromisoformat(dt), "usdidr": round(float(v["IDR"]), 2)}
        for dt, v in sorted(rates.items())
        if "IDR" in v and WINDOW_START <= date.fromisoformat(dt) <= CUTOFF
    ]
    return pl.DataFrame(rows).sort("date")


def _parse_bi_rate() -> pl.DataFrame:
    html = (RAW / "macro" / "bi_rate.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    raw_json = None
    for inp in doc.css("input"):
        if "HiddenFieldChartData" in (inp.attributes.get("name") or ""):
            raw_json = inp.attributes.get("value")
            break
    if not raw_json:
        raise RuntimeError("Could not find BI Rate HiddenFieldChartData")
    arr = json.loads(raw_json)
    rows = []
    for ts_ms, rate_val, _label in arr:
        d = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if d <= CUTOFF:
            rows.append({"date": d, "bi_rate_pct": round(float(rate_val), 2)})
    return pl.DataFrame(rows).unique("date").sort("date")


# ---------------------------------------------------------------------------
# 5. PHEI INDOBeX 1Y Daily Total Return & Stress Betas
# ---------------------------------------------------------------------------
def _parse_phei_index_map(fname: str, col_name: str) -> pl.DataFrame:
    html = (RAW / "phei" / "indeks" / fname).read_text()
    doc = LexborHTMLParser(html)
    rows = []
    for a in doc.css("area[title]"):
        t = a.attributes.get("title", "")
        m = re.search(r"Date:\s*(\d{2})/(\d{2})/(\d{2})\s+Index:\s*([\d.,]+)", t)
        if not m:
            continue
        dd, mm, yy = int(m.group(1)), int(m.group(2)), 2000 + int(m.group(3))
        d = date(yy, mm, dd)
        if d > CUTOFF:
            continue
        val = _parse_num(m.group(4))
        if val is not None:
            rows.append({"date": d, col_name: round(val, 4)})
    return pl.DataFrame(rows).unique("date").sort("date")


def _build_indobex_and_betas(
    djppr: pl.DataFrame,
    jkse: pl.DataFrame,
    usdidr: pl.DataFrame,
    bi_rate: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Join PHEI 1Y daily INDOBeX/ISIX total return series with DJPPR, JCI, USD/IDR, BI Rate & run stress regressions."""
    icbi = _parse_phei_index_map("icbi_1y.html", "icbi")
    govt = _parse_phei_index_map("indobex_govt_1y.html", "indobex_govt")
    corp = _parse_phei_index_map("indobex_corp_1y.html", "indobex_corp")
    sgovt = _parse_phei_index_map("isix_govt_1y.html", "isix_govt")
    scorp = _parse_phei_index_map("isix_corp_1y.html", "isix_corp")

    df = (
        icbi.join(govt, on="date", how="inner")
        .join(corp, on="date", how="inner")
        .join(sgovt, on="date", how="inner")
        .join(scorp, on="date", how="inner")
        .sort("date")
    )
    g0 = float(df["indobex_govt"][0])
    c0 = float(df["indobex_corp"][0])
    i0 = float(df["icbi"][0])
    sg0 = float(df["isix_govt"][0])
    sc0 = float(df["isix_corp"][0])

    # Align to trading days (weekdays where DJPPR or JKSE traded) via asof joins
    df = (
        df.with_columns(
            ((pl.col("indobex_govt") / g0 - 1.0) * 100.0).round(3).alias("cum_govt_pct"),
            ((pl.col("indobex_corp") / c0 - 1.0) * 100.0).round(3).alias("cum_corp_pct"),
            ((pl.col("icbi") / i0 - 1.0) * 100.0).round(3).alias("cum_icbi_pct"),
            ((pl.col("isix_govt") / sg0 - 1.0) * 100.0).round(3).alias("cum_isix_govt_pct"),
            ((pl.col("isix_corp") / sc0 - 1.0) * 100.0).round(3).alias("cum_isix_corp_pct"),
            ((pl.col("indobex_govt") / pl.col("indobex_govt").cum_max() - 1.0) * 100.0).round(3).alias("dd_govt_pct"),
            ((pl.col("indobex_corp") / pl.col("indobex_corp").cum_max() - 1.0) * 100.0).round(3).alias("dd_corp_pct"),
        )
        .with_columns(
            (pl.col("cum_corp_pct") - pl.col("cum_govt_pct")).round(3).alias("cum_excess_pct"),
            (pl.col("cum_isix_corp_pct") - pl.col("cum_isix_govt_pct")).round(3).alias("cum_isix_excess_pct"),
        )
        .join(djppr.select(["date", "y_2y", "y_5y", "y_10y", "slope_2s10s_bps"]), on="date", how="left")
        .join(jkse.select(["date", "jkse_close", "jkse_ret_pct", "jkse_dd_pct"]), on="date", how="left")
        .join_asof(usdidr.sort("date"), on="date", strategy="backward")
        .join_asof(bi_rate.sort("date"), on="date", strategy="backward")
    )

    # Filter trading-day panel (days where INDOBeX actually changed or DJPPR/JKSE observed) for stress regressions
    td = (
        df.filter(pl.col("y_10y").is_not_null() & pl.col("jkse_close").is_not_null())
        .sort("date")
        .with_columns(
            ((pl.col("indobex_govt").pct_change()) * 10000.0).round(2).alias("ret_govt_bps"),
            ((pl.col("indobex_corp").pct_change()) * 10000.0).round(2).alias("ret_corp_bps"),
            ((pl.col("isix_govt").pct_change()) * 10000.0).round(2).alias("ret_isix_govt_bps"),
            ((pl.col("isix_corp").pct_change()) * 10000.0).round(2).alias("ret_isix_corp_bps"),
            (pl.col("y_10y").diff() * 100.0).round(2).alias("dy10_bps"),
            ((pl.col("usdidr").pct_change()) * 100.0).round(4).alias("dfx_pct"),
        )
        .with_columns(
            (pl.col("ret_corp_bps") - pl.col("ret_govt_bps")).round(2).alias("excess_corp_govt_bps"),
            (pl.col("ret_isix_corp_bps") - pl.col("ret_isix_govt_bps")).round(2).alias("excess_isix_bps"),
        )
    )

    df = df.join(
        td.select(["date", "ret_govt_bps", "ret_corp_bps", "excess_corp_govt_bps", "dy10_bps", "dfx_pct"]),
        on="date",
        how="left",
    )

    # Weekly non-overlapping (every 5 trading days) & daily trading-day stress beta OLS (HC3)
    wk = (
        td.with_row_index("i")
        .filter(pl.col("i") % 5 == 0)
        .with_columns(
            ((pl.col("indobex_govt").pct_change()) * 10000.0).alias("ret_govt_bps"),
            ((pl.col("indobex_corp").pct_change()) * 10000.0).alias("ret_corp_bps"),
            ((pl.col("isix_govt").pct_change()) * 10000.0).alias("ret_isix_govt_bps"),
            ((pl.col("isix_corp").pct_change()) * 10000.0).alias("ret_isix_corp_bps"),
            (pl.col("y_10y").diff() * 100.0).alias("dy10_bps"),
            ((pl.col("usdidr").pct_change()) * 100.0).alias("dfx_pct"),
            ((pl.col("jkse_close").pct_change()) * 100.0).alias("djkse_pct"),
        )
        .with_columns(
            (pl.col("ret_corp_bps") - pl.col("ret_govt_bps")).alias("excess_corp_govt_bps"),
            (pl.col("ret_isix_corp_bps") - pl.col("ret_isix_govt_bps")).alias("excess_isix_bps"),
        )
        .drop_nulls(subset=["ret_corp_bps", "dy10_bps", "dfx_pct", "djkse_pct"])
    )

    td_clean = td.drop_nulls(subset=["ret_corp_bps", "dy10_bps", "dfx_pct", "jkse_ret_pct"]).with_columns(
        pl.col("jkse_ret_pct").alias("djkse_pct")
    )

    beta_rows = []
    for freq_lbl, frame in [("Weekly (5td)", wk), ("Daily (1td)", td_clean)]:
        X = sm.add_constant(frame.select(["dy10_bps", "dfx_pct", "djkse_pct"]).to_numpy())
        for dep_col, dep_lbl in [
            ("ret_corp_bps", "INDOBeX Corporate TR (bps)"),
            ("ret_govt_bps", "INDOBeX Government TR (bps)"),
            ("excess_corp_govt_bps", "Corp minus Govt Excess (bps)"),
            ("excess_isix_bps", "Corp Sukuk minus Govt Sukuk (bps)"),
        ]:
            y = frame[dep_col].to_numpy()
            fit = sm.OLS(y, X).fit(cov_type="HC3")
            for idx_p, (var_nm, unit) in enumerate(
                [("dy10_bps", "bps per +1bp 10Y SBN"), ("dfx_pct", "bps per +1% USD/IDR"), ("djkse_pct", "bps per +1% JCI")],
                start=1,
            ):
                beta_rows.append(
                    {
                        "frequency": freq_lbl,
                        "dependent": dep_lbl,
                        "factor": var_nm,
                        "unit": unit,
                        "n_obs": int(len(y)),
                        "beta": round(float(fit.params[idx_p]), 3),
                        "se_hc3": round(float(fit.bse[idx_p]), 3),
                        "t_stat": round(float(fit.tvalues[idx_p]), 2),
                        "p_value": round(float(fit.pvalues[idx_p]), 4),
                        "r2": round(float(fit.rsquared), 3),
                    }
                )
    return df, pl.DataFrame(beta_rows)


# ---------------------------------------------------------------------------
# 6. KSEI Corporate Bond Universe & Primary Spreads + Holder Breakdown
# ---------------------------------------------------------------------------
def _dl_fit(tenors: np.ndarray, yields: np.ndarray, lam: float = 2.0) -> tuple[float, float, float]:
    """Closed-form Diebold-Li fixed-lambda Nelson-Siegel OLS (avoids small-lambda short-end blowups)."""
    x = tenors / lam
    f1 = (1.0 - np.exp(-x)) / x
    f2 = f1 - np.exp(-x)
    X = np.column_stack([np.ones_like(tenors), f1, f2])
    b0, b1, b2 = np.linalg.lstsq(X, yields, rcond=None)[0]
    return float(b0), float(b1), float(b2)


def _build_ksei_universe_and_holders(djppr: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Build 2021-2026 corporate bond primary-issue spreads and 2022-2026 investor holder breakdown."""
    # Precompute daily Diebold-Li sovereign curve (lambda=2.0) for 2022-2026 (2Y-25Y full curve)
    tenors_full = np.array([2.0, 4.0, 5.0, 10.0, 15.0, 20.0, 25.0])
    cols_full = ["y_2y", "y_4y", "y_5y", "y_10y", "y_15y", "y_20y", "y_25y"]
    ns_by_date: dict[date, tuple[float, float, float]] = {}
    djppr_dates: list[date] = []
    for row in djppr.drop_nulls(subset=cols_full).sort("date").iter_rows(named=True):
        y_vec = np.array([row[c] for c in cols_full], dtype=float)
        ns_by_date[row["date"]] = _dl_fit(tenors_full, y_vec, lam=2.0)
        djppr_dates.append(row["date"])

    # Also build 2021 SUN-only linear fallback for >=4.5Y bonds
    sun21_by_date: dict[date, tuple[np.ndarray, np.ndarray]] = {}
    for row in djppr.filter(pl.col("date") < date(2022, 1, 1)).drop_nulls(subset=["y_5y", "y_10y"]).sort("date").iter_rows(named=True):
        ts, ys = [], []
        for t, c in [(5.0, "y_5y"), (10.0, "y_10y"), (15.0, "y_15y"), (20.0, "y_20y")]:
            if row[c] is not None:
                ts.append(t)
                ys.append(row[c])
        sun21_by_date[row["date"]] = (np.array(ts), np.array(ys))
    sun21_dates = sorted(sun21_by_date.keys())

    def _match_sbn(list_dt: date, tenor_y: float) -> float | None:
        if list_dt >= date(2022, 1, 3):
            cands = [d for d in djppr_dates if d <= list_dt and (list_dt - d).days <= 10]
            if not cands:
                return None
            b0, b1, b2 = ns_by_date[cands[-1]]
            tau = float(np.clip(tenor_y, 0.7, 25.0))
            val = float(nelson_siegel(np.array([tau]), b0, b1, b2, 2.0)[0])
            return val if 2.0 <= val <= 11.0 else None
        if tenor_y >= 4.5:
            cands = [d for d in sun21_dates if d <= list_dt and (list_dt - d).days <= 10]
            if not cands:
                return None
            ts, ys = sun21_by_date[cands[-1]]
            val = float(np.interp(tenor_y, ts, ys))
            return val if 2.0 <= val <= 11.0 else None
        return None

    # Deduplicate KSEI StatisEfek records across 2021-2026 (latest snapshot wins for status/curr_amt)
    seen: dict[str, list[str]] = {}
    for zp in sorted((RAW / "ksei").glob("StatisEfek*.txt.zip")):
        with zipfile.ZipFile(zp) as zf:
            raw_txt = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")
        recs: list[str] = []
        for ln in raw_txt.splitlines()[1:]:
            if re.match(r"^\d{2}-[A-Z]{3}-\d{4}\|", ln):
                recs.append(ln)
            elif recs:
                recs[-1] += " " + ln.strip()
        for r in recs:
            p = r.split("|")
            if len(p) >= 27 and p[3].strip() in ("CORPORATE BOND", "SUKUK", "TERM NOTES"):
                seen[p[1].strip()] = p

    fin_sectors = {"BANK", "FINANCE", "FINANCIAL INSTITUTION", "INSURANCE", "SECURITIES COMPANY", "INVESTMENT FUND/MUTUAL FUND"}
    univ_rows = []
    for code, p in seen.items():
        btype = p[3].strip()
        int_type = p[16].strip().upper()
        if btype != "CORPORATE BOND":
            continue
        if int_type and "FLOAT" in int_type:
            continue
        ld = _parse_ksei_date(p[8]) or _parse_ksei_date(p[11])
        md = _parse_ksei_date(p[12])
        cpn = _parse_num(p[15])
        if ld is None or md is None or cpn is None:
            continue
        if not (date(2021, 1, 1) <= ld <= date(2026, 11, 30)):
            continue
        if not (3.5 <= cpn <= 16.0):
            continue
        tenor_y = (md - ld).days / 365.25
        if not (0.7 <= tenor_y <= 15.0):
            continue
        orig_amt = _parse_num(p[20]) or 0.0
        curr_amt = _parse_num(p[21]) or 0.0
        sec = p[26].strip() or "OTHER"
        sbn_y = _match_sbn(ld, tenor_y)
        sp_bps = round((cpn - sbn_y) * 100.0, 1) if sbn_y is not None else None
        univ_rows.append(
            {
                "code": code,
                "issuer": p[5].strip(),
                "sector": sec,
                "is_financial": sec in fin_sectors,
                "listing_date": ld,
                "maturity_date": md,
                "issue_year": ld.year,
                "issue_quarter": f"{ld.year}-Q{(ld.month - 1) // 3 + 1}",
                "orig_tenor_y": round(tenor_y, 2),
                "tenor_bucket": "<2Y" if tenor_y < 2.0 else ("2Y-4Y" if tenor_y < 4.5 else "5Y+"),
                "coupon_pct": round(cpn, 3),
                "matched_sbn_pct": round(sbn_y, 3) if sbn_y is not None else None,
                "primary_spread_bps": sp_bps,
                "orig_amt_rp_b": round(orig_amt / 1e9, 2),
                "curr_amt_rp_b": round(curr_amt / 1e9, 2),
                "status": p[6].strip(),
            }
        )
    univ_df = pl.DataFrame(univ_rows).sort(["listing_date", "code"])

    # BalanceposEfek holder breakdown (2022-12 through 2026-11; skip partial 2021-12-31 holiday stub < 1000 rows)
    holder_rows = []
    for zp in sorted((RAW / "ksei").glob("BalanceposEfek*.zip")):
        with zipfile.ZipFile(zp) as zf:
            lines = zf.read(zf.namelist()[0]).decode("latin-1", errors="replace").splitlines()
        if len(lines) < 1000:
            continue
        snap_dt = _parse_ksei_date(lines[1].split("|")[0])
        if snap_dt is None or snap_dt > CUTOFF:
            continue
        agg: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        counts: dict[str, int] = defaultdict(int)
        for ln in lines[1:]:
            p = ln.split("|")
            if len(p) < 25:
                continue
            raw_t = p[2].strip()
            if raw_t in ("CORPORATE BOND", "SUKUK", "TERM NOTES"):
                grp = "Corporate Debt (All)"
            elif raw_t in ("GOVERNMENT BOND", "SBSN"):
                grp = "Government (SBN)"
            else:
                continue
            sub_groups = [grp]
            if raw_t == "CORPORATE BOND":
                sub_groups.append("Corporate Bond Only")
            vals = [float(x or 0.0) for x in p[5:25]]
            # Local indices: 0=IS, 1=CP, 2=PF, 3=IB, 4=ID, 5=MF, 6=SC, 7=FD, 8=OT, 9=LocTotal
            # Foreign indices: 10..18, 19=ForTotal
            for g in sub_groups:
                counts[g] += 1
                agg[g]["Insurance (IS)"] += vals[0]
                agg[g]["Corporates (CP)"] += vals[1]
                agg[g]["Pension Funds (PF)"] += vals[2]
                agg[g]["Banks (IB)"] += vals[3]
                agg[g]["Individuals (ID)"] += vals[4]
                agg[g]["Mutual Funds (MF)"] += vals[5]
                agg[g]["Securities & Others"] += vals[6] + vals[7] + vals[8]
                agg[g]["Foreign (All)"] += vals[19]
                agg[g]["total_idr"] += vals[9] + vals[19]
        for g, d_vals in agg.items():
            tot = d_vals["total_idr"]
            if tot <= 0:
                continue
            for holder_cat in [
                "Banks (IB)",
                "Insurance (IS)",
                "Mutual Funds (MF)",
                "Pension Funds (PF)",
                "Corporates (CP)",
                "Individuals (ID)",
                "Securities & Others",
                "Foreign (All)",
            ]:
                amt = d_vals[holder_cat]
                holder_rows.append(
                    {
                        "snapshot_date": snap_dt,
                        "asset_class": g,
                        "holder_type": holder_cat,
                        "n_securities": counts[g],
                        "amount_rp_t": round(amt / 1e12, 2),
                        "total_rp_t": round(tot / 1e12, 2),
                        "share_pct": round(amt / tot * 100.0, 2),
                    }
                )
    return univ_df, pl.DataFrame(holder_rows).sort(["snapshot_date", "asset_class", "share_pct"], descending=[False, False, True])


# ---------------------------------------------------------------------------
# 7. Hero PNG (1200x630 in delomite.com palette)
# ---------------------------------------------------------------------------
def _generate_hero_png(csm: pl.DataFrame, pef_pd: pl.DataFrame) -> Path:
    """Render 1200x630 Delomite dark-themed hero chart: PHEI Spread Term Structure vs Breakeven PD."""
    W, H = 1200, 630
    bg = _hex_to_rgb(BG)
    panel = _hex_to_rgb(PANEL)
    grid = _hex_to_rgb(GREY_DARK)
    gold = _hex_to_rgb(GOLD)
    teal = _hex_to_rgb(TEAL)
    green = _hex_to_rgb(GREEN)
    red = _hex_to_rgb(RED)
    grey = _hex_to_rgb(GREY)
    white = _hex_to_rgb(TEXT)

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
        f_sub = ImageFont.truetype(font_path, 15)
        f_axis = ImageFont.truetype(font_path, 13)
        f_lbl = ImageFont.truetype(font_path, 14)
    else:
        f_title = f_sub = f_axis = f_lbl = ImageFont.load_default()

    draw.text((56, 30), "Corporate Credit Spreads by Rating (IDR · AAA → BBB)", fill=white, font=f_title)
    draw.text(
        (56, 66),
        "PHEI credit spread term structure over IGSYC (bps) vs PEFINDO 2007–2025 cumulative default reality",
        fill=grey,
        font=f_sub,
    )

    # Left panel: Spread term structure (0.1Y-10Y); Right panel: 5Y Breakeven vs Empirical PD
    lx0, ly0, lx1, ly1 = 76, 118, 725, 498
    rx0, ry0, rx1, ry1 = 765, 118, 1144, 498
    draw.rectangle([lx0, ly0, lx1, ly1], fill=panel, outline=grid)
    draw.rectangle([rx0, ry0, rx1, ry1], fill=panel, outline=grid)

    # Left chart axes (0 to 350 bps)
    s_min, s_max = 0.0, 350.0
    for tick in [0, 75, 150, 225, 300]:
        yy = ly1 - (tick - s_min) / (s_max - s_min) * (ly1 - ly0)
        draw.line([(lx0, yy), (lx1, yy)], fill=grid, width=1)
        draw.text((28, yy - 8), f"{tick:3d}", fill=grey, font=f_axis)

    def _lxy(t: float, s: float) -> tuple[float, float]:
        xx = lx0 + 18 + (t / 10.2) * (lx1 - lx0 - 36)
        yy = ly1 - (s - s_min) / (s_max - s_min) * (ly1 - ly0)
        return xx, yy

    for tt in [1, 3, 5, 7, 10]:
        xd, _ = _lxy(float(tt), 0.0)
        draw.line([(xd, ly0), (xd, ly1)], fill=grid, width=1)
        draw.text((xd - 10, ly1 + 10), f"{tt}Y", fill=grey, font=f_axis)

    rtg_styles = [
        ("AAA", green),
        ("AA", teal),
        ("A", gold),
        ("BBB", red),
    ]
    for idx_r, (rtg, col) in enumerate(rtg_styles):
        sub = csm.filter(pl.col("rating") == rtg).sort("tenor_y")
        pts = [_lxy(float(r["tenor_y"]), float(r["spread_bps"])) for r in sub.iter_rows(named=True)]
        draw.line(pts, fill=col, width=3)
        for px, py in pts:
            draw.ellipse([px - 3, py - 3, px + 3, py + 3], fill=col)
        sp5 = float(sub.filter(pl.col("tenor_y") == 5.0)["spread_bps"][0])
        lx_leg = lx0 + 18 + idx_r * 155
        draw.line([(lx_leg, ly0 + 18), (lx_leg + 22, ly0 + 18)], fill=col, width=4)
        draw.text((lx_leg + 28, ly0 + 10), f"{rtg} {sp5:.0f}bp", fill=white, font=f_axis)

    # Right panel: 5Y Cumulative Breakeven (R=40%) vs PEFINDO 5Y Empirical Default Rate (%)
    draw.text((rx0 + 16, ry0 + 12), "5Y Default: Implied vs PEFINDO", fill=white, font=f_lbl)
    p_max = 22.0
    for tick in [0, 5, 10, 15, 20]:
        yy = ry1 - (tick / p_max) * (ry1 - ry0 - 44)
        draw.line([(rx0, yy), (rx1, yy)], fill=grid, width=1)
        draw.text((rx0 + 8, yy - 14), f"{tick}%", fill=grey, font=f_axis)

    for idx_r, rtg in enumerate(RATINGS_IG):
        sub5 = csm.filter((pl.col("rating") == rtg) & (pl.col("tenor_y") == 5.0)).row(0, named=True)
        be_ann = float(sub5["be_ann_pd_r40_pct"]) / 100.0
        be_5y = (1.0 - (1.0 - be_ann) ** 5) * 100.0
        emp_5y = float(pef_pd.filter((pl.col("rating") == rtg) & (pl.col("horizon_y") == 5))["cum_pd_pct"][0])
        cx = rx0 + 68 + idx_r * 78
        bw = 22
        y_be = ry1 - (be_5y / p_max) * (ry1 - ry0 - 44)
        y_emp = ry1 - (emp_5y / p_max) * (ry1 - ry0 - 44)
        draw.rectangle([cx - bw - 2, y_be, cx - 2, ry1], fill=teal)
        draw.rectangle([cx + 2, y_emp, cx + bw + 2, ry1], fill=red)
        draw.text((cx - 12, ry1 + 10), rtg, fill=white, font=f_axis)

    draw.rectangle([rx0 + 18, ry0 + 38, rx0 + 32, ry0 + 50], fill=teal)
    draw.text((rx0 + 38, ry0 + 37), "Breakeven (R=40%)", fill=grey, font=f_axis)
    draw.rectangle([rx0 + 195, ry0 + 38, rx0 + 209, ry0 + 50], fill=red)
    draw.text((rx0 + 215, ry0 + 37), "PEFINDO 5Y", fill=grey, font=f_axis)

    bbb5 = csm.filter((pl.col("rating") == "BBB") & (pl.col("tenor_y") == 5.0)).row(0, named=True)
    aaa5 = csm.filter((pl.col("rating") == "AAA") & (pl.col("tenor_y") == 5.0)).row(0, named=True)
    kpi = (
        f"5Y Spread: AAA +{aaa5['spread_bps']:.0f} bps vs BBB +{bbb5['spread_bps']:.0f} bps   ·   "
        f"PEFINDO 6Y Default: AAA 0.00% vs BBB 19.34%   ·   INDOBeX BBB Share: 1.2%"
    )
    draw.text((56, 545), kpi, fill=gold, font=f_sub)
    draw.text(
        (56, 580),
        f"Source: PHEI, PEFINDO Default Study (2007–2025), KSEI & DJPPR · Cutoff {CUTOFF.isoformat()} · research.delomite.com",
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

    snap_date, csm_raw = _parse_phei_spreads_and_yields()
    ind_prof = _parse_indobex_factsheet_profile()
    pef_pd, pef_trans = _parse_pefindo_default_study()
    csm, be_tbl = _build_spread_and_breakeven(csm_raw, pef_pd, ind_prof)

    djppr = _parse_djppr_curves()
    jkse = _parse_jkse()
    usdidr = _parse_usdidr()
    bi_rate = _parse_bi_rate()
    indobex_daily, stress_betas = _build_indobex_and_betas(djppr, jkse, usdidr, bi_rate)
    corp_univ, holder_bd = _build_ksei_universe_and_holders(djppr)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            f"Public PHEI Credit Spread Matrix & HPW curves reflect PHEI's live snapshot ({snap_date.isoformat()}, "
            "as public PHEI gates multi-year historical ICBYC daily rating curves behind subscription). "
            "Historical series combine: (1) PHEI 1Y daily INDOBeX & ISIX Corporate vs Government Total Return "
            "(2025-12-02 to 2026-12-01), (2) PHEI October 2026 INDOBeX Fact Sheet rating/sector weights, "
            "(3) PEFINDO Default Study (2007-2025, Aug 2026) empirical cumulative default & 2025 transition rates, "
            "(4) KSEI StatisEfek & BalanceposEfek corporate bond universe (2021-2026) paired with DJPPR Nelson-Siegel "
            "sovereign yields for primary-market new-issue spreads, and (5) ^JKSE, BI Rate, and ECB USD/IDR."
        ),
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(csm, "credit_spread_matrix")
    fz.write(be_tbl, "breakeven_default_table")
    fz.write(pef_pd, "pefindo_default_rates")
    fz.write(pef_trans, "pefindo_transition_2025")
    fz.write(ind_prof, "indobex_rating_profile")
    fz.write(indobex_daily, "indobex_daily")
    fz.write(stress_betas, "stress_betas")
    fz.write(corp_univ, "corp_bond_universe")
    fz.write(holder_bd, "holder_breakdown")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(csm, pef_pd)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"credit_spread_matrix: {csm.height} rows (PHEI snapshot {snap_date})")
    print(f"breakeven_default_table: {be_tbl.height} rows")
    print(f"pefindo_default_rates: {pef_pd.height} rows | pefindo_transition_2025: {pef_trans.height} rows")
    print(f"indobex_rating_profile: {ind_prof.height} rows")
    print(f"indobex_daily: {indobex_daily.height} rows ({indobex_daily['date'].min()} -> {indobex_daily['date'].max()})")
    print(f"stress_betas: {stress_betas.height} rows")
    print(f"corp_bond_universe: {corp_univ.height} rows (with primary spread: {corp_univ.filter(pl.col('primary_spread_bps').is_not_null()).height})")
    print(f"holder_breakdown: {holder_bd.height} rows")


if __name__ == "__main__":
    main()
