"""Offline build step for 2026-12-19-srbi-vs-sbn-carry.

Reads raw files from data/raw/ ONLY (zero network calls) and writes:
- data/frozen/srbi_auctions.{parquet,csv}
- data/frozen/bi_rate.{parquet,csv}
- data/frozen/daily_macro.{parquet,csv}
- data/frozen/carry_benchmarks.{parquet,csv}
- data/frozen/foreign_srbi_flows.{parquet,csv}
- data/frozen/srbi_monthly.{parquet,csv}
- data/frozen/manifest.json
- figures/hero.png (1200x630)
"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import openpyxl
import pdfplumber
import polars as pl
from PIL import Image, ImageDraw, ImageFont
from selectolax.lexbor import LexborHTMLParser

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2026-12-19-srbi-vs-sbn-carry"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2023, 9, 15)
WINDOW_END = date(2026, 11, 30)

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
    """Parse Indonesian or English date strings like '20 November 2026' or '2-Jan-26'."""
    if not text:
        return None
    # Take Indonesian part before '/' if bilingual
    part = text.split("/")[0].strip()
    part = re.sub(r"\([^)]*\)", "", part).strip()
    # Match 'DD Month YYYY' or 'DD-Mon-YY'
    m1 = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", part)
    if m1:
        d, mon_s, y = int(m1.group(1)), m1.group(2).lower(), int(m1.group(3))
        mon = MONTH_MAP.get(mon_s)
        if mon:
            return date(y, mon, d)
    m2 = re.search(r"(\d{1,2})[-/]([A-Za-z]+)[-/](\d{2,4})", part)
    if m2:
        d, mon_s, y_s = int(m2.group(1)), m2.group(2).lower(), m2.group(3)
        y = int(y_s) + (2000 if len(y_s) == 2 else 0)
        mon = MONTH_MAP.get(mon_s)
        if mon:
            return date(y, mon, d)
    # Fallback: try English part after '/'
    if "/" in text:
        eng = text.split("/", 1)[1].strip()
        m3 = re.search(r"([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})", eng)
        if m3:
            mon = MONTH_MAP.get(m3.group(1).lower())
            if mon:
                return date(int(m3.group(3)), mon, int(m3.group(2)))
    return None


def _parse_num_id(text: str | None) -> float | None:
    """Parse Indonesian or English number string (handles '10.582,00', '6,67833', '5.43%', '9 8,55')."""
    if text is None:
        return None
    s = re.sub(r"\s+", "", str(text)).replace("%", "").strip()
    if not s or s in {"-", "—", "N/A", "#N/A", "na"}:
        return None
    # If both '.' and ',' exist: '.' is thousands separator, ',' is decimal (Indonesian)
    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        # Indonesian decimal comma unless pattern like 1,234 (3 digits after comma and no decimals? No, BI uses 6,67833 or 550,00)
        if re.match(r"^-?\d{1,3}(,\d{3})+$", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    elif "." in s:
        # Careful: '10.582' without decimals vs '5.43'
        if re.match(r"^-?\d{1,3}(\.\d{3})+$", s):
            # In BI auction amounts, 10.582 is 10,582 if >= 1000, wait: yields have 2 or 5 decimals, amounts have ,00
            pass
    try:
        return float(s)
    except ValueError:
        return None


def _parse_rate_range(text: str) -> tuple[float | None, float | None]:
    s = re.sub(r"\s+", "", text or "")
    if not s or s in {"-", "—"}:
        return None, None
    parts = re.split(r"[-–]", s)
    if len(parts) == 2:
        return _parse_num_id(parts[0]), _parse_num_id(parts[1])
    v = _parse_num_id(s)
    return v, v


def _parse_srbi_auctions() -> pl.DataFrame:
    """Parse all saved BI SRBI auction HTML pages into a tidy tenor-auction DataFrame."""
    pages = sorted((RAW / "bi_auctions" / "pages").glob("*.html"))
    if not pages:
        raise FileNotFoundError("No SRBI auction HTML files found in data/raw/bi_auctions/pages/")

    rows: list[dict] = []
    for p in pages:
        doc = LexborHTMLParser(p.read_text(errors="replace"))
        target_tbl = None
        for tbl in doc.css("table"):
            txt = tbl.text(strip=True)
            if ("Jangka Waktu" in txt or "Term" in txt) and ("Nominal" in txt or "Bidding" in txt):
                target_tbl = tbl
                break
        if target_tbl is None:
            raise ValueError(f"Missing auction result table in {p.name}")

        kv: dict[str, list[str]] = {}
        header_date: date | None = None
        for tr in target_tbl.css("tr"):
            cells = [re.sub(r"\s+", " ", td.text(strip=True)).strip() for td in tr.css("th, td")]
            if not any(cells):
                continue
            k_low = cells[0].lower()
            if not cells[0] and len(cells) >= 2 and header_date is None:
                header_date = _parse_id_date(cells[1])
                continue
            vals = cells[1:]
            if "tanggal transaksi" in k_low or "transaction date" in k_low:
                kv["tx_date"] = vals
            elif k_low.startswith("seri"):
                kv["series"] = vals
            elif "jangka waktu" in k_low or "term" in k_low:
                kv["term"] = vals
            elif "setelmen" in k_low or "settlement" in k_low:
                kv["settle_date"] = vals
            elif "jatuh" in k_low or "maturity" in k_low:
                kv["mat_date"] = vals
            elif "nominal penawaran" in k_low or "bidding amount" in k_low:
                kv["bid_amt"] = vals
            elif "rate penawaran" in k_low or "bidding rate" in k_low:
                kv["bid_rate"] = vals
            elif "tertimbang penawaran" in k_low or "weighted average bidding" in k_low:
                kv["bid_way"] = vals
            elif "tertimbang pemenang" in k_low or "weighted average winner" in k_low:
                kv["award_way"] = vals
            elif "total" in k_low and ("pemenang" in k_low or "awarded" in k_low):
                kv["total_award"] = vals
            elif "nominal pemenang" in k_low or "nominal awarded" in k_low:
                kv["award_amt"] = vals

        tx_date = _parse_id_date(kv["tx_date"][0]) if kv.get("tx_date") else header_date
        if tx_date is None:
            # Fallback from filename: Hasil-Lelang-SRBI-11-September-2026.html
            m_fn = re.search(r"(\d{1,2})-([A-Za-z]+)-(\d{4})", p.stem)
            if m_fn:
                tx_date = _parse_id_date(f"{m_fn.group(1)} {m_fn.group(2)} {m_fn.group(3)}")
        if tx_date is None:
            raise ValueError(f"Could not parse auction date in {p.name}")
        if tx_date < WINDOW_START or tx_date > WINDOW_END:
            continue

        terms = kv.get("term", [])
        n_tenors = len(terms)
        if n_tenors == 0:
            raise ValueError(f"No tenor columns found in {p.name}")

        settle_date = _parse_id_date(kv["settle_date"][0]) if kv.get("settle_date") else tx_date
        total_award_b = _parse_num_id(kv["total_award"][0]) if kv.get("total_award") else None

        for i in range(n_tenors):
            term_str = terms[i]
            m_m = re.search(r"(\d+)\s*(?:Bulan|Month)", term_str, re.I)
            m_d = re.search(r"(\d+)\s*(?:Hari|Day)", term_str, re.I)
            tenor_m = int(m_m.group(1)) if m_m else None
            tenor_days = int(m_d.group(1)) if m_d else (tenor_m * 30 if tenor_m else None)
            if tenor_m is None:
                continue

            series_raw = kv["series"][i] if kv.get("series") and i < len(kv["series"]) else ""
            series_clean = re.sub(r"\([^)]*\)", "", series_raw).strip()
            is_reissuance = "reissuance" in series_raw.lower()

            mat_str = kv["mat_date"][i] if kv.get("mat_date") and i < len(kv["mat_date"]) else ""
            mat_date = _parse_id_date(mat_str)

            bid_b = _parse_num_id(kv["bid_amt"][i]) if kv.get("bid_amt") and i < len(kv["bid_amt"]) else None
            award_b = _parse_num_id(kv["award_amt"][i]) if kv.get("award_amt") and i < len(kv["award_amt"]) else None
            bid_min, bid_max = _parse_rate_range(kv["bid_rate"][i]) if kv.get("bid_rate") and i < len(kv["bid_rate"]) else (None, None)
            bid_way = _parse_num_id(kv["bid_way"][i]) if kv.get("bid_way") and i < len(kv["bid_way"]) else None
            award_way = _parse_num_id(kv["award_way"][i]) if kv.get("award_way") and i < len(kv["award_way"]) else None

            bid_t = (bid_b / 1000.0) if bid_b is not None else None
            award_t = (award_b / 1000.0) if award_b is not None else None
            tot_award_t = (total_award_b / 1000.0) if total_award_b is not None else None
            btc = (bid_t / award_t) if (bid_t is not None and award_t and award_t > 0) else None
            aw_ratio = (award_t / bid_t) if (award_t is not None and bid_t and bid_t > 0) else None

            rows.append(
                {
                    "auction_date": tx_date,
                    "settlement_date": settle_date,
                    "maturity_date": mat_date,
                    "series": series_clean,
                    "is_reissuance": is_reissuance,
                    "tenor_m": tenor_m,
                    "tenor_days": tenor_days,
                    "bidding_idr_t": round(bid_t, 4) if bid_t is not None else None,
                    "awarded_idr_t": round(award_t, 4) if award_t is not None else None,
                    "total_awarded_idr_t": round(tot_award_t, 4) if tot_award_t is not None else None,
                    "bid_rate_min_pct": round(bid_min, 5) if bid_min is not None else None,
                    "bid_rate_max_pct": round(bid_max, 5) if bid_max is not None else None,
                    "bid_way_pct": round(bid_way, 5) if bid_way is not None else None,
                    "awarded_way_pct": round(award_way, 5) if award_way is not None else None,
                    "bid_to_cover": round(btc, 4) if btc is not None else None,
                    "awarded_to_incoming": round(aw_ratio, 4) if aw_ratio is not None else None,
                    "source_slug": p.stem,
                }
            )

    df = (
        pl.DataFrame(rows)
        .unique(subset=["auction_date", "tenor_m"], keep="first")
        .sort(["auction_date", "tenor_m"])
    )
    return df


def _parse_bi_rate() -> pl.DataFrame:
    """Parse BI Rate history from Embedded HiddenFieldChartData in bi_rate.html."""
    html = (RAW / "bi" / "bi_rate.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    raw_json = None
    for inp in doc.css("input"):
        nm = inp.attributes.get("name") or ""
        if "HiddenFieldChartData" in nm:
            raw_json = inp.attributes.get("value")
            break
    if not raw_json:
        raise ValueError("HiddenFieldChartData not found in bi_rate.html")

    arr = json.loads(raw_json)
    recs = []
    for ts_ms, rate_val, _label in arr:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if date(2023, 1, 1) <= dt <= CUTOFF:
            recs.append({"date": dt, "bi_rate_pct": round(float(rate_val), 2)})

    df = pl.DataFrame(recs).unique(subset=["date"]).sort("date")
    df = df.with_columns(
        pl.col("bi_rate_pct").shift(1).alias("prev_rate_pct"),
    ).with_columns(
        ((pl.col("bi_rate_pct") - pl.col("prev_rate_pct")) * 100.0).round(0).alias("change_bps"),
    ).with_columns(
        (pl.col("change_bps").fill_null(0) != 0).alias("is_decision_change")
    )
    return df


def _parse_bi_monops() -> pl.DataFrame:
    """Parse daily SRBI outstanding (total + 6M/9M/12M) and Reverse Repo SBN from BI MonOps ZIP."""
    zpath = RAW / "bi" / "posisi_operasi_moneter_20261201.zip"
    with zipfile.ZipFile(zpath) as zf:
        xlsx_name = next(n for n in zf.namelist() if n.lower().endswith(".xlsx"))
        with zf.open(xlsx_name) as f:
            wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
            ws = wb["Page1"]
            dates: list[date] = []
            col_indices: list[int] = []
            series_rows: dict[str, list[float | None]] = {}
            in_srbi_block = False

            for idx, row in enumerate(ws.iter_rows(max_row=75, values_only=True)):
                if idx == 8:
                    for c_i, val in enumerate(row):
                        if isinstance(val, datetime):
                            d = val.date()
                            if WINDOW_START <= d <= CUTOFF:
                                dates.append(d)
                                col_indices.append(c_i)
                    continue
                if not col_indices:
                    continue
                lbl = str(row[1] or "").strip()
                if lbl.startswith("I.A.4. Reverse Repo SBN"):
                    series_rows["rr_sbn_idr_t"] = [
                        round(float(row[c_i]) / 1000.0, 4) if row[c_i] is not None else None
                        for c_i in col_indices
                    ]
                elif lbl.startswith("I.A.6 Sekuritas Rupiah Bank Indonesia (SRBI)"):
                    in_srbi_block = True
                    series_rows["srbi_total_idr_t"] = [
                        round(float(row[c_i]) / 1000.0, 4) if row[c_i] is not None else None
                        for c_i in col_indices
                    ]
                elif in_srbi_block and lbl.startswith("I.A.7"):
                    in_srbi_block = False
                elif in_srbi_block and lbl == "6 Bulan":
                    series_rows["srbi_6m_idr_t"] = [
                        round(float(row[c_i]) / 1000.0, 4) if row[c_i] is not None else None
                        for c_i in col_indices
                    ]
                elif in_srbi_block and lbl == "9 Bulan":
                    series_rows["srbi_9m_idr_t"] = [
                        round(float(row[c_i]) / 1000.0, 4) if row[c_i] is not None else None
                        for c_i in col_indices
                    ]
                elif in_srbi_block and lbl == "12 Bulan":
                    series_rows["srbi_12m_idr_t"] = [
                        round(float(row[c_i]) / 1000.0, 4) if row[c_i] is not None else None
                        for c_i in col_indices
                    ]

    data = {"date": dates, **series_rows}
    return pl.DataFrame(data).sort("date")


def _parse_djppr_sun_xlsx(path: Path) -> pl.DataFrame:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = []
    for r in ws.iter_rows(values_only=True):
        if r and isinstance(r[0], datetime):
            d = r[0].date()
            if d < WINDOW_START or d > CUTOFF:
                continue
            def _y(v):
                if v is None or isinstance(v, str):
                    return None
                fv = float(v)
                return round(fv * 100.0 if fv < 1.0 else fv, 4)
            rows.append(
                {
                    "date": d,
                    "sbn_5y_yield_pct": _y(r[2]),
                    "sbn_10y_yield_pct": _y(r[4]),
                    "sbn_15y_yield_pct": _y(r[6]),
                    "sbn_20y_yield_pct": _y(r[8]),
                }
            )
    return pl.DataFrame(rows)


def _parse_djppr_pdf_table(path: Path, kind: str) -> pl.DataFrame:
    """Parse DJPPR SUN (5/10/15/20Y) or SBSN (2/4/13/25Y) daily benchmark PDF tables."""
    rows = []
    with pdfplumber.open(path) as pdf:
        for pg in pdf.pages:
            for tbl in pg.extract_tables():
                for r in tbl:
                    if not r or not r[0]:
                        continue
                    d = _parse_id_date(str(r[0]))
                    if d is None or d < WINDOW_START or d > CUTOFF:
                        continue
                    y1 = _parse_num_id(r[2]) if len(r) > 2 else None
                    y2 = _parse_num_id(r[4]) if len(r) > 4 else None
                    y3 = _parse_num_id(r[6]) if len(r) > 6 else None
                    y4 = _parse_num_id(r[8]) if len(r) > 8 else None
                    if kind == "sun":
                        rows.append(
                            {
                                "date": d,
                                "sbn_5y_yield_pct": round(y1, 4) if y1 is not None else None,
                                "sbn_10y_yield_pct": round(y2, 4) if y2 is not None else None,
                                "sbn_15y_yield_pct": round(y3, 4) if y3 is not None else None,
                                "sbn_20y_yield_pct": round(y4, 4) if y4 is not None else None,
                            }
                        )
                    else:
                        rows.append(
                            {
                                "date": d,
                                "sbn_2y_yield_pct": round(y1, 4) if y1 is not None else None,
                                "sbn_4y_yield_pct": round(y2, 4) if y2 is not None else None,
                            }
                        )
    return pl.DataFrame(rows).unique(subset=["date"]).sort("date")


def _parse_sbn_benchmarks() -> pl.DataFrame:
    bdir = RAW / "benchmarks"
    sun_parts = [
        _parse_djppr_sun_xlsx(bdir / "djppr_sun_2023.xlsx"),
        _parse_djppr_sun_xlsx(bdir / "djppr_sun_2024.xlsx"),
        _parse_djppr_pdf_table(bdir / "djppr_sun_2025.pdf", "sun"),
        _parse_djppr_pdf_table(bdir / "djppr_sun_2026.pdf", "sun"),
    ]
    sbsn_parts = [
        _parse_djppr_pdf_table(bdir / "djppr_sbsn_2023.pdf", "sbsn"),
        _parse_djppr_pdf_table(bdir / "djppr_sbsn_2024.pdf", "sbsn"),
        _parse_djppr_pdf_table(bdir / "djppr_sbsn_2025.pdf", "sbsn"),
        _parse_djppr_pdf_table(bdir / "djppr_sbsn_2026.pdf", "sbsn"),
    ]
    sun = pl.concat(sun_parts).unique(subset=["date"]).sort("date")
    sbsn = pl.concat(sbsn_parts).unique(subset=["date"]).sort("date")
    return sbsn.join(sun, on="date", how="full", coalesce=True).sort("date")


def _parse_usdidr() -> pl.DataFrame:
    raw = json.loads((RAW / "fx" / "usdidr_frankfurter.json").read_text())
    rows = []
    for dt_s, obj in sorted(raw["rates"].items()):
        d = date.fromisoformat(dt_s)
        if date(2023, 9, 1) <= d <= CUTOFF:
            rows.append({"date": d, "usdidr": round(float(obj["IDR"]), 2)})
    return pl.DataFrame(rows).sort("date")


def _parse_abo_and_phei_snapshots() -> dict[str, dict[int, float]]:
    """Extract real 1Y..10Y curve snapshots from AsianBondsOnline & PHEI."""
    abo_html = (RAW / "benchmarks" / "abo_yield_curve_id.html").read_text(errors="replace")
    snapshots: dict[str, dict[int, float]] = {}
    for m in re.finditer(r"name:\s*'([^']+)'[^}]*data:\s*(\[\[[^\]]*(?:\],\[[^\]]*)*\]\])", abo_html, re.S):
        nm = m.group(1)
        pts = json.loads(m.group(2))
        snapshots[nm] = {int(t): float(y) for t, y in pts}

    phei_html = (RAW / "benchmarks" / "phei_igsyc_snapshot.html").read_text(errors="replace")
    doc = LexborHTMLParser(phei_html)
    phei_today: dict[int, float] = {}
    for tr in doc.css("table tr"):
        cells = [td.text(strip=True) for td in tr.css("td")]
        if len(cells) >= 3:
            t_v = _parse_num_id(cells[0])
            y_v = _parse_num_id(cells[1])
            if t_v in (1.0, 2.0, 5.0, 10.0) and y_v is not None:
                phei_today[int(t_v)] = y_v
    if phei_today:
        snapshots["PHEI_Today"] = phei_today
    return snapshots


def _parse_seki_foreign_flows() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Parse quarterly BOP Central Bank debt flows (TABEL5_7.pdf) & monthly private BI holdings (TABEL1_2.pdf)."""
    # 1. TABEL5_7.pdf (page 1: 2023, 2024 Q3, 2024 Q4, 2024; page 2: 2025 Q1..Q4, 2025, 2026 Q1..Q3)
    with pdfplumber.open(RAW / "bi" / "seki_tabel5_7.pdf") as pdf:
        def _parse_bop_num(tok: str) -> float:
            tok = tok.strip()
            neg = tok.startswith("(") and tok.endswith(")")
            clean = tok.strip("()").replace(".", "").replace(",", ".")
            val = float(clean)
            return -val if neg else val

        p1_txt = pdf.pages[0].extract_text() or ""
        p2_txt = pdf.pages[1].extract_text() or ""

    def _find_bop_nums(txt: str, prefix_pat: str) -> list[float]:
        for line in txt.splitlines():
            if re.search(prefix_pat, line):
                # Strip row labels like '13 1) Bank Sentral' or '1) Central Bank 13'
                cleaned = re.sub(r"^\s*\d+\s+\d+\)\s*[A-Za-z\s]+", "", line)
                cleaned = re.sub(r"\d+\)\s*[A-Za-z\s]+\d+\s*$", "", cleaned)
                tokens = re.findall(r"\(\d[\d.]*\)|-?\d[\d.]*", cleaned)
                return [_parse_bop_num(t) for t in tokens]
        raise ValueError(f"Pattern {prefix_pat} not found in TABEL5_7")

    p1_cb = _find_bop_nums(p1_txt, r"1\)\s*Bank Sentral")
    p1_gov = _find_bop_nums(p1_txt, r"2\)\s*Pemerintah")
    p2_cb = _find_bop_nums(p2_txt, r"1\)\s*Central Bank")
    p2_gov = _find_bop_nums(p2_txt, r"2\)\s*Government")

    # Verify page 1 columns: [2019, 2020, 2021, 2022, 2023, 2024_Q3, 2024_Q4, 2024]
    # Verify page 2 columns: [2025_Q1, 2025_Q2, 2025_Q3, 2025_Q4, 2025, 2026_Q1, 2026_Q2, 2026_Q3]
    q_records = [
        ("2023-Q3/Q4", date(2023, 12, 31), "annual_2023_launch", p1_cb[4], p1_gov[4]),
        ("2024-H1", date(2024, 6, 30), "derived_2024_minus_h2", p1_cb[7] - p1_cb[5] - p1_cb[6], p1_gov[7] - p1_gov[5] - p1_gov[6]),
        ("2024-Q3", date(2024, 9, 30), "quarterly", p1_cb[5], p1_gov[5]),
        ("2024-Q4", date(2024, 12, 31), "quarterly", p1_cb[6], p1_gov[6]),
        ("2025-Q1", date(2025, 3, 31), "quarterly", p2_cb[0], p2_gov[0]),
        ("2025-Q2", date(2025, 6, 30), "quarterly", p2_cb[1], p2_gov[1]),
        ("2025-Q3", date(2025, 9, 30), "quarterly", p2_cb[2], p2_gov[2]),
        ("2025-Q4", date(2025, 12, 31), "quarterly", p2_cb[3], p2_gov[3]),
        ("2026-Q1", date(2026, 3, 31), "quarterly", p2_cb[5], p2_gov[5]),
        ("2026-Q2", date(2026, 6, 30), "quarterly", p2_cb[6], p2_gov[6]),
        ("2026-Q3", date(2026, 9, 30), "quarterly", p2_cb[7], p2_gov[7]),
    ]
    bop_df = pl.DataFrame(
        [
            {
                "period": per,
                "period_end": dt,
                "granularity": gran,
                "central_bank_debt_flow_usd_m": float(cb),
                "govt_debt_flow_usd_m": float(gov),
                "public_debt_flow_usd_m": float(cb + gov),
            }
            for per, dt, gran, cb, gov in q_records
        ]
    )

    # 2. TABEL1_2.pdf (row 10: Private Sector holdings of BI Securities, Sep 2025..Oct 2026 + 2023/2024 Dec)
    with pdfplumber.open(RAW / "bi" / "seki_tabel1_2.pdf") as pdf:
        p1_t12 = pdf.pages[0].extract_text() or ""
        p2_t12 = pdf.pages[1].extract_text() or ""

    def _find_t12_nums(txt: str, pat: str) -> list[float]:
        for line in txt.splitlines():
            if re.search(pat, line):
                # remove leading/trailing row label '10'
                cleaned = re.sub(r"^\s*10\s+", "", line)
                cleaned = re.sub(r"\s+10\s*$", "", cleaned)
                vals = []
                for tok in re.findall(r"\d[\d,]*", cleaned):
                    if tok == "3":
                        continue
                    vals.append(float(tok.replace(",", "")))
                return vals
        return []

    r10_p1 = _find_t12_nums(p1_t12, r"Surat Berharga Diterbitkan BI")
    r10_p2 = _find_t12_nums(p2_t12, r"Securities Issued by BI and Held by Private Sector")
    # p1 cols: [2020, 2021, 2022, 2023, 2024, 2025_Oct, 2025_Nov, 2025_Dec, 2026_Jan]
    # p2 cols: [2026_Feb, Mar, Apr, May, Jun, Jul, Aug, Sep, Oct]
    priv_months = [
        ("2023-12", r10_p1[3] / 1000.0),
        ("2024-12", r10_p1[4] / 1000.0),
        ("2025-10", r10_p1[5] / 1000.0),
        ("2025-11", r10_p1[6] / 1000.0),
        ("2025-12", r10_p1[7] / 1000.0),
        ("2026-01", r10_p1[8] / 1000.0),
        ("2026-02", r10_p2[0] / 1000.0),
        ("2026-03", r10_p2[1] / 1000.0),
        ("2026-04", r10_p2[2] / 1000.0),
        ("2026-05", r10_p2[3] / 1000.0),
        ("2026-06", r10_p2[4] / 1000.0),
        ("2026-07", r10_p2[5] / 1000.0),
        ("2026-08", r10_p2[6] / 1000.0),
        ("2026-09", r10_p2[7] / 1000.0),
        ("2026-10", r10_p2[8] / 1000.0),
    ]
    priv_df = pl.DataFrame(
        [{"year_month": ym, "private_bi_sec_idr_t": round(val, 3)} for ym, val in priv_months]
    )
    return bop_df, priv_df


