"""Network step for 2027-02-01-idr-credit-spreads: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL fetched in data/raw/sources.json so build.py can write them to manifest.json.
"""

from __future__ import annotations

import calendar
import io
import json
import re
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA, download, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

PHEI_CSM_URL = "https://www.phei.co.id/Data/Credit-Spread-Matrix"
PHEI_HPW_URL = "https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil"
PHEI_INDEKS_URL = "https://www.phei.co.id/Data/Indeks"
PEFINDO_DEFAULT_URL = "https://www.pefindo.com/default-study"

DJPPR_BENCH_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=daftarkuotasihargasbnseribenchmarkmingguan"
)
BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
FRANKFURTER_USDIDR_URL = (
    "https://api.frankfurter.app/2021-01-01..2026-12-01?from=USD&to=IDR"
)
# 2021-01-01 UTC -> 2026-12-02 UTC covers 2021-01-04..2026-12-01 WIB
YAHOO_JKSE_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE"
    "?period1=1609459200&period2=1796256000&interval=1d"
)

KSEI_STATIC_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek"
KSEI_OWNERSHIP_URL = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
KSEI_STORAGE = "https://www.ksei.co.id/storage/Download"
KSEI_TARGET_YMS = [(2021, 12), (2022, 12), (2023, 12), (2024, 12), (2025, 12), (2026, 11)]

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


def _extract_aspnet_form(html: str) -> dict[str, str]:
    doc = LexborHTMLParser(html)
    form: dict[str, str] = {}
    for inp in doc.css("input"):
        nm = inp.attributes.get("name")
        if not nm:
            continue
        t = (inp.attributes.get("type") or "text").lower()
        if t in ("hidden", "text"):
            form[nm] = inp.attributes.get("value", "")
    for sel in doc.css("select"):
        nm = sel.attributes.get("name")
        if not nm:
            continue
        first = sel.css_first("option[selected]") or sel.css_first("option")
        if first:
            form[nm] = first.attributes.get("value", "")
    return form


