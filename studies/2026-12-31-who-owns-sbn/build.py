"""Offline step for 2026-12-31-who-owns-sbn: raw files -> frozen Parquet/CSV + manifest.json.

Must not use the network. Re-running on the same raw files must give identical output.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import openpyxl
import pdfplumber
import polars as pl

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"

CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2019, 1, 2)
WINDOW_END = CUTOFF

HOLDER_COLS = [
    "banks",
    "bi_net",
    "foreign",
    "insurance_pension",
    "mutual_funds",
    "individuals",
    "others",
]

HOLDER_LABELS = {
    "banks": "Commercial Banks",
    "bi_net": "Bank Indonesia (net)",
    "foreign": "Foreign (Non-Resident)",
    "insurance_pension": "Insurance & Pension Funds",
    "mutual_funds": "Mutual Funds",
    "individuals": "Individuals (Retail)",
    "others": "Other Domestic",
}

MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "mei": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "agu": 8,
    "ags": 8,
    "sep": 9,
    "oct": 10,
    "okt": 10,
    "nov": 11,
    "dec": 12,
    "des": 12,
}


def _parse_id_float(raw: object) -> float:
    """Parse Indonesian ('1 .299,19') or English ('1 ,130.25') formatted numbers, incl. '(39,51)' negatives."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s or s in {"-", "–", "—", "n/a", "N/A"}:
        return 0.0
    s = re.sub(r"\s+", "", s)
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    elif s.startswith("-"):
        neg = True
        s = s[1:]
    has_comma = "," in s
    has_dot = "." in s
    if has_comma and has_dot:
        if s.rfind(",") > s.rfind("."):
            # Indonesian locale: '.' thousands, ',' decimal
            s = s.replace(".", "").replace(",", ".")
        else:
            # English locale: ',' thousands, '.' decimal
            s = s.replace(",", "")
    elif has_comma:
        # Comma followed by 3 digits is thousands; otherwise decimal (DJPPR uses 2 decimal places)
        after = s.rsplit(",", 1)[1]
        s = s.replace(",", "") if len(after) == 3 else s.replace(",", ".")
    val = float(s)
    return -val if neg else val


def _parse_date_token(tok: object) -> date | None:
    """Parse date cell from XLSX (datetime/date/str) or PDF ('2-Nov-26', '30-Dec-25')."""
    if tok is None:
        return None
    if isinstance(tok, datetime):
        return tok.date()
    if isinstance(tok, date):
        return tok
    s = re.sub(r"\s+", "", str(tok).strip())
    if not s:
        return None
    m = re.match(r"^(\d{1,2})[-/]([A-Za-z]{3,})[-/](\d{2,4})$", s)
    if not m:
        return None
    day = int(m.group(1))
    mon_key = m.group(2).lower()[:3]
    if mon_key not in MONTH_ABBR:
        return None
    yr = int(m.group(3))
    if yr < 100:
        yr += 2000
    try:
        return date(yr, MONTH_ABBR[mon_key], day)
    except ValueError:
        return None