def _build_daily_macro(
    bi_rate: pl.DataFrame,
    sbn_bench: pl.DataFrame,
    monops: pl.DataFrame,
    usdidr: pl.DataFrame,
) -> pl.DataFrame:
    """Build daily macro & benchmark yield panel (2023-09-15 -> 2026-11-30)."""
    # Use union of MonOps business days + SBN dates in window
    dates = (
        pl.concat([monops.select("date"), sbn_bench.select("date")])
        .unique()
        .filter((pl.col("date") >= WINDOW_START) & (pl.col("date") <= WINDOW_END))
        .sort("date")
    )

    daily = (
        dates
        .join_asof(bi_rate.select(["date", "bi_rate_pct"]), on="date", strategy="backward")
        .join_asof(sbn_bench, on="date", strategy="backward", tolerance="7d")
        .join(monops, on="date", how="left")
        .join_asof(usdidr, on="date", strategy="backward", tolerance="5d")
        .with_columns(
            pl.col("sbn_2y_yield_pct").forward_fill(),
            pl.col("sbn_4y_yield_pct").forward_fill(),
            pl.col("sbn_5y_yield_pct").forward_fill(),
            pl.col("sbn_10y_yield_pct").forward_fill(),
            pl.col("sbn_15y_yield_pct").forward_fill(),
            pl.col("sbn_20y_yield_pct").forward_fill(),
            pl.col("usdidr").forward_fill(),
        )
        .with_columns(
            ((pl.col("usdidr") / pl.col("usdidr").shift(21) - 1.0) * 100.0).round(3).alias("usdidr_1m_chg_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(63) - 1.0) * 100.0).round(3).alias("usdidr_3m_chg_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(126) - 1.0) * 100.0).round(3).alias("usdidr_6m_chg_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(252) - 1.0) * 100.0).round(3).alias("usdidr_12m_chg_pct"),
            ((pl.col("sbn_10y_yield_pct") - pl.col("sbn_2y_yield_pct")) * 100.0).round(1).alias("sbn_2s10s_bps"),
        )
    )
    return daily