def _pull_phei() -> None:
    """Download PHEI Credit Spread Matrix, HPW yields, 1Y INDOBeX index series, and Fact Sheets."""
    _fetch_file(
        "PHEI Credit Spread Matrix (AAA/AA/A/BBB by tenor 0.1Y-10Y)",
        PHEI_CSM_URL,
        "phei/credit_spread_matrix.html",
        terms_note="Public daily spread matrix published by PT Penilai Harga Efek Indonesia (PHEI).",
    )
    _fetch_file(
        "PHEI HPW & IGSYC Sovereign/Corporate Par Yield Curves",
        PHEI_HPW_URL,
        "phei/hpw_imbal_hasil.html",
        terms_note="Public daily curve snapshot published by PT Penilai Harga Efek Indonesia (PHEI).",
    )

    ind_dir = RAW / "phei" / "indeks"
    ind_dir.mkdir(parents=True, exist_ok=True)
    with httpx.Client(headers={"User-Agent": UA}, timeout=45.0, follow_redirects=True) as client:
        r0 = client.get(PHEI_INDEKS_URL)
        r0.raise_for_status()
        base_html = r0.text
        (ind_dir / "indeks_landing.html").write_text(base_html)
        _record_source(
            "PHEI Indonesia Bond Indexes (INDOBeX & ISIX Landing)",
            PHEI_INDEKS_URL,
            "phei/indeks/indeks_landing.html",
            terms_note="Public bond index page published by PHEI.",
        )

        # 1. Fetch 1-Year (12 Months) daily historical HTML image-map series for each index
        indobex_targets = [
            ("INDOBex-TR", "icbi_1y.html", "PHEI ICBI (INDOBeX Composite Total Return) 1Y Daily"),
            ("INDOBexG-TR", "indobex_govt_1y.html", "PHEI INDOBeX Government Total Return 1Y Daily"),
            ("INDOBexC-TR", "indobex_corp_1y.html", "PHEI INDOBeX Corporate Total Return 1Y Daily"),
        ]
        for idx_code, fname, label in indobex_targets:
            dest = ind_dir / fname
            if not dest.exists():
                form = _extract_aspnet_form(base_html)
                form["dnn$ctr1478$BondIndexes$indobexdata$ddlIndexType"] = idx_code
                form["dnn$ctr1478$BondIndexes$indobexdata$ddlIndexRange"] = "1Y"
                form["dnn$ctr1478$BondIndexes$indobexdata$ibFind.x"] = "12"
                form["dnn$ctr1478$BondIndexes$indobexdata$ibFind.y"] = "12"
                time.sleep(0.35)
                resp = client.post(PHEI_INDEKS_URL, data=form)
                resp.raise_for_status()
                dest.write_text(resp.text)
            _record_source(
                label,
                f"{PHEI_INDEKS_URL}#indobex={idx_code}&range=1Y",
                f"phei/indeks/{fname}",
                terms_note="Public 12-month daily INDOBeX chart series published by PHEI.",
            )

        isix_targets = [
            ("INDOBeXSG-TR", "isix_govt_1y.html", "PHEI Indonesia Government Sukuk Index TR 1Y Daily"),
            ("INDOBeXSC-TR", "isix_corp_1y.html", "PHEI Indonesia Corporate Sukuk Index TR 1Y Daily"),
        ]
        for idx_code, fname, label in isix_targets:
            dest = ind_dir / fname
            if not dest.exists():
                form = _extract_aspnet_form(base_html)
                form["dnn$ctr1478$BondIndexes$isixData$ddlIndexType"] = idx_code
                form["dnn$ctr1478$BondIndexes$isixData$ddlIndexRange"] = "1Y"
                form["dnn$ctr1478$BondIndexes$isixData$ibFind.x"] = "12"
                form["dnn$ctr1478$BondIndexes$isixData$ibFind.y"] = "12"
                time.sleep(0.35)
                resp = client.post(PHEI_INDEKS_URL, data=form)
                resp.raise_for_status()
                dest.write_text(resp.text)
            _record_source(
                label,
                f"{PHEI_INDEKS_URL}#isix={idx_code}&range=1Y",
                f"phei/indeks/{fname}",
                terms_note="Public 12-month daily ISIX sukuk index series published by PHEI.",
            )

        # 2. Download recent INDOBeX Fact Sheet PDFs (Oct, Sep, Aug 2026) and Sucorinvest AAA Fact Sheet
        fs_targets = [
            ("dnn$ctr1478$BondIndexes$idINDOBEX_Announcement$gvIndoBexFS$ctl02$lbDownload", "indobex_fs_2026_10.pdf", "PHEI INDOBeX Fact Sheet October 2026"),
            ("dnn$ctr1478$BondIndexes$idINDOBEX_Announcement$gvIndoBexFS$ctl03$lbDownload", "indobex_fs_2026_09.pdf", "PHEI INDOBeX Fact Sheet September 2026"),
            ("dnn$ctr1478$BondIndexes$idINDOBEX_Announcement$gvIndoBexFS$ctl04$lbDownload", "indobex_fs_2026_08.pdf", "PHEI INDOBeX Fact Sheet August 2026"),
            ("dnn$ctr1478$BondIndexes$Sucorinvest_CB_AAA_Announcement$gvBNIAMFS$ctl02$lbDownload", "sucor_aaa_fs_2026_10.pdf", "Sucorinvest PHEI AAA Corporate Bond Index Fact Sheet October 2026"),
        ]
        for target, fname, label in fs_targets:
            dest = ind_dir / fname
            if not dest.exists() or not dest.read_bytes().startswith(b"%PDF"):
                form = _extract_aspnet_form(base_html)
                form["__EVENTTARGET"] = target
                form["__EVENTARGUMENT"] = ""
                time.sleep(0.35)
                resp = client.post(PHEI_INDEKS_URL, data=form)
                resp.raise_for_status()
                if not resp.content.startswith(b"%PDF"):
                    raise RuntimeError(f"Expected PDF from PHEI postback {target}, got {resp.headers.get('content-type')}")
                dest.write_bytes(resp.content)
            _record_source(
                label,
                f"{PHEI_INDEKS_URL}#{fname}",
                f"phei/indeks/{fname}",
                terms_note="Public monthly INDOBeX Fact Sheet PDF published by PHEI.",
            )


def _pull_pefindo() -> None:
    """Download PEFINDO Default Study PDF (2007-2025) from pefindo.com/default-study."""
    pef_dir = RAW / "pefindo"
    pef_dir.mkdir(parents=True, exist_ok=True)
    landing_path = _fetch_file(
        "PEFINDO Default Study Landing Page",
        PEFINDO_DEFAULT_URL,
        "pefindo/default_study.html",
        terms_note="Public default study landing page published by PT Pemeringkat Efek Indonesia (PEFINDO).",
    )
    doc = LexborHTMLParser(landing_path.read_text())
    pdf_url = None
    for a in doc.css("a[href]"):
        href = a.attributes.get("href", "")
        if "download" in href.lower():
            pdf_url = href
            break
    if not pdf_url:
        raise RuntimeError("Could not find PEFINDO Default Study PDF link on pefindo.com/default-study")
    pdf_path = _fetch_file(
        "PEFINDO Default Study 2007-2025 Report (PDF)",
        pdf_url,
        "pefindo/pefindo_default_study_2025.pdf",
        terms_note="Public annual corporate default & rating transition study published by PEFINDO (Aug 2026).",
        timeout=60.0,
    )
    if not pdf_path.read_bytes().startswith(b"%PDF"):
        raise RuntimeError("PEFINDO download did not return a valid PDF")


