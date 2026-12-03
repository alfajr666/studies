"""Offline step for 2027-01-08-idx-foreign-flow-regimes: raw files -> frozen Parquet/CSV + manifest.json + hero.png.

Must NOT use the network. Re-running on the same raw files produces identical output.

Reads data/raw/:
  - ksei/BalanceposEfek*.zip (2020-12 .. 2026-11; 72 month-ends)
  - ksei/StatisEfek*.txt.zip (2020-12 .. 2026-11; 72 month-ends)
  - djppr/sbn_ownership_*.xlsx & *.pdf (2020-12 .. 2026-11)
  - bi/posisi_operasi_moneter_20261201.zip (daily SRBI & Reverse Repo SBN)
  - bi/seki_tabel5_7.pdf (quarterly BOP portfolio debt & equity flows)
  - yahoo/jkse_daily.json (^JKSE daily OHLCV, 2020-12-01 .. 2026-11-30)
  - fx/usdidr_frankfurter.json (USD/IDR daily spot, 2020-12-01 .. 2026-11-30)

Freezes into data/frozen/ (*.parquet + *.csv + manifest.json):
  1. monthly_flows
  2. regime_transitions
  3. concentration_monthly
  4. top_movers_stocks
  5. cross_asset_quarterly

Also exports figures/hero.png (1200x630) in the delomite.com palette.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import openpyxl
import pdfplumber
import polars as pl
import statsmodels.api as sm
from PIL import Image, ImageDraw, ImageFont
from scipy import stats as scipy_stats
from statsmodels.stats.diagnostic import acorr_ljungbox
from statsmodels.tsa.regime_switching.markov_regression import MarkovRegression

from qlib.charts import BG, GOLD, GREEN, GREY, GRID, PANEL, RED, TEAL, TEXT
from qlib.freeze import Freezer
from qlib.stats import bootstrap_ci

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
DJPPR_DIR = RAW / "djppr"
BI_DIR = RAW / "bi"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
FX_PATH = RAW / "fx" / "usdidr_frankfurter.json"
HERO_PATH = HERE / "figures" / "hero.png"

WIB = ZoneInfo("Asia/Jakarta")
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2021, 1, 1)
WINDOW_END = CUTOFF

# Threshold defaults for 3-month rolling flow regimes (Rp Trillions)
THRESH_ALL_3M = 15.0
THRESH_CORE_3M = 10.0

BAL_COLS = [
    "date_str", "code", "type", "sec_num", "price",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]

INT_COLS = ["sec_num", "local_total", "foreign_total"]

MONTH_ABBR = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "mei": 5,
    "jun": 6, "jul": 7, "aug": 8, "agu": 8, "ags": 8, "sep": 9,
    "oct": 10, "okt": 10, "nov": 11, "dec": 12, "des": 12,
}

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


def _load_ksei_equity_panel() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Load 72 KSEI BalanceposEfek + StatisEfek ZIPs and compute split-adjusted monthly equity flows.

    Guardrail against KSEI corporate-action denominator lags:
    When total issued shares (`sec_num`) and total scripless shares (`local_total + foreign_total`)
    stay synchronized (`0.80 <= sec_r / scr_r <= 1.25`), the standard split-adjusted formula
    `Delta(foreign_total / sec_num) * (price * sec_num)` cancels pure splits cleanly.
    When `sec_num` jumps out of sync with scripless holdings (e.g., KSEI 100x denominator
    reporting lags in MFIN/CUAN/JTPE/ADMF/FORU), we fall back to `scr_r` if a split occurred
    or raw `(foreign_total_t - foreign_total_{t-1}) * price_t` so denominator lags create zero
    spurious flows.
    """
    bal_zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    stat_zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not bal_zips or not stat_zips:
        raise FileNotFoundError(f"Missing KSEI ZIPs in {KSEI_DIR}. Run pull.py first.")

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
        bal_frames.append(
            df.filter(pl.col("type").str.strip_chars() == "EQUITY").select(
                "date_str", "code", "sec_num", "price", "local_total", "foreign_total"
            )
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
        .filter(pl.col("exchange") == "IDX")
        .with_columns(
            pl.col("ksei_sector")
            .fill_null("")
            .replace_strict(KSEI_TO_MACRO_SECTOR, default="Other")
            .alias("macro_sector")
        )
        .sort("code")
    )

    bal = (
        pl.concat(bal_frames)
        .with_columns(
            pl.col("date_str").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("date"),
            pl.col("code").str.strip_chars().str.to_uppercase(),
            pl.col("price").str.strip_chars().cast(pl.Float64, strict=False),
            *[pl.col(c).str.strip_chars().cast(pl.Int64, strict=False).fill_null(0) for c in INT_COLS],
        )
        .filter(
            pl.col("date").is_not_null()
            & (pl.col("date") <= CUTOFF)
            & (pl.col("sec_num") > 0)
            & pl.col("price").is_not_null()
            & (pl.col("price") > 0)
        )
        .join(stat, on="code", how="inner")
        .unique(subset=["code", "date"], keep="last")
        .sort("code", "date")
    )

    panel = (
        bal.with_columns(
            (pl.col("local_total") + pl.col("foreign_total")).alias("tot_scr"),
            (pl.col("foreign_total").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("f_pct"),
            (pl.col("price") * pl.col("sec_num").cast(pl.Float64)).alias("mcap_idr"),
            (pl.col("price") * pl.col("foreign_total").cast(pl.Float64)).alias("foreign_val_idr"),
            pl.col("date").dt.strftime("%Y-%m").alias("year_month"),
        )
        .with_columns(
            (pl.col("tot_scr").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64)).alias("scr_pct"),
            pl.col("sec_num").shift(1).over("code").alias("prev_sec"),
            pl.col("tot_scr").shift(1).over("code").alias("prev_scr"),
            pl.col("foreign_total").shift(1).over("code").alias("prev_f"),
            pl.col("price").shift(1).over("code").alias("prev_p"),
        )
        .with_columns(
            (pl.col("sec_num").cast(pl.Float64) / pl.col("prev_sec").cast(pl.Float64)).alias("sec_r"),
            (pl.col("tot_scr").cast(pl.Float64) / pl.col("prev_scr").cast(pl.Float64)).alias("scr_r"),
            (pl.col("price") / pl.col("prev_p")).alias("p_r"),
            (
                (pl.col("tot_scr").cast(pl.Float64) / pl.col("sec_num").cast(pl.Float64))
                - (pl.col("prev_scr").cast(pl.Float64) / pl.col("prev_sec").cast(pl.Float64))
            ).alias("d_scr_pct"),
            (pl.col("f_pct").diff().over("code") * pl.col("mcap_idr") / 1e12).alias("naive_flow_t"),
        )
        .with_columns(
            pl.when(pl.col("prev_sec").is_null())
            .then(None)
            .when((pl.col("sec_r") / pl.col("scr_r")).is_between(0.80, 1.25))
            .then(pl.col("naive_flow_t"))
            .when((pl.col("scr_r") * pl.col("p_r")).is_between(0.50, 2.00) & (pl.col("scr_r") > 1.5))
            .then(
                (
                    (pl.col("foreign_total").cast(pl.Float64) - pl.col("prev_f").cast(pl.Float64) * pl.col("scr_r"))
                    * pl.col("price")
                )
                / 1e12
            )
            .otherwise(
                ((pl.col("foreign_total") - pl.col("prev_f")).cast(pl.Float64) * pl.col("price")) / 1e12
            )
            .alias("flow_idr_t")
        )
        .with_columns(
            (
                (pl.col("flow_idr_t").abs() > 15.0)
                | ((pl.col("d_scr_pct").abs() > 0.25) & (pl.col("flow_idr_t").abs() > 3.0))
            )
            .fill_null(False)
            .alias("is_crossing")
        )
    )
    return panel, stat