def _enrich_auctions(auctions: pl.DataFrame, daily: pl.DataFrame) -> pl.DataFrame:
    """Attach benchmark SBN yields, BI Rate, USD/IDR, and spreads to every SRBI auction row."""
    # Compute auction-to-auction FX change on unique auction dates
    auc_dates = auctions.select("auction_date").unique().sort("auction_date")
    auc_fx = (
        auc_dates.join_asof(
            daily.select(
                [
                    pl.col("date").alias("auction_date"),
                    "bi_rate_pct",
                    "sbn_2y_yield_pct",
                    "sbn_4y_yield_pct",
                    "sbn_5y_yield_pct",
                    "sbn_10y_yield_pct",
                    "usdidr",
                    "srbi_total_idr_t",
                    "rr_sbn_idr_t",
                ]
            ),
            on="auction_date",
            strategy="backward",
            tolerance="7d",
        )
        .with_columns(
            ((pl.col("usdidr") / pl.col("usdidr").shift(1) - 1.0) * 100.0).round(3).alias("usdidr_prev_auc_chg_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(4) - 1.0) * 100.0).round(3).alias("usdidr_4auc_chg_pct"),
        )
    )

    # Also attach 5d & 20d trailing FX move using daily index
    daily_fx = daily.select(
        [
            pl.col("date").alias("auction_date"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(5) - 1.0) * 100.0).round(3).alias("usdidr_5d_chg_pct"),
            ((pl.col("usdidr") / pl.col("usdidr").shift(20) - 1.0) * 100.0).round(3).alias("usdidr_20d_chg_pct"),
        ]
    )

    enriched = (
        auctions.join(auc_fx, on="auction_date", how="left")
        .join_asof(daily_fx, on="auction_date", strategy="backward", tolerance="7d")
        .with_columns(
            ((pl.col("awarded_way_pct") - pl.col("bi_rate_pct")) * 100.0).round(1).alias("spread_vs_bi_rate_bps"),
            ((pl.col("awarded_way_pct") - pl.col("sbn_2y_yield_pct")) * 100.0).round(1).alias("spread_vs_sbn2y_bps"),
            ((pl.col("awarded_way_pct") - pl.col("sbn_5y_yield_pct")) * 100.0).round(1).alias("spread_vs_sbn5y_bps"),
            ((pl.col("awarded_way_pct") - pl.col("sbn_10y_yield_pct")) * 100.0).round(1).alias("spread_vs_sbn10y_bps"),
            (pl.col("auction_date").dt.strftime("%Y-%m")).alias("year_month"),
        )
        .sort(["auction_date", "tenor_m"])
    )
    return enriched