def _walk_djppr_items(obj: object, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if "@judul" in obj and "@link" in obj:
            out.append(obj)
        for v in obj.values():
            _walk_djppr_items(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _walk_djppr_items(x, out)


def _pull_djppr_and_macro() -> None:
    """Download DJPPR sovereign benchmarks (2021-2026), Yahoo ^JKSE, BI Rate, and ECB USD/IDR."""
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
        _fetch_file(
            f"DJPPR {kind} Benchmark Daily Quotes {yr}",
            url,
            f"benchmarks/djppr_{kind.lower()}_{yr}.{ext}",
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
            pause=0.35,
        )

    _fetch_file(
        "Yahoo Finance IHSG / Jakarta Composite Index (^JKSE, 2021-2026)",
        YAHOO_JKSE_URL,
        "macro/jkse_daily.json",
        terms_note="Public market index series via Yahoo Finance chart API.",
    )
    _fetch_file(
        "USD/IDR Daily Reference Rate (2021-2026, ECB via Frankfurter API)",
        FRANKFURTER_USDIDR_URL,
        "macro/usdidr_frankfurter.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app.",
    )
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History",
        BI_RATE_URL,
        "macro/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
    )


def _is_valid_zip(data: bytes) -> bool:
    if len(data) < 10_000 or not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return len(zf.namelist()) > 0
    except zipfile.BadZipFile:
        return False


def _pull_ksei() -> None:
    """Download KSEI StatisEfek and BalanceposEfek ZIPs for year-ends 2021-2025 + Nov 2026."""
    ksei_dir = RAW / "ksei"
    ksei_dir.mkdir(parents=True, exist_ok=True)

    with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
        stat_dates: dict[tuple[int, int], str] = {}
        bal_dates: dict[tuple[int, int], str] = {}

        # Discover recent links from paginated KSEI pages
        for page in range(1, 7):
            r_s = client.get(KSEI_STATIC_URL, params={"page": page})
            if r_s.status_code == 200:
                doc = LexborHTMLParser(r_s.text)
                for a in doc.css("a[href]"):
                    m = re.search(r"StatisEfek(\d{8})\.txt\.zip", a.attributes.get("href", ""))
                    if m:
                        ds = m.group(1)
                        ym = (int(ds[:4]), int(ds[4:6]))
                        if ym in KSEI_TARGET_YMS:
                            stat_dates[ym] = ds
            r_b = client.get(KSEI_OWNERSHIP_URL, params={"page": page})
            if r_b.status_code == 200:
                doc = LexborHTMLParser(r_b.text)
                for a in doc.css("a[href]"):
                    m = re.search(r"BalanceposEfek(\d{8})\.zip", a.attributes.get("href", ""))
                    if m:
                        ds = m.group(1)
                        ym = (int(ds[:4]), int(ds[4:6]))
                        if ym in KSEI_TARGET_YMS:
                            bal_dates[ym] = ds
            time.sleep(0.15)

        # Fallback HEAD discovery for older year-ends (2021-12, 2022-12)
        for ym in KSEI_TARGET_YMS:
            y, m = ym
            last_day = calendar.monthrange(y, m)[1]
            if ym not in stat_dates:
                for d in range(last_day, 20, -1):
                    ds = f"{y:04d}{m:02d}{d:02d}"
                    if (ksei_dir / f"StatisEfek{ds}.txt.zip").exists():
                        stat_dates[ym] = ds
                        break
                    h = client.head(f"{KSEI_STORAGE}/StatisEfek{ds}.txt.zip")
                    if h.status_code == 200 and "html" not in (h.headers.get("content-type") or "").lower():
                        stat_dates[ym] = ds
                        break
                    time.sleep(0.08)
            if ym not in bal_dates:
                for d in range(last_day, 20, -1):
                    ds = f"{y:04d}{m:02d}{d:02d}"
                    if (ksei_dir / f"BalanceposEfek{ds}.zip").exists():
                        bal_dates[ym] = ds
                        break
                    h = client.head(f"{KSEI_STORAGE}/BalanceposEfek{ds}.zip")
                    if h.status_code == 200 and "html" not in (h.headers.get("content-type") or "").lower():
                        bal_dates[ym] = ds
                        break
                    time.sleep(0.08)

        for ym in KSEI_TARGET_YMS:
            if ym in stat_dates:
                ds = stat_dates[ym]
                url = f"{KSEI_STORAGE}/StatisEfek{ds}.txt.zip"
                dest = ksei_dir / f"StatisEfek{ds}.txt.zip"
                if not dest.exists() or not _is_valid_zip(dest.read_bytes()):
                    download(url, dest, cache=True, timeout=45.0, pause=0.25)
                _record_source(
                    f"KSEI Static Securities Master ({ds})",
                    url,
                    f"ksei/StatisEfek{ds}.txt.zip",
                    terms_note="Public monthly securities master published by PT Kustodian Sentral Efek Indonesia (KSEI).",
                )
            if ym in bal_dates:
                ds = bal_dates[ym]
                url = f"{KSEI_STORAGE}/BalanceposEfek{ds}.zip"
                dest = ksei_dir / f"BalanceposEfek{ds}.zip"
                if not dest.exists() or not _is_valid_zip(dest.read_bytes()):
                    download(url, dest, cache=True, timeout=45.0, pause=0.25)
                _record_source(
                    f"KSEI Securities Ownership Balance ({ds})",
                    url,
                    f"ksei/BalanceposEfek{ds}.zip",
                    terms_note="Public monthly investor ownership breakdown published by KSEI.",
                )


def main() -> None:
    _pull_phei()
    _pull_pefindo()
    _pull_djppr_and_macro()
    _pull_ksei()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}")


if __name__ == "__main__":
    main()
