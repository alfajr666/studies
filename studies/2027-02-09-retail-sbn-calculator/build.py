"""Offline step for 2027-02-09-retail-sbn-calculator: raw files -> frozen Parquet/CSV + manifest.json.

Must NEVER touch the network. Re-running on the same raw files produces identical output.
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import pdfplumber
import polars as pl
from PIL import Image, ImageDraw, ImageFont
from selectolax.lexbor import LexborHTMLParser

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
FIGURES = HERE / "figures"
FIGURES.mkdir(parents=True, exist_ok=True)

SLUG = "2027-02-09-retail-sbn-calculator"
CUTOFF = date(2026, 12, 1)  # "terms as of 2026-12-01"
WINDOW_START = date(2023, 1, 1)
WINDOW_END = CUTOFF

ID_MONTHS = {
    "januari": 1,
    "februari": 2,
    "maret": 3,
    "april": 4,
    "mei": 5,
    "juni": 6,
    "juli": 7,
    "agustus": 8,
    "agsutus": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "desember": 12,
}

# Verified DJPPR press release mapping per retail SBN offering (2024-2026)
OFFERINGS_SPEC = [
    # (family, base_series, offering_prs, extra_meta)
    ("ORI", "ORI025", ["pr_ori025t3danori025t6pilihanberhargauntukpenuhijanjimasadepan.json", "pr_membukatahun2024hasilpenjualanori025t3danori025t6mencapairp23_92.json"]),
    ("SR", "SR020", ["pr_pembukaanmasapenawaransukukritelserisr020.json", "pr_kphasilpenjualansr020.json"]),
    ("ST", "ST012", ["pr_pembukaanmasapenawaransukuktabunganserist012t2danserist012t4.json", "pr_kphasilpenjualanst012.json"]),
    ("SBR", "SBR013", ["pr_racketfunsbr013dibalikpapan.json", "pr_sbr013t2dansbr013t4mampumenjangkau60.508investor.json"]),
    ("SR", "SR021", ["pr_pembukaanmasapenawaransukukritelserisr021t3danserisr021t5.json", "pr_sr021masihmenjadiidolainvestasi_meraihtotalrp24triliun.json"]),
    ("ORI", "ORI026", ["pr_sdgtalksdanlikeit-ori026t3danori026t6_pilihanberhargauntuksejaht.json", "pr_hasilpenjualanori026t3danori026t6mencapairp19_36triliun.json"]),
    ("ST", "ST013", ["pr_pembukaanmasapenawaransukuktabunganserist013t2danserist013t4.json", "pr_st013menjadisbnritelpenutupditahun2024_meraihtotalrp20_4triliun.json"]),
    ("ORI", "ORI027", ["pr_hasilpenjualanori027t3danori027t6mencapairp37_35triliun.json"]),
    ("ST", "ST014", ["pr_pembukaanmasapenawaransukuktabunganserist014.json", "pr_st014menjangkaulebihdari84ribuinvestor.json"]),
    ("SR", "SR022", ["pr_pembukaanmasapenawaransukukritelserisr022t3dansr022t5.json", "pr_hasilpenjualansukukritelserisr022mencapairp27_84triliun.json"]),
    ("SBR", "SBR014", ["pr_dukunganmasyarakatterhadapsbnritelcapairp14_92triliunmelaluisbr0.json"]),
    ("SR", "SR023", ["pr_hasilpenjualansukukritelserisr023mencapairp18_72triliun.json"]),
    ("ORI", "ORI028", ["pr_hasilpenjualanori028t3danori028t6sebesarrp15_5triliun.json"]),
    ("ST", "ST015", ["pr_st015akhiripenawaransbnritel2025denganpenjualanmencapairp15trili.json"]),
    ("ORI", "ORI029", ["pr_hasilpenjualanori029t3danori029t6sebesarrp14_44triliun.json"]),
    ("SR", "SR024", ["pr_pembukaanmasapenawaransukukritelserisr024t3dansr024t5.json", "pr_hasilpenjualansukukritelserisr024mencapairp17_49triliun.json"]),
    ("ST", "ST016", ["pr_sukuktabunganserist016t2danserist016t4.json", "pr_hasilpenjualanst016mencapairp22triliun.json"]),
    ("ORI", "ORI030", ["pr_hasilpenjualanori030t3danori030t6mencapairp40triliun.json"]),
    ("SR", "SR025", ["pr_pembukaanmasapenawaransukukritelserisr025t3dansr025t5.json", "pr_hasilpenjualansukukritelserisr025mencapairp29_77triliun.json"]),
    ("SBR", "SBR015", ["pr_hasilpenjualansbr015mencapairp17triliun.json"]),
    ("ST", "ST017", ["pr_sukuktabunganserist017t2danserist017t4.json"]),
]


def _clean_html(s: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\s+", " ", txt).strip()


def _parse_id_date(s: str) -> date:
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", s.strip())
    if not m:
        raise ValueError(f"Cannot parse Indonesian date: {s!r}")
    day = int(m.group(1))
    mon = ID_MONTHS[m.group(2).lower()]
    yr = int(m.group(3))
    return date(yr, mon, day)


def _parse_id_num(s: str) -> float:
    s = s.strip().replace(".", "").replace(",", ".")
    return float(s)


def _extract_djppr_json_text(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    pcl = json.loads(data["Data"]["PageContentLive"])
    parts: list[str] = []

    def walk(obj: object) -> None:
        if isinstance(obj, dict):
            for k in ("@Konten", "@judul", "htmlContent", "text"):
                val = obj.get(k)
                if isinstance(val, str) and val.strip():
                    parts.append(_clean_html(val))
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for x in obj:
                walk(x)

    walk(pcl)
    return "\n".join(parts)


def _parse_bi_rate() -> pl.DataFrame:
    doc = LexborHTMLParser((RAW / "bi" / "bi_rate.html").read_text(encoding="utf-8"))
    raw_val = None
    for inp in doc.css("input"):
        if "HiddenFieldChartData" in (inp.attributes.get("name") or ""):
            raw_val = inp.attributes.get("value")
            break
    if not raw_val:
        raise RuntimeError("HiddenFieldChartData not found in bi_rate.html")
    pts = json.loads(raw_val)
    rows = []
    for ts_ms, rate_val, _lbl in pts:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).date()
        if dt <= CUTOFF:
            rows.append({"date": dt, "bi_rate_pct": round(float(rate_val), 2)})
    df = pl.DataFrame(rows).unique(subset=["date"]).sort("date")
    return df


def _lookup_bi_rate(bi_df: pl.DataFrame, target_date: date) -> float:
    sub = bi_df.filter(pl.col("date") <= target_date)
    if sub.is_empty():
        return float(bi_df.row(0, named=True)["bi_rate_pct"])
    return float(sub.tail(1).row(0, named=True)["bi_rate_pct"])


def _parse_spreads_from_djppr() -> dict[str, int]:
    """Extract fixed spreads (bps) for all floating-with-floor SBR/ST series from DJPPR JSON & PDFs."""
    spreads: dict[str, int] = {}

    # 1. From sbnritel kupon widgets
    sbn_data = json.loads((RAW / "djppr" / "page_sbnritel.json").read_text(encoding="utf-8"))
    pcl = json.loads(sbn_data["Data"]["PageContentLive"])

    def walk_widgets(obj: object) -> None:
        if isinstance(obj, dict):
            if "@nama_kupon" in obj and "@spread_tetap" in obj:
                ser = str(obj["@nama_kupon"]).replace("-", "").strip().upper()
                sp_raw = str(obj["@spread_tetap"]).replace("%", "").replace(",", ".").strip()
                if re.match(r"^(?:ST|SBR)\d{3}T\d$", ser) and sp_raw:
                    spreads[ser] = round(float(sp_raw) * 100)
            for v in obj.values():
                walk_widgets(v)
        elif isinstance(obj, list):
            for x in obj:
                walk_widgets(x)

    walk_widgets(pcl)

    # 2. From floating coupon reset PRs (Nov 2024 & Aug 2026)
    for fn in (
        "pr_penyesuaiantingkatimbalanstdanswrnovember2024februari2025.json",
        "pr_penyesuaiantingkatimbalanstdanswrperiode11agustuss.d.10november2.json",
    ):
        txt = _extract_djppr_json_text(RAW / "djppr" / fn)
        for m in re.finditer(r"\b((?:ST|SBR)\d{3}T\d)\*?\s+(\d+[.,]\d+)\s*%", txt):
            spreads.setdefault(m.group(1), round(float(m.group(2).replace(",", ".")) * 100))
        for m in re.finditer(r"\b((?:ST|SBR)\d{3}T\d)\*?\s+(\d+)\s*bps\b", txt):
            spreads.setdefault(m.group(1), int(m.group(2)))

    # 3. ST016 & ST017 from their opening PRs / sukuktabungan page
    for fn in ("pr_sukuktabunganserist016t2danserist016t4.json", "pr_sukuktabunganserist017t2danserist017t4.json"):
        txt = _extract_djppr_json_text(RAW / "djppr" / fn)
        for m in re.finditer(
            r"(\d[.,]\d{2})\s*%\s*\(\s*BI[- ]Rate\s*\+\s*(\d+)\s*bps\)\s*per tahun untuk\s*((?:ST|SBR)\d{3}T\d)",
            txt,
            re.I,
        ):
            spreads[m.group(3).upper()] = int(m.group(2))

    # 4. SBR015T2 & SBR015T4 from Simulasi PDFs
    for ser, pdf_name in [("SBR015T2", "simulasi_sbr015t2.pdf"), ("SBR015T4", "simulasi_sbr015t4.pdf")]:
        with pdfplumber.open(RAW / "djppr" / pdf_name) as pdf:
            txt = "\n".join(p.extract_text() or "" for p in pdf.pages)
        m = re.search(r"\+\s*(\d+)\s*bps", txt)
        if m:
            spreads[ser] = int(m.group(1))

    return spreads


def _parse_offering_dates(text: str, base: str, pr_date: date | None) -> tuple[date, date]:
    # Pattern A: "menawarkan ... pada periode DD Month YYYY ..." or "ditawarkan pada tanggal DD Month - DD Month YYYY"
    patterns = [
        r"(?:menawarkan|ditawarkan|berlangsung)[^.\n]{0,80}?(?:tanggal|periode)\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s*(?:sampai dengan|s\.d\.|hingga|dan berakhir pada tanggal|-|–)\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
        r"(?:menawarkan|ditawarkan|berlangsung)[^.\n]{0,80}?\bpada\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s*(?:sampai dengan|s\.d\.|hingga|-|–)\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
        r"(?:menawarkan|ditawarkan|berlangsung)[^.\n]{0,80}?(?:tanggal|periode)\s+(\d{1,2})\s*(?:–|-|s\.d\.|hingga|sampai dengan)\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
        r"(?:menawarkan|ditawarkan|berlangsung)[^.\n]{0,80}?(?:tanggal|periode|\bpada)\s+(\d{1,2})\s+([A-Za-z]+)\s*(?:–|-|s\.d\.|hingga|sampai dengan)\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
        r"Masa Penawaran\s+(\d{1,2})\s+([A-Za-z]+)\s*(?:\d{4})?\s*[-–]\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
    ]
    for idx, pat in enumerate(patterns):
        m = re.search(pat, text, re.I)
        if not m:
            continue
        g = m.groups()
        if idx in (0, 1):
            return _parse_id_date(f"{g[0]} {g[1]} {g[2]}"), _parse_id_date(f"{g[3]} {g[4]} {g[5]}")
        if idx == 2:
            return _parse_id_date(f"{g[0]} {g[2]} {g[3]}"), _parse_id_date(f"{g[1]} {g[2]} {g[3]}")
        if idx in (3, 4):
            yr = int(g[4])
            m1 = ID_MONTHS[g[1].lower()]
            m2 = ID_MONTHS[g[3].lower()]
            yr1 = yr - 1 if m1 > m2 else yr
            return date(yr1, m1, int(g[0])), date(yr, m2, int(g[2]))

    raise ValueError(f"Could not extract offering dates for {base}")


def _parse_tranche_coupons_and_sales(text: str, base: str, tenors: list[int]) -> tuple[dict[str, float], dict[str, float | None]]:
    coupons: dict[str, float] = {}
    sales: dict[str, float | None] = {f"{base}T{t}": None for t in tenors}

    # Explicit coupons in ORI027 Memo Info PDFs
    if base == "ORI027":
        for t in tenors:
            ser = f"{base}T{t}"
            with pdfplumber.open(RAW / "djppr" / f"memo_{ser.lower()}.pdf") as pdf:
                ptxt = "\n".join(p.extract_text() or "" for p in pdf.pages[:3])
            mc = re.search(r"Tingkat Kupon Tetap\s+(\d[.,]\d{2})\s*%", ptxt, re.I)
            if mc:
                coupons[ser] = float(mc.group(1).replace(",", "."))

    # Regex patterns covering all DJPPR PR phrasings
    t1, t2 = tenors[0], tenors[1]
    s1, s2 = f"{base}T{t1}", f"{base}T{t2}"

    # Pattern 1: "masing-masing (seri) sebesar X% dan Y%"
    m_pair = re.search(
        r"(?:masing-masing(?:\s+seri)?\s+sebesar|yaitu\s+masing-masing\s+sebesar)\s+(\d[.,]\d{2})\s*%\s+dan\s+(\d[.,]\d{2})\s*%",
        text,
        re.I,
    )
    if m_pair and s1 not in coupons:
        coupons[s1] = float(m_pair.group(1).replace(",", "."))
        coupons[s2] = float(m_pair.group(2).replace(",", "."))

    # Pattern 2: "X% per tahun untuk SR025T3 dan Y% per tahun untuk SR025T5" or "(BI-Rate + ...) per tahun untuk ST016T2"
    for ser in (s1, s2):
        ser_pat = rf"{base}[-\s]?T{ser[-1]}"
        m1 = re.search(rf"(\d[.,]\d{{2}})\s*%(?:\s*\([^)]+\))?\s*(?:per\s+tahun\s+)?untuk\s+(?:seri\s+)?{ser_pat}", text, re.I)
        if m1 and ser not in coupons:
            coupons[ser] = float(m1.group(1).replace(",", "."))
        m2 = re.search(rf"{ser_pat}(?:\s*\([^)]+\))?[^.\n]{{0,70}}?sebesar\s+(\d[.,]\d{{2}})\s*%", text, re.I)
        if m2 and ser not in coupons:
            coupons[ser] = float(m2.group(1).replace(",", "."))
        m3 = re.search(rf"Kupon\s+{ser_pat}\s+(\d[.,]\d{{2}})\s*%", text, re.I)
        if m3 and ser not in coupons:
            coupons[ser] = float(m3.group(1).replace(",", "."))

    # Pattern 3: ST013 / ST012 / SR020 / SR021 "sebesar X% per tahun untuk ST013T2 dan Y% per tahun untuk ST013T4" or "... sebesar X% dan ST014T4 sebesar Y%"
    if s1 not in coupons or s2 not in coupons:
        m_two = re.findall(r"sebesar\s+(\d[.,]\d{2})\s*%", text, re.I)
        if len(m_two) >= 2 and s1 not in coupons:
            coupons[s1] = float(m_two[0].replace(",", "."))
            coupons[s2] = float(m_two[1].replace(",", "."))

    # Sales per tranche (in IDR Trillion)
    for ser in (s1, s2):
        ser_pat = rf"{base}[-\s]?T{ser[-1]}"
        ms = re.search(
            rf"{ser_pat}(?:\s*\([^)]+\))?(?:,\s*yang merupakan seri Green Sukuk Ritel\s*,)?\s+sebesar\s+Rp([\d.,]+)(?:\s*(triliun|miliar|T\b))?",
            text,
            re.I,
        )
        if ms:
            val = _parse_id_num(ms.group(1))
            unit = (ms.group(2) or "").lower()
            if unit in ("triliun", "t"):
                sales[ser] = round(val, 3)
            elif unit == "miliar":
                sales[ser] = round(val / 1000.0, 3)
            else:
                sales[ser] = round(val / 1e12, 3)

    return coupons, sales


def _parse_retail_sbn(bi_df: pl.DataFrame) -> pl.DataFrame:
    spreads = _parse_spreads_from_djppr()

    # Load dedicated product pages too for 2026 live offerings (ORI030, SR025, SBR015, ST017)
    live_texts = {
        "ORI": _extract_djppr_json_text(RAW / "djppr" / "page_obligasinegararitel.json"),
        "SR": _extract_djppr_json_text(RAW / "djppr" / "page_sukukritel.json"),
        "SBR": _extract_djppr_json_text(RAW / "djppr" / "page_savingsbondritel.json"),
        "ST": _extract_djppr_json_text(RAW / "djppr" / "page_sukuktabungan.json"),
    }

    # Latest active Q4 2026 coupon lookup from sbnritel kupon widgets (for floating-with-floor series)
    active_q4_coupons: dict[str, float] = {}
    sbn_data = json.loads((RAW / "djppr" / "page_sbnritel.json").read_text(encoding="utf-8"))
    pcl = json.loads(sbn_data["Data"]["PageContentLive"])

    def walk_active(obj: object) -> None:
        if isinstance(obj, dict):
            if "@nama_kupon" in obj and "@kupon" in obj:
                ser = str(obj["@nama_kupon"]).replace("-", "").strip().upper()
                mk = re.search(r"(\d[.,]\d{2})", str(obj["@kupon"]))
                if mk:
                    active_q4_coupons[ser] = float(mk.group(1).replace(",", "."))
            for v in obj.values():
                walk_active(v)
        elif isinstance(obj, list):
            for x in obj:
                walk_active(x)

    walk_active(pcl)

    bi_cutoff = _lookup_bi_rate(bi_df, CUTOFF)  # 6.00%
    rows = []

    for family, base, pr_files in OFFERINGS_SPEC:
        tenors = [3, 6] if family == "ORI" else ([3, 5] if family == "SR" else [2, 4])
        combined = "\n".join(_extract_djppr_json_text(RAW / "djppr" / fn) for fn in pr_files)
        if base in ("ORI030", "SR025", "SBR015", "ST017"):
            combined = combined + "\n" + live_texts[family]

        off_start, off_end = _parse_offering_dates(combined, base, None)
        coupons, sales = _parse_tranche_coupons_and_sales(combined, base, tenors)

        is_sharia = family in ("SR", "ST")
        is_tradable = family in ("ORI", "SR")
        coupon_type = "Fixed" if is_tradable else "Floating with floor"
        bi_launch = _lookup_bi_rate(bi_df, off_start)

        for t in tenors:
            ser = f"{base}T{t}"
            if ser not in coupons:
                raise RuntimeError(f"Missing coupon for {ser}")
            init_c = round(coupons[ser], 2)
            sp_bps = spreads.get(ser) if not is_tradable else None
            if not is_tradable and sp_bps is None:
                raise RuntimeError(f"Missing spread for floating series {ser}")

            if is_tradable:
                active_c = init_c
                proforma_c = init_c
            else:
                assert sp_bps is not None
                # Active coupon as of Nov/Dec 2026 period (ST017/SBR015 on initial period; earlier series at latest DJPPR widget or BI 5.75%/6.00%)
                proforma_c = round(max(init_c, bi_cutoff + sp_bps / 100.0), 2)
                if base in ("ST017", "SBR015"):
                    # ST017 & SBR015 were still in their initial coupon period on 2026-12-01 (first reset Feb / Apr 2027)
                    active_c = init_c
                else:
                    active_c = active_q4_coupons.get(ser, proforma_c)

            net_init = round(init_c * 0.90, 4)
            net_proforma = round(proforma_c * 0.90, 4)
            be_dep = round(init_c * 0.90 / 0.80, 4)
            be_dep_proforma = round(proforma_c * 0.90 / 0.80, 4)

            rows.append(
                {
                    "series": ser,
                    "offering_code": base,
                    "family": family,
                    "instrument_type": "Sharia (SBSN)" if is_sharia else "Conventional (SUN)",
                    "coupon_type": coupon_type,
                    "tradable": is_tradable,
                    "early_redemption": not is_tradable,
                    "tenor_years": t,
                    "offering_start": off_start,
                    "offering_end": off_end,
                    "bi_rate_at_launch_pct": bi_launch,
                    "initial_coupon_pct": init_c,
                    "spread_bps": sp_bps,
                    "active_coupon_cutoff_pct": active_c,
                    "proforma_coupon_600_pct": proforma_c,
                    "net_coupon_initial_pct": net_init,
                    "net_coupon_600_pct": net_proforma,
                    "breakeven_deposit_initial_pct": be_dep,
                    "breakeven_deposit_600_pct": be_dep_proforma,
                    "sales_rp_t": sales.get(ser),
                    "is_latest_2026": base in ("ORI030", "SR025", "SBR015", "ST017"),
                }
            )

    return pl.DataFrame(rows).sort(["offering_start", "tenor_years"])


def _parse_rate_benchmarks(bi_df: pl.DataFrame) -> pl.DataFrame:
    rows = []

    # 1. BI Rate latest <= CUTOFF
    bi_last = bi_df.tail(1).row(0, named=True)
    rows.append(
        {
            "benchmark_id": "BI_RATE",
            "category": "Policy Rate",
            "instrument": "Bank Indonesia Policy Rate (BI-Rate)",
            "tenor_years": 0.02,
            "gross_rate_pct": float(bi_last["bi_rate_pct"]),
            "tax_rate_pct": 0.0,
            "net_rate_pct": float(bi_last["bi_rate_pct"]),
            "as_of_date": bi_last["date"],
            "source": "Bank Indonesia (bi.go.id)",
            "notes": "Reference rate for SBR/ST quarterly floating-with-floor resets",
        }
    )

    # 2. LPS PENG-9/DSPB/2026 & PENG-10/DSPB/2026
    with pdfplumber.open(RAW / "lps" / "peng9.pdf") as pdf:
        t9 = pdf.pages[0].extract_text() or ""
    m9 = re.search(r"(\d[.,]\d{2})%\s+(\d[.,]\d{2})%", t9)
    if not m9:
        raise RuntimeError("Could not parse LPS rates from peng9.pdf")
    lps_bank_idr = float(m9.group(1).replace(",", "."))
    lps_bank_fx = float(m9.group(2).replace(",", "."))

    with pdfplumber.open(RAW / "lps" / "peng10.pdf") as pdf:
        t10 = pdf.pages[0].extract_text() or ""
    m10 = re.search(r"Bank Perekonomian Rakyat\s+Rupiah\s+(\d[.,]\d{2})%", t10)
    if not m10:
        raise RuntimeError("Could not parse LPS BPR rate from peng10.pdf")
    lps_bpr_idr = float(m10.group(1).replace(",", "."))

    rows.extend(
        [
            {
                "benchmark_id": "LPS_BANK_UMUM_IDR",
                "category": "Deposit Cap",
                "instrument": "LPS Guarantee Cap — Bank Umum (IDR)",
                "tenor_years": 1.0,
                "gross_rate_pct": lps_bank_idr,
                "tax_rate_pct": 20.0,
                "net_rate_pct": round(lps_bank_idr * 0.80, 4),
                "as_of_date": date(2026, 12, 1),
                "source": "LPS PENG-9/DSPB/2026 (1 Dec 2026 – 31 Jan 2027)",
                "notes": "Max IDR rate insured up to Rp 2B/depositor/bank; exceeding voids entire LPS guarantee",
            },
            {
                "benchmark_id": "LPS_BPR_IDR",
                "category": "Deposit Cap",
                "instrument": "LPS Guarantee Cap — BPR (IDR)",
                "tenor_years": 1.0,
                "gross_rate_pct": lps_bpr_idr,
                "tax_rate_pct": 20.0,
                "net_rate_pct": round(lps_bpr_idr * 0.80, 4),
                "as_of_date": date(2026, 12, 1),
                "source": "LPS PENG-10/DSPB/2026 (1 Dec 2026 – 31 Jan 2027)",
                "notes": "Max IDR rate insured at rural banks (BPR) up to Rp 2B/depositor/bank",
            },
            {
                "benchmark_id": "LPS_BANK_UMUM_FX",
                "category": "Deposit Cap",
                "instrument": "LPS Guarantee Cap — Bank Umum (Valas/FX)",
                "tenor_years": 1.0,
                "gross_rate_pct": lps_bank_fx,
                "tax_rate_pct": 20.0,
                "net_rate_pct": round(lps_bank_fx * 0.80, 4),
                "as_of_date": date(2026, 12, 1),
                "source": "LPS PENG-9/DSPB/2026 (1 Dec 2026 – 31 Jan 2027)",
                "notes": "FX deposit guarantee ceiling (non-IDR)",
            },
        ]
    )

    # 3. BI Latest SRBI auction (20 Nov 2026)
    doc_srbi = LexborHTMLParser((RAW / "bi" / "srbi_latest.html").read_text(encoding="utf-8"))
    srbi_way = None
    for tr in doc_srbi.css("table tr"):
        cells = [td.text(strip=True) for td in tr.css("th,td")]
        if cells and "rata-rata tertimbang pemenang" in cells[0].lower() and len(cells) >= 4:
            srbi_way = [float(x.replace(",", ".")) for x in cells[1:4]]
            break
    if not srbi_way:
        raise RuntimeError("Could not parse SRBI WAY from srbi_latest.html")
    for lbl, yr, val in [("SRBI_6M", 0.5, srbi_way[0]), ("SRBI_9M", 0.75, srbi_way[1]), ("SRBI_12M", 1.0, srbi_way[2])]:
        rows.append(
            {
                "benchmark_id": lbl,
                "category": "Money Market",
                "instrument": f"BI SRBI Auction WAY ({lbl.split('_')[1]})",
                "tenor_years": yr,
                "gross_rate_pct": round(val, 4),
                "tax_rate_pct": 10.0,
                "net_rate_pct": round(val * 0.90, 4),
                "as_of_date": date(2026, 11, 20),
                "source": "Bank Indonesia SRBI Auction (20 Nov 2026)",
                "notes": "Wholesale BI securities; retail access only via money-market mutual funds (RDPU)",
            }
        )

    # 4. DJPPR 2026 SBSN & SUN Benchmark Quotes (27 Nov 2026)
    with pdfplumber.open(RAW / "benchmarks" / "djppr_sbsn_2026.pdf") as pdf:
        sbsn_txt = pdf.pages[-1].extract_text() or ""
    m_sbsn = re.search(r"27 November 2026\s+[\d,]+\s+([\d,]+)%\s+[\d,]+\s+([\d,]+)%", sbsn_txt)
    if not m_sbsn:
        raise RuntimeError("Could not parse 27 Nov 2026 SBSN yields from djppr_sbsn_2026.pdf")
    sbsn_2y = float(m_sbsn.group(1).replace(",", "."))
    sbsn_4y = float(m_sbsn.group(2).replace(",", "."))

    with pdfplumber.open(RAW / "benchmarks" / "djppr_sun_2026.pdf") as pdf:
        sun_txt = pdf.pages[-1].extract_text() or ""
    m_sun = re.search(r"27-Nov-26\s+[\d.]+\s+([\d.]+)%\s+[\d.]+\s+([\d.]+)%", sun_txt)
    if not m_sun:
        raise RuntimeError("Could not parse 27-Nov-26 SUN yields from djppr_sun_2026.pdf")
    sun_5y = float(m_sun.group(1))
    sun_10y = float(m_sun.group(2))

    for bid, inst, yr, yld in [
        ("SBN_2Y_PBS030", "DJPPR 2Y SBSN Benchmark (PBS030)", 2.0, sbsn_2y),
        ("SBN_4Y_PBS040", "DJPPR 4Y SBSN Benchmark (PBS040)", 4.0, sbsn_4y),
        ("SBN_5Y_FR0109", "DJPPR 5Y SUN Benchmark (FR0109)", 5.0, sun_5y),
        ("SBN_10Y_FR0108", "DJPPR 10Y SUN Benchmark (FR0108)", 10.0, sun_10y),
    ]:
        rows.append(
            {
                "benchmark_id": bid,
                "category": "Tradable SBN",
                "instrument": inst,
                "tenor_years": yr,
                "gross_rate_pct": round(yld, 4),
                "tax_rate_pct": 10.0,
                "net_rate_pct": round(yld * 0.90, 4),
                "as_of_date": date(2026, 11, 27),
                "source": "DJPPR Primary-Dealer Benchmark Quotes (27 Nov 2026)",
                "notes": "Secondary market benchmark yield; subject to mark-to-market price fluctuation",
            }
        )

    return pl.DataFrame(rows)


def _build_tax_rules() -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "instrument_class": "Retail SBN (ORI / SR / SBR / ST)",
                "investor_tax_pct": 10.0,
                "fund_level_tax_pct": 0.0,
                "effective_coupon_tax_pct": 10.0,
                "tax_nature": "Final withholding tax (PPh Pasal 4 ayat 2)",
                "statutory_basis": "PP No. 91 Tahun 2021 (effective 30 Aug 2021)",
                "threshold_or_condition": "Applies to resident individuals & domestic taxpayers on bond coupons and discounts",
                "guarantee_or_fee_note": "100% principal & coupon guaranteed by Indonesian law (UU SUN / UU SBSN); Rp 0 DJPPR fee",
            },
            {
                "instrument_class": "Bank Time Deposit / Savings (> Rp 7.5M)",
                "investor_tax_pct": 20.0,
                "fund_level_tax_pct": 0.0,
                "effective_coupon_tax_pct": 20.0,
                "tax_nature": "Final withholding tax (PPh Pasal 4 ayat 2)",
                "statutory_basis": "PP No. 131 Tahun 2000 jo. PP No. 123 Tahun 2015",
                "threshold_or_condition": "20% final PPh when total deposits/savings exceed Rp 7.5 million; exempt below Rp 7.5M",
                "guarantee_or_fee_note": "LPS cap: Rp 2B/depositor/bank & <= 4.25% Bank Umum (6.50% BPR) per PENG-9/10-DSPB/2026",
            },
            {
                "instrument_class": "Fixed-Income Mutual Fund (RDPT)",
                "investor_tax_pct": 0.0,
                "fund_level_tax_pct": 10.0,
                "effective_coupon_tax_pct": 10.0,
                "tax_nature": "0% investor redemption (non-tax object); 10% final tax inside fund",
                "statutory_basis": "UU PPh Art. 4(3)(i) / UU No. 7 Tahun 2021 (HPP) & PP No. 91 Tahun 2021",
                "threshold_or_condition": "Unit-holder redemption gain is non-tax object; underlying bond coupons taxed 10% inside fund",
                "guarantee_or_fee_note": "No LPS/sovereign guarantee on NAV; annual TER typically 0.75%–1.50% reduces net yield",
            },
            {
                "instrument_class": "Money-Market Mutual Fund (RDPU)",
                "investor_tax_pct": 0.0,
                "fund_level_tax_pct": 15.0,
                "effective_coupon_tax_pct": 15.0,
                "tax_nature": "0% investor redemption; blended 10%–20% final tax inside fund",
                "statutory_basis": "UU PPh Art. 4(3)(i) / UU HPP, PP No. 91/2021 (bonds/SRBI) & PP No. 131/2000 (deposits)",
                "threshold_or_condition": "Fund pays 20% final tax on deposit interest and 10% on <1Y bonds; unit holders pay 0% on exit",
                "guarantee_or_fee_note": "No LPS guarantee; annual TER typically 0.50%–1.00%; daily T+1/T+2 liquidity",
            },
        ]
    )


def _build_comparison_grid(sbn_df: pl.DataFrame, bench_df: pl.DataFrame) -> pl.DataFrame:
    """Pre-compute after-tax comparisons across latest 2026 SBN series & alternatives under BI-Rate shocks."""
    latest_sbn = sbn_df.filter(pl.col("is_latest_2026"))
    bmap = {r["benchmark_id"]: r["gross_rate_pct"] for r in bench_df.iter_rows(named=True)}
    bi0 = bmap["BI_RATE"]  # 6.00%
    lps_bank = bmap["LPS_BANK_UMUM_IDR"]  # 4.25%
    lps_bpr = bmap["LPS_BPR_IDR"]  # 6.50%
    sbn2y = bmap["SBN_2Y_PBS030"]  # 6.93%
    sbn5y = bmap["SBN_5Y_FR0109"]  # 7.54%
    srbi12 = bmap["SRBI_12M"]  # 6.8446%

    rows = []
    for shock_bps in (-150, -100, -50, 0, 50, 100, 150):
        bi_shocked = round(bi0 + shock_bps / 100.0, 2)

        # Latest 8 Retail SBN tranches
        for r in latest_sbn.iter_rows(named=True):
            if r["coupon_type"] == "Fixed":
                gross = float(r["initial_coupon_pct"])
            else:
                gross = round(max(float(r["initial_coupon_pct"]), bi_shocked + float(r["spread_bps"]) / 100.0), 4)
            net = round(gross * 0.90, 4)
            be_dep = round(net / 0.80, 4)
            rows.append(
                {
                    "bi_shock_bps": shock_bps,
                    "bi_rate_scenario_pct": bi_shocked,
                    "instrument": r["series"],
                    "category": f"Retail SBN ({r['family']})",
                    "coupon_type": r["coupon_type"],
                    "tenor_years": float(r["tenor_years"]),
                    "gross_yield_pct": gross,
                    "tax_rate_pct": 10.0,
                    "expense_ratio_pct": 0.0,
                    "net_yield_pct": net,
                    "monthly_net_per_100m_idr": round(100_000_000 * (net / 100.0) / 12.0, 0),
                    "pickup_vs_lps_bank_bps": round((net - lps_bank * 0.80) * 100.0, 1),
                    "breakeven_gross_deposit_pct": be_dep,
                    "lps_guaranteed": True,
                }
            )

        # Benchmark alternatives (beta to BI-Rate shock modeled at 0.5x for deposits/funds at shock != 0)
        # Keep baseline at shock=0 exact to cutoff benchmarks
        alts = [
            ("Deposit (LPS Bank Umum Cap)", "Bank Deposit", "Variable", 1.0, max(1.0, lps_bank + 0.5 * shock_bps / 100.0), 20.0, 0.0, True),
            ("Deposit (LPS BPR Cap)", "Bank Deposit", "Variable", 1.0, max(2.0, lps_bpr + 0.5 * shock_bps / 100.0), 20.0, 0.0, True),
            ("Promo Bank Deposit (6.00%, Uninsured)", "Bank Deposit", "Fixed", 1.0, 6.00, 20.0, 0.0, False),
            ("RDPT Fixed-Income Fund (2Y SBN, 1.0% TER)", "Mutual Fund", "Market Yield", 2.0, sbn2y, 10.0, 1.00, False),
            ("RDPT Fixed-Income Fund (5Y SBN, 1.0% TER)", "Mutual Fund", "Market Yield", 5.0, sbn5y, 10.0, 1.00, False),
            ("RDPU Money-Market Fund (12M SRBI, 0.75% TER)", "Mutual Fund", "Money Market", 1.0, srbi12, 10.0, 0.75, False),
        ]
        for nm, cat, ctype, ten, gr, tax, ter, lps_ok in alts:
            net = round(gr * (1.0 - tax / 100.0) - ter, 4)
            rows.append(
                {
                    "bi_shock_bps": shock_bps,
                    "bi_rate_scenario_pct": bi_shocked,
                    "instrument": nm,
                    "category": cat,
                    "coupon_type": ctype,
                    "tenor_years": ten,
                    "gross_yield_pct": round(gr, 4),
                    "tax_rate_pct": tax,
                    "expense_ratio_pct": ter,
                    "net_yield_pct": net,
                    "monthly_net_per_100m_idr": round(100_000_000 * (net / 100.0) / 12.0, 0),
                    "pickup_vs_lps_bank_bps": round((net - lps_bank * 0.80) * 100.0, 1),
                    "breakeven_gross_deposit_pct": round(net / 0.80, 4),
                    "lps_guaranteed": lps_ok,
                }
            )

    return pl.DataFrame(rows)


def _generate_hero_png(grid_df: pl.DataFrame, bench_df: pl.DataFrame) -> Path:
    """Render 1200x630 Delomite dark-themed hero chart comparing after-tax yields & breakevens."""
    W, H = 1200, 630
    bg = (14, 14, 16)
    panel = (20, 20, 24)
    grid = (36, 36, 42)
    gold = (212, 168, 67)
    teal = (79, 179, 191)
    grey = (138, 138, 147)
    grey_dark = (74, 74, 82)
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
        f_lbl = ImageFont.truetype(fp, 14)
        f_axis = ImageFont.truetype(fp, 13)
    else:
        f_title = f_sub = f_lbl = f_axis = ImageFont.load_default()

    draw.text((52, 30), "Retail SBN vs Deposits & Bond Funds: After-Tax Net Yield", fill=white, font=f_title)
    draw.text((52, 66), "Net annualized yield (% p.a.) after PP 91/2021 (10%), PP 131/2000 (20%) & fund TER · Terms as of 2026-12-01", fill=grey, font=f_sub)

    base0 = grid_df.filter(pl.col("bi_shock_bps") == 0)
    bmap = {r["instrument"]: r for r in base0.iter_rows(named=True)}

    bars = [
        ("ST017T4 (4Y Floating, 6.0% BI)", bmap["ST017T4"]["net_yield_pct"], gold, f"{bmap['ST017T4']['gross_yield_pct']:.2f}% gross -> {bmap['ST017T4']['net_yield_pct']:.2f}% net"),
        ("ST017T2 (2Y Floating, 6.0% BI)", bmap["ST017T2"]["net_yield_pct"], gold, f"{bmap['ST017T2']['gross_yield_pct']:.2f}% gross -> {bmap['ST017T2']['net_yield_pct']:.2f}% net"),
        ("ORI030T6 (6Y Fixed)", bmap["ORI030T6"]["net_yield_pct"], gold, f"{bmap['ORI030T6']['gross_yield_pct']:.2f}% gross -> {bmap['ORI030T6']['net_yield_pct']:.2f}% net"),
        ("ORI030T3 (3Y Fixed)", bmap["ORI030T3"]["net_yield_pct"], gold, f"{bmap['ORI030T3']['gross_yield_pct']:.2f}% gross -> {bmap['ORI030T3']['net_yield_pct']:.2f}% net"),
        ("SR025T3 (3Y Sharia Fixed)", bmap["SR025T3"]["net_yield_pct"], gold, f"{bmap['SR025T3']['gross_yield_pct']:.2f}% gross -> {bmap['SR025T3']['net_yield_pct']:.2f}% net"),
        ("RDPT 5Y SBN (7.54%, 1.0% TER)", bmap["RDPT Fixed-Income Fund (5Y SBN, 1.0% TER)"]["net_yield_pct"], teal, f"7.54% gross -> {bmap['RDPT Fixed-Income Fund (5Y SBN, 1.0% TER)']['net_yield_pct']:.2f}% net"),
        ("RDPU 12M SRBI (6.84%, 0.75% TER)", bmap["RDPU Money-Market Fund (12M SRBI, 0.75% TER)"]["net_yield_pct"], teal, f"6.84% gross -> {bmap['RDPU Money-Market Fund (12M SRBI, 0.75% TER)']['net_yield_pct']:.2f}% net"),
        ("BPR Deposit (6.50% LPS Cap)", bmap["Deposit (LPS BPR Cap)"]["net_yield_pct"], grey, f"6.50% gross -> {bmap['Deposit (LPS BPR Cap)']['net_yield_pct']:.2f}% net"),
        ("Promo Bank Deposit (6.00% Uninsured)", bmap["Promo Bank Deposit (6.00%, Uninsured)"]["net_yield_pct"], red, f"6.00% gross -> {bmap['Promo Bank Deposit (6.00%, Uninsured)']['net_yield_pct']:.2f}% net (No LPS)"),
        ("Bank Umum Deposit (4.25% LPS Cap)", bmap["Deposit (LPS Bank Umum Cap)"]["net_yield_pct"], grey_dark, f"4.25% gross -> {bmap['Deposit (LPS Bank Umum Cap)']['net_yield_pct']:.2f}% net"),
    ]

    cx0, cy0, cx1, cy1 = 380, 108, 1148, 526
    draw.rectangle([48, cy0, cx1, cy1], fill=panel, outline=grid)

    x_max = 9.5
    bar_span = cx1 - cx0 - 20
    for tick in [0, 2, 4, 6, 8]:
        xx = cx0 + (tick / x_max) * bar_span
        draw.line([(xx, cy0), (xx, cy1)], fill=grid, width=1)
        draw.text((xx - 12, cy1 + 8), f"{tick:.0f}%", fill=grey, font=f_axis)

    row_h = (cy1 - cy0 - 20) / len(bars)
    for i, (label, val, col, note) in enumerate(bars):
        y_top = cy0 + 12 + i * row_h
        y_mid = y_top + row_h * 0.45
        bar_h = row_h * 0.56
        bx1 = cx0 + (val / x_max) * bar_span
        draw.text((64, y_top + 4), label, fill=white, font=f_lbl)
        draw.rectangle([cx0, y_mid - bar_h / 2, bx1, y_mid + bar_h / 2], fill=col)
        draw.text((bx1 + 8, y_top + 4), note, fill=col if col != grey_dark else grey, font=f_axis)

    draw.text(
        (52, 560),
        "Breakeven hurdle: 1.125x gross deposit rate needed to match SBN (ST017T2 7.20% at 6.00% BI Rate = 8.10% gross bank deposit)",
        fill=gold,
        font=f_sub,
    )
    draw.text(
        (52, 590),
        f"Source: DJPPR Kemenkeu, LPS (PENG-9/10-DSPB/2026), Bank Indonesia, PP 91/2021 · Cutoff {CUTOFF.isoformat()} · research.delomite.com",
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

    bi_full = _parse_bi_rate()
    bi_window = bi_full.filter(pl.col("date") >= WINDOW_START)
    retail_sbn = _parse_retail_sbn(bi_full)
    rate_bench = _parse_rate_benchmarks(bi_full)
    tax_rules = _build_tax_rules()
    comparison_grid = _build_comparison_grid(retail_sbn, rate_bench)

    fz = Freezer(
        HERE,
        slug=SLUG,
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        notes=(
            "Retail SBN after-tax calculator dataset frozen as of 2026-12-01. Covers 42 retail SBN tranches across "
            "21 DJPPR offerings (2024–2026: ORI025–030, SR020–025, SBR013–015, ST012–017), BI-Rate history (2023–2026, "
            "latest 6.00% on 2026-11-18), LPS deposit guarantee caps (PENG-9/10-DSPB/2026 effective 2026-12-01: 4.25% Bank "
            "Umum IDR, 6.50% BPR IDR, 2.00% FX), 20 Nov 2026 BI SRBI auction yields, 27 Nov 2026 DJPPR SUN/SBSN benchmark "
            "yields, and verified statutory tax rules (PP No. 91/2021, PP No. 131/2000 jo. PP No. 123/2015, UU HPP)."
        ),
    )
    for src in json.loads(sources_path.read_text(encoding="utf-8")):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    fz.write(retail_sbn, "retail_sbn_series")
    fz.write(rate_bench, "rate_benchmarks")
    fz.write(tax_rules, "tax_rules")
    fz.write(comparison_grid, "comparison_grid")
    fz.write(bi_window, "bi_rate_history")

    manifest_path = fz.finalize()
    hero_path = _generate_hero_png(comparison_grid, rate_bench)

    print(f"Wrote {manifest_path} and {hero_path}")
    print(f"retail_sbn_series: {retail_sbn.height} tranches | latest 2026: {retail_sbn.filter(pl.col('is_latest_2026')).height}")
    print(f"rate_benchmarks: {rate_bench.height} rows | comparison_grid: {comparison_grid.height} rows | bi_rate_history: {bi_window.height} pts")


if __name__ == "__main__":
    main()