def _parse_xlsx_ownership(path: Path) -> list[dict]:
    """Parse one annual DJPPR SBN ownership Excel file (2019-2024)."""
    m_yr = re.search(r"(\d{4})", path.name)
    file_year = int(m_yr.group(1)) if m_yr else None
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    records: list[dict] = []
    for sname in wb.sheetnames:
        ws = wb[sname]
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) < 18:
            continue

        # Locate Section A header row ('INSTITUSI') and subheader row ('SUN', 'SBSN', 'TOTAL')
        inst_row_idx = None
        for idx, r in enumerate(rows[:15]):
            if r and r[0] is not None and "institusi" in str(r[0]).lower():
                inst_row_idx = idx
                break
        if inst_row_idx is None:
            continue

        date_row = rows[inst_row_idx]
        sub_row = rows[inst_row_idx + 1]

        # Build row-label lookup strictly inside Section A (stop before 'B. Dalam Persentase')
        row_map: dict[str, tuple] = {}
        for r in rows[inst_row_idx + 2 :]:
            lbl_raw = r[0] if r else None
            if lbl_raw is None:
                continue
            lbl = re.sub(r"\s+", " ", str(lbl_raw)).strip().lower()
            if lbl.startswith("b.") or "persentase" in lbl:
                break
            if lbl.startswith("bank*"):
                row_map["banks"] = r
            elif "bank konvensional" in lbl:
                row_map["banks_conv"] = r
            elif "bank syariah" in lbl:
                row_map["banks_islamic"] = r
            elif "bank indonesia" in lbl and "net" in lbl:
                row_map["bi_net"] = r
            elif "bank indonesia" in lbl and "gross" in lbl:
                row_map["bi_gross"] = r
            elif "operasi moneter" in lbl:
                row_map["bi_monops"] = r
            elif lbl == "non-bank" or lbl == "non bank":
                row_map["non_bank"] = r
            elif "reksadana" in lbl:
                row_map["mutual_funds"] = r
            elif "asuransi dan dana pensiun" in lbl:
                row_map["insurance_pension"] = r
            elif lbl == "asuransi":
                row_map["insurance_only"] = r
            elif lbl == "dana pensiun":
                row_map["pension_only"] = r
            elif lbl == "non residen" or lbl == "non-residen":
                row_map["foreign"] = r
            elif "bank sentral negara asing" in lbl or "pemerintah & bank sentral" in lbl:
                row_map["foreign_sovereign_cb"] = r
            elif "individu" in lbl:
                row_map["individuals"] = r
            elif "lain-lain" in lbl or "lainnya" in lbl:
                row_map["others"] = r
            elif lbl == "total":
                row_map["total"] = r

        if "total" not in row_map or "banks" not in row_map or "foreign" not in row_map:
            continue

        # Iterate every TOTAL column in Section A
        for j in range(1, len(sub_row)):
            sub = str(sub_row[j]).strip().upper() if sub_row[j] is not None else ""
            if sub != "TOTAL":
                continue
            dt = None
            for back in (0, 1, 2):
                if j - back >= 1 and j - back < len(date_row):
                    dt = _parse_date_token(date_row[j - back])
                    if dt is not None:
                        break
            if dt is None:
                continue
            # Fix DJPPR Excel year-rollover typo (e.g., 2022-12-30 entered as 2023-12-30 in sbn_ownership_2022.xlsx)
            if file_year is not None and dt.year != file_year:
                dt = dt.replace(year=file_year)

            def val(key: str, col: int = j, rmap: dict[str, tuple] = row_map) -> float:
                row = rmap.get(key)
                if row is None or col >= len(row):
                    return 0.0
                return _parse_id_float(row[col])

            total_val = val("total")
            if total_val <= 0:
                continue

            ins_pen = (
                val("insurance_pension")
                if "insurance_pension" in row_map
                else val("insurance_only") + val("pension_only")
            )
            sun_total = val("total", j - 2) if j >= 2 and str(sub_row[j - 2]).strip().upper() == "SUN" else None
            sbsn_total = val("total", j - 1) if j >= 1 and str(sub_row[j - 1]).strip().upper() == "SBSN" else None

            rec = {
                "date": dt,
                "banks": val("banks"),
                "banks_conv": val("banks_conv"),
                "banks_islamic": val("banks_islamic"),
                "bi_net": val("bi_net"),
                "bi_gross": val("bi_gross"),
                "bi_monops": val("bi_monops"),
                "non_bank": val("non_bank"),
                "mutual_funds": val("mutual_funds"),
                "insurance_pension": ins_pen,
                "foreign": val("foreign"),
                "foreign_sovereign_cb": val("foreign_sovereign_cb"),
                "individuals": val("individuals"),
                "others": val("others"),
                "total": total_val,
                "total_sun": sun_total,
                "total_sbsn": sbsn_total,
                "source_file": path.name,
            }
            _assert_accounting(rec, path.name)
            records.append(rec)
    wb.close()
    return records


def _flatten_pdf_column(table: list[list[str | None]], col_idx: int) -> list[float]:
    """Flatten Section A rows for one column in a DJPPR ownership PDF table into 15 floats."""
    vals: list[float] = []
    for row in table[2:]:
        cell = row[col_idx] if col_idx < len(row) else None
        if cell is None:
            continue
        for part in str(cell).split("\n"):
            p = part.strip()
            if p:
                vals.append(_parse_id_float(p))
    return vals


