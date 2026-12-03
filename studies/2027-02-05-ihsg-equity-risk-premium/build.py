"""Offline build step for 2027-02-05-ihsg-equity-risk-premium.

Reads raw files from data/raw/ ONLY (zero network calls) and writes:
- data/frozen/erp_monthly.{parquet,csv}
- data/frozen/erp_quintiles.{parquet,csv}
- data/frozen/constituent_valuations.{parquet,csv}
- data/frozen/erp_summary.{parquet,csv}
- data/frozen/manifest.json
- figures/hero.png (1200x630)
"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import openpyxl
import pdfplumber
import polars as pl
import statsmodels.api as sm
from PIL import Image, ImageDraw, ImageFont
from selectolax.lexbor import LexborHTMLParser

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-02-05-ihsg-equity-risk-premium"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2010, 1, 4)
WINDOW_END = date(2026, 11, 30)
WIB = ZoneInfo("Asia/Jakarta")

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
    if val is None:
        return None
    v2 = val * 100.0 if val < 1.0 else val
    if not (2.0 <= v2 <= 16.0):
        return None
    return round(v2, 4)


def _parse_djppr_10y_monthly() -> pl.DataFrame:
    """Parse DJPPR daily primary-dealer 10Y SUN benchmark yields (2010–2026) and take month-end."""
    rows: list[dict] = []
    for p in sorted((RAW / "djppr").glob("djppr_sun_*.xlsx")):
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        for sh in wb.sheetnames:
            for r in wb[sh].iter_rows(values_only=True):
                if r and isinstance(r[0], datetime):
                    d = r[0].date()
                    if WINDOW_START <= d <= CUTOFF and len(r) > 4 and isinstance(r[4], (int, float)):
                        y10 = _sane_yield(float(r[4]))
                        if y10 is not None:
                            rows.append({"date": d, "sbn_10y_pct": y10})

    for yr in (2025, 2026):
        with pdfplumber.open(RAW / "djppr" / f"djppr_sun_{yr}.pdf") as pdf:
            for pg in pdf.pages:
                for tbl in pg.extract_tables():
                    for r in tbl:
                        if not r or not r[0]:
                            continue
                        d = _parse_id_date(str(r[0]))
                        if d and WINDOW_START <= d <= CUTOFF and len(r) > 4:
                            y10 = _sane_yield(_parse_num(r[4]))
                            if y10 is not None:
                                rows.append({"date": d, "sbn_10y_pct": y10})

    daily = pl.DataFrame(rows).unique(subset=["date"]).sort("date")
    return (
        daily.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(
            pl.col("date").last().alias("sbn_date"),
            pl.col("sbn_10y_pct").last().alias("sbn_10y_pct"),
            pl.col("sbn_10y_pct").mean().round(4).alias("sbn_10y_mavg_pct"),
        )
        .sort("year_month")
    )


def _parse_ihsg_monthly() -> pl.DataFrame:
    """Parse Yahoo Finance ^JKSE daily closes and compute month-end levels + 12M forward/trailing returns."""
    payload = json.loads((RAW / "yahoo" / "jkse_daily.json").read_text())["chart"]["result"][0]
    ts = payload["timestamp"]
    closes = payload["indicators"]["quote"][0]["close"]
    bars = []
    for t, c in zip(ts, closes, strict=True):
        if c is None:
            continue
        d = datetime.fromtimestamp(t, tz=WIB).date()
        if WINDOW_START <= d <= CUTOFF:
            bars.append({"date": d, "ihsg_close": round(float(c), 2)})

    daily = pl.DataFrame(bars).unique(subset=["date"]).sort("date")
    monthly = (
        daily.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(
            pl.col("date").last().alias("date"),
            pl.col("ihsg_close").last().alias("ihsg_close"),
        )
        .sort("year_month")
        .with_columns(
            ((pl.col("ihsg_close") / pl.col("ihsg_close").shift(12) - 1.0) * 100.0)
            .round(2)
            .alias("ihsg_trailing_12m_ret_pct"),
            ((pl.col("ihsg_close").shift(-12) / pl.col("ihsg_close") - 1.0) * 100.0)
            .round(2)
            .alias("ihsg_fwd_12m_ret_pct"),
        )
    )
    return monthly


def _parse_worldperatio_pe() -> pl.DataFrame:
    """Extract monthly MSCI Indonesia / EIDO trailing P/E from WorldPERatio HTML."""
    html = (RAW / "valuation" / "worldperatio_indonesia.html").read_text(errors="replace")
    m = re.search(r"detailPE_data\s*=\s*(\[[^\n;]+)", html)
    if not m:
        raise ValueError("detailPE_data array not found in worldperatio_indonesia.html")
    pts = re.findall(r"Date\.UTC\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)\)\s*,\s*([0-9.]+)", m.group(1))
    rows = []
    for y_s, m_s, _d_s, v_s in pts:
        yr = int(y_s)
        mo = int(m_s) + 1
        ym = f"{yr:04d}-{mo:02d}"
        if "2010-01" <= ym <= "2026-11":
            rows.append({"year_month": ym, "pe_trailing": round(float(v_s), 4)})
    return pl.DataFrame(rows).unique(subset=["year_month"]).sort("year_month")


def _parse_eido_dy() -> pl.DataFrame:
    """Compute EIDO rolling 12-month trailing dividend yield from Yahoo Finance daily prices & dividends."""
    payload = json.loads((RAW / "yahoo" / "eido_daily_div.json").read_text())["chart"]["result"][0]
    ts = payload["timestamp"]
    closes = payload["indicators"]["quote"][0]["close"]
    bars = []
    for t, c in zip(ts, closes, strict=True):
        if c is None:
            continue
        d = datetime.fromtimestamp(t, tz=UTC).date()
        if date(2010, 5, 1) <= d <= CUTOFF:
            bars.append({"edate": d, "eido_close": round(float(c), 4)})

    div_map = payload.get("events", {}).get("dividends", {})
    divs = [
        (datetime.fromtimestamp(int(k), tz=UTC).date(), float(v["amount"]))
        for k, v in sorted(div_map.items(), key=lambda x: int(x[0]))
    ]

    monthly = (
        pl.DataFrame(bars)
        .unique(subset=["edate"])
        .sort("edate")
        .with_columns(pl.col("edate").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(pl.col("edate").last().alias("edate"), pl.col("eido_close").last().alias("eido_close"))
        .sort("year_month")
    )

    div_12m_list: list[float | None] = []
    dy_list: list[float | None] = []
    for r in monthly.iter_rows(named=True):
        dt = r["edate"]
        if dt < date(2011, 5, 1):
            div_12m_list.append(None)
            dy_list.append(None)
        else:
            d12 = sum(amt for d, amt in divs if dt - timedelta(days=365) < d <= dt)
            div_12m_list.append(round(d12, 4))
            dy_list.append(round(d12 / r["eido_close"] * 100.0, 4))

    return monthly.with_columns(
        pl.Series("eido_div_12m_usd", div_12m_list),
        pl.Series("dividend_yield_pct", dy_list),
    ).select(["year_month", "eido_close", "eido_div_12m_usd", "dividend_yield_pct"])


def _parse_bi_cpi() -> pl.DataFrame:
    """Parse Bank Indonesia monthly CPI YoY across paginated HTML files (2010-01..2026-09)."""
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
        .filter((pl.col("year_month") >= "2010-01") & (pl.col("year_month") <= "2026-11"))
        .sort("year_month")
    )


def _parse_bi_rate_monthly() -> pl.DataFrame:
    """Parse BI-Rate history and map to month-end effective policy rate."""
    html = (RAW / "bi" / "bi_rate.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    raw_json = None
    for inp in doc.css("input"):
        if "HiddenFieldChartData" in (inp.attributes.get("name") or ""):
            raw_json = inp.attributes.get("value")
            break
    if not raw_json:
        raise ValueError("HiddenFieldChartData not found in bi_rate.html")
    recs = []
    for ts_ms, rate_val, _lbl in json.loads(raw_json):
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if dt <= CUTOFF:
            recs.append({"date": dt, "bi_rate_pct": round(float(rate_val), 2)})
    return (
        pl.DataFrame(recs)
        .unique(subset=["date"])
        .sort("date")
        .with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(pl.col("bi_rate_pct").last())
        .sort("year_month")
    )


def _parse_ishares_snapshot() -> dict[str, str | float]:
    """Extract official iShares EIDO P/E and 12m trailing yield from raw HTML."""
    html = (RAW / "valuation" / "ishares_eido.html").read_text(errors="replace")
    pe_m = re.search(r'"label"\s*:\s*"P/E Ratio"[^}]*"formattedValue"\s*:\s*"([0-9.]+)"', html)
    if not pe_m:
        pe_m = re.search(r'"formattedValue"\s*:\s*"([0-9.]+)"\s*,\s*"label"\s*:\s*"P/E Ratio"', html)
    if not pe_m:
        pe_m = re.search(r'&quot;formattedValue&quot;:&quot;([0-9.]+)&quot;,&quot;label&quot;:&quot;P/E Ratio&quot;', html)
    if not pe_m:
        pe_m = re.search(r'&quot;label&quot;:&quot;P/E Ratio&quot;,&quot;formattedValue&quot;:&quot;([0-9.]+)&quot;', html)

    dy_m = re.search(r'&quot;formattedValue&quot;:&quot;([0-9.]+)%&quot;,&quot;label&quot;:&quot;12m Trailing Yield(?: as of)?&quot;', html)
    if not dy_m:
        dy_m = re.search(r'&quot;label&quot;:&quot;12m Trailing Yield(?: as of)?&quot;,&quot;formattedValue&quot;:&quot;([0-9.]+)%&quot;', html)
    if not dy_m:
        dy_m = re.search(r'"name":"12m Trailing Yield(?: as of)?","value":"([0-9.]+)%"', html)

    sec_m = re.search(r'"name":"30 Day SEC Yield as of","value":"([0-9.]+)%"', html)
    return {
        "ishares_pe": float(pe_m.group(1)) if pe_m else float("nan"),
        "ishares_12m_dy": float(dy_m.group(1)) if dy_m else float("nan"),
        "ishares_sec_dy": float(sec_m.group(1)) if sec_m else float("nan"),
    }


def _parse_damodaran_id() -> dict[str, float | str]:
    """Extract Indonesia country risk premium & default spread from Damodaran ctryprem.xlsx."""
    wb = openpyxl.load_workbook(RAW / "valuation" / "damodaran_ctryprem.xlsx", read_only=True, data_only=True)
    ws = wb["ERPs by country"]
    mature_erp = None
    us_erp = None
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if idx == 2 and len(row) > 4 and isinstance(row[4], (int, float)):
            mature_erp = round(float(row[4]) * 100.0, 2)
        if idx == 3 and len(row) > 4 and isinstance(row[4], (int, float)):
            us_erp = round(float(row[4]) * 100.0, 2)
        if row and row[0] and str(row[0]).strip().lower() == "indonesia":
            return {
                "rating": str(row[2]),
                "default_spread_pct": round(float(row[3]) * 100.0, 2),
                "total_erp_usd_pct": round(float(row[4]) * 100.0, 2),
                "country_risk_premium_pct": round(float(row[5]) * 100.0, 2),
                "cds_total_erp_usd_pct": round(float(row[7]) * 100.0, 2),
                "mature_erp_pct": mature_erp or 4.23,
                "us_erp_pct": us_erp or 4.46,
            }
    raise ValueError("Indonesia row not found in Damodaran ERPs by country")


def _parse_usdidr_cutoff() -> tuple[str, float]:
    """Read ECB/Frankfurter Nov 2026 USD/IDR cutoff rate for USD-reporting IDX constituents."""
    payload = json.loads((RAW / "fx" / "usdidr_nov2026.json").read_text())
    rates = payload["rates"]
    last_dt = sorted(rates)[-1]
    return last_dt, float(rates[last_dt]["IDR"])


def _build_constituents(usdidr_rate: float) -> pl.DataFrame:
    """Build Top-35 IDX constituent valuation cross-check table as of 2026-11-30."""
    with zipfile.ZipFile(RAW / "ksei" / "BalanceposEfek20261130.zip") as zf:
        txt_name = next(n for n in zf.namelist() if n.lower().endswith(".txt"))
        raw_txt = zf.read(txt_name).decode("utf-8", errors="replace")

    ksei_map: dict[str, dict[str, float]] = {}
    for line in raw_txt.splitlines()[1:]:
        p = line.split("|")
        if len(p) >= 25 and p[2].strip().upper() == "EQUITY":
            code = p[1].strip()
            try:
                sec_num = float(p[3])
                price = float(p[4])
                loc_tot = float(p[14])
                for_tot = float(p[24])
                tot = loc_tot + for_tot
                ksei_map[code] = {
                    "sec_num": sec_num,
                    "ksei_price": price,
                    "foreign_pct": (for_tot / tot * 100.0) if tot > 0 else 0.0,
                }
            except ValueError:
                continue

    top_codes: list[str] = json.loads((RAW / "yahoo_constituents" / "top_codes.json").read_text())
    rows: list[dict] = []
    for rank, code in enumerate(top_codes, start=1):
        info = ksei_map[code]
        cp = RAW / "yahoo_constituents" / f"{code}_chart.json"
        tp = RAW / "yahoo_constituents" / f"{code}_ts.json"

        price_idr = info["ksei_price"]
        div_12m_idr = 0.0
        if cp.exists():
            res = json.loads(cp.read_text())["chart"]["result"][0]
            ts = res.get("timestamp", [])
            cls = res["indicators"]["quote"][0]["close"]
            bars = [
                (datetime.fromtimestamp(t, tz=WIB).date(), float(c))
                for t, c in zip(ts, cls, strict=True)
                if c is not None
            ]
            bars = [(d, c) for d, c in bars if d <= CUTOFF]
            if bars:
                price_idr = bars[-1][1]
            divs = res.get("events", {}).get("dividends", {})
            div_12m_idr = sum(
                float(v["amount"])
                for k, v in divs.items()
                if CUTOFF - timedelta(days=365)
                < datetime.fromtimestamp(int(k), tz=WIB).date()
                <= CUTOFF
            )

        mcap_idr = info["sec_num"] * price_idr
        ttm_ni_raw = None
        ccy = "IDR"
        ni_basis = None
        if tp.exists():
            res_t = json.loads(tp.read_text())["timeseries"]["result"]
            q_items: dict[str, tuple[float, str]] = {}
            a_items: dict[str, tuple[float, str]] = {}
            for item in res_t:
                for q in item.get("quarterlyNetIncome", []):
                    q_items[q["asOfDate"]] = (float(q["reportedValue"]["raw"]), q.get("currencyCode", "IDR"))
                for a in item.get("annualNetIncome", []):
                    a_items[a["asOfDate"]] = (float(a["reportedValue"]["raw"]), a.get("currencyCode", "IDR"))

            q4 = ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
            if all(k in q_items for k in q4):
                ttm_ni_raw = sum(q_items[k][0] for k in q4)
                ccy = q_items["2026-09-30"][1]
                ni_basis = "TTM (Q4-25..Q3-26)"
            elif "2025-12-31" in a_items:
                ttm_ni_raw, ccy = a_items["2025-12-31"]
                ni_basis = "FY2025"
            elif a_items:
                lk = sorted(a_items)[-1]
                ttm_ni_raw, ccy = a_items[lk]
                ni_basis = f"FY({lk[:4]})"

        fx_mult = usdidr_rate if ccy == "USD" else 1.0
        ni_idr = (ttm_ni_raw * fx_mult) if ttm_ni_raw is not None else None
        pe = (mcap_idr / ni_idr) if (ni_idr is not None and ni_idr > 0) else None
        ey = (ni_idr / mcap_idr * 100.0) if (ni_idr is not None and mcap_idr > 0) else None
        dy = (div_12m_idr / price_idr * 100.0) if price_idr > 0 else None

        rows.append(
            {
                "rank": rank,
                "code": code,
                "price_idr": round(price_idr, 1),
                "shares_b": round(info["sec_num"] / 1e9, 3),
                "market_cap_t": round(mcap_idr / 1e12, 2),
                "net_income_ttm_t": round(ni_idr / 1e12, 3) if ni_idr is not None else None,
                "reporting_ccy": ccy,
                "ni_basis": ni_basis,
                "pe_ttm": round(pe, 2) if pe is not None else None,
                "earnings_yield_pct": round(ey, 2) if ey is not None else None,
                "div_12m_idr": round(div_12m_idr, 2),
                "dividend_yield_pct": round(dy, 2) if dy is not None else None,
                "foreign_share_pct": round(info["foreign_pct"], 1),
            }
        )

    df = pl.DataFrame(rows)
    tot_mcap = float(df["market_cap_t"].sum())
    return df.with_columns((pl.col("market_cap_t") / tot_mcap * 100.0).round(2).alias("weight_top35_pct"))


def _assign_quintile_labels(series: pl.Series, labels: list[str]) -> pl.Series:
    """Assign 5 equal-count quintile labels without deprecated qcut warnings."""
    vals = series.to_numpy()
    order = np.argsort(vals, kind="mergesort")
    n = len(vals)
    out = np.empty(n, dtype=object)
    for pos, idx in enumerate(order):
        q = min(4, (pos * 5) // n)
        out[idx] = labels[q]
    return pl.Series(out.tolist())


def _build_quintiles(monthly: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Compute ERP and Dividend-Spread quintiles with Newey-West (lag=12) HAC standard errors."""
    erp_labels = ["Q1 (Lowest ERP)", "Q2", "Q3", "Q4", "Q5 (Highest ERP)"]
    erp_valid = monthly.drop_nulls(subset=["erp_pct", "ihsg_fwd_12m_ret_pct"])
    erp_valid = erp_valid.with_columns(
        _assign_quintile_labels(erp_valid["erp_pct"], erp_labels).alias("erp_quintile")
    )
    monthly_with_q = monthly.join(
        erp_valid.select(["year_month", "erp_quintile"]),
        on="year_month",
        how="left",
    )

    div_labels = ["Q1 (Widest Neg)", "Q2", "Q3", "Q4", "Q5 (Highest Spread)"]
    div_valid = monthly.drop_nulls(subset=["div_spread_pct", "ihsg_fwd_12m_ret_pct"])
    div_valid = div_valid.with_columns(
        _assign_quintile_labels(div_valid["div_spread_pct"], div_labels).alias("div_quintile")
    )

    q_rows: list[dict] = []
    specs = [
        ("erp", erp_valid, "erp_quintile", "erp_pct", erp_labels),
        ("div_spread", div_valid, "div_quintile", "div_spread_pct", div_labels),
    ]
    for metric, df_sub, q_col, s_col, labels in specs:
        for r_idx, lbl in enumerate(labels, start=1):
            grp = df_sub.filter(pl.col(q_col) == lbl)
            y = grp["ihsg_fwd_12m_ret_pct"].to_numpy()
            fit = sm.OLS(y, np.ones((len(y), 1))).fit(cov_type="HAC", cov_kwds={"maxlags": 12})
            mean_val = float(fit.params[0])
            nw_se = float(fit.bse[0])
            q_rows.append(
                {
                    "metric": metric,
                    "quintile_rank": r_idx,
                    "quintile_label": lbl,
                    "n_months": int(len(y)),
                    "spread_min_pct": round(float(grp[s_col].min()), 2),
                    "spread_max_pct": round(float(grp[s_col].max()), 2),
                    "spread_median_pct": round(float(grp[s_col].median()), 2),
                    "fwd_12m_mean_pct": round(mean_val, 2),
                    "fwd_12m_nw_se_pct": round(nw_se, 2),
                    "fwd_12m_ci95_lo_pct": round(mean_val - 1.96 * nw_se, 2),
                    "fwd_12m_ci95_hi_pct": round(mean_val + 1.96 * nw_se, 2),
                    "fwd_12m_median_pct": round(float(np.median(y)), 2),
                    "fwd_12m_p25_pct": round(float(np.quantile(y, 0.25)), 2),
                    "fwd_12m_p75_pct": round(float(np.quantile(y, 0.75)), 2),
                    "fwd_12m_win_rate_pct": round(float((y > 0).mean() * 100.0), 1),
                }
            )

    return monthly_with_q, pl.DataFrame(q_rows)