def _build_carry_benchmarks(
    auctions: pl.DataFrame,
    daily: pl.DataFrame,
    snapshots: dict[str, dict[int, float]],
) -> pl.DataFrame:
    """Build preset instrument/regime carry benchmarks + FX move distribution quantiles for the simulator."""
    # Historical rolling 12M & 6M USD/IDR change percentiles
    fx_12m = daily["usdidr_12m_chg_pct"].drop_nulls().to_numpy()
    fx_6m = daily["usdidr_6m_chg_pct"].drop_nulls().to_numpy()
    fx_3m = daily["usdidr_3m_chg_pct"].drop_nulls().to_numpy()

    def _pcts(arr: np.ndarray) -> dict[str, float]:
        return {
            "fx_p10": round(float(np.percentile(arr, 10)), 2),
            "fx_p25": round(float(np.percentile(arr, 25)), 2),
            "fx_p50": round(float(np.percentile(arr, 50)), 2),
            "fx_p75": round(float(np.percentile(arr, 75)), 2),
            "fx_p90": round(float(np.percentile(arr, 90)), 2),
        }

    p12 = _pcts(fx_12m)

    # Identify key market dates
    a12 = auctions.filter((pl.col("tenor_m") == 12) & pl.col("awarded_way_pct").is_not_null())
    latest_auc_dt = a12["auction_date"].max()
    peak_2026_dt = a12.filter(pl.col("auction_date") >= date(2026, 1, 1)).sort("awarded_way_pct", descending=True)["auction_date"][0]
    trough_2025_dt = a12.filter(pl.col("auction_date") >= date(2025, 1, 1)).sort("awarded_way_pct")["auction_date"][0]

    def _get_regime_yields(dt: date | None, label: str, mode: str) -> list[dict]:
        out = []
        if mode == "date" and dt is not None:
            sub_a = auctions.filter(pl.col("auction_date") == dt)
            sub_d = daily.filter(pl.col("date") <= dt).tail(1).row(0, named=True)
            bi_r = float(sub_d["bi_rate_pct"])
            fx_r = float(sub_d["usdidr"])
            for tm, inst in [(6, "SRBI 6M"), (9, "SRBI 9M"), (12, "SRBI 12M")]:
                r_a = sub_a.filter(pl.col("tenor_m") == tm)
                yld = float(r_a["awarded_way_pct"][0]) if r_a.height > 0 and r_a["awarded_way_pct"][0] is not None else None
                out.append(
                    {
                        "regime": label,
                        "as_of_date": dt,
                        "instrument": inst,
                        "tenor_m": tm,
                        "yield_pct": yld,
                        "bi_rate_pct": bi_r,
                        "sbn_2y_yield_pct": float(sub_d["sbn_2y_yield_pct"]),
                        "sbn_5y_yield_pct": float(sub_d["sbn_5y_yield_pct"]),
                        "sbn_10y_yield_pct": float(sub_d["sbn_10y_yield_pct"]),
                        "usdidr": fx_r,
                        **p12,
                    }
                )
            for tm, col, inst in [
                (24, "sbn_2y_yield_pct", "SBN 2Y (SBSN)"),
                (60, "sbn_5y_yield_pct", "SBN 5Y (SUN)"),
                (120, "sbn_10y_yield_pct", "SBN 10Y (SUN)"),
            ]:
                out.append(
                    {
                        "regime": label,
                        "as_of_date": dt,
                        "instrument": inst,
                        "tenor_m": tm,
                        "yield_pct": float(sub_d[col]),
                        "bi_rate_pct": bi_r,
                        "sbn_2y_yield_pct": float(sub_d["sbn_2y_yield_pct"]),
                        "sbn_5y_yield_pct": float(sub_d["sbn_5y_yield_pct"]),
                        "sbn_10y_yield_pct": float(sub_d["sbn_10y_yield_pct"]),
                        "usdidr": fx_r,
                        **p12,
                    }
                )
        elif mode == "median_2026":
            sub_a = auctions.filter(pl.col("auction_date") >= date(2026, 1, 1))
            sub_d = daily.filter(pl.col("date") >= date(2026, 1, 1))
            bi_r = round(float(sub_d["bi_rate_pct"].median()), 2)
            s2 = round(float(sub_d["sbn_2y_yield_pct"].median()), 2)
            s5 = round(float(sub_d["sbn_5y_yield_pct"].median()), 2)
            s10 = round(float(sub_d["sbn_10y_yield_pct"].median()), 2)
            fx_r = round(float(sub_d["usdidr"].median()), 2)
            for tm, inst in [(6, "SRBI 6M"), (9, "SRBI 9M"), (12, "SRBI 12M")]:
                med_y = sub_a.filter(pl.col("tenor_m") == tm)["awarded_way_pct"].median()
                out.append(
                    {
                        "regime": label,
                        "as_of_date": CUTOFF,
                        "instrument": inst,
                        "tenor_m": tm,
                        "yield_pct": round(float(med_y), 4) if med_y is not None else None,
                        "bi_rate_pct": bi_r,
                        "sbn_2y_yield_pct": s2,
                        "sbn_5y_yield_pct": s5,
                        "sbn_10y_yield_pct": s10,
                        "usdidr": fx_r,
                        **p12,
                    }
                )
            for tm, val, inst in [
                (24, s2, "SBN 2Y (SBSN)"),
                (60, s5, "SBN 5Y (SUN)"),
                (120, s10, "SBN 10Y (SUN)"),
            ]:
                out.append(
                    {
                        "regime": label,
                        "as_of_date": CUTOFF,
                        "instrument": inst,
                        "tenor_m": tm,
                        "yield_pct": val,
                        "bi_rate_pct": bi_r,
                        "sbn_2y_yield_pct": s2,
                        "sbn_5y_yield_pct": s5,
                        "sbn_10y_yield_pct": s10,
                        "usdidr": fx_r,
                        **p12,
                    }
                )
        return out

    rows = []
    rows.extend(_get_regime_yields(latest_auc_dt, "Nov 2026 Cutoff", "date"))
    rows.extend(_get_regime_yields(peak_2026_dt, "2026 Peak Stress (Jun)", "date"))
    rows.extend(_get_regime_yields(trough_2025_dt, "Late-2025 Low", "date"))
    rows.extend(_get_regime_yields(None, "2026 Full-Year Median", "median_2026"))

    # Also add ABO 1Y SBN snapshot rows for reference
    for snap_name, snap_dt in [("End of 2025", date(2025, 12, 31)), ("End of Nov", CUTOFF)]:
        if snap_name in snapshots and 1 in snapshots[snap_name]:
            s1 = snapshots[snap_name][1]
            sub_d = daily.filter(pl.col("date") <= snap_dt).tail(1).row(0, named=True)
            rows.append(
                {
                    "regime": f"ABO Curve Snapshot ({snap_name})",
                    "as_of_date": snap_dt,
                    "instrument": "SBN 1Y (ABO/Bloomberg)",
                    "tenor_m": 12,
                    "yield_pct": round(s1, 4),
                    "bi_rate_pct": float(sub_d["bi_rate_pct"]),
                    "sbn_2y_yield_pct": float(sub_d["sbn_2y_yield_pct"]),
                    "sbn_5y_yield_pct": float(sub_d["sbn_5y_yield_pct"]),
                    "sbn_10y_yield_pct": float(sub_d["sbn_10y_yield_pct"]),
                    "usdidr": float(sub_d["usdidr"]),
                    "fx_p10": round(float(np.percentile(fx_3m, 10)), 2),
                    "fx_p25": round(float(np.percentile(fx_6m, 25)), 2),
                    "fx_p50": p12["fx_p50"],
                    "fx_p75": p12["fx_p75"],
                    "fx_p90": p12["fx_p90"],
                }
            )
    return pl.DataFrame(rows)