def _parse_id_float(raw: object) -> float:
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    s = re.sub(r"\s+", "", str(raw).strip())
    if not s or s in {"-", "–", "—", "n/a", "N/A"}:
        return 0.0
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    elif s.startswith("-"):
        neg = True
        s = s[1:]
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        after = s.rsplit(",", 1)[1]
        s = s.replace(",", "") if len(after) == 3 else s.replace(",", ".")
    val = float(s)
    return -val if neg else val


def _parse_date_token(tok: object) -> date | None:
    if tok is None:
        return None
    if isinstance(tok, datetime):
        return tok.date()
    if isinstance(tok, date):
        return tok
    s = re.sub(r"\s+", "", str(tok).strip())
    m = re.match(r"^(\d{1,2})[-/]([A-Za-z]{3,})[-/](\d{2,4})$", s)
    if not m:
        return None
    day = int(m.group(1))
    mon = MONTH_ABBR.get(m.group(2).lower()[:3])
    if mon is None:
        return None
    yr = int(m.group(3))
    if yr < 100:
        yr += 2000
    try:
        return date(yr, mon, day)
    except ValueError:
        return None


def _load_djppr_sbn_monthly() -> pl.DataFrame:
    """Parse DJPPR 2020-2024 XLSXs + 2025-2026 PDFs -> month-end foreign & total SBN (Rp T)."""
    records: list[dict] = []

    for path in sorted(DJPPR_DIR.glob("sbn_ownership_*.xlsx")):
        m_yr = re.search(r"(\d{4})", path.name)
        file_year = int(m_yr.group(1)) if m_yr else None
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for sname in wb.sheetnames:
            rows = list(wb[sname].iter_rows(max_row=45, values_only=True))
            if len(rows) < 18:
                continue
            inst_idx = next(
                (i for i, r in enumerate(rows[:15]) if r and r[0] is not None and "institusi" in str(r[0]).lower()),
                None,
            )
            if inst_idx is None:
                continue
            date_row, sub_row = rows[inst_idx], rows[inst_idx + 1]
            row_map: dict[str, tuple] = {}
            for r in rows[inst_idx + 2 :]:
                lbl_raw = r[0] if r else None
                if lbl_raw is None:
                    continue
                lbl = re.sub(r"\s+", " ", str(lbl_raw)).strip().lower()
                if lbl.startswith("b.") or "persentase" in lbl:
                    break
                if lbl in {"non residen", "non-residen"}:
                    row_map["foreign"] = r
                elif lbl == "total":
                    row_map["total"] = r
            if "foreign" not in row_map or "total" not in row_map:
                continue

            for j in range(1, len(sub_row)):
                if (str(sub_row[j]).strip().upper() if sub_row[j] is not None else "") != "TOTAL":
                    continue
                dt = None
                for back in (0, 1, 2):
                    if 1 <= j - back < len(date_row):
                        dt = _parse_date_token(date_row[j - back])
                        if dt is not None:
                            break
                if dt is None:
                    continue
                if file_year is not None and dt.year != file_year:
                    dt = dt.replace(year=file_year)
                tot = _parse_id_float(row_map["total"][j]) if j < len(row_map["total"]) else 0.0
                for_v = _parse_id_float(row_map["foreign"][j]) if j < len(row_map["foreign"]) else 0.0
                if tot > 0:
                    records.append({"date": dt, "sbn_foreign_idr_t": for_v, "sbn_total_idr_t": tot, "src": path.name})
        wb.close()

    for path in sorted(DJPPR_DIR.glob("sbn_ownership_*.pdf")):
        with pdfplumber.open(path) as pdf:
            for pi, page in enumerate(pdf.pages):
                tables = page.extract_tables()
                if not tables:
                    continue
                t0 = tables[0]
                if len(t0) < 12:
                    continue
                r0, r1 = t0[0], t0[1]
                for j in range(len(r1)):
                    if (str(r1[j]).strip().upper() if r1[j] is not None else "") != "TOTAL":
                        continue
                    dt = None
                    for back in (0, 1, 2):
                        if 0 <= j - back < len(r0):
                            dt = _parse_date_token(r0[j - back])
                            if dt is not None:
                                break
                    if dt is None:
                        raise ValueError(f"Unresolved date col {j} in {path.name} p.{pi + 1}")
                    vals: list[float] = []
                    for row in t0[2:]:
                        cell = row[j] if j < len(row) else None
                        if cell is not None:
                            for part in str(cell).split("\n"):
                                if part.strip():
                                    vals.append(_parse_id_float(part.strip()))
                    if len(vals) != 15:
                        raise ValueError(f"Expected 15 values in {path.name} p.{pi + 1} col {j}, got {len(vals)}")
                    records.append({"date": dt, "sbn_foreign_idr_t": vals[10], "sbn_total_idr_t": vals[14], "src": path.name})

    df = (
        pl.DataFrame(records)
        .filter((pl.col("date") >= date(2020, 12, 1)) & (pl.col("date") <= CUTOFF))
        .sort(["date", "src"])
        .unique(subset=["date"], keep="last")
        .sort("date")
        .with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
    )

    monthly = (
        df.group_by("year_month", maintain_order=True)
        .agg(pl.all().last())
        .sort("date")
        .with_columns(
            pl.col("sbn_foreign_idr_t").diff().round(3).alias("sbn_flow_idr_t"),
            (pl.col("sbn_foreign_idr_t") / pl.col("sbn_total_idr_t") * 100.0).round(2).alias("sbn_foreign_pct"),
        )
        .select("year_month", "sbn_foreign_idr_t", "sbn_total_idr_t", "sbn_foreign_pct", "sbn_flow_idr_t")
    )
    return monthly