def _parse_pdf_ownership(path: Path) -> list[dict]:
    """Parse one monthly DJPPR SBN ownership PDF file (2025-2026)."""
    records: list[dict] = []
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
                sub = str(r1[j]).strip().upper() if r1[j] is not None else ""
                if sub != "TOTAL":
                    continue
                dt = None
                for back in (0, 1, 2):
                    if 0 <= j - back < len(r0):
                        dt = _parse_date_token(r0[j - back])
                        if dt is not None:
                            break
                if dt is None:
                    raise ValueError(f"Could not resolve date for TOTAL col {j} in {path.name} p.{pi + 1}")

                vals = _flatten_pdf_column(t0, j)
                if len(vals) != 15:
                    raise ValueError(
                        f"Expected 15 values in {path.name} p.{pi + 1} col {j} ({dt}), got {len(vals)}: {vals}"
                    )

                sun_total = None
                sbsn_total = None
                if j >= 2 and str(r1[j - 2] or "").strip().upper() == "SUN":
                    sun_vals = _flatten_pdf_column(t0, j - 2)
                    if len(sun_vals) == 15:
                        sun_total = sun_vals[14]
                if j >= 1 and str(r1[j - 1] or "").strip().upper() == "SBSN":
                    sbsn_vals = _flatten_pdf_column(t0, j - 1)
                    if len(sbsn_vals) == 15:
                        sbsn_total = sbsn_vals[14]

                rec = {
                    "date": dt,
                    "banks": vals[0],
                    "banks_conv": vals[1],
                    "banks_islamic": vals[2],
                    "bi_net": vals[4],
                    "bi_gross": vals[5],
                    "bi_monops": vals[6],
                    "non_bank": vals[7],
                    "mutual_funds": vals[8],
                    "insurance_pension": vals[9],
                    "foreign": vals[10],
                    "foreign_sovereign_cb": vals[11],
                    "individuals": vals[12],
                    "others": vals[13],
                    "total": vals[14],
                    "total_sun": sun_total,
                    "total_sbsn": sbsn_total,
                    "source_file": path.name,
                }
                _assert_accounting(rec, f"{path.name} p.{pi + 1}")
                records.append(rec)
    return records


def _assert_accounting(rec: dict, ctx: str) -> None:
    """Verify exact DJPPR accounting identities on every observation."""
    tot_sum = rec["banks"] + rec["bi_net"] + rec["non_bank"]
    if abs(tot_sum - rec["total"]) > 0.15:
        raise ValueError(f"Total mismatch on {rec['date']} ({ctx}): sum={tot_sum:.3f} vs total={rec['total']:.3f}")
    nb_sum = (
        rec["mutual_funds"]
        + rec["insurance_pension"]
        + rec["foreign"]
        + rec["individuals"]
        + rec["others"]
    )
    if abs(nb_sum - rec["non_bank"]) > 0.15:
        raise ValueError(
            f"Non-bank mismatch on {rec['date']} ({ctx}): sum={nb_sum:.3f} vs non_bank={rec['non_bank']:.3f}"
        )
    if abs((rec["bi_gross"] - rec["bi_monops"]) - rec["bi_net"]) > 0.15:
        raise ValueError(
            f"BI net/gross mismatch on {rec['date']} ({ctx}): "
            f"gross={rec['bi_gross']:.3f}, monops={rec['bi_monops']:.3f}, net={rec['bi_net']:.3f}"
        )


def _load_fx() -> pl.DataFrame:
    """Load daily USD/IDR reference rate from Frankfurter JSON (ECB open fallback)."""
    payload = json.loads((RAW / "fx" / "usdidr_frankfurter_2019_2026.json").read_text())
    rows = [
        {"date": date.fromisoformat(d), "usdidr": float(v["IDR"])}
        for d, v in sorted(payload["rates"].items())
        if "IDR" in v
    ]
    return pl.DataFrame(rows).filter(pl.col("date") <= CUTOFF).sort("date")