def _build_monthly_and_quarterly(
    auctions: pl.DataFrame,
    daily: pl.DataFrame,
    bop_df: pl.DataFrame,
    priv_df: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Aggregate SRBI auctions & macro to monthly and quarterly panels for H2/H3 testing."""
    a12 = auctions.filter(pl.col("tenor_m") == 12)
    a_tot = (
        auctions.group_by("year_month")
        .agg(
            pl.col("auction_date").n_unique().alias("n_auctions"),
            pl.col("bidding_idr_t").sum().round(2).alias("total_bidding_idr_t"),
            pl.col("awarded_idr_t").sum().round(2).alias("total_awarded_idr_t"),
        )
        .with_columns(
            (pl.col("total_bidding_idr_t") / pl.col("total_awarded_idr_t")).round(3).alias("agg_bid_to_cover")
        )
    )
    a12_m = (
        a12.group_by("year_month")
        .agg(
            pl.col("awarded_way_pct").mean().round(4).alias("srbi_12m_way_pct"),
            pl.col("spread_vs_bi_rate_bps").mean().round(1).alias("spread_vs_bi_rate_bps"),
            pl.col("spread_vs_sbn2y_bps").mean().round(1).alias("spread_vs_sbn2y_bps"),
            pl.col("spread_vs_sbn10y_bps").mean().round(1).alias("spread_vs_sbn10y_bps"),
            pl.col("bid_to_cover").mean().round(3).alias("srbi_12m_btc"),
        )
    )
    a6_m = (
        auctions.filter(pl.col("tenor_m") == 6)
        .group_by("year_month")
        .agg(pl.col("awarded_way_pct").mean().round(4).alias("srbi_6m_way_pct"))
    )
    d_m = (
        daily.with_columns(pl.col("date").dt.strftime("%Y-%m").alias("year_month"))
        .group_by("year_month")
        .agg(
            pl.col("date").max().alias("month_end_date"),
            pl.col("bi_rate_pct").last().alias("bi_rate_pct"),
            pl.col("sbn_2y_yield_pct").mean().round(4).alias("sbn_2y_yield_pct"),
            pl.col("sbn_5y_yield_pct").mean().round(4).alias("sbn_5y_yield_pct"),
            pl.col("sbn_10y_yield_pct").mean().round(4).alias("sbn_10y_yield_pct"),
            pl.col("srbi_total_idr_t").last().round(2).alias("srbi_outstanding_idr_t"),
            pl.col("rr_sbn_idr_t").last().round(2).alias("rr_sbn_idr_t"),
            pl.col("usdidr").last().round(2).alias("usdidr_end"),
            pl.col("usdidr").mean().round(2).alias("usdidr_avg"),
        )
        .sort("year_month")
        .with_columns(
            pl.col("srbi_outstanding_idr_t").diff().round(2).alias("d_srbi_outstanding_idr_t"),
            ((pl.col("usdidr_end") / pl.col("usdidr_end").shift(1) - 1.0) * 100.0).round(3).alias("usdidr_mom_pct"),
        )
    )

    monthly = (
        d_m.join(a_tot, on="year_month", how="left")
        .join(a12_m, on="year_month", how="left")
        .join(a6_m, on="year_month", how="left")
        .join(priv_df, on="year_month", how="left")
        .sort("year_month")
    )

    # Quarterly alignment for BOP foreign Central Bank debt flows (TABEL5_7.pdf)
    q_rows = []
    for r in bop_df.iter_rows(named=True):
        per = r["period"]
        pend = r["period_end"]
        if per == "2023-Q3/Q4":
            pstart = date(2023, 9, 15)
        elif per == "2024-H1":
            pstart = date(2024, 1, 1)
        else:
            q_m = pend.month - 2
            pstart = date(pend.year, q_m, 1)

        sub_a = a12.filter((pl.col("auction_date") >= pstart) & (pl.col("auction_date") <= pend))
        sub_d = daily.filter((pl.col("date") >= pstart) & (pl.col("date") <= pend))
        def _mean_or_none(df_sub: pl.DataFrame, col: str, ndigits: int) -> float | None:
            s = df_sub[col].drop_nulls()
            return round(float(s.mean()), ndigits) if s.len() > 0 else None

        q_rows.append(
            {
                **r,
                "period_start": pstart,
                "srbi_12m_way_pct": _mean_or_none(sub_a, "awarded_way_pct", 3),
                "spread_vs_bi_rate_bps": _mean_or_none(sub_a, "spread_vs_bi_rate_bps", 1),
                "spread_vs_sbn2y_bps": _mean_or_none(sub_a, "spread_vs_sbn2y_bps", 1),
                "srbi_12m_btc": _mean_or_none(sub_a, "bid_to_cover", 3),
                "sbn_2y_yield_pct": _mean_or_none(sub_d, "sbn_2y_yield_pct", 3),
                "srbi_outstanding_end_idr_t": round(float(sub_d["srbi_total_idr_t"].drop_nulls().tail(1)[0]), 2) if sub_d["srbi_total_idr_t"].drop_nulls().len() else None,
                "usdidr_end": round(float(sub_d["usdidr"].tail(1)[0]), 2) if sub_d.height else None,
            }
        )
    quarterly = pl.DataFrame(q_rows).with_columns(
        pl.col("srbi_outstanding_end_idr_t").diff().round(2).alias("d_srbi_outstanding_idr_t"),
    )
    return monthly, quarterly


def _generate_hero_png(auctions: pl.DataFrame, daily: pl.DataFrame) -> Path:
    """Render 1200x630 Delomite dark-themed hero chart: 12M SRBI WAY vs 2Y SBN & BI Rate."""
    W, H = 1200, 630
    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid = (36, 36, 42)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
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

    draw.text((56, 34), "SRBI vs SBN: Where the Carry Went in 2026", fill=white, font=f_title)
    draw.text((56, 70), "12M SRBI auction yield (%) vs 2Y SBN benchmark yield and BI Rate · Sep 2023 – Nov 2026", fill=grey, font=f_sub)

    cx0, cy0, cx1, cy1 = 80, 120, 1140, 510
    draw.rectangle([cx0, cy0, cx1, cy1], fill=panel, outline=grid)

    y_min, y_max = 4.5, 8.25
    for tick in [5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0]:
        yy = cy1 - (tick - y_min) / (y_max - y_min) * (cy1 - cy0)
        draw.line([(cx0, yy), (cx1, yy)], fill=grid, width=1)
        draw.text((34, yy - 8), f"{tick:.1f}%", fill=grey, font=f_axis)

    t0 = WINDOW_START.toordinal()
    t1 = CUTOFF.toordinal()

    def _xy(d: date, y: float) -> tuple[float, float]:
        xx = cx0 + (d.toordinal() - t0) / (t1 - t0) * (cx1 - cx0)
        yy = cy1 - (y - y_min) / (y_max - y_min) * (cy1 - cy0)
        return xx, yy

    for yr in [2024, 2025, 2026]:
        xd, _ = _xy(date(yr, 1, 1), y_min)
        draw.line([(xd, cy0), (xd, cy1)], fill=grid, width=1)
        draw.text((xd - 18, cy1 + 10), str(yr), fill=grey, font=f_axis)

    # BI Rate step line
    bi_pts = [_xy(r["date"], r["bi_rate_pct"]) for r in daily.select(["date", "bi_rate_pct"]).drop_nulls().iter_rows(named=True)]
    if len(bi_pts) > 1:
        draw.line(bi_pts, fill=grey, width=2)

    # 2Y SBN benchmark
    sbn_pts = [_xy(r["date"], r["sbn_2y_yield_pct"]) for r in daily.select(["date", "sbn_2y_yield_pct"]).drop_nulls().iter_rows(named=True)]
    if len(sbn_pts) > 1:
        draw.line(sbn_pts, fill=teal, width=3)

    # 12M SRBI auction yield
    a12 = auctions.filter((pl.col("tenor_m") == 12) & pl.col("awarded_way_pct").is_not_null())
    srbi_pts = [_xy(r["auction_date"], r["awarded_way_pct"]) for r in a12.iter_rows(named=True)]
    if len(srbi_pts) > 1:
        draw.line(srbi_pts, fill=gold, width=3)

    # Legend
    draw.line([(cx0 + 18, cy0 + 20), (cx0 + 50, cy0 + 20)], fill=gold, width=4)
    draw.text((cx0 + 58, cy0 + 11), "12M SRBI WAY", fill=white, font=f_lbl)
    draw.line([(cx0 + 200, cy0 + 20), (cx0 + 232, cy0 + 20)], fill=teal, width=4)
    draw.text((cx0 + 240, cy0 + 11), "2Y SBN (SBSN Benchmark)", fill=white, font=f_lbl)
    draw.line([(cx0 + 490, cy0 + 20), (cx0 + 522, cy0 + 20)], fill=grey, width=3)
    draw.text((cx0 + 530, cy0 + 11), "BI Rate", fill=white, font=f_lbl)

    # KPI footer
    last_a = a12.tail(1).row(0, named=True)
    peak_sp = a12.filter(pl.col("auction_date") >= date(2026, 1, 1)).sort("spread_vs_sbn2y_bps", descending=True).row(0, named=True)
    kpi = (
        f"Nov 2026: 12M SRBI {last_a['awarded_way_pct']:.2f}% vs 2Y SBN {last_a['sbn_2y_yield_pct']:.2f}% "
        f"({last_a['spread_vs_sbn2y_bps']:+.0f} bps)   ·   2026 peak spread: {peak_sp['spread_vs_sbn2y_bps']:+.0f} bps"
    )
    draw.text((56, 554), kpi, fill=gold, font=f_sub)
    draw.text((56, 586), f"Source: Bank Indonesia & DJPPR Ministry of Finance · Cutoff {CUTOFF.isoformat()} · research.delomite.com", fill=grey, font=f_axis)

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    auctions_raw = _parse_srbi_auctions()
    bi_rate = _parse_bi_rate()
    monops = _parse_bi_monops()
    sbn_bench = _parse_sbn_benchmarks()
    usdidr = _parse_usdidr()
    snapshots = _parse_abo_and_phei_snapshots()
    bop_df, priv_df = _parse_seki_foreign_flows()

    daily_macro = _build_daily_macro(bi_rate, sbn_bench, monops, usdidr)
    srbi_auctions = _enrich_auctions(auctions_raw, daily_macro)
    carry_benchmarks = _build_carry_benchmarks(srbi_auctions, daily_macro, snapshots)
    srbi_monthly, foreign_srbi_flows = _build_monthly_and_quarterly(srbi_auctions, daily_macro, bop_df, priv_df)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            "Auction-level BI SRBI results (6M/9M/12M, 2023-09-15 to 2026-11-30) paired with daily BI Monetary "
            "Operations outstanding balances, BI Rate decisions, DJPPR daily primary-dealer sovereign benchmark yields "
            "(2Y/4Y SBSN and 5Y/10Y/15Y/20Y SUN as documented fallback for multi-year PHEI IGSYC history, supplemented by "
            "AsianBondsOnline/PHEI 1Y snapshots), ECB/Frankfurter USD/IDR daily reference rates (open fallback for BI JISDOR), "
            "and BI SEKI quarterly BOP Central Bank foreign debt flows (Table V.7) plus monthly private BI-paper holdings (Table I.2)."
        ),
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(srbi_auctions, "srbi_auctions")
    fz.write(bi_rate, "bi_rate")
    fz.write(daily_macro, "daily_macro")
    fz.write(carry_benchmarks, "carry_benchmarks")
    fz.write(foreign_srbi_flows, "foreign_srbi_flows")
    fz.write(srbi_monthly, "srbi_monthly")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(srbi_auctions, daily_macro)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"SRBI auction rows: {srbi_auctions.height} across {srbi_auctions['auction_date'].n_unique()} auction dates ({srbi_auctions['auction_date'].min()} -> {srbi_auctions['auction_date'].max()})")
    print(f"Tenors: {srbi_auctions['tenor_m'].value_counts().sort('tenor_m').to_dicts()}")
    print(f"Daily macro rows: {daily_macro.height} ({daily_macro['date'].min()} -> {daily_macro['date'].max()})")
    print(f"Monthly rows: {srbi_monthly.height} | Quarterly BOP rows: {foreign_srbi_flows.height}")


if __name__ == "__main__":
    main()
