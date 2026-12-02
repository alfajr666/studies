"""Offline build step for 2027-01-12-sbn-auction-demand.

Reads raw files from data/raw/ ONLY (zero network calls) and writes:
- data/frozen/auctions_summary.{parquet,csv}
- data/frozen/auction_series.{parquet,csv}
- data/frozen/auctions_monthly.{parquet,csv}
- data/frozen/worst_auctions.{parquet,csv}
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

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-01-12-sbn-auction-demand"
CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2023, 1, 1)
WINDOW_END = date(2026, 11, 30)

MONTH_MAP = {
    "januari": 1, "january": 1, "jan": 1,
    "februari": 2, "february": 2, "feb": 2,
    "maret": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "agustus": 8, "august": 8, "aug": 8, "agu": 8, "ags": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "october": 10, "oct": 10, "okt": 10,
    "november": 11, "nopember": 11, "nov": 11,
    "desember": 12, "december": 12, "dec": 12, "des": 12,
}


def _parse_id_date(text: str | None) -> date | None:
    if not text:
        return None
    clean = re.sub(r"\s+", " ", str(text)).strip()
    m1 = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})", clean)
    if m1:
        d, mon_s, y = int(m1.group(1)), m1.group(2).lower(), int(m1.group(3))
        mon = MONTH_MAP.get(mon_s)
        if mon:
            return date(y, mon, d)
    m2 = re.search(r"(\d{1,2})[-/]([A-Za-z]+)[-/](\d{2,4})", clean)
    if m2:
        d, mon_s, y_s = int(m2.group(1)), m2.group(2).lower(), m2.group(3)
        y = int(y_s) + (2000 if len(y_s) == 2 else 0)
        mon = MONTH_MAP.get(mon_s)
        if mon:
            return date(y, mon, d)
    return None


def _parse_num_id(text: str | None) -> float | None:
    if text is None:
        return None
    s = re.sub(r"\s+", "", str(text)).replace("%", "").strip()
    if not s or s in {"-", "–", "—", "N/A", "#N/A", "na", "Diskonto", "nihil"}:
        return None
    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        if re.match(r"^-?\d{1,3}(,\d{3})+$", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _parse_idr_trillion(text: str | None) -> float | None:
    """Parse IDR strings like 'Rp9,412 triliun', 'Rp500 miliar', 'Rp30.000.000.000.000,00', or '-'."""
    if text is None:
        return None
    s = re.sub(r"\s+", " ", str(text)).strip()
    if not s or s in {"-", "–", "—", "0", "nihil", "Nihil"}:
        return 0.0
    sl = s.lower()
    m = re.search(r"rp\s*([\d.,\s]+)\s*(triliun|miliar|milyar|juta)?", sl)
    if not m:
        raw_num = re.sub(r"\s+", "", s)
        # Bare number in DJPPR Indonesian text uses ',' as decimal separator
        if "." in raw_num and "," in raw_num:
            raw_num = raw_num.replace(".", "").replace(",", ".")
        elif "," in raw_num:
            raw_num = raw_num.replace(",", ".")
        try:
            return float(raw_num)
        except ValueError:
            return None

    num_str = re.sub(r"\s+", "", m.group(1))
    # In Indonesian DJPPR releases, '.' is thousands separator and ',' is ALWAYS decimal separator
    if "." in num_str and "," in num_str:
        if num_str.rfind(",") > num_str.rfind("."):
            num_str = num_str.replace(".", "").replace(",", ".")
        else:
            num_str = num_str.replace(",", "")
    elif "," in num_str:
        # e.g. '4,370' in 'Rp4,370 triliun' -> 4.370 (NEVER 4370!)
        num_str = num_str.replace(",", ".")
    elif "." in num_str:
        # e.g. 'Rp10.000.000.000.000' -> remove thousand dots if >= 2 dots or 3-digit groups
        if num_str.count(".") >= 2 or re.match(r"^\d{1,3}(\.\d{3})+$", num_str):
            num_str = num_str.replace(".", "")

    try:
        num = float(num_str)
    except ValueError:
        return None

    unit = m.group(2)
    if unit == "triliun":
        return num
    if unit in ("miliar", "milyar"):
        return num / 1000.0
    if unit == "juta":
        return num / 1_000_000.0
    if num >= 1e9:
        return num / 1e12
    return num


def _extract_page_konten(path: Path) -> tuple[str, str]:
    j = json.loads(path.read_text())
    d = j.get("Data") or {}
    title = str(d.get("Title") or "").strip()
    live = json.loads(d.get("PageContentLive") or "[]")
    konten: list[str] = []

    def _walk(obj: object) -> None:
        if isinstance(obj, dict):
            k = obj.get("@Konten")
            if k:
                konten.append(str(k))
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for x in obj:
                _walk(x)

    _walk(live)
    return title, "\n".join(konten)


def _html_to_plain_text(html: str) -> str:
    txt = re.sub(r"<[^>]+>", "", html).replace("&nbsp;", " ")
    txt = re.sub(r"\s+", " ", txt).strip()
    return re.sub(r"(?<=\d)\s+(?=\d)", "", txt)


def _parse_rencana_targets() -> tuple[dict[tuple[str, date], dict], dict[date, float]]:
    """Parse indicative and maximum targets from Rencana Lelang pages, plus any GSO award."""
    targets: dict[tuple[str, date], dict] = {}
    for p in sorted((RAW / "auctions" / "rencana").glob("*.json")):
        title, html = _extract_page_konten(p)
        dt = _parse_id_date(title)
        if dt is None or dt < WINDOW_START or dt > WINDOW_END:
            continue
        inst = "SBSN" if ("syariah" in title.lower() or "sukuk" in title.lower() or "sbsn" in title.lower()) else "SUN"
        txt = _html_to_plain_text(html)

        m_ind = re.search(
            r"Target\s*I\s*ndikatif\s*:?\s*(Rp\s*[\d.,]+(?:\s*(?:triliun|miliar|milyar))?)",
            txt,
            re.I,
        )
        if not m_ind:
            raise ValueError(f"Missing Target Indikatif in {p.name}")
        ind_t = _parse_idr_trillion(m_ind.group(1))
        if ind_t is None or ind_t <= 0:
            raise ValueError(f"Invalid Target Indikatif in {p.name}: {m_ind.group(1)}")

        m_max = re.search(
            r"Target\s*Maksimal\s*:?\s*(?:(\d+)\s*%\s*dari\s*target\s*indikatif|(Rp\s*[\d.,]+(?:\s*(?:triliun|miliar|milyar))?))",
            txt,
            re.I,
        )
        max_t = None
        if m_max:
            if m_max.group(1):
                max_t = round(ind_t * (float(m_max.group(1)) / 100.0), 4)
            elif m_max.group(2):
                max_t = _parse_idr_trillion(m_max.group(2))
        if max_t is None:
            max_t = round(ind_t * (2.0 if inst == "SBSN" else 1.5), 4)

        targets[(inst, dt)] = {
            "indicative_target_idr_t": round(ind_t, 4),
            "max_target_idr_t": round(max_t, 4),
        }

    # Check if there is a GSO press release in hasil/ (e.g. 2024-04-24 SBSN GSO)
    gso_by_main_date: dict[date, float] = {}
    for p in sorted((RAW / "auctions" / "hasil").glob("*.json")):
        title, html = _extract_page_konten(p)
        if "tambahan" not in title.lower() and "gso" not in title.lower():
            continue
        dt = _parse_id_date(title)
        if dt is None or dt < WINDOW_START or dt > WINDOW_END:
            continue
        txt = _html_to_plain_text(html)
        m_aw = re.search(r"nominal yang dimenangkan[^R]*?(Rp\s*[\d.,]+)", txt, re.I)
        if m_aw:
            val = _parse_idr_trillion(m_aw.group(1))
            if val is not None:
                # GSO settles/pairs with the prior day's regular SBSN auction (2024-04-23)
                gso_by_main_date[date.fromordinal(dt.toordinal() - 1)] = round(val, 4)

    return targets, gso_by_main_date


def _parse_table_rows(tbl) -> list[list[str]]:
    out = []
    for tr in tbl.css("tr"):
        cells = [re.sub(r"\s+", " ", td.text(strip=True)).strip() for td in tr.css("td, th")]
        if any(cells):
            out.append(cells)
    return out


def _clean_series_code(raw: str) -> str:
    s = re.sub(r"\([^)]*\)", "", raw).strip().upper()
    s = re.sub(r"\s+", "", s)
    return s


def _tenor_bucket(tenor_y: float | None) -> str:
    if tenor_y is None:
        return "Unknown"
    if tenor_y <= 1.5:
        return "<=1.5Y (Bills)"
    if tenor_y <= 5.5:
        return "1.5-5.5Y (Short-Belly)"
    if tenor_y <= 10.5:
        return "5.5-10.5Y (Belly)"
    if tenor_y <= 18.0:
        return "10.5-18Y (Long)"
    return ">18Y (Ultra-Long)"


def _parse_hasil_auctions(
    targets: dict[tuple[str, date], dict],
    gso_by_main_date: dict[date, float],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Parse all 2023-2026 primary SUN & SBSN auction HTML tables into summary and series DataFrames."""
    summary_rows: list[dict] = []
    series_rows: list[dict] = []

    for p in sorted((RAW / "auctions" / "hasil").glob("*.json")):
        title, html = _extract_page_konten(p)
        if "tambahan" in title.lower() or "gso" in title.lower():
            continue
        dt = _parse_id_date(title)
        if dt is None:
            dt = _parse_id_date(_html_to_plain_text(html))
        if dt is None or dt < WINDOW_START or dt > WINDOW_END:
            continue
        inst = "SBSN" if ("syariah" in title.lower() or "sukuk" in title.lower() or "sbsn" in title.lower()) else "SUN"

        tgt_info = targets.get((inst, dt))
        if tgt_info is None:
            raise ValueError(f"Missing Rencana Lelang target for {inst} {dt} ({p.name})")

        doc = LexborHTMLParser(html)
        tbls = doc.css("table")
        if len(tbls) < 2:
            raise ValueError(f"Expected >=2 tables in {p.name}, got {len(tbls)}")

        t_bid = _parse_table_rows(tbls[0])
        t_aw = _parse_table_rows(tbls[1])

        # Row 1 holds the series headers (after Row 0 'Keterangan' + 'Surat ...')
        bid_series = [_clean_series_code(x) for x in t_bid[1]]
        aw_series = [_clean_series_code(x) for x in t_aw[1]]
        if bid_series != aw_series:
            # Handle rare case where row 0 already contains headers if rowspan absent
            raise ValueError(f"Series mismatch between bid & award tables in {p.name}: {bid_series} vs {aw_series}")

        def _row_map(rows: list[list[str]]) -> dict[str, list[str]]:
            mp: dict[str, list[str]] = {}
            for r in rows[2:]:
                key = r[0].lower()
                mp[key] = r[1:]
            return mp

        bid_map = _row_map(t_bid)
        aw_map = _row_map(t_aw)

        def _find_vals(mp: dict[str, list[str]], *substrings: str) -> list[str] | None:
            for k, v in mp.items():
                if all(sub in k for sub in substrings):
                    return v
            return None

        inc_vals = _find_vals(bid_map, "penawaran", "masuk")
        way_vals = _find_vals(aw_map, "rata-rata tertimbang")
        cpn_vals = _find_vals(aw_map, "kupon") or _find_vals(aw_map, "imbalan")
        # Avoid matching 'Tanggal pembayaran imbalan' when looking for 'Tingkat imbalan'
        for k, v in aw_map.items():
            if ("tingkat kupon" in k or "tingkat imbalan" in k):
                cpn_vals = v
                break
        mat_vals = _find_vals(aw_map, "jatuh tempo")
        aw_nom_vals = _find_vals(aw_map, "nominal dimenangkan") or _find_vals(aw_map, "jumlah nominal")
        # Distinguish non-kompetitif from kompetitif
        comp_exact = None
        noncomp_exact = None
        for k, v in aw_map.items():
            if "non-kompetitif" in k or "non kompetitif" in k:
                noncomp_exact = v
            elif "kompetitif" in k:
                comp_exact = v

        if inc_vals is None or aw_nom_vals is None or mat_vals is None:
            raise ValueError(f"Missing core row in {p.name}: inc={inc_vals is not None}, aw={aw_nom_vals is not None}, mat={mat_vals is not None}")

        # Parse issuance_type (new vs reopening) from intro text
        plain = _html_to_plain_text(html)
        issuance_map: dict[str, str] = {}
        for ser in bid_series:
            m_it = re.search(rf"{re.escape(ser)}\s*\(([^)]+)\)", plain, re.I)
            if m_it:
                lbl = m_it.group(1).lower()
                issuance_map[ser] = "new" if "new" in lbl else ("reopening" if "reopen" in lbl else lbl)
            else:
                issuance_map[ser] = "unknown"

        # Parse headline totals from paragraphs for cross-check
        m_tot_inc = re.search(r"Total penawaran yang masuk sebesar\s*(Rp\s*[\d.,]+(?:\s*(?:triliun|miliar))?)", plain, re.I)
        m_tot_aw = re.search(r"nominal yang dimenangkan[^R]*?(Rp\s*[\d.,]+(?:\s*(?:triliun|miliar))?)", plain, re.I)
        hdr_inc = _parse_idr_trillion(m_tot_inc.group(1)) if m_tot_inc else None
        hdr_aw = _parse_idr_trillion(m_tot_aw.group(1)) if m_tot_aw else None

        sum_inc = 0.0
        sum_aw = 0.0
        n_aw_series = 0

        for i, ser in enumerate(bid_series):
            inc_t = _parse_idr_trillion(inc_vals[i]) if i < len(inc_vals) else 0.0
            aw_t = _parse_idr_trillion(aw_nom_vals[i]) if i < len(aw_nom_vals) else 0.0
            inc_t = inc_t or 0.0
            aw_t = aw_t or 0.0
            sum_inc += inc_t
            sum_aw += aw_t
            if aw_t > 0:
                n_aw_series += 1

            way = _parse_num_id(way_vals[i]) if (way_vals and i < len(way_vals)) else None
            cpn = _parse_num_id(cpn_vals[i]) if (cpn_vals and i < len(cpn_vals)) else None
            mat_dt = _parse_id_date(mat_vals[i]) if i < len(mat_vals) else None
            tenor_y = round((mat_dt - dt).days / 365.25, 3) if mat_dt else None

            comp_t = _parse_idr_trillion(comp_exact[i]) if (comp_exact and i < len(comp_exact)) else None
            noncomp_t = _parse_idr_trillion(noncomp_exact[i]) if (noncomp_exact and i < len(noncomp_exact)) else None
            ser_btc = round(inc_t / aw_t, 4) if aw_t > 0 else None

            series_rows.append(
                {
                    "auction_date": dt,
                    "year": dt.year,
                    "year_month": dt.strftime("%Y-%m"),
                    "instrument": inst,
                    "series": ser,
                    "issuance_type": issuance_map.get(ser, "unknown"),
                    "maturity_date": mat_dt,
                    "tenor_y": tenor_y,
                    "tenor_bucket": _tenor_bucket(tenor_y),
                    "coupon_pct": round(cpn, 5) if cpn is not None else None,
                    "incoming_idr_t": round(inc_t, 5),
                    "awarded_idr_t": round(aw_t, 5),
                    "competitive_idr_t": round(comp_t, 5) if comp_t is not None else None,
                    "non_competitive_idr_t": round(noncomp_t, 5) if noncomp_t is not None else None,
                    "bid_to_cover": ser_btc,
                    "way_pct": round(way, 5) if (way is not None and aw_t > 0) else None,
                }
            )

        # Prefer headline total if within rounding tolerance, else sum of series
        if hdr_inc is not None and abs(hdr_inc - sum_inc) >= 0.05:
            print(f"  WARN inc mismatch {inst} {dt}: hdr={hdr_inc} vs sum={sum_inc:.4f}")
        if hdr_aw is not None and abs(hdr_aw - sum_aw) >= 0.05:
            print(f"  WARN aw mismatch {inst} {dt}: hdr={hdr_aw} vs sum={sum_aw:.4f}")
        tot_inc = round(hdr_inc if (hdr_inc is not None and abs(hdr_inc - sum_inc) < 0.05) else sum_inc, 4)
        tot_aw = round(hdr_aw if (hdr_aw is not None and abs(hdr_aw - sum_aw) < 0.05) else sum_aw, 4)
        ind_t = tgt_info["indicative_target_idr_t"]
        max_t = tgt_info["max_target_idr_t"]
        gso_t = gso_by_main_date.get(dt, 0.0) if inst == "SBSN" else 0.0

        btc = round(tot_inc / tot_aw, 4) if tot_aw > 0 else None
        aw_to_tgt = round(tot_aw / ind_t, 4)
        inc_to_tgt = round(tot_inc / ind_t, 4)
        aw_to_max = round(tot_aw / max_t, 4)

        summary_rows.append(
            {
                "auction_date": dt,
                "year": dt.year,
                "year_month": dt.strftime("%Y-%m"),
                "instrument": inst,
                "indicative_target_idr_t": ind_t,
                "max_target_idr_t": max_t,
                "incoming_bids_idr_t": tot_inc,
                "awarded_idr_t": tot_aw,
                "gso_awarded_idr_t": gso_t,
                "bid_to_cover": btc,
                "incoming_to_target": inc_to_tgt,
                "awarded_to_target": aw_to_tgt,
                "awarded_to_max_target": aw_to_max,
                "below_target": tot_aw < ind_t - 1e-4,
                "shortfall_idr_t": round(max(0.0, ind_t - tot_aw), 4),
                "n_series_offered": len(bid_series),
                "n_series_awarded": n_aw_series,
                "source_slug": p.stem,
            }
        )

    df_sum = pl.DataFrame(summary_rows).unique(subset=["auction_date", "instrument"]).sort(["auction_date", "instrument"])
    df_ser = pl.DataFrame(series_rows).unique(subset=["auction_date", "instrument", "series"]).sort(["auction_date", "instrument", "tenor_y"])
    return df_sum, df_ser