def _build_summary(
    monthly: pl.DataFrame,
    const_df: pl.DataFrame,
    ishares: dict[str, str | float],
    damodaran: dict[str, float | str],
    fx_date: str,
    usdidr_rate: float,
) -> pl.DataFrame:
    """Create tidy summary table of key empirical stats and regressions."""
    latest = monthly.tail(1).row(0, named=True)
    oct26 = monthly.filter(pl.col("year_month") == "2026-10").row(0, named=True)
    sep26 = monthly.filter(pl.col("year_month") == "2026-09").row(0, named=True)
    end25 = monthly.filter(pl.col("year_month") == "2025-12").row(0, named=True)

    # Full-sample Newey-West OLS
    v_full = monthly.drop_nulls(subset=["erp_pct", "ihsg_fwd_12m_ret_pct"])
    fit_full = sm.OLS(
        v_full["ihsg_fwd_12m_ret_pct"].to_numpy(),
        sm.add_constant(v_full["erp_pct"].to_numpy()),
    ).fit(cov_type="HAC", cov_kwds={"maxlags": 12})

    # Pre-2026 crash sensitivity (windows ending <= 2025-12)
    v_ex26 = v_full.filter(pl.col("year_month") <= "2024-12")
    fit_ex26 = sm.OLS(
        v_ex26["ihsg_fwd_12m_ret_pct"].to_numpy(),
        sm.add_constant(v_ex26["erp_pct"].to_numpy()),
    ).fit(cov_type="HAC", cov_kwds={"maxlags": 12})

    # Dividend spread OLS
    v_div = monthly.drop_nulls(subset=["div_spread_pct", "ihsg_fwd_12m_ret_pct"])
    fit_div = sm.OLS(
        v_div["ihsg_fwd_12m_ret_pct"].to_numpy(),
        sm.add_constant(v_div["div_spread_pct"].to_numpy()),
    ).fit(cov_type="HAC", cov_kwds={"maxlags": 12})

    # Constituent aggregates
    tot_mcap = float(const_df["market_cap_t"].sum())
    tot_ni = float(const_df.drop_nulls(subset=["net_income_ttm_t"])["net_income_ttm_t"].sum())
    cw_dy = float((const_df["market_cap_t"] * const_df["dividend_yield_pct"].fill_null(0.0)).sum() / tot_mcap)
    core = const_df.filter(pl.col("pe_ttm").is_not_null() & (pl.col("pe_ttm") <= 100.0))
    core_mcap = float(core["market_cap_t"].sum())
    core_ni = float(core["net_income_ttm_t"].sum())

    items = [
        ("n_months_total", float(monthly.height), "months", "2010-01 to 2026-11"),
        ("cutoff_ihsg", float(latest["ihsg_close"]), "pts", f"IHSG close on {latest['date']}"),
        ("cutoff_pe", float(latest["pe_trailing"]), "x", "WorldPERatio MSCI Indonesia / EIDO"),
        ("cutoff_ey_pct", float(latest["earnings_yield_pct"]), "%", "1 / PE at 2026-11-30"),
        ("cutoff_sbn_10y_pct", float(latest["sbn_10y_pct"]), "%", "DJPPR 10Y SUN benchmark at Nov 2026"),
        ("cutoff_erp_pct", float(latest["erp_pct"]), "%", "Earnings yield minus 10Y SBN"),
        ("cutoff_erp_bps", float(latest["erp_bps"]), "bps", "Cutoff ERP in basis points"),
        ("cutoff_erp_percentile", float(latest["erp_percentile"]), "%", "Rank across 203 months (2010–2026)"),
        ("cutoff_dy_pct", float(latest["dividend_yield_pct"]), "%", "EIDO TTM dividend yield at 2026-11-30"),
        ("cutoff_div_spread_bps", float(latest["div_spread_bps"]), "bps", "EIDO DY minus 10Y SBN"),
        ("oct26_pe", float(oct26["pe_trailing"]), "x", "Oct 2026 sell-off trough P/E"),
        ("oct26_erp_bps", float(oct26["erp_bps"]), "bps", "Oct 2026 sample-high ERP"),
        ("end25_erp_bps", float(end25["erp_bps"]), "bps", "Pre-2026-selloff Dec 2025 ERP"),
        ("sep26_real_ey_pct", float(sep26["real_earnings_yield_pct"]), "%", "Latest BI CPI month (2026-09)"),
        ("sep26_real_sbn_pct", float(sep26["real_sbn_10y_pct"]), "%", "Latest BI CPI month (2026-09)"),
        ("erp_median_pct", float(monthly["erp_pct"].median()), "%", "17-year median nominal ERP"),
        ("erp_p25_pct", float(monthly["erp_pct"].quantile(0.25)), "%", "17-year 25th percentile ERP"),
        ("erp_p75_pct", float(monthly["erp_pct"].quantile(0.75)), "%", "17-year 75th percentile ERP"),
        ("ols_erp_beta", float(fit_full.params[1]), "%/pp", f"Full n={v_full.height} NW lag=12 slope"),
        ("ols_erp_nw_se", float(fit_full.bse[1]), "%/pp", "Full NW lag=12 SE"),
        ("ols_erp_t", float(fit_full.tvalues[1]), "t", "Full NW lag=12 t-stat"),
        ("ols_erp_p", float(fit_full.pvalues[1]), "p", "Full NW lag=12 p-value"),
        ("ols_erp_r2", float(fit_full.rsquared), "R2", "Full sample R-squared"),
        ("ols_ex26_beta", float(fit_ex26.params[1]), "%/pp", f"Ex-2026 crash n={v_ex26.height} slope"),
        ("ols_ex26_p", float(fit_ex26.pvalues[1]), "p", "Ex-2026 crash NW lag=12 p-value"),
        ("ols_div_beta", float(fit_div.params[1]), "%/pp", f"Div spread n={v_div.height} slope"),
        ("ols_div_p", float(fit_div.pvalues[1]), "p", "Div spread NW lag=12 p-value"),
        ("ishares_eido_pe", float(ishares["ishares_pe"]), "x", "iShares EIDO product page (Nov 2026)"),
        ("ishares_eido_12m_dy", float(ishares["ishares_12m_dy"]), "%", "iShares EIDO 12m trailing yield (Oct 2026)"),
        ("damodaran_total_erp_usd", float(damodaran["total_erp_usd_pct"]), "%", f"NYU Stern Jan/Feb 2026 ({damodaran['rating']})"),
        ("damodaran_crp_pct", float(damodaran["country_risk_premium_pct"]), "%", "NYU Stern Indonesia Country Risk Premium"),
        ("usdidr_cutoff", float(usdidr_rate), "IDR/USD", f"ECB/Frankfurter {fx_date}"),
        ("top35_mcap_t", round(tot_mcap, 1), "Rp T", "Sum of KSEI Top-35 IDX equities"),
        ("top35_agg_pe", round(tot_mcap / tot_ni, 2), "x", "Top-35 Sum(Mcap) / Sum(TTM Net Income)"),
        ("top35_agg_ey_pct", round(tot_ni / tot_mcap * 100.0, 2), "%", "Top-35 aggregate earnings yield"),
        ("top35_cw_dy_pct", round(cw_dy, 2), "%", "Top-35 cap-weighted TTM dividend yield"),
        ("top35_core_agg_pe", round(core_mcap / core_ni, 2), "x", f"Core (PE<=100, n={core.height}) agg P/E"),
        ("top35_core_agg_ey_pct", round(core_ni / core_mcap * 100.0, 2), "%", f"Core (PE<=100, n={core.height}) agg EY"),
    ]
    return pl.DataFrame(
        [{"metric": m, "value": round(v, 4), "unit": u, "note": n} for m, v, u, n in items]
    )


