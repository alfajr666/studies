"""Network step for 2027-01-24-indogb-curve-lab: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL fetched in data/raw/sources.json so build.py can write them to manifest.json.
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA, download, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

DJPPR_BENCH_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=daftarkuotasihargasbnseribenchmarkmingguan"
)
PHEI_YIELD_URL = "https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil"
ABO_YIELD_CURVE_URL = (
    "https://asianbondsonline.adb.org/charts/government_bond_yields.php?economies=ID"
)
BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
BI_CPI_URL = "https://www.bi.go.id/en/statistik/indikator/data-inflasi.aspx"
BI_JISDOR_URL = "https://www.bi.go.id/en/statistik/informasi-kurs/jisdor/default.aspx"
FRANKFURTER_USDIDR_URL = (
    "https://api.frankfurter.app/2019-01-01..2026-11-30?from=USD&to=IDR"
)
TREASURY_YIELD_XML_URL = (
    "https://home.treasury.gov/sites/default/files/interest-rates/yield.xml"
)

# 2019-01-01 UTC -> 2026-12-01 UTC covers through 2026-11-30 US close
YAHOO_PERIOD1 = 1546300800
YAHOO_PERIOD2 = 1796169600
YAHOO_UST_SERIES = [
    ("%5ETNX", "tnx_10y", "Yahoo Finance CBOE 10-Year US Treasury Yield (^TNX)"),
    ("%5EFVX", "fvx_5y", "Yahoo Finance CBOE 5-Year US Treasury Yield (^FVX)"),
    ("%5ETYX", "tyx_30y", "Yahoo Finance CBOE 30-Year US Treasury Yield (^TYX)"),
    ("%5EIRX", "irx_13w", "Yahoo Finance CBOE 13-Week US Treasury Bill Yield (^IRX)"),
    ("2YY%3DF", "ust_2yyf", "Yahoo Finance CBOT 2-Year US Treasury Yield Futures (2YY=F)"),
]

SOURCES: list[dict] = []


def _record_source(name: str, url: str, dest: str, terms_note: str = "") -> None:
    SOURCES.append(
        {
            "name": name,
            "url": url,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "file": dest,
            "terms_note": terms_note,
        }
    )


def _fetch_file(
    name: str,
    url: str,
    dest: str,
    *,
    terms_note: str = "",
    pause: float = 0.35,
    timeout: float = 45.0,
) -> Path:
    path = RAW / dest
    download(url, path, cache=True, timeout=timeout, pause=pause)
    _record_source(name, url, dest, terms_note)
    return path


def _walk_djppr_items(obj: object, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if "@judul" in obj and "@link" in obj:
            out.append(obj)
        for v in obj.values():
            _walk_djppr_items(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _walk_djppr_items(x, out)


def _pull_djppr_and_curves() -> None:
    """Download DJPPR daily benchmark quotes (SUN 2019-2026, SBSN 2022-2026) + PHEI/ABO snapshots."""
    raw_json = get(DJPPR_BENCH_PAGE, cache=True, timeout=45.0, pause=0.4)
    cat_path = RAW / "benchmarks" / "djppr_benchmark_catalog.json"
    cat_path.parent.mkdir(parents=True, exist_ok=True)
    cat_path.write_bytes(raw_json)
    _record_source(
        "DJPPR Sovereign Benchmark Series Catalog API",
        DJPPR_BENCH_PAGE,
        "benchmarks/djppr_benchmark_catalog.json",
        terms_note="Public catalog metadata published by DJPPR, Ministry of Finance.",
    )

    payload = json.loads(raw_json)
    live = json.loads(payload["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_items(live, items)

    targets = [
        ("SUN", 2019, "xlsx"),
        ("SUN", 2020, "xlsx"),
        ("SUN", 2021, "xlsx"),
        ("SUN", 2022, "xlsx"),
        ("SUN", 2023, "xlsx"),
        ("SUN", 2024, "xlsx"),
        ("SUN", 2025, "pdf"),
        ("SUN", 2026, "pdf"),
        ("SBSN", 2022, "pdf"),
        ("SBSN", 2023, "pdf"),
        ("SBSN", 2024, "pdf"),
        ("SBSN", 2025, "pdf"),
        ("SBSN", 2026, "pdf"),
    ]
    for kind, yr, ext in targets:
        pat = f"Daftar Kuotasi Harga {kind} Seri Benchmark {yr}"
        match = next(
            (it for it in items if pat.lower() in str(it.get("@judul", "")).lower()),
            None,
        )
        if match is None:
            raise RuntimeError(f"Could not find DJPPR benchmark file matching: {pat}")
        url = str(match["@link"]).strip()
        desc = str(match.get("@deskripsi") or "").strip()
        _fetch_file(
            f"DJPPR {kind} Benchmark Daily Quotes {yr}" + (f" ({desc})" if desc else ""),
            url,
            f"benchmarks/djppr_{kind.lower()}_{yr}.{ext}",
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
            pause=0.4,
        )

    _fetch_file(
        "PHEI IGSYC & Benchmark SBN Snapshot (Today & Yesterday)",
        PHEI_YIELD_URL,
        "benchmarks/phei_igsyc_snapshot.html",
        terms_note="Public daily curve snapshot published by PT Penilai Harga Efek Indonesia (PHEI).",
        pause=0.4,
    )
    _fetch_file(
        "AsianBondsOnline Indonesia LCY Government Bond Yield Curve Snapshots",
        ABO_YIELD_CURVE_URL,
        "benchmarks/abo_yield_curve_id.html",
        terms_note="AsianBondsOnline / ADB yield curve snapshots (Bloomberg LP underlying).",
        pause=0.4,
    )


def _extract_form_inputs(html: str) -> dict[str, str]:
    doc = LexborHTMLParser(html)
    data: dict[str, str] = {}
    for inp in doc.css("input"):
        nm = inp.attributes.get("name")
        if not nm:
            continue
        t = (inp.attributes.get("type") or "text").lower()
        if t in ("hidden", "text"):
            data[nm] = inp.attributes.get("value", "")
    return data


def _pull_bi_macro() -> None:
    """Download BI Rate HTML, paginated BI monthly CPI YoY HTML pages, and BI JISDOR snapshot."""
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History (2016-2026)",
        BI_RATE_URL,
        "bi/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
        pause=0.4,
    )
    _fetch_file(
        "Bank Indonesia JISDOR Exchange Rate (latest snapshot cross-check)",
        BI_JISDOR_URL,
        "fx/bi_jisdor_latest.html",
        terms_note="Public JISDOR reference exchange rate published by Bank Indonesia.",
        pause=0.4,
    )

    cpi_dir = RAW / "bi" / "cpi_pages"
    cpi_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(cpi_dir.glob("cpi_page_*.html"))
    if len(existing) >= 10:
        print(f"Loaded {len(existing)} cached BI CPI HTML pages from {cpi_dir}")
    else:
        with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
            r0 = client.get(BI_CPI_URL)
            r0.raise_for_status()
            html = r0.text
            for page_num in range(1, 12):
                out_p = cpi_dir / f"cpi_page_{page_num:02d}.html"
                out_p.write_text(html)
                doc = LexborHTMLParser(html)
                target = None
                for a in doc.css("a"):
                    href = a.attributes.get("href") or ""
                    if "DataPagerDataInflasi" in href and a.text(strip=True) == str(page_num + 1):
                        m = re.search(r"__doPostBack\('([^']+)'", href)
                        if m:
                            target = m.group(1)
                            break
                if target is None:
                    break
                form = _extract_form_inputs(html)
                form["__EVENTTARGET"] = target
                form["__EVENTARGUMENT"] = ""
                time.sleep(0.25)
                rn = client.post(BI_CPI_URL, data=form)
                rn.raise_for_status()
                html = rn.text
        print(f"Saved {len(list(cpi_dir.glob('cpi_page_*.html')))} BI CPI pages.")

    _record_source(
        "Bank Indonesia Monthly CPI Inflation YoY (2018-06 to 2026-09)",
        BI_CPI_URL,
        "bi/cpi_pages/cpi_page_01.html",
        terms_note="Public monthly headline YoY CPI inflation published by Bank Indonesia.",
    )


def _pull_ust_and_fx() -> None:
    """Download daily US Treasury yield proxies (Yahoo Finance), official Treasury XML cross-check, and USD/IDR."""
    for sym_enc, slug_name, label in YAHOO_UST_SERIES:
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym_enc}"
            f"?period1={YAHOO_PERIOD1}&period2={YAHOO_PERIOD2}&interval=1d"
        )
        _fetch_file(
            label,
            url,
            f"ust/{slug_name}.json",
            terms_note="Public market index/futures yield series via Yahoo Finance chart API.",
            pause=0.35,
        )

    _fetch_file(
        "US Treasury Daily Par Yield Curve XML (latest week scale verification)",
        TREASURY_YIELD_XML_URL,
        "ust/treasury_yield_latest.xml",
        terms_note="Official US Department of the Treasury daily par yield curve XML.",
        pause=0.35,
    )

    _fetch_file(
        "USD/IDR Daily Reference Rate (2019-2026, ECB via Frankfurter API)",
        FRANKFURTER_USDIDR_URL,
        "fx/usdidr_frankfurter.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app (open public data).",
        pause=0.35,
    )


def main() -> None:
    _pull_djppr_and_curves()
    _pull_bi_macro()
    _pull_ust_and_fx()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}")


if __name__ == "__main__":
    main()