def _load_bi_monops() -> pl.DataFrame:
    """Parse Bank Indonesia Monetary Operations daily position XLSX inside ZIP (Rp Billions -> Rp Trillions)."""
    zpath = RAW / "bi" / "posisi_operasi_moneter_20261201.zip"
    with zipfile.ZipFile(zpath) as zf:
        xlsx_name = next(n for n in zf.namelist() if n.lower().endswith(".xlsx"))
        wb = openpyxl.load_workbook(io.BytesIO(zf.read(xlsx_name)), read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()

    header = rows[8]
    date_cols = [(j, v.date() if isinstance(v, datetime) else v) for j, v in enumerate(header) if hasattr(v, "year")]

    def find_row(substr: str) -> tuple:
        low = substr.lower()
        for r in rows:
            lbl = next((str(x).strip() for x in r[:3] if isinstance(x, str)), "")
            if low in lbl.lower():
                return r
        raise ValueError(f"Row containing {substr!r} not found in BI MonOps XLSX")

    r_total_om = rows[9]  # Total Operasi Moneter values sit on row 9 ('(Dalam Milyar Rp)')
    r_srbi = find_row("I.A.6 Sekuritas Rupiah Bank Indonesia")
    r_rr_sbn = find_row("I.A.4. Reverse Repo SBN")
    r_repo = find_row("I.A.3. Repo")

    def to_trillion(row: tuple, col: int) -> float | None:
        if col >= len(row) or row[col] is None:
            return None
        try:
            return float(row[col]) / 1000.0
        except (TypeError, ValueError):
            return None

    out = []
    for col, dt in date_cols:
        if dt > CUTOFF:
            continue
        out.append(
            {
                "date": dt,
                "monops_total_idr_t": to_trillion(r_total_om, col),
                "srbi_idr_t": to_trillion(r_srbi, col),
                "reverse_repo_sbn_idr_t": to_trillion(r_rr_sbn, col),
                "repo_idr_t": to_trillion(r_repo, col),
            }
        )
    return pl.DataFrame(out).sort("date")


def _extract_tenor_bars(path: Path, page_no: int) -> list[list[float]]:
    """Extract 5-segment stacked bar percentages [0-1Y, >1-2Y, >2-5Y, >5-10Y, >10Y] from a DJPPR update PDF."""
    with pdfplumber.open(path) as pdf:
        pg = pdf.pages[page_no - 1]
        left = pg.crop((0, 0, pg.width * 0.54, pg.height))
        shapes = [
            rc for rc in left.rects if rc.get("non_stroking_color") not in (None, (1, 1, 1), (0, 0, 0), 1, 0)
        ] + [
            cv
            for cv in left.curves
            if cv.get("fill") and cv.get("non_stroking_color") not in (None, (1, 1, 1), (0, 0, 0), 1, 0)
        ]
        ws = [round(s["width"], 0) for s in shapes if 4.0 <= s["width"] <= 20.0 and s["height"] > 0.2]
        modal_w = Counter(ws).most_common(1)[0][0]
        bars = [s for s in shapes if abs(s["width"] - modal_w) <= 1.5 and s["height"] > 0.2]
        bars.sort(key=lambda s: s["x0"])

        clusters: list[list] = []
        for b in bars:
            if not clusters or abs(b["x0"] - clusters[-1][0]) > 2.0:
                clusters.append([b["x0"], [b]])
            else:
                clusters[-1][1].append(b)

        out: list[list[float]] = []
        for _x0, bs in clusters:
            uniq = []
            for b in sorted(bs, key=lambda z: z["bottom"], reverse=True):
                if not uniq or abs(b["bottom"] - uniq[-1]["bottom"]) > 0.2:
                    uniq.append(b)
            if len(uniq) == 5 and sum(z["height"] for z in uniq) > 100:
                tot = sum(z["height"] for z in uniq)
                out.append([round(z["height"] / tot * 100.0, 2) for z in uniq])
        return out


def _month_sequence(start_ym: tuple[int, int], count: int) -> list[str]:
    y, m = start_ym
    res = []
    for _ in range(count):
        res.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return res


def _load_foreign_maturity() -> pl.DataFrame:
    """Stitch verified monthly foreign SBN maturity mix (2022-01 -> 2026-11) from DJPPR investor updates."""
    djppr_dir = RAW / "djppr"
    b23 = _extract_tenor_bars(djppr_dir / "investor_update_2023_12.pdf", 16)
    b24 = _extract_tenor_bars(djppr_dir / "investor_update_2024_12.pdf", 14)
    b26 = _extract_tenor_bars(djppr_dir / "investor_update_2026_11.pdf", 7)

    if len(b23) != 24 or len(b24) != 25 or len(b26) != 24:
        raise ValueError(f"Unexpected maturity bar counts: 2023={len(b23)}, 2024={len(b24)}, 2026={len(b26)}")

    # Cross-verify exact overlap anchors
    if sum(abs(a - b) for a, b in zip(b23[11], b24[0], strict=True)) > 0.2:
        raise ValueError(f"Overlap mismatch at 2022-12: {b23[11]} vs {b24[0]}")
    if sum(abs(a - b) for a, b in zip(b24[24], b26[0], strict=True)) > 0.3:
        raise ValueError(f"Overlap mismatch at 2024-12: {b24[24]} vs {b26[0]}")

    by_month: dict[str, tuple[list[float], str]] = {}
    for ym, vals in zip(_month_sequence((2022, 1), 24), b23, strict=True):
        by_month[ym] = (vals, "investor_update_2023_12.pdf")
    for ym, vals in zip(_month_sequence((2022, 12), 25), b24, strict=True):
        by_month[ym] = (vals, "investor_update_2024_12.pdf")
    for ym, vals in zip(_month_sequence((2024, 12), 24), b26, strict=True):
        by_month[ym] = (vals, "investor_update_2026_11.pdf")

    rows = []
    for ym in sorted(by_month):
        vals, src = by_month[ym]
        y, m = int(ym[:4]), int(ym[5:7])
        # Represent each monthly observation by month-start date string + year_month
        rows.append(
            {
                "year_month": ym,
                "month_date": date(y, m, 1),
                "tenor_0_1y_pct": vals[0],
                "tenor_1_2y_pct": vals[1],
                "tenor_2_5y_pct": vals[2],
                "tenor_5_10y_pct": vals[3],
                "tenor_gt10y_pct": vals[4],
                "short_le5y_pct": round(vals[0] + vals[1] + vals[2], 2),
                "long_gt5y_pct": round(vals[3] + vals[4], 2),
                "source_file": src,
            }
        )
    return pl.DataFrame(rows).sort("month_date")


def main() -> None:
    djppr_dir = RAW / "djppr"
    all_records: list[dict] = []
    for p in sorted(djppr_dir.glob("sbn_ownership_*.xlsx")):
        all_records.extend(_parse_xlsx_ownership(p))
    for p in sorted(djppr_dir.glob("sbn_ownership_*.pdf")):
        all_records.extend(_parse_pdf_ownership(p))

    raw_df = (
        pl.DataFrame(all_records)
        .filter((pl.col("date") >= WINDOW_START) & (pl.col("date") <= CUTOFF))
        .sort(["date", "source_file"])
        .unique(subset=["date"], keep="last")
        .sort("date")
    )

    # Add percentage shares, concentration metrics (HHI on 0-10,000 scale, BI + Banks share, top-2 share)
    share_exprs = [(pl.col(c) / pl.col("total") * 100.0).round(4).alias(f"{c}_pct") for c in HOLDER_COLS]
    hhi_expr = sum((pl.col(c) / pl.col("total") * 100.0) ** 2 for c in HOLDER_COLS)

    daily = (
        raw_df.with_columns(
            *share_exprs,
            (pl.col("bi_gross") / pl.col("total") * 100.0).round(4).alias("bi_gross_pct"),
            (pl.col("foreign_sovereign_cb") / pl.col("foreign") * 100.0)
            .round(4)
            .alias("foreign_sovereign_share_of_foreign_pct"),
            ((pl.col("banks") + pl.col("bi_net")) / pl.col("total") * 100.0)
            .round(4)
            .alias("bi_plus_banks_pct"),
            hhi_expr.round(1).alias("hhi"),
            pl.col("date").dt.strftime("%Y-%m").alias("year_month"),
            pl.col("date").dt.year().alias("year"),
        )
        .with_columns(
            # Compute top-2 holder share dynamically per date across the 7 mutually exclusive buckets
            pl.concat_list([pl.col(f"{c}_pct") for c in HOLDER_COLS])
            .list.sort(descending=True)
            .list.slice(0, 2)
            .list.sum()
            .round(4)
            .alias("top2_share_pct")
        )
    )

    # Join daily USD/IDR (asof backward within 5 calendar days so Indonesia-only trading days get latest ECB rate)
    fx = _load_fx()
    monops = _load_bi_monops()

    daily = (
        daily.join_asof(fx, on="date", strategy="backward", tolerance="5d")
        .join_asof(monops, on="date", strategy="backward", tolerance="5d")
        .sort("date")
    )

    # Monthly (last business day of each month)
    monthly = (
        daily.group_by("year_month", maintain_order=True)
        .agg(pl.all().last())
        .sort("date")
        .with_columns(
            pl.col("foreign").diff().round(4).alias("d_foreign_idr_t"),
            pl.col("bi_net").diff().round(4).alias("d_bi_net_idr_t"),
            pl.col("bi_gross").diff().round(4).alias("d_bi_gross_idr_t"),
            pl.col("banks").diff().round(4).alias("d_banks_idr_t"),
            pl.col("insurance_pension").diff().round(4).alias("d_insurance_pension_idr_t"),
            pl.col("individuals").diff().round(4).alias("d_individuals_idr_t"),
            pl.col("total").diff().round(4).alias("d_total_idr_t"),
            pl.col("srbi_idr_t").diff().round(4).alias("d_srbi_idr_t"),
            pl.col("reverse_repo_sbn_idr_t").diff().round(4).alias("d_reverse_repo_sbn_idr_t"),
            (pl.col("usdidr").pct_change() * 100.0).round(4).alias("usdidr_pct_chg"),
            pl.col("banks_pct").diff().round(4).alias("d_banks_pct"),
            pl.col("bi_net_pct").diff().round(4).alias("d_bi_net_pct"),
            pl.col("foreign_pct").diff().round(4).alias("d_foreign_pct"),
        )
    )

    # Weekly (last business day of each ISO week)
    weekly = (
        daily.with_columns(
            (pl.col("date").dt.iso_year().cast(pl.String) + "-W" + pl.col("date").dt.week().cast(pl.String).str.zfill(2))
            .alias("iso_week")
        )
        .group_by("iso_week", maintain_order=True)
        .agg(pl.all().last())
        .sort("date")
        .with_columns(
            pl.col("foreign").diff().round(4).alias("d_foreign_idr_t"),
            pl.col("bi_net").diff().round(4).alias("d_bi_net_idr_t"),
            pl.col("banks").diff().round(4).alias("d_banks_idr_t"),
            pl.col("total").diff().round(4).alias("d_total_idr_t"),
            pl.col("srbi_idr_t").diff().round(4).alias("d_srbi_idr_t"),
            (pl.col("usdidr").pct_change() * 100.0).round(4).alias("usdidr_pct_chg"),
            pl.col("banks_pct").diff().round(4).alias("d_banks_pct"),
        )
    )

    # Annual net flow decomposition (year-end minus prior year-end; 2019 uses Jan 2 2019 as base)
    yr_ends = daily.group_by("year", maintain_order=True).agg(pl.all().last()).sort("year")
    first_day = daily.head(1)
    annual_rows: list[dict] = []
    prev_row = first_day.row(0, named=True)
    for row in yr_ends.iter_rows(named=True):
        yr = int(row["year"])
        label = "2019 (Jan–Dec)" if yr == 2019 else ("2026 YTD (Nov)" if yr == 2026 else str(yr))
        d_total = row["total"] - prev_row["total"]
        entry: dict[str, object] = {
            "year": yr,
            "period_label": label,
            "end_date": row["date"],
            "total_end_idr_t": round(row["total"], 2),
            "d_total_idr_t": round(d_total, 2),
        }
        for c in HOLDER_COLS:
            dc = row[c] - prev_row[c]
            entry[f"d_{c}_idr_t"] = round(dc, 2)
            entry[f"{c}_absorption_share_pct"] = round(dc / d_total * 100.0, 2) if d_total != 0 else 0.0
        entry["d_bi_gross_idr_t"] = round(row["bi_gross"] - prev_row["bi_gross"], 2)
        annual_rows.append(entry)
        prev_row = row
    annual_flows = pl.DataFrame(annual_rows)

    # Foreign maturity mix joined with month-end foreign holdings (Rp T)
    mat_raw = _load_foreign_maturity()
    foreign_maturity = (
        mat_raw.join(
            monthly.select(["year_month", "date", "foreign", "foreign_pct", "total", "usdidr"]),
            on="year_month",
            how="left",
        )
        .with_columns(
            (pl.col("foreign") * pl.col("tenor_0_1y_pct") / 100.0).round(2).alias("tenor_0_1y_idr_t"),
            (pl.col("foreign") * pl.col("tenor_1_2y_pct") / 100.0).round(2).alias("tenor_1_2y_idr_t"),
            (pl.col("foreign") * pl.col("tenor_2_5y_pct") / 100.0).round(2).alias("tenor_2_5y_idr_t"),
            (pl.col("foreign") * pl.col("tenor_5_10y_pct") / 100.0).round(2).alias("tenor_5_10y_idr_t"),
            (pl.col("foreign") * pl.col("tenor_gt10y_pct") / 100.0).round(2).alias("tenor_gt10y_idr_t"),
            (pl.col("foreign") * pl.col("short_le5y_pct") / 100.0).round(2).alias("short_le5y_idr_t"),
        )
        .sort("month_date")
    )

    # Latest snapshot table for the OJS simulator
    latest = daily.tail(1).row(0, named=True)
    latest_rows = []
    for c in HOLDER_COLS:
        col_d = f"d_{c}_idr_t"
        hist_flows = annual_flows[col_d].to_list()
        latest_rows.append(
            {
                "as_of_date": latest["date"],
                "holder": c,
                "holder_label": HOLDER_LABELS[c],
                "is_foreign": c == "foreign",
                "amount_idr_t": round(float(latest[c]), 2),
                "share_pct": round(float(latest[f"{c}_pct"]), 2),
                "total_market_idr_t": round(float(latest["total"]), 2),
                "peak_annual_absorption_idr_t": round(float(max(hist_flows)), 2),
                "avg_annual_absorption_idr_t": round(float(sum(hist_flows) / len(hist_flows)), 2),
                "min_annual_flow_idr_t": round(float(min(hist_flows)), 2),
            }
        )
    ownership_latest = pl.DataFrame(latest_rows).sort("amount_idr_t", descending=True)

    # Freeze all tables + manifest.json
    actual_start = daily["date"].min()
    actual_end = daily["date"].max()
    fz = Freezer(
        HERE,
        slug="2026-12-31-who-owns-sbn",
        data_cutoff=CUTOFF,
        window_start=actual_start,
        window_end=actual_end,
        tz="Asia/Jakarta",
        notes=(
            "Tradable domestic IDR SBN ownership (nominal par value, Rp Trillions) from DJPPR daily files "
            "(2019-2024 XLSX, Jan 2025-Nov 2026 PDF). Note: DJPPR merged 'Asuransi' and 'Dana Pensiun' into "
            "'Asuransi dan Dana Pensiun' starting in 2020; 2019 rows are summed for continuity. "
            "USD/IDR uses ECB daily reference rates via api.frankfurter.app as sanctioned open fallback for BI JISDOR. "
            "BI Monetary Operations ZIP provides daily total SRBI outstanding and Reverse Repo SBN (2021-2026); "
            "daily foreign vs bank SRBI ownership split is not published in that file. "
            "Foreign SBN maturity mix (2022-01 to 2026-11) is extracted from DJPPR bi-weekly investor update PDFs (BI-SSSS)."
        ),
    )
    for s in json.loads((RAW / "sources.json").read_text()):
        fz.add_source(
            s["name"],
            s["url"],
            datetime.fromisoformat(s["retrieved_at"]),
            terms_note=s.get("terms_note", ""),
        )

    fz.write(daily, "ownership_daily")
    fz.write(monthly, "ownership_monthly")
    fz.write(weekly, "ownership_weekly")
    fz.write(annual_flows, "annual_flows")
    fz.write(foreign_maturity, "foreign_maturity_monthly")
    fz.write(ownership_latest, "ownership_latest")
    manifest_path = fz.finalize()

    print(f"wrote {manifest_path}")
    print(f"Daily coverage: {actual_start} -> {actual_end} ({daily.height} trading days)")
    print(f"Monthly coverage: {monthly.height} months | Weekly: {weekly.height} weeks")
    print(f"Foreign maturity coverage: {foreign_maturity['year_month'].min()} -> {foreign_maturity['year_month'].max()} ({foreign_maturity.height} months)")
    print(f"Latest ({latest['date']}): Total={latest['total']:.2f}T | Foreign={latest['foreign']:.2f}T ({latest['foreign_pct']:.2f}%) | "
          f"BI net={latest['bi_net']:.2f}T ({latest['bi_net_pct']:.2f}%) | BI gross={latest['bi_gross']:.2f}T | "
          f"Banks={latest['banks']:.2f}T ({latest['banks_pct']:.2f}%) | BI+Banks={latest['bi_plus_banks_pct']:.2f}% | HHI={latest['hhi']:.1f}")


if __name__ == "__main__":
    main()