def _parse_djppr_sun_xlsx(path: Path) -> list[dict]:
    """Parse SUN 2023/2024 XLSX into long records (date, curve, tenor_label, maturity_date, yield_pct)."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    all_rows = list(ws.iter_rows(values_only=True))
    # Row 4 holds maturity dates at columns 1, 3, 5, 7
    mat_row = all_rows[4]
    tenors = [(1, "5Y"), (3, "10Y"), (5, "15Y"), (7, "20Y")]
    mats = {lbl: (mat_row[col].date() if isinstance(mat_row[col], datetime) else None) for col, lbl in tenors}

    recs: list[dict] = []
    for r in all_rows[6:]:
        if not r or not isinstance(r[0], datetime):
            continue
        d = r[0].date()
        if d < WINDOW_START or d > CUTOFF:
            continue
        for col, lbl in tenors:
            yv = r[col + 1]
            if yv is None or isinstance(yv, str):
                continue
            fv = float(yv)
            ypct = round(fv * 100.0 if fv < 1.0 else fv, 4)
            md = mats[lbl]
            if md is not None:
                recs.append(
                    {
                        "date": d,
                        "curve": "SUN",
                        "tenor_label": lbl,
                        "maturity_date": md,
                        "bench_tenor_y": round((md - d).days / 365.25, 4),
                        "yield_pct": ypct,
                    }
                )
    return recs


def _parse_djppr_pdf(path: Path, curve: str) -> list[dict]:
    """Parse DJPPR SUN (5/10/15/20Y) or SBSN (2/4/13/25Y) PDF into long curve records."""
    recs: list[dict] = []
    tenor_labels = ["5Y", "10Y", "15Y", "20Y"] if curve == "SUN" else ["2Y", "4Y", "13Y", "25Y"]
    mats: dict[str, date | None] = {}

    with pdfplumber.open(path) as pdf:
        for pg in pdf.pages:
            for tbl in pg.extract_tables():
                # Find maturity row inside table headers if not yet set
                if not mats:
                    for r in tbl[:6]:
                        if not r:
                            continue
                        row_dates = [_parse_id_date(str(c)) if c else None for c in r]
                        valid_mats = [row_dates[col] for col in (1, 3, 5, 7) if col < len(row_dates) and row_dates[col] is not None]
                        if len(valid_mats) >= 3 and r[0] is None:
                            for idx, lbl in enumerate(tenor_labels):
                                col = 1 + 2 * idx
                                mats[lbl] = row_dates[col] if col < len(row_dates) else None
                            break

                for r in tbl:
                    if not r or not r[0]:
                        continue
                    d = _parse_id_date(str(r[0]))
                    if d is None or d < WINDOW_START or d > CUTOFF:
                        continue
                    for idx, lbl in enumerate(tenor_labels):
                        y_col = 2 + 2 * idx
                        if y_col >= len(r):
                            continue
                        ypct = _parse_num_id(r[y_col])
                        md = mats.get(lbl)
                        if ypct is not None and md is not None:
                            recs.append(
                                {
                                    "date": d,
                                    "curve": curve,
                                    "tenor_label": lbl,
                                    "maturity_date": md,
                                    "bench_tenor_y": round((md - d).days / 365.25, 4),
                                    "yield_pct": round(ypct, 4),
                                }
                            )
    return recs


def _load_all_benchmarks() -> pl.DataFrame:
    bdir = RAW / "benchmarks"
    recs: list[dict] = []
    recs.extend(_parse_djppr_sun_xlsx(bdir / "djppr_sun_2023.xlsx"))
    recs.extend(_parse_djppr_sun_xlsx(bdir / "djppr_sun_2024.xlsx"))
    recs.extend(_parse_djppr_pdf(bdir / "djppr_sun_2025.pdf", "SUN"))
    recs.extend(_parse_djppr_pdf(bdir / "djppr_sun_2026.pdf", "SUN"))
    for yr in (2023, 2024, 2025, 2026):
        recs.extend(_parse_djppr_pdf(bdir / f"djppr_sbsn_{yr}.pdf", "SBSN"))
    return pl.DataFrame(recs).unique(subset=["date", "curve", "tenor_label"]).sort(["date", "curve", "bench_tenor_y"])


def _interpolate_series_tails(series_df: pl.DataFrame, bench_df: pl.DataFrame) -> pl.DataFrame:
    """Match each awarded coupon/PBS series to linear interpolation of DJPPR benchmark yields on auction_date."""
    # Pre-index benchmarks by date -> {"SUN": [(tau, y), ...], "SBSN": [(tau, y), ...], "ALL": [...]}
    by_date: dict[date, dict[str, list[tuple[float, float]]]] = {}
    for row in bench_df.iter_rows(named=True):
        d = row["date"]
        c = row["curve"]
        pt = (float(row["bench_tenor_y"]), float(row["yield_pct"]))
        bucket = by_date.setdefault(d, {"SUN": [], "SBSN": [], "ALL": []})
        bucket[c].append(pt)
        bucket["ALL"].append(pt)

    for d in by_date:
        for k in ("SUN", "SBSN", "ALL"):
            by_date[d][k].sort(key=lambda x: x[0])

    curve_dates = {
        k: sorted(d for d, curves in by_date.items() if len(curves[k]) >= 2)
        for k in ("SUN", "SBSN", "ALL")
    }

    def _nearest_bench_date(target_d: date, curve_key: str) -> date | None:
        # Backward lookup up to 7 calendar days per curve (zero look-ahead)
        best = None
        for bd in curve_dates[curve_key]:
            if bd <= target_d and (target_d - bd).days <= 7:
                best = bd
            elif bd > target_d:
                break
        return best

    def _interp(pts: list[tuple[float, float]], tau: float) -> tuple[float | None, str]:
        if len(pts) < 2:
            return None, "insufficient_curve"
        taus = [p[0] for p in pts]
        ylds = [p[1] for p in pts]
        if taus[0] <= tau <= taus[-1]:
            return float(np.interp(tau, taus, ylds)), "interp"
        if tau < taus[0] and (taus[0] - tau) <= 1.5:
            slope = (ylds[1] - ylds[0]) / max(0.1, (taus[1] - taus[0]))
            return float(ylds[0] + slope * (tau - taus[0])), "short_extrap"
        if tau > taus[-1] and (tau - taus[-1]) <= 2.5:
            # Small clamp at long end (e.g. 25Y PBS038 when remaining tenor is 25.5Y vs 24.5Y)
            return float(ylds[-1]), "long_anchor"
        return None, "out_of_range"

    bench_y_list: list[float | None] = []
    tail_bps_list: list[float | None] = []
    tail_method_list: list[str] = []

    for r in series_df.iter_rows(named=True):
        ser = r["series"]
        inst = r["instrument"]
        tau = r["tenor_y"]
        way = r["way_pct"]
        dt = r["auction_date"]

        # Skip discount bills (SPN / SPN-S <= 1.2Y) because DJPPR benchmark quotes start at 2Y
        if ser.startswith("SPN") or tau is None or tau < 1.3 or way is None:
            bench_y_list.append(None)
            tail_bps_list.append(None)
            tail_method_list.append("bill_or_unallocated")
            continue

        if inst == "SBSN":
            bd = _nearest_bench_date(dt, "SBSN")
            if bd is None:
                bench_y_list.append(None)
                tail_bps_list.append(None)
                tail_method_list.append("no_bench_date")
                continue
            by, mode = _interp(by_date[bd]["SBSN"], tau)
            method = f"sbsn_{mode}"
        else:
            bd_sun = _nearest_bench_date(dt, "SUN")
            if bd_sun is not None and tau >= by_date[bd_sun]["SUN"][0][0] - 1.5:
                by, mode = _interp(by_date[bd_sun]["SUN"], tau)
                method = f"sun_{mode}"
            else:
                bd_all = _nearest_bench_date(dt, "ALL")
                if bd_all is None:
                    by, mode = None, "no_bench_date"
                else:
                    by, mode = _interp(by_date[bd_all]["ALL"], tau)
                method = f"combined_{mode}"

        if by is None:
            bench_y_list.append(None)
            tail_bps_list.append(None)
            tail_method_list.append(method)
        else:
            bench_y_list.append(round(by, 4))
            tail_bps_list.append(round((way - by) * 100.0, 2))
            tail_method_list.append(method)

    return series_df.with_columns(
        pl.Series("bench_yield_pct", bench_y_list, dtype=pl.Float64),
        pl.Series("tail_bps", tail_bps_list, dtype=pl.Float64),
        pl.Series("tail_method", tail_method_list, dtype=pl.String),
    )


def _parse_macro() -> tuple[pl.DataFrame, pl.DataFrame]:
    html = (RAW / "macro" / "bi_rate.html").read_text(errors="replace")
    doc = LexborHTMLParser(html)
    raw_json = None
    for inp in doc.css("input"):
        if "HiddenFieldChartData" in (inp.attributes.get("name") or ""):
            raw_json = inp.attributes.get("value")
            break
    if not raw_json:
        raise ValueError("HiddenFieldChartData not found in bi_rate.html")
    bi_recs = []
    for ts_ms, val, _ in json.loads(raw_json):
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if dt <= CUTOFF:
            bi_recs.append({"date": dt, "bi_rate_pct": round(float(val), 2)})
    bi_df = pl.DataFrame(bi_recs).unique(subset=["date"]).sort("date")

    fx_raw = json.loads((RAW / "macro" / "usdidr_frankfurter.json").read_text())
    fx_recs = [
        {"date": date.fromisoformat(k), "usdidr": round(float(v["IDR"]), 2)}
        for k, v in sorted(fx_raw["rates"].items())
        if date.fromisoformat(k) <= CUTOFF
    ]
    fx_df = pl.DataFrame(fx_recs).sort("date")
    return bi_df, fx_df


def _enrich_summary(
    summary: pl.DataFrame,
    series: pl.DataFrame,
    bi_df: pl.DataFrame,
    fx_df: pl.DataFrame,
) -> pl.DataFrame:
    """Attach auction-level tail stats, tenor shares, and macro context to auctions_summary."""
    # Tail stats per auction (only series with tail_bps not null)
    tail_agg = (
        series.filter(pl.col("tail_bps").is_not_null())
        .group_by(["auction_date", "instrument"])
        .agg(
            pl.len().alias("n_tail_series"),
            pl.col("tail_bps").mean().round(2).alias("mean_tail_bps"),
            (
                (pl.col("tail_bps") * pl.col("awarded_idr_t")).sum()
                / pl.col("awarded_idr_t").sum()
            ).round(2).alias("weighted_tail_bps"),
            pl.col("tail_bps").max().round(2).alias("max_tail_bps"),
            (
                (pl.col("way_pct") * pl.col("awarded_idr_t")).sum()
                / pl.col("awarded_idr_t").sum()
            ).round(4).alias("bond_avg_way_pct"),
        )
    )

    # Tenor composition of incoming bids per auction
    tenor_agg = (
        series.group_by(["auction_date", "instrument"])
        .agg(
            pl.col("incoming_idr_t").filter(pl.col("tenor_y") <= 1.5).sum().round(4).alias("inc_short_bills_idr_t"),
            pl.col("incoming_idr_t").filter((pl.col("tenor_y") > 1.5) & (pl.col("tenor_y") <= 5.5)).sum().round(4).alias("inc_short_belly_idr_t"),
            pl.col("incoming_idr_t").filter((pl.col("tenor_y") > 5.5) & (pl.col("tenor_y") <= 10.5)).sum().round(4).alias("inc_belly_idr_t"),
            pl.col("incoming_idr_t").filter(pl.col("tenor_y") > 10.5).sum().round(4).alias("inc_long_idr_t"),
            pl.col("awarded_idr_t").filter(pl.col("tenor_y") <= 1.5).sum().round(4).alias("aw_short_bills_idr_t"),
            pl.col("awarded_idr_t").filter(pl.col("tenor_y") > 1.5).sum().round(4).alias("aw_bonds_idr_t"),
        )
    )

    enriched = (
        summary.join(tail_agg, on=["auction_date", "instrument"], how="left")
        .join(tenor_agg, on=["auction_date", "instrument"], how="left")
        .with_columns(
            pl.when(pl.col("incoming_bids_idr_t") > 0)
            .then((pl.col("inc_short_bills_idr_t") / pl.col("incoming_bids_idr_t") * 100.0).round(2))
            .otherwise(None)
            .alias("bills_bid_share_pct"),
            pl.when(pl.col("incoming_bids_idr_t") > 0)
            .then(((pl.col("inc_belly_idr_t") + pl.col("inc_long_idr_t")) / pl.col("incoming_bids_idr_t") * 100.0).round(2))
            .otherwise(None)
            .alias("duration_bid_share_pct"),
        )
        .sort("auction_date")
        .join_asof(bi_df, left_on="auction_date", right_on="date", strategy="backward")
        .join_asof(fx_df, left_on="auction_date", right_on="date", strategy="backward", tolerance="7d")
        .sort(["auction_date", "instrument"])
    )
    return enriched


def _build_monthly(summary: pl.DataFrame) -> pl.DataFrame:
    """Build monthly panel by instrument (SUN, SBSN) plus combined ALL."""
    def _agg(df_in: pl.DataFrame, inst_label: str | None = None) -> pl.DataFrame:
        grp = ["year_month"] if inst_label else ["year_month", "instrument"]
        out = (
            df_in.group_by(grp)
            .agg(
                pl.col("year").first().alias("year"),
                pl.len().alias("n_auctions"),
                pl.col("indicative_target_idr_t").sum().round(2).alias("total_target_idr_t"),
                pl.col("incoming_bids_idr_t").sum().round(2).alias("total_incoming_idr_t"),
                pl.col("awarded_idr_t").sum().round(2).alias("total_awarded_idr_t"),
                pl.col("bid_to_cover").mean().round(3).alias("mean_btc"),
                pl.col("bid_to_cover").median().round(3).alias("median_btc"),
                pl.col("below_target").sum().alias("n_below_target"),
                (pl.col("below_target").mean() * 100.0).round(1).alias("pct_below_target"),
                pl.col("weighted_tail_bps").mean().round(2).alias("mean_tail_bps"),
                pl.col("bills_bid_share_pct").mean().round(1).alias("mean_bills_share_pct"),
                pl.col("bi_rate_pct").last().alias("bi_rate_pct"),
                pl.col("usdidr").last().alias("usdidr_end"),
            )
            .with_columns(
                pl.when(pl.col("total_awarded_idr_t") > 0)
                .then((pl.col("total_incoming_idr_t") / pl.col("total_awarded_idr_t")).round(3))
                .otherwise(None)
                .alias("agg_btc"),
                (pl.col("total_awarded_idr_t") / pl.col("total_target_idr_t")).round(3).alias("agg_awarded_to_target"),
            )
        )
        if inst_label:
            out = out.with_columns(pl.lit(inst_label).alias("instrument"))
        return out

    m_inst = _agg(summary)
    m_all = _agg(summary, "ALL").select(m_inst.columns)
    combined = pl.concat([m_inst, m_all]).sort(["year_month", "instrument"])

    # Flag stress months objectively on the ALL aggregate:
    # agg_btc < 1.80 OR agg_awarded_to_target < 0.90 OR mean_tail_bps >= 5.0
    stress_ym = (
        combined.filter(pl.col("instrument") == "ALL")
        .with_columns(
            (
                (pl.col("agg_btc").fill_null(0.0) < 1.80)
                | (pl.col("agg_awarded_to_target") < 0.90)
                | (pl.col("mean_tail_bps").fill_null(0.0) >= 5.0)
            ).alias("is_stress_month")
        )
        .select(["year_month", "is_stress_month"])
    )
    return combined.join(stress_ym, on="year_month", how="left").sort(["year_month", "instrument"])


def _build_worst_auctions(summary: pl.DataFrame) -> pl.DataFrame:
    """Rank auctions by composite funding-stress severity (low BTC, below-target shortfall, wide tail)."""
    # Compute z-like stress score using sample stats on primary auctions
    df = summary.with_columns(
        (1.0 - pl.col("awarded_to_target")).clip(lower_bound=0.0).alias("_shortfall_frac"),
        pl.col("weighted_tail_bps").fill_null(0.0).alias("_tail_fill"),
        pl.col("bid_to_cover").fill_null(0.0).alias("_btc_fill"),
    )
    # Composite stress index: shortfall penalty + low-BTC penalty + positive tail penalty
    scored = (
        df.with_columns(
            (
                (pl.col("_shortfall_frac") * 4.0)
                + ((2.0 - pl.col("_btc_fill")).clip(lower_bound=0.0) * 1.5)
                + (pl.col("_tail_fill").clip(lower_bound=0.0) / 10.0)
            ).round(3).alias("stress_score")
        )
        .drop(["_shortfall_frac", "_tail_fill", "_btc_fill"])
        .sort(["stress_score", "awarded_to_target", "bid_to_cover"], descending=[True, False, False])
        .with_row_index("stress_rank", offset=1)
    )
    return scored


def _generate_hero_png(summary: pl.DataFrame) -> Path:
    """Render 1200x630 Delomite dark-theme hero PNG: SUN vs SBSN Bid-to-Cover & Target Shortfalls."""
    W, H = 1200, 630
    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid = (36, 36, 42)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    grey = (138, 138, 147)
    red = (217, 83, 79)
    white = (230, 230, 230)

    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ]
    fp = next((p for p in font_candidates if Path(p).exists()), None)
    if fp:
        f_title = ImageFont.truetype(fp, 25)
        f_sub = ImageFont.truetype(fp, 15)
        f_axis = ImageFont.truetype(fp, 13)
        f_lbl = ImageFont.truetype(fp, 14)
    else:
        f_title = f_sub = f_axis = f_lbl = ImageFont.load_default()

    draw.text((56, 32), "SUN & SBSN Auction Demand: Reading the Stress Signals", fill=white, font=f_title)
    draw.text((56, 68), "Primary auction bid-to-cover (x) and below-target shortfalls · Jan 2023 – Nov 2026", fill=grey, font=f_sub)

    cx0, cy0, cx1, cy1 = 80, 118, 1140, 505
    draw.rectangle([cx0, cy0, cx1, cy1], fill=panel, outline=grid)

    btc_max = max(5.5, float(summary["bid_to_cover"].drop_nulls().max() or 5.0) * 1.08)
    btc_max = min(btc_max, 8.0)

    def _xy(d: date, v: float) -> tuple[float, float]:
        t0 = WINDOW_START.toordinal()
        t1 = CUTOFF.toordinal()
        xx = cx0 + (d.toordinal() - t0) / (t1 - t0) * (cx1 - cx0)
        vv = min(max(v, 0.0), btc_max)
        yy = cy1 - (vv / btc_max) * (cy1 - cy0)
        return xx, yy

    for tick in [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]:
        if tick > btc_max:
            continue
        _, yy = _xy(WINDOW_START, tick)
        draw.line([(cx0, yy), (cx1, yy)], fill=grid, width=1)
        draw.text((34, yy - 8), f"{tick:.1f}x", fill=grey, font=f_axis)

    for yr in (2024, 2025, 2026):
        xd, _ = _xy(date(yr, 1, 1), 0.0)
        draw.line([(xd, cy0), (xd, cy1)], fill=grid, width=1)
        draw.text((xd - 18, cy1 + 10), str(yr), fill=grey, font=f_axis)

    # 1.5x stress threshold line
    _, y_ref = _xy(WINDOW_START, 1.5)
    for x in range(cx0, cx1, 14):
        draw.line([(x, y_ref), (min(x + 7, cx1), y_ref)], fill=red, width=1)

    sun = summary.filter((pl.col("instrument") == "SUN") & pl.col("bid_to_cover").is_not_null())
    sbsn = summary.filter((pl.col("instrument") == "SBSN") & pl.col("bid_to_cover").is_not_null())

    sun_pts = [_xy(r["auction_date"], r["bid_to_cover"]) for r in sun.iter_rows(named=True)]
    sbsn_pts = [_xy(r["auction_date"], r["bid_to_cover"]) for r in sbsn.iter_rows(named=True)]
    if len(sbsn_pts) > 1:
        draw.line(sbsn_pts, fill=teal, width=2)
    if len(sun_pts) > 1:
        draw.line(sun_pts, fill=gold, width=3)

    # Mark below-target auctions
    for r in summary.filter(pl.col("below_target")).iter_rows(named=True):
        val = r["bid_to_cover"] if r["bid_to_cover"] is not None else 0.2
        xx, yy = _xy(r["auction_date"], val)
        draw.ellipse([xx - 5, yy - 5, xx + 5, yy + 5], fill=red, outline=white)

    draw.line([(cx0 + 18, cy0 + 20), (cx0 + 50, cy0 + 20)], fill=gold, width=4)
    draw.text((cx0 + 58, cy0 + 11), f"SUN (n={sun.height})", fill=white, font=f_lbl)
    draw.line([(cx0 + 185, cy0 + 20), (cx0 + 217, cy0 + 20)], fill=teal, width=3)
    draw.text((cx0 + 225, cy0 + 11), f"SBSN (n={sbsn.height})", fill=white, font=f_lbl)
    draw.ellipse([cx0 + 365, cy0 + 15, cx0 + 375, cy0 + 25], fill=red, outline=white)
    draw.text((cx0 + 383, cy0 + 11), "Below indicative target", fill=white, font=f_lbl)

    n_tot = summary.height
    n_below = int(summary["below_target"].sum())
    med_btc = float(summary["bid_to_cover"].drop_nulls().median() or 0.0)
    kpi = f"{n_tot} primary auctions  ·  Median BTC: {med_btc:.2f}x  ·  Below-target awards: {n_below} ({n_below / n_tot * 100:.1f}%)"
    draw.text((56, 550), kpi, fill=gold, font=f_sub)
    draw.text((56, 584), f"Source: DJPPR Ministry of Finance · Cutoff {CUTOFF.isoformat()} · research.delomite.com", fill=grey, font=f_axis)

    out = FIGURES / "hero.png"
    img.save(out, format="PNG")
    return out


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull {SLUG}` first.")

    targets, gso_map = _parse_rencana_targets()
    summary_raw, series_raw = _parse_hasil_auctions(targets, gso_map)
    bench_df = _load_all_benchmarks()
    series_df = _interpolate_series_tails(series_raw, bench_df)
    bi_df, fx_df = _parse_macro()

    auctions_summary = _enrich_summary(summary_raw, series_df, bi_df, fx_df)
    auctions_monthly = _build_monthly(auctions_summary)
    worst_auctions = _build_worst_auctions(auctions_summary)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            "Primary Indonesian government bond auctions (SUN & SBSN, 2023-01-01 to 2026-11-30) parsed from DJPPR "
            "Hasil Lelang and Rencana Lelang announcements, excluding debt switches/buybacks and isolating the single "
            "2024-04-24 SBSN Greenshoe Option (Rp 5.925 T) into gso_awarded_idr_t on the 2024-04-23 SBSN tender. "
            "Auction tails (WAY minus linearly interpolated DJPPR daily primary-dealer benchmark curve in bps) are "
            "computed for coupon-bearing FR/PBS series >= 1.3Y; short-term discount bills (SPN/SPN-S) have null tails "
            "because DJPPR daily benchmark quotes start at 2Y."
        ),
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(auctions_summary, "auctions_summary")
    fz.write(series_df, "auction_series")
    fz.write(auctions_monthly, "auctions_monthly")
    fz.write(worst_auctions, "worst_auctions")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(auctions_summary)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"Primary auctions: {auctions_summary.height} ({auctions_summary['auction_date'].min()} -> {auctions_summary['auction_date'].max()})")
    print("By instrument:", auctions_summary.group_by("instrument").len().sort("instrument").to_dicts())
    print("By year & instrument:", auctions_summary.group_by(["year", "instrument"]).agg(
        pl.len().alias("n"),
        pl.col("bid_to_cover").median().round(2).alias("med_btc"),
        pl.col("below_target").sum().alias("n_below"),
        pl.col("weighted_tail_bps").median().round(2).alias("med_tail_bps"),
    ).sort(["year", "instrument"]).to_dicts())
    print(f"Series rows: {series_df.height} | Tail-matched series: {series_df.filter(pl.col('tail_bps').is_not_null()).height}")


if __name__ == "__main__":
    main()