def _load_bi_monops_monthly() -> pl.DataFrame:
    """Parse BI Monetary Operations ZIP -> month-end SRBI & Reverse Repo SBN (Rp T)."""
    zpath = BI_DIR / "posisi_operasi_moneter_20261201.zip"
    with zipfile.ZipFile(zpath) as zf:
        xlsx_name = next(n for n in zf.namelist() if n.lower().endswith(".xlsx"))
        wb = openpyxl.load_workbook(io.BytesIO(zf.read(xlsx_name)), read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()

    header = rows[8]
    date_cols = [(j, v.date() if isinstance(v, datetime) else v) for j, v in enumerate(header) if hasattr(v, "year")]
    r_srbi = next(r for r in rows if any(isinstance(x, str) and "i.a.6 sekuritas rupiah bank indonesia" in x.lower() for x in r[:3]))
    r_rr = next(r for r in rows if any(isinstance(x, str) and "i.a.4. reverse repo sbn" in x.lower() for x in r[:3]))

    def to_t(r: tuple, c: int) -> float | None:
        if c >= len(r) or r[c] is None:
            return None
        try:
            return float(r[c]) / 1000.0
        except (TypeError, ValueError):
            return None

    daily = pl.DataFrame(
        [
            {
                "date": dt,
                "year_month": dt.strftime("%Y-%m"),
                "srbi_idr_t": to_t(r_srbi, col),
                "rr_sbn_idr_t": to_t(r_rr, col),
            }
            for col, dt in date_cols
            if dt <= CUTOFF
        ]
    ).sort("date")

    monthly = (
        daily.group_by("year_month", maintain_order=True)
        .agg(pl.all().last())
        .sort("date")
        .with_columns(
            pl.col("srbi_idr_t").fill_null(0.0).diff().round(3).alias("d_srbi_idr_t"),
            pl.col("srbi_idr_t").round(3),
            pl.col("rr_sbn_idr_t").round(3),
        )
        .select("year_month", "srbi_idr_t", "d_srbi_idr_t", "rr_sbn_idr_t")
    )
    return monthly


def _load_ihsg_and_fx() -> tuple[pl.DataFrame, pl.DataFrame]:
    jkse = json.loads(YAHOO_JKSE_PATH.read_text())["chart"]["result"][0]
    ts = jkse["timestamp"]
    closes = jkse["indicators"]["quote"][0]["close"]
    ihsg = (
        pl.DataFrame(
            [
                {"date": datetime.fromtimestamp(t, tz=WIB).date(), "ihsg_close": float(c)}
                for t, c in zip(ts, closes, strict=True)
                if c is not None and c > 0
            ]
        )
        .filter(pl.col("date") <= CUTOFF)
        .unique(subset=["date"], keep="last")
        .sort("date")
    )

    fx_raw = json.loads(FX_PATH.read_text())["rates"]
    fx = (
        pl.DataFrame(
            [
                {"date": date.fromisoformat(d_str), "usdidr": float(vals["IDR"])}
                for d_str, vals in fx_raw.items()
                if "IDR" in vals and vals["IDR"] is not None
            ]
        )
        .filter(pl.col("date") <= CUTOFF)
        .sort("date")
    )
    return ihsg, fx


def _load_seki_bop_quarterly() -> pl.DataFrame:
    """Parse BI SEKI Table V.7 quarterly BOP portfolio flows (2024-Q3..2026-Q3) + annual 2021-2023."""
    with pdfplumber.open(BI_DIR / "seki_tabel5_7.pdf") as pdf:
        p1_txt = pdf.pages[0].extract_text() or ""
        p2_txt = pdf.pages[1].extract_text() or ""

    def _parse_bop_num(tok: str) -> float:
        tok = tok.strip()
        neg = tok.startswith("(") and tok.endswith(")")
        val = float(tok.strip("()").replace(".", "").replace(",", "."))
        return -val if neg else val

    def _find_bop_nums(txt: str, pat: str) -> list[float]:
        for line in txt.splitlines():
            if re.search(pat, line):
                cleaned = re.sub(r"^\s*\d+\s+(?:\d+[.)]|[A-Z]\.)\s*[A-Za-z\s]+", "", line)
                cleaned = re.sub(r"(?:\d+[.)]|[A-Z]\.)\s*[A-Za-z\s]+\d+\s*$", "", cleaned)
                tokens = re.findall(r"\(\d[\d.]*\)|-?\d[\d.]*", cleaned)
                return [_parse_bop_num(t) for t in tokens]
        raise ValueError(f"Pattern {pat} not found in TABEL5_7")

    # Page 1 cols: [2019, 2020, 2021, 2022, 2023, 2024_Q3, 2024_Q4, 2024]
    p1_cb = _find_bop_nums(p1_txt, r"1\)\s*Bank Sentral")
    p1_gov = _find_bop_nums(p1_txt, r"2\)\s*Pemerintah")
    p1_gov_idr = _find_bop_nums(p1_txt, r"^\s*24\s+1\.\s*Dalam Rupiah")
    p1_peq = _find_bop_nums(p1_txt, r"^\s*18\s+A\.\s*Modal Ekuitas")

    # Page 2 cols: [2025_Q1, 2025_Q2, 2025_Q3, 2025_Q4, 2025, 2026_Q1, 2026_Q2, 2026_Q3]
    p2_cb = _find_bop_nums(p2_txt, r"1\)\s*Central Bank")
    p2_gov = _find_bop_nums(p2_txt, r"2\)\s*Government")
    p2_gov_idr = _find_bop_nums(p2_txt, r"1\.\s*Denominated In Rupiah\s+24\s*$")
    p2_peq = _find_bop_nums(p2_txt, r"A\.\s*Equity Capital\s+18\s*$")

    rows = [
        ("2021", "annual", p1_cb[2], p1_gov[2], p1_gov_idr[2], p1_peq[2]),
        ("2022", "annual", p1_cb[3], p1_gov[3], p1_gov_idr[3], p1_peq[3]),
        ("2023", "annual", p1_cb[4], p1_gov[4], p1_gov_idr[4], p1_peq[4]),
        (
            "2024-H1",
            "half_year_derived",
            p1_cb[7] - p1_cb[5] - p1_cb[6],
            p1_gov[7] - p1_gov[5] - p1_gov[6],
            p1_gov_idr[7] - p1_gov_idr[5] - p1_gov_idr[6],
            p1_peq[7] - p1_peq[5] - p1_peq[6],
        ),
        ("2024-Q3", "quarterly", p1_cb[5], p1_gov[5], p1_gov_idr[5], p1_peq[5]),
        ("2024-Q4", "quarterly", p1_cb[6], p1_gov[6], p1_gov_idr[6], p1_peq[6]),
        ("2025-Q1", "quarterly", p2_cb[0], p2_gov[0], p2_gov_idr[0], p2_peq[0]),
        ("2025-Q2", "quarterly", p2_cb[1], p2_gov[1], p2_gov_idr[1], p2_peq[1]),
        ("2025-Q3", "quarterly", p2_cb[2], p2_gov[2], p2_gov_idr[2], p2_peq[2]),
        ("2025-Q4", "quarterly", p2_cb[3], p2_gov[3], p2_gov_idr[3], p2_peq[3]),
        ("2026-Q1", "quarterly", p2_cb[5], p2_gov[5], p2_gov_idr[5], p2_peq[5]),
        ("2026-Q2", "quarterly", p2_cb[6], p2_gov[6], p2_gov_idr[6], p2_peq[6]),
        ("2026-Q3", "quarterly", p2_cb[7], p2_gov[7], p2_gov_idr[7], p2_peq[7]),
    ]
    return pl.DataFrame(
        [
            {
                "bop_period": per,
                "bop_granularity": gran,
                "bop_cb_debt_usd_m": float(cb),
                "bop_govt_debt_usd_m": float(gov),
                "bop_govt_idr_debt_usd_m": float(gov_idr),
                "bop_private_equity_usd_m": float(peq),
            }
            for per, gran, cb, gov, gov_idr, peq in rows
        ]
    )


def _fit_hmm_regimes(monthly: pl.DataFrame) -> tuple[pl.DataFrame, dict]:
    """Fit 2-state MarkovRegression on core 3M flow and 3-state MarkovRegression on all-equity 3M flow."""
    y_core = monthly["eq_core_flow_3m_t"].to_numpy()
    y_all = monthly["eq_flow_3m_t"].to_numpy()

    # 2-state Markov-switching model on core 3M flow (constant variance -> clean EM convergence)
    res2 = MarkovRegression(y_core, k_regimes=2, trend="c", switching_variance=False).fit(disp=False, search_reps=25)
    p2 = dict(zip(res2.model.param_names, res2.params, strict=True))
    means2 = [float(p2[f"const[{i}]"]) for i in range(2)]
    order2 = np.argsort(means2)  # [0]=Outflow, [1]=Inflow
    idx_out2, idx_in2 = int(order2[0]), int(order2[1])

    probs2 = res2.smoothed_marginal_probabilities
    p_in2 = probs2[:, idx_in2]
    p_out2 = probs2[:, idx_out2]
    reg2_labels = ["Inflow (HMM)" if p >= 0.5 else "Outflow (HMM)" for p in p_in2]

    trans2 = res2.regime_transition[..., 0]  # shape (2, 2) where [i, j] = P(S_t = i | S_{t-1} = j)
    durs2 = res2.expected_durations

    # 3-state Markov-switching model on all-equity 3M flow
    res3 = MarkovRegression(y_all, k_regimes=3, trend="c", switching_variance=False).fit(disp=False, search_reps=30)
    p3 = dict(zip(res3.model.param_names, res3.params, strict=True))
    means3 = [float(p3[f"const[{i}]"]) for i in range(3)]
    order3 = np.argsort(means3)  # [0]=Outflow, [1]=Moderate, [2]=Crossing Surge
    idx_out3, idx_mid3, idx_srg3 = int(order3[0]), int(order3[1]), int(order3[2])

    probs3 = res3.smoothed_marginal_probabilities
    p_out3, p_mid3, p_srg3 = probs3[:, idx_out3], probs3[:, idx_mid3], probs3[:, idx_srg3]
    names3 = ["Outflow (HMM)", "Moderate Inflow (HMM)", "Crossing Surge (HMM)"]
    reg3_labels = [names3[int(np.argmax([a, b, c]))] for a, b, c in zip(p_out3, p_mid3, p_srg3, strict=True)]

    trans3 = res3.regime_transition[..., 0]
    durs3 = res3.expected_durations

    out = monthly.with_columns(
        pl.Series("hmm2_core_prob_inflow", [round(float(x), 4) for x in p_in2]),
        pl.Series("hmm2_core_prob_outflow", [round(float(x), 4) for x in p_out2]),
        pl.Series("hmm2_core_regime", reg2_labels),
        pl.Series("hmm3_all_prob_outflow", [round(float(x), 4) for x in p_out3]),
        pl.Series("hmm3_all_prob_moderate", [round(float(x), 4) for x in p_mid3]),
        pl.Series("hmm3_all_prob_surge", [round(float(x), 4) for x in p_srg3]),
        pl.Series("hmm3_all_regime", reg3_labels),
    )

    hmm_meta = {
        "hmm2_core": {
            "aic": round(float(res2.aic), 2),
            "bic": round(float(res2.bic), 2),
            "sigma": round(float(np.sqrt(p2["sigma2"])), 2),
            "states": [
                {"label": "Outflow (HMM)", "orig_idx": idx_out2, "mean_3m_t": round(means2[idx_out2], 2), "expected_dur": round(float(durs2[idx_out2]), 2)},
                {"label": "Inflow (HMM)", "orig_idx": idx_in2, "mean_3m_t": round(means2[idx_in2], 2), "expected_dur": round(float(durs2[idx_in2]), 2)},
            ],
            "trans_mat": trans2,
        },
        "hmm3_all": {
            "aic": round(float(res3.aic), 2),
            "bic": round(float(res3.bic), 2),
            "sigma": round(float(np.sqrt(p3["sigma2"])), 2),
            "states": [
                {"label": "Outflow (HMM)", "orig_idx": idx_out3, "mean_3m_t": round(means3[idx_out3], 2), "expected_dur": round(float(durs3[idx_out3]), 2)},
                {"label": "Moderate Inflow (HMM)", "orig_idx": idx_mid3, "mean_3m_t": round(means3[idx_mid3], 2), "expected_dur": round(float(durs3[idx_mid3]), 2)},
                {"label": "Crossing Surge (HMM)", "orig_idx": idx_srg3, "mean_3m_t": round(means3[idx_srg3], 2), "expected_dur": round(float(durs3[idx_srg3]), 2)},
            ],
            "trans_mat": trans3,
        },
    }
    return out, hmm_meta


def _empirical_spell_durations(seq: list[str], states: list[str]) -> dict[str, float]:
    spells: dict[str, list[int]] = {s: [] for s in states}
    if not seq:
        return {s: 0.0 for s in states}
    cur = seq[0]
    run = 1
    for s in seq[1:]:
        if s == cur:
            run += 1
        else:
            spells[cur].append(run)
            cur = s
            run = 1
    spells[cur].append(run)
    return {s: (round(float(np.mean(spells[s])), 2) if spells[s] else 0.0) for s in states}


def _nw_mean_se(vals: np.ndarray, maxlags: int = 3) -> tuple[float, float, float]:
    """Newey-West HAC mean, SE, and t-stat for a 1D sample."""
    v = vals[~np.isnan(vals)]
    if len(v) < 3:
        return (round(float(np.mean(v)), 3) if len(v) else np.nan, np.nan, np.nan)
    fit = sm.OLS(v, np.ones((len(v), 1))).fit(cov_type="HAC", cov_kwds={"maxlags": min(maxlags, len(v) - 1)})
    return round(float(fit.params[0]), 3), round(float(fit.bse[0]), 3), round(float(fit.tvalues[0]), 2)


def _build_regime_transitions(monthly: pl.DataFrame, hmm_meta: dict) -> pl.DataFrame:
    """Build empirical transition matrices, expected/empirical durations, and per-regime cross-asset + forward return stats."""
    rows: list[dict] = []

    models_spec = [
        ("Threshold Core 3M (±Rp 10T)", "core_thresh_regime", ["Outflow", "Neutral", "Inflow"], None),
        ("Threshold All 3M (±Rp 15T)", "thresh_regime", ["Outflow", "Neutral", "Inflow"], None),
        ("HMM 2-State (Core 3M)", "hmm2_core_regime", ["Outflow (HMM)", "Inflow (HMM)"], hmm_meta["hmm2_core"]),
        ("HMM 3-State (All 3M)", "hmm3_all_regime", ["Outflow (HMM)", "Moderate Inflow (HMM)", "Crossing Surge (HMM)"], hmm_meta["hmm3_all"]),
    ]

    for model_name, col, states, hmeta in models_spec:
        seq = monthly[col].to_list()
        emp_durs = _empirical_spell_durations(seq, states)

        # Lookup model-implied expected duration and transition probabilities if HMM
        hmm_dur_map = {}
        hmm_mean_map = {}
        hmm_trans_lookup = {}
        if hmeta is not None:
            for st in hmeta["states"]:
                hmm_dur_map[st["label"]] = st["expected_dur"]
                hmm_mean_map[st["label"]] = st["mean_3m_t"]
            mat = hmeta["trans_mat"]
            for s_from in hmeta["states"]:
                for s_to in hmeta["states"]:
                    # statsmodels trans_mat[to_idx, from_idx] = P(S_t = to | S_{t-1} = from)
                    hmm_trans_lookup[(s_from["label"], s_to["label"])] = round(
                        float(mat[s_to["orig_idx"], s_from["orig_idx"]]) * 100.0, 2
                    )

        # Compute per-regime summary stats
        reg_stats: dict[str, dict] = {}
        for st in states:
            sub = monthly.filter(pl.col(col) == st)
            n_m = sub.height
            fx_arr = sub["usdidr_ret_1m_pct"].drop_nulls().to_numpy()
            sbn_arr = sub["sbn_flow_idr_t"].drop_nulls().to_numpy()
            f1_arr = sub["ihsg_fwd_1m_pct"].drop_nulls().to_numpy()
            f3_arr = sub["ihsg_fwd_3m_pct"].drop_nulls().to_numpy()

            f1_m, f1_se, _ = _nw_mean_se(f1_arr, maxlags=1)
            f3_m, f3_se, _ = _nw_mean_se(f3_arr, maxlags=3)
            _, f1_lo, f1_hi = bootstrap_ci(f1_arr, n=2000, seed=7) if len(f1_arr) >= 3 else (np.nan, np.nan, np.nan)
            _, f3_lo, f3_hi = bootstrap_ci(f3_arr, n=2000, seed=7) if len(f3_arr) >= 3 else (np.nan, np.nan, np.nan)

            reg_stats[st] = {
                "n_months_in_from": n_m,
                "share_of_months_pct": round(100.0 * n_m / len(seq), 1),
                "avg_empirical_duration_m": emp_durs[st],
                "hmm_expected_duration_m": hmm_dur_map.get(st),
                "hmm_state_mean_3m_t": hmm_mean_map.get(st),
                "mean_eq_flow_1m_t": round(float(sub["eq_flow_idr_t"].mean()), 2) if n_m else None,
                "mean_core_flow_1m_t": round(float(sub["eq_core_flow_idr_t"].mean()), 2) if n_m else None,
                "mean_sbn_flow_1m_t": round(float(np.mean(sbn_arr)), 2) if len(sbn_arr) else None,
                "mean_usdidr_1m_pct": round(float(np.mean(fx_arr)), 3) if len(fx_arr) else None,
                "mean_ihsg_fwd_1m_pct": f1_m if not np.isnan(f1_m) else None,
                "nw_se_ihsg_fwd_1m_pct": f1_se if not np.isnan(f1_se) else None,
                "boot95_lo_1m_pct": round(f1_lo, 2) if not np.isnan(f1_lo) else None,
                "boot95_hi_1m_pct": round(f1_hi, 2) if not np.isnan(f1_hi) else None,
                "mean_ihsg_fwd_3m_pct": f3_m if not np.isnan(f3_m) else None,
                "nw_se_ihsg_fwd_3m_pct": f3_se if not np.isnan(f3_se) else None,
                "boot95_lo_3m_pct": round(f3_lo, 2) if not np.isnan(f3_lo) else None,
                "boot95_hi_3m_pct": round(f3_hi, 2) if not np.isnan(f3_hi) else None,
            }

        # Build empirical transition counts & probabilities
        counts: dict[tuple[str, str], int] = {(a, b): 0 for a in states for b in states}
        row_totals: dict[str, int] = {a: 0 for a in states}
        for a, b in zip(seq[:-1], seq[1:], strict=True):
            counts[(a, b)] += 1
            row_totals[a] += 1

        for s_from in states:
            for s_to in states:
                cnt = counts[(s_from, s_to)]
                tot = row_totals[s_from]
                emp_p = round(100.0 * cnt / tot, 2) if tot > 0 else 0.0
                rows.append(
                    {
                        "model": model_name,
                        "from_regime": s_from,
                        "to_regime": s_to,
                        "transition_count": cnt,
                        "from_transitions_total": tot,
                        "empirical_prob_pct": emp_p,
                        "hmm_prob_pct": hmm_trans_lookup.get((s_from, s_to)),
                        **reg_stats[s_from],
                    }
                )

    return pl.DataFrame(rows)


def _build_concentration_and_top_movers(panel: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Compute monthly concentration (Top-10 share, HHI, Banks share) and stock-level cumulative movers."""
    sub = panel.filter((pl.col("date") >= WINDOW_START) & pl.col("flow_idr_t").is_not_null())

    # Monthly concentration
    conc_rows: list[dict] = []
    for (ym, dt), grp in sub.group_by(["year_month", "date"], maintain_order=True):
        codes = grp["code"].to_list()
        f = grp["flow_idr_t"].to_numpy()
        is_cross = grp["is_crossing"].to_numpy()
        sectors = grp["macro_sector"].to_list()

        af = np.abs(f)
        tot_af = float(af.sum())
        order = np.argsort(af)[::-1]
        top1_i = int(order[0])
        top5_sh = float(af[order[:5]].sum() / tot_af * 100.0) if tot_af > 0 else 0.0
        top10_sh = float(af[order[:10]].sum() / tot_af * 100.0) if tot_af > 0 else 0.0
        top20_sh = float(af[order[:20]].sum() / tot_af * 100.0) if tot_af > 0 else 0.0
        hhi_all = float(10000.0 * np.sum((af / tot_af) ** 2)) if tot_af > 0 else 0.0

        # Core (ex-crossings) concentration
        core_mask = ~is_cross
        f_core = f[core_mask]
        af_core = np.abs(f_core)
        tot_af_core = float(af_core.sum())
        core_order = np.argsort(af_core)[::-1]
        core_top10_sh = float(af_core[core_order[:10]].sum() / tot_af_core * 100.0) if tot_af_core > 0 else 0.0
        hhi_core = float(10000.0 * np.sum((af_core / tot_af_core) ** 2)) if tot_af_core > 0 else 0.0

        # Banks share
        bank_mask = np.array([s == "Banks" for s in sectors])
        banks_net = float(f[bank_mask].sum())
        banks_abs = float(af[bank_mask].sum())

        conc_rows.append(
            {
                "year_month": ym,
                "date": dt,
                "n_flow_stocks": int(len(f)),
                "net_flow_idr_t": round(float(f.sum()), 3),
                "gross_abs_flow_idr_t": round(tot_af, 3),
                "core_net_flow_idr_t": round(float(f_core.sum()), 3),
                "core_gross_abs_flow_idr_t": round(tot_af_core, 3),
                "top1_code": codes[top1_i],
                "top1_flow_idr_t": round(float(f[top1_i]), 3),
                "top1_abs_share_pct": round(float(af[top1_i] / tot_af * 100.0), 2) if tot_af > 0 else 0.0,
                "top5_abs_share_pct": round(top5_sh, 2),
                "top10_abs_share_pct": round(top10_sh, 2),
                "top20_abs_share_pct": round(top20_sh, 2),
                "core_top10_abs_share_pct": round(core_top10_sh, 2),
                "hhi_abs_flow": round(hhi_all, 1),
                "effective_n_stocks": round(10000.0 / hhi_all, 1) if hhi_all > 0 else None,
                "core_hhi_abs_flow": round(hhi_core, 1),
                "core_effective_n_stocks": round(10000.0 / hhi_core, 1) if hhi_core > 0 else None,
                "banks_net_flow_idr_t": round(banks_net, 3),
                "banks_abs_share_pct": round(banks_abs / tot_af * 100.0, 2) if tot_af > 0 else 0.0,
            }
        )
    conc_df = pl.DataFrame(conc_rows).sort("date")

    # Stock-level cumulative movers (top 100 by cumulative absolute flow)
    total_market_abs = float(sub["flow_idr_t"].abs().sum())
    stocks_df = (
        sub.sort("date")
        .group_by("code")
        .agg(
            pl.col("issuer").last().alias("issuer"),
            pl.col("ksei_sector").last().alias("ksei_sector"),
            pl.col("macro_sector").last().alias("macro_sector"),
            pl.len().alias("n_months"),
            pl.col("flow_idr_t").sum().round(3).alias("cum_net_flow_idr_t"),
            pl.when(~pl.col("is_crossing")).then(pl.col("flow_idr_t")).otherwise(0.0).sum().round(3).alias("cum_core_flow_idr_t"),
            pl.col("flow_idr_t").abs().sum().round(3).alias("cum_abs_flow_idr_t"),
            pl.col("is_crossing").sum().cast(pl.Int64).alias("n_crossing_months"),
            pl.col("flow_idr_t").max().round(3).alias("max_monthly_inflow_idr_t"),
            pl.col("flow_idr_t").min().round(3).alias("max_monthly_outflow_idr_t"),
            (pl.col("f_pct").first() * 100.0).round(2).alias("start_foreign_pct"),
            (pl.col("f_pct").last() * 100.0).round(2).alias("end_foreign_pct"),
            (pl.col("mcap_idr").last() / 1e12).round(2).alias("end_mcap_idr_t"),
            (pl.col("foreign_val_idr").last() / 1e12).round(2).alias("end_foreign_val_idr_t"),
        )
        .with_columns(
            (pl.col("cum_abs_flow_idr_t") / total_market_abs * 100.0).round(3).alias("share_of_market_abs_flow_pct")
        )
        .sort("cum_abs_flow_idr_t", descending=True)
        .head(100)
        .with_row_index("rank_abs_flow", offset=1)
    )
    return conc_df, stocks_df


def _build_cross_asset_quarterly(monthly: pl.DataFrame, bop_df: pl.DataFrame) -> pl.DataFrame:
    """Aggregate monthly equity/SBN/SRBI/FX/IHSG by quarter and align BI SEKI Table V.7 BOP flows."""
    q_m = (
        monthly.with_columns(
            (
                pl.col("year").cast(pl.String)
                + "-Q"
                + (((pl.col("date").dt.month() - 1) // 3) + 1).cast(pl.String)
            ).alias("quarter")
        )
        .sort("date")
        .group_by("quarter", maintain_order=True)
        .agg(
            pl.col("date").max().alias("period_end"),
            pl.len().alias("n_months"),
            pl.col("eq_flow_idr_t").sum().round(2).alias("eq_flow_idr_t"),
            pl.col("eq_core_flow_idr_t").sum().round(2).alias("eq_core_flow_idr_t"),
            pl.col("sbn_flow_idr_t").sum().round(2).alias("sbn_flow_idr_t"),
            pl.col("d_srbi_idr_t").sum().round(2).alias("d_srbi_idr_t"),
            pl.col("srbi_idr_t").last().round(2).alias("srbi_end_idr_t"),
            pl.col("usdidr").first().round(2).alias("usdidr_start"),
            pl.col("usdidr").last().round(2).alias("usdidr_end"),
            pl.col("usdidr").mean().round(2).alias("usdidr_avg"),
            pl.col("ihsg_close").first().round(2).alias("ihsg_start"),
            pl.col("ihsg_close").last().round(2).alias("ihsg_end"),
            pl.col("eq_flow_idr_t").sum().alias("_raw_eq"),
            pl.col("eq_core_flow_idr_t").sum().alias("_raw_core"),
            pl.col("sbn_flow_idr_t").sum().alias("_raw_sbn"),
            (((1.0 + pl.col("ihsg_ret_1m_pct") / 100.0).product() - 1.0) * 100.0).round(2).alias("ihsg_q_ret_pct"),
            (((1.0 + pl.col("usdidr_ret_1m_pct") / 100.0).product() - 1.0) * 100.0).round(2).alias("usdidr_q_chg_pct"),
        )
        .with_columns(
            (pl.col("_raw_eq") * 1e6 / pl.col("usdidr_avg")).round(1).alias("eq_flow_usd_m_est"),
            (pl.col("_raw_core") * 1e6 / pl.col("usdidr_avg")).round(1).alias("eq_core_flow_usd_m_est"),
            (pl.col("_raw_sbn") * 1e6 / pl.col("usdidr_avg")).round(1).alias("sbn_flow_usd_m_est"),
        )
        .drop("_raw_eq", "_raw_core", "_raw_sbn")
        .join(bop_df, left_on="quarter", right_on="bop_period", how="left")
        .sort("period_end")
    )
    return q_m


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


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
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def _render_hero_png(monthly: pl.DataFrame, conc: pl.DataFrame, hmm_meta: dict) -> None:
    """Render 1200x630 social/OG hero PNG in the delomite.com palette."""
    HERO_PATH.parent.mkdir(parents=True, exist_ok=True)
    scale = 2
    w, h = 1200 * scale, 630 * scale

    bg = _hex_to_rgb(BG)
    panel = _hex_to_rgb(PANEL)
    grid_c = _hex_to_rgb(GRID)
    gold = _hex_to_rgb(GOLD)
    teal = _hex_to_rgb(TEAL)
    green = _hex_to_rgb(GREEN)
    red = _hex_to_rgb(RED)
    text_c = _hex_to_rgb(TEXT)
    muted_c = _hex_to_rgb(GREY)

    img = Image.new("RGBA", (w, h), bg + (255,))
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _load_mono_font(31 * scale, bold=True)
    f_sub = _load_mono_font(14 * scale, bold=False)
    f_tag = _load_mono_font(12 * scale, bold=True)
    f_axis = _load_mono_font(11 * scale, bold=False)
    f_label = _load_mono_font(12 * scale, bold=True)
    f_kpi_v = _load_mono_font(21 * scale, bold=True)
    f_kpi_l = _load_mono_font(11 * scale, bold=False)
    f_foot = _load_mono_font(10 * scale, bold=False)

    draw.rectangle([0, 0, w, 5 * scale], fill=gold + (255,))
    draw.text((52 * scale, 24 * scale), "DELOMITE RESEARCH · STUDY 7 · IDX EQUITIES & CROSS-ASSET", fill=gold + (255,), font=f_tag)
    draw.text((52 * scale, 48 * scale), "Foreign Flow Regimes on the IDX", fill=text_c + (255,), font=f_title)
    draw.text(
        (52 * scale, 92 * scale),
        "Split-adjusted KSEI equity flows (2021–Nov 2026, n=71 mos) · Markov regimes, SBN/SRBI & USD/IDR",
        fill=muted_c + (255,),
        font=f_sub,
    )

    px0, py0 = 88 * scale, 138 * scale
    px1, py1 = 1090 * scale, 462 * scale
    draw.rounded_rectangle(
        [px0 - 20 * scale, py0 - 14 * scale, px1 + 58 * scale, py1 + 38 * scale],
        radius=8 * scale,
        fill=panel + (255,),
        outline=grid_c + (255,),
        width=scale,
    )

    dates = monthly["date"].to_list()
    cum_core = monthly["eq_core_cum_flow_idr_t"].to_list()
    cum_sbn = monthly["sbn_cum_flow_idr_t"].to_list()
    hmm_reg = monthly["hmm2_core_regime"].to_list()
    n_obs = len(dates)

    all_y = cum_core + cum_sbn
    y_min = min(-160.0, float(np.floor(min(all_y) / 80.0) * 80.0))
    y_max = max(280.0, float(np.ceil((max(all_y) + 40.0) / 80.0) * 80.0))

    def _x(i: int) -> float:
        return px0 + (i / max(n_obs - 1, 1)) * (px1 - px0)

    def _y(v: float) -> float:
        return py1 - ((v - y_min) / (y_max - y_min)) * (py1 - py0)

    # Shade Outflow (HMM) regimes softly in red, Inflow (HMM) in green
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for i, r_lbl in enumerate(hmm_reg):
        x_a = _x(max(0, i)) - (0.5 * (px1 - px0) / max(n_obs - 1, 1) if i > 0 else 0)
        x_b = _x(min(n_obs - 1, i)) + (0.5 * (px1 - px0) / max(n_obs - 1, 1) if i < n_obs - 1 else 0)
        x_a = max(px0, x_a)
        x_b = min(px1, x_b)
        col = red + (28,) if "Outflow" in r_lbl else green + (18,)
        odraw.rectangle([x_a, py0, x_b, py1], fill=col)
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    # Gridlines
    step = 80
    for yv in range(int(y_min), int(y_max) + 1, step):
        yy = _y(float(yv))
        if py0 <= yy <= py1:
            w_line = 2 * scale if yv == 0 else scale
            c_line = muted_c + (160,) if yv == 0 else grid_c + (220,)
            draw.line([(px0, yy), (px1, yy)], fill=c_line, width=w_line)
            draw.text((px0 - 62 * scale, yy - 7 * scale), f"{yv:+d}T", fill=muted_c + (255,), font=f_axis)

    # Year ticks
    seen_y: set[int] = set()
    for i, d in enumerate(dates):
        if d.year not in seen_y:
            seen_y.add(d.year)
            xx = _x(i)
            draw.line([(xx, py0), (xx, py1)], fill=grid_c + (140,), width=scale)
            draw.text((xx - 12 * scale, py1 + 10 * scale), str(d.year), fill=muted_c + (255,), font=f_axis)

    pts_core = [(_x(i), _y(v)) for i, v in enumerate(cum_core)]
    pts_sbn = [(_x(i), _y(v)) for i, v in enumerate(cum_sbn)]
    draw.line(pts_sbn, fill=teal + (220,), width=int(2.4 * scale), joint="curve")
    draw.line(pts_core, fill=gold + (255,), width=int(3.2 * scale), joint="curve")

    draw.text(
        (px0 + 14 * scale, py0 + 8 * scale),
        "— IDX Core Equity Foreign Flow (cum. Rp T)    — DJPPR SBN Foreign Flow (cum. Rp T)    [Shading: 2-state HMM Outflow vs Inflow]",
        fill=text_c + (235,),
        font=f_label,
    )

    # KPI cards
    ar1_3m = float(np.corrcoef(monthly["eq_core_flow_3m_t"].to_numpy()[:-1], monthly["eq_core_flow_3m_t"].to_numpy()[1:])[0, 1])
    c_fx, _ = scipy_stats.pearsonr(monthly["eq_flow_idr_t"].to_numpy(), monthly["usdidr_ret_1m_pct"].to_numpy())
    med_top10 = float(conc["top10_abs_share_pct"].median())
    durs = {s["label"]: s["expected_dur"] for s in hmm_meta["hmm2_core"]["states"]}

    kpis = [
        (f"{ar1_3m:+.2f}", "3M core flow AR(1) persistence", gold),
        (f"{durs['Inflow (HMM)']:.1f} / {durs['Outflow (HMM)']:.1f}m", "HMM Inflow vs Outflow duration", green),
        (f"{c_fx:+.2f}", "Corr(Equity flow, ΔUSD/IDR)", red),
        (f"{med_top10:.1f}%", "Median Top-10 stock abs flow share", teal),
    ]
    card_y0, card_y1 = 520 * scale, 590 * scale
    card_w = 264 * scale
    gap = 14 * scale
    for i, (val_s, desc_s, col) in enumerate(kpis):
        cx0 = 52 * scale + i * (card_w + gap)
        cx1 = cx0 + card_w
        draw.rounded_rectangle([cx0, card_y0, cx1, card_y1], radius=6 * scale, fill=panel + (255,), outline=grid_c + (255,), width=scale)
        draw.text((cx0 + 14 * scale, card_y0 + 10 * scale), val_s, fill=col + (255,), font=f_kpi_v)
        draw.text((cx0 + 14 * scale, card_y0 + 44 * scale), desc_s, fill=muted_c + (255,), font=f_kpi_l)

    draw.text(
        (52 * scale, 604 * scale),
        f"Source: PT KSEI (BalanceposEfek, 72 mos), DJPPR SBN, BI MonOps & SEKI V.7, Yahoo ^JKSE, Frankfurter FX · Data as of {CUTOFF.isoformat()}",
        fill=muted_c + (255,),
        font=f_foot,
    )

    out = img.convert("RGB").resize((1200, 630), Image.Resampling.LANCZOS)
    out.save(HERO_PATH, format="PNG", optimize=True)


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull 2027-01-08-idx-foreign-flow-regimes` first.")

    panel, _stat = _load_ksei_equity_panel()
    sbn_m = _load_djppr_sbn_monthly()
    monops_m = _load_bi_monops_monthly()
    ihsg_d, fx_d = _load_ihsg_and_fx()
    bop_df = _load_seki_bop_quarterly()

    # Aggregate KSEI monthly equity holdings and flows (2020-12 baseline + 2021-01..2026-11)
    eq_m_all = (
        panel.group_by(["year_month", "date"])
        .agg(
            pl.len().alias("n_idx_stocks"),
            (pl.col("mcap_idr").sum() / 1e12).alias("idx_mcap_idr_t"),
            (pl.col("foreign_val_idr").sum() / 1e12).alias("eq_foreign_val_idr_t"),
            (pl.col("foreign_total").sum().cast(pl.Float64) / pl.col("sec_num").sum().cast(pl.Float64) * 100.0).alias(
                "eq_foreign_share_issued_pct"
            ),
            (pl.col("foreign_total").sum().cast(pl.Float64) / pl.col("tot_scr").sum().cast(pl.Float64) * 100.0).alias(
                "eq_foreign_share_scripless_pct"
            ),
            pl.col("flow_idr_t").fill_null(0.0).sum().alias("eq_flow_idr_t"),
            pl.when(~pl.col("is_crossing")).then(pl.col("flow_idr_t")).otherwise(0.0).fill_null(0.0).sum().alias(
                "eq_core_flow_idr_t"
            ),
            pl.col("flow_idr_t").fill_null(0.0).abs().sum().alias("eq_gross_abs_flow_idr_t"),
            pl.when(~pl.col("is_crossing")).then(pl.col("flow_idr_t")).otherwise(0.0).fill_null(0.0).abs().sum().alias(
                "eq_core_gross_abs_flow_idr_t"
            ),
        )
        .sort("date")
    )

    # Align IHSG & FX onto the 72 KSEI month-end dates (2020-12..2026-11), compute returns & forward returns
    joined_72 = (
        eq_m_all.join(sbn_m, on="year_month", how="left")
        .join(monops_m, on="year_month", how="left")
        .join_asof(ihsg_d, on="date", strategy="backward")
        .join_asof(fx_d, on="date", strategy="backward")
        .sort("date")
        .with_columns(
            (pl.col("eq_flow_idr_t") - pl.col("eq_core_flow_idr_t")).alias("eq_crossing_flow_idr_t"),
            (pl.col("eq_foreign_val_idr_t") / pl.col("idx_mcap_idr_t") * 100.0).alias("eq_foreign_share_mcap_pct"),
            (pl.col("ihsg_close").pct_change() * 100.0).alias("ihsg_ret_1m_pct"),
            ((pl.col("ihsg_close") / pl.col("ihsg_close").shift(3) - 1.0) * 100.0).alias("ihsg_ret_3m_pct"),
            ((pl.col("ihsg_close").shift(-1) / pl.col("ihsg_close") - 1.0) * 100.0).alias("ihsg_fwd_1m_pct"),
            ((pl.col("ihsg_close").shift(-3) / pl.col("ihsg_close") - 1.0) * 100.0).alias("ihsg_fwd_3m_pct"),
            ((pl.col("ihsg_close").shift(-6) / pl.col("ihsg_close") - 1.0) * 100.0).alias("ihsg_fwd_6m_pct"),
            (pl.col("usdidr").pct_change() * 100.0).alias("usdidr_ret_1m_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(3) - 1.0) * 100.0).alias("usdidr_ret_3m_pct"),
        )
    )

    # Slice to the 71 analysis flow months (2021-01 .. 2026-11)
    monthly = (
        joined_72.filter(pl.col("date") >= WINDOW_START)
        .sort("date")
        .with_columns(
            pl.col("date").dt.year().alias("year"),
            pl.col("eq_flow_idr_t").rolling_sum(3, min_samples=1).alias("eq_flow_3m_t"),
            pl.col("eq_flow_idr_t").rolling_sum(6, min_samples=1).alias("eq_flow_6m_t"),
            pl.col("eq_flow_idr_t").cum_sum().alias("eq_cum_flow_idr_t"),
            pl.col("eq_core_flow_idr_t").rolling_sum(3, min_samples=1).alias("eq_core_flow_3m_t"),
            pl.col("eq_core_flow_idr_t").rolling_sum(6, min_samples=1).alias("eq_core_flow_6m_t"),
            pl.col("eq_core_flow_idr_t").cum_sum().alias("eq_core_cum_flow_idr_t"),
            pl.col("sbn_flow_idr_t").rolling_sum(3, min_samples=1).alias("sbn_flow_3m_t"),
            pl.col("sbn_flow_idr_t").cum_sum().alias("sbn_cum_flow_idr_t"),
            (pl.col("eq_flow_idr_t") / pl.col("idx_mcap_idr_t") * 100.0).alias("eq_flow_pct_mcap"),
            (pl.col("eq_core_flow_idr_t") / pl.col("idx_mcap_idr_t") * 100.0).alias("eq_core_flow_pct_mcap"),
        )
        .with_columns(
            pl.when(pl.col("eq_flow_3m_t") > THRESH_ALL_3M)
            .then(pl.lit("Inflow"))
            .when(pl.col("eq_flow_3m_t") < -THRESH_ALL_3M)
            .then(pl.lit("Outflow"))
            .otherwise(pl.lit("Neutral"))
            .alias("thresh_regime"),
            pl.when(pl.col("eq_core_flow_3m_t") > THRESH_CORE_3M)
            .then(pl.lit("Inflow"))
            .when(pl.col("eq_core_flow_3m_t") < -THRESH_CORE_3M)
            .then(pl.lit("Outflow"))
            .otherwise(pl.lit("Neutral"))
            .alias("core_thresh_regime"),
        )
    )

    monthly, hmm_meta = _fit_hmm_regimes(monthly)

    # Round floats cleanly for frozen CSV/Parquet readability
    round3 = [
        "eq_flow_idr_t", "eq_core_flow_idr_t", "eq_crossing_flow_idr_t",
        "eq_flow_3m_t", "eq_flow_6m_t", "eq_cum_flow_idr_t",
        "eq_core_flow_3m_t", "eq_core_flow_6m_t", "eq_core_cum_flow_idr_t",
        "eq_gross_abs_flow_idr_t", "eq_core_gross_abs_flow_idr_t",
        "sbn_flow_idr_t", "sbn_flow_3m_t", "sbn_cum_flow_idr_t",
        "eq_flow_pct_mcap", "eq_core_flow_pct_mcap",
        "ihsg_ret_1m_pct", "ihsg_ret_3m_pct", "ihsg_fwd_1m_pct", "ihsg_fwd_3m_pct", "ihsg_fwd_6m_pct",
        "usdidr_ret_1m_pct", "usdidr_ret_3m_pct",
    ]
    round2 = [
        "idx_mcap_idr_t", "eq_foreign_val_idr_t", "eq_foreign_share_mcap_pct",
        "eq_foreign_share_issued_pct", "eq_foreign_share_scripless_pct",
        "sbn_foreign_idr_t", "sbn_total_idr_t", "sbn_foreign_pct",
        "ihsg_close", "usdidr",
    ]
    monthly = monthly.with_columns(
        *[pl.col(c).round(3) for c in round3],
        *[pl.col(c).round(2) for c in round2],
    )

    regime_transitions = _build_regime_transitions(monthly, hmm_meta)
    conc_df, top_movers_df = _build_concentration_and_top_movers(panel)
    cross_q_df = _build_cross_asset_quarterly(monthly, bop_df)

    # Quick diagnostic checks (persistence, Ljung-Box)
    c_1m = monthly["eq_core_flow_idr_t"].to_numpy()
    c_3m = monthly["eq_core_flow_3m_t"].to_numpy()
    lb_1m = acorr_ljungbox(c_1m, lags=[3, 6], return_df=True)
    ar1_core_1m = float(np.corrcoef(c_1m[:-1], c_1m[1:])[0, 1])
    ar1_core_3m = float(np.corrcoef(c_3m[:-1], c_3m[1:])[0, 1])

    notes = (
        f"71 monthly IDX equity flow observations (2021-01..2026-11 from 2020-12-30 baseline; "
        f"{monthly['n_idx_stocks'].min()}..{monthly['n_idx_stocks'].max()} active IDX equities). "
        "Daily IDX broker flow (S1) is Cloudflare-blocked, so flows use PT KSEI BalanceposEfek "
        "split-adjusted monthly ownership changes with a denominator-lag guard against KSEI sec_num "
        "reporting mismatches, and separately isolate 23 mega-crossings/lock-up dematerializations "
        "(eq_core_flow_idr_t). "
        f"Core 1M AR(1)={ar1_core_1m:+.3f} (Ljung-Box Q(3) p={lb_1m.loc[3, 'lb_pvalue']:.4f}); "
        f"Core 3M AR(1)={ar1_core_3m:+.3f}. "
        f"2-state HMM Core 3M AIC={hmm_meta['hmm2_core']['aic']}; 3-state HMM All 3M AIC={hmm_meta['hmm3_all']['aic']}."
    )

    fz = Freezer(
        HERE,
        slug="2027-01-08-idx-foreign-flow-regimes",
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

    fz.write(monthly, "monthly_flows", csv=True)
    fz.write(regime_transitions, "regime_transitions", csv=True)
    fz.write(conc_df, "concentration_monthly", csv=True)
    fz.write(top_movers_df, "top_movers_stocks", csv=True)
    fz.write(cross_q_df, "cross_asset_quarterly", csv=True)
    manifest_path = fz.finalize()

    _render_hero_png(monthly, conc_df, hmm_meta)

    print(f"Built {manifest_path}")
    print(f"Months: {monthly.height} ({monthly['year_month'].min()} -> {monthly['year_month'].max()})")
    print(f"Core 1M AR(1)={ar1_core_1m:+.3f} (LB Q(3) p={lb_1m.loc[3, 'lb_pvalue']:.4f}), 3M AR(1)={ar1_core_3m:+.3f}")
    print(f"HMM2 Core states: {hmm_meta['hmm2_core']['states']}")
    print(f"HMM3 All states: {hmm_meta['hmm3_all']['states']}")
    print(f"Hero PNG -> {HERO_PATH}")


if __name__ == "__main__":
    main()