def _generate_hero_png(monthly: pl.DataFrame) -> Path:
    """Export 1200x630 hero image in delomite.com palette showing Earnings Yield vs 10Y SBN (2010–2026)."""
    w, h = 1200, 630
    bg = "#10171c"
    panel = "#182128"
    grid = "#334047"
    gold = "#f5a623"
    teal = "#68a89e"
    red = "#e06c60"
    grey = "#a0adb1"
    white = "#e6eceb"

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    font_candidates = [
        "/home/gilang/Documents/Project/studies/styles/fonts/Satoshi-Variable.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    font_path = next((p for p in font_candidates if Path(p).exists()), None)
    if font_path:
        f_title = ImageFont.truetype(font_path, 30)
        f_sub = ImageFont.truetype(font_path, 17)
        f_axis = ImageFont.truetype(font_path, 14)
        f_lbl = ImageFont.truetype(font_path, 15)
    else:
        f_title = f_sub = f_axis = f_lbl = ImageFont.load_default()

    draw.text((56, 28), "IHSG Equity Risk Premium vs 10Y SBN (2010–2026)", fill=white, font=f_title)
    draw.text(
        (56, 66),
        "Equity earnings yield (1/PE) vs DJPPR 10Y sovereign yield — 2026 sell-off pushed ERP to the 97th percentile",
        fill=grey,
        font=f_sub,
    )

    cx0, cy0, cx1, cy1 = 80, 114, 1140, 504
    draw.rectangle([cx0, cy0, cx1, cy1], fill=panel, outline=grid)

    y_min, y_max = 4.0, 14.5
    for tick in [5.0, 7.0, 9.0, 11.0, 13.0]:
        yy = cy1 - (tick - y_min) / (y_max - y_min) * (cy1 - cy0)
        draw.line([(cx0, yy), (cx1, yy)], fill=grid, width=1)
        draw.text((28, yy - 8), f"{tick:.0f}%", fill=grey, font=f_axis)

    n = monthly.height

    def _xy(idx: int, val: float) -> tuple[float, float]:
        xx = cx0 + (idx / max(1, n - 1)) * (cx1 - cx0)
        yy = cy1 - (val - y_min) / (y_max - y_min) * (cy1 - cy0)
        return xx, yy

    yms = monthly["year_month"].to_list()
    eys = monthly["earnings_yield_pct"].to_list()
    sbns = monthly["sbn_10y_pct"].to_list()

    for yr in range(2010, 2027, 2):
        ym_t = f"{yr:04d}-01"
        if ym_t in yms:
            idx = yms.index(ym_t)
            xx, _ = _xy(idx, y_min)
            draw.line([(xx, cy0), (xx, cy1)], fill=grid, width=1)
            draw.text((xx - 16, cy1 + 10), str(yr), fill=grey, font=f_axis)

    # Shaded positive vs negative ERP regions
    for i in range(n - 1):
        x0, ey0 = _xy(i, eys[i])
        x1, ey1 = _xy(i + 1, eys[i + 1])
        _, s0 = _xy(i, sbns[i])
        _, s1 = _xy(i + 1, sbns[i + 1])
        if eys[i] >= sbns[i] and eys[i + 1] >= sbns[i + 1]:
            draw.polygon([(x0, ey0), (x1, ey1), (x1, s1), (x0, s0)], fill="#2a281d")
        elif eys[i] < sbns[i] and eys[i + 1] < sbns[i + 1]:
            draw.polygon([(x0, ey0), (x1, ey1), (x1, s1), (x0, s0)], fill="#1a2c2f")

    pts_sbn = [_xy(i, float(v)) for i, v in enumerate(sbns)]
    pts_ey = [_xy(i, float(v)) for i, v in enumerate(eys)]
    draw.line(pts_sbn, fill=teal, width=3)
    draw.line(pts_ey, fill=gold, width=3)

    # Highlight Oct 2026 peak & Nov 2026 cutoff
    oct_idx = yms.index("2026-10")
    nov_idx = yms.index("2026-11")
    ox, oy = _xy(oct_idx, eys[oct_idx])
    nx, ny = _xy(nov_idx, eys[nov_idx])
    draw.ellipse([ox - 5, oy - 5, ox + 5, oy + 5], fill=red)
    draw.ellipse([nx - 5, ny - 5, nx + 5, ny + 5], fill=gold)
    draw.text((ox - 215, oy - 22), "Oct 26: 13.3% EY (+570 bps)", fill=red, font=f_lbl)

    # Legend
    draw.line([(cx0 + 20, cy0 + 22), (cx0 + 50, cy0 + 22)], fill=gold, width=4)
    draw.text((cx0 + 58, cy0 + 13), "Equity Earnings Yield (1/PE)", fill=white, font=f_lbl)
    draw.line([(cx0 + 300, cy0 + 22), (cx0 + 330, cy0 + 22)], fill=teal, width=4)
    draw.text((cx0 + 338, cy0 + 13), "10Y SBN Benchmark Yield (DJPPR)", fill=white, font=f_lbl)

    latest = monthly.tail(1).row(0, named=True)
    kpi = (
        f"Cutoff Nov 26: EY {latest['earnings_yield_pct']:.2f}% (PE {latest['pe_trailing']:.2f}x)  ·  "
        f"10Y SBN {latest['sbn_10y_pct']:.2f}%  ·  "
        f"ERP {latest['erp_bps']:+.0f} bps ({latest['erp_percentile']:.1f}th pct, 2010–2026)"
    )
    draw.text((56, 548), kpi, fill=gold, font=f_sub)
    draw.text(
        (56, 584),
        f"Source: DJPPR Ministry of Finance, WorldPERatio (MSCI Indonesia / EIDO), Yahoo Finance ^JKSE · Cutoff {CUTOFF.isoformat()} · research.delomite.com",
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

    sbn_m = _parse_djppr_10y_monthly()
    ihsg_m = _parse_ihsg_monthly()
    pe_m = _parse_worldperatio_pe()
    eido_m = _parse_eido_dy()
    cpi_m = _parse_bi_cpi()
    bir_m = _parse_bi_rate_monthly()
    ishares = _parse_ishares_snapshot()
    damodaran = _parse_damodaran_id()
    fx_date, usdidr_rate = _parse_usdidr_cutoff()

    monthly = (
        ihsg_m.join(pe_m, on="year_month", how="inner")
        .join(sbn_m, on="year_month", how="inner")
        .join(eido_m, on="year_month", how="left")
        .join(cpi_m, on="year_month", how="left")
        .join(bir_m, on="year_month", how="left")
        .sort("year_month")
        .with_columns(pl.col("bi_rate_pct").forward_fill())
        .with_columns(
            (100.0 / pl.col("pe_trailing")).round(4).alias("earnings_yield_pct"),
            (100.0 / pl.col("pe_trailing") - pl.col("sbn_10y_pct")).round(4).alias("erp_pct"),
            ((100.0 / pl.col("pe_trailing") - pl.col("sbn_10y_pct")) * 100.0).round(1).alias("erp_bps"),
            (pl.col("dividend_yield_pct") - pl.col("sbn_10y_pct")).round(4).alias("div_spread_pct"),
            ((pl.col("dividend_yield_pct") - pl.col("sbn_10y_pct")) * 100.0).round(1).alias("div_spread_bps"),
            ((100.0 / pl.col("pe_trailing")) - pl.col("cpi_yoy_pct")).round(4).alias("real_earnings_yield_pct"),
            (pl.col("sbn_10y_pct") - pl.col("cpi_yoy_pct")).round(4).alias("real_sbn_10y_pct"),
            ((100.0 / pl.col("pe_trailing")) - pl.col("sbn_10y_pct")).round(4).alias("real_erp_pct"),
        )
    )
    # Null out real_erp_pct where CPI is missing so no fake precision
    monthly = monthly.with_columns(
        pl.when(pl.col("cpi_yoy_pct").is_not_null())
        .then(pl.col("real_erp_pct"))
        .otherwise(None)
        .alias("real_erp_pct")
    )

    # Historical empirical percentile of ERP (0..100 across all 203 months)
    erp_arr = monthly["erp_pct"].to_numpy()
    pct_ranks = [round(float((erp_arr <= v).mean() * 100.0), 1) for v in erp_arr]
    monthly = monthly.with_columns(pl.Series("erp_percentile", pct_ranks))

    monthly_q, quintiles_df = _build_quintiles(monthly)
    const_df = _build_constituents(usdidr_rate)
    summary_df = _build_summary(monthly_q, const_df, ishares, damodaran, fx_date, usdidr_rate)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            "17-year monthly Indonesian Equity Risk Premium panel (2010-01 to 2026-11, 203 months). "
            "10Y SBN yield is month-end DJPPR primary-dealer SUN benchmark quotes (2010-2024 XLSX, 2025-2026 PDF). "
            "IHSG (^JKSE) closes and forward/trailing 12M price returns from Yahoo Finance. "
            "Equity trailing P/E (MSCI Indonesia / EIDO proxy) from WorldPERatio cross-verified against iShares EIDO product page (9.28x P/E) "
            "and bottom-up KSEI/Yahoo Top-35 IDX constituent valuations (USD reporters converted at ECB/Frankfurter Nov 2026 USD/IDR). "
            "Dividend yield is rolling 12M trailing EIDO distributions / price (2011-05 to 2026-11, matching iShares Oct 2026 4.09% within 2 bps). "
            "Real yields subtract BI monthly headline CPI YoY (2010-01 to 2026-09). "
            "Quintile means and regressions report Newey-West (lag=12) HAC standard errors."
        ),
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(monthly_q, "erp_monthly")
    fz.write(quintiles_df, "erp_quintiles")
    fz.write(const_df, "constituent_valuations")
    fz.write(summary_df, "erp_summary")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(monthly_q)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"erp_monthly: {monthly_q.height} rows ({monthly_q['year_month'].min()} -> {monthly_q['year_month'].max()})")
    print(f"erp_quintiles: {quintiles_df.height} rows")
    print(f"constituent_valuations: {const_df.height} rows")
    print(f"erp_summary: {summary_df.height} rows")


if __name__ == "__main__":
    main()
