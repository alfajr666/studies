"""Network step for 2026-12-19-srbi-vs-sbn-carry: download raw source files into data/raw/.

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

BI_LELANG_URL = "https://www.bi.go.id/id/publikasi/lelang/operasi-moneter/default.aspx"
BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
BI_JISDOR_URL = "https://www.bi.go.id/en/statistik/informasi-kurs/jisdor/default.aspx"
BI_MONOPS_ZIP_URL = (
    "https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/"
    "Posisi-Operasi-Moneter%20-%2001122026.zip"
)
DJPPR_BENCH_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=daftarkuotasihargasbnseribenchmarkmingguan"
)
ABO_YIELD_CURVE_URL = (
    "https://asianbondsonline.adb.org/charts/government_bond_yields.php?economies=ID"
)
PHEI_YIELD_URL = "https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil"
FRANKFURTER_USDIDR_URL = (
    "https://api.frankfurter.app/2023-09-01..2026-11-30?from=USD&to=IDR"
)
SEKI_BOP_PORTFOLIO_URL = "https://www.bi.go.id/SEKI/tabel/TABEL5_7.pdf"
SEKI_BASE_MONEY_URL = "https://www.bi.go.id/SEKI/tabel/TABEL1_2.pdf"
SEKI_RATES_URL = "https://www.bi.go.id/SEKI/tabel/TABEL1_25_1.pdf"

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
    pause: float = 0.4,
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


def _extract_srbi_links(html: str) -> list[str]:
    doc = LexborHTMLParser(html)
    links: list[str] = []
    for a in doc.css("a"):
        href = a.attributes.get("href") or ""
        if "/Pages/" in href and "srbi" in href.lower():
            if href.startswith("http"):
                path = "/" + href.split("/", 3)[-1]
            else:
                path = href
            if path not in links:
                links.append(path)
    return links


def _pull_srbi_auctions() -> None:
    """Paginate Bank Indonesia Operasi Moneter (Lelang SRBI) from 2023-09 to 2026-11-30 and save each auction page."""
    index_path = RAW / "bi_auctions" / "srbi_auction_urls.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)

    prefix = "ctl00$ctl51$g_7479a363_e1c8_4b39_9580_d8d6eed7b2fe$ctl00$"
    all_links: list[str] = []
    seen: set[str] = set()

    if index_path.exists():
        all_links = json.loads(index_path.read_text())
        print(f"Loaded {len(all_links)} cached SRBI auction URLs from {index_path.name}")
    else:
        with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
            r0 = client.get(BI_LELANG_URL)
            r0.raise_for_status()
            form = _extract_form_inputs(r0.text)
            form[prefix + "CheckBoxJenisLaporan$CheckBoxJenisLaporan_1"] = "Lelang SRBI"
            form[prefix + "TextBoxDateStart"] = "01/09/2023"
            form[prefix + "TextBoxDateEnd"] = "30/11/2026"
            form[prefix + "ButtonFilter"] = "Cari"

            r1 = client.post(BI_LELANG_URL, data=form)
            r1.raise_for_status()
            curr_html = r1.text

            # Parse total record count for verification
            m_tot = re.search(r"Menampilkan\s+\d+[–-]\d+\s+dari\s+(\d+)\s+data", curr_html)
            total_expected = int(m_tot.group(1)) if m_tot else None
            print(f"BI SRBI filter matched {total_expected} auction announcements.")

            # Walk pages deterministically using DataPagerLaporan numeric/next links
            visited_pages: set[int] = {1}
            page_num = 1
            while True:
                page_links = _extract_srbi_links(curr_html)
                for lnk in page_links:
                    if lnk not in seen:
                        seen.add(lnk)
                        all_links.append(lnk)

                doc = LexborHTMLParser(curr_html)
                # Find numeric pager link for page_num + 1, or the trailing '...' next-block link
                next_target: str | None = None
                trailing_dots: str | None = None
                for a in doc.css("a"):
                    href = a.attributes.get("href") or ""
                    if "DataPagerLaporan" not in href:
                        continue
                    txt = a.text(strip=True)
                    m_pb = re.search(r"__doPostBack\('([^']+)'", href)
                    if not m_pb:
                        continue
                    tgt = m_pb.group(1)
                    if txt.isdigit() and int(txt) == page_num + 1:
                        next_target = tgt
                        break
                    if txt == "...":
                        # Only take trailing '...' (ctl05 or last '...' after current numeric links)
                        trailing_dots = tgt

                if next_target is None and trailing_dots is not None:
                    # Check if we already passed page 5 and there are two '...' links; take the last one
                    # only if current page < total pages
                    if total_expected is None or len(all_links) < total_expected:
                        next_target = trailing_dots

                if next_target is None or (total_expected is not None and len(all_links) >= total_expected):
                    break

                page_num += 1
                if page_num in visited_pages or page_num > 40:
                    break
                visited_pages.add(page_num)

                form_n = _extract_form_inputs(curr_html)
                form_n[prefix + "CheckBoxJenisLaporan$CheckBoxJenisLaporan_1"] = "Lelang SRBI"
                form_n["__EVENTTARGET"] = next_target
                form_n["__EVENTARGUMENT"] = ""
                time.sleep(0.3)
                rn = client.post(BI_LELANG_URL, data=form_n)
                rn.raise_for_status()
                curr_html = rn.text

        index_path.write_text(json.dumps(all_links, indent=2))
        print(f"Collected {len(all_links)} SRBI auction URLs across {page_num} pages.")

    _record_source(
        "Bank Indonesia SRBI Auction Results Archive (2023-09 to 2026-11)",
        BI_LELANG_URL,
        "bi_auctions/srbi_auction_urls.json",
        terms_note="Public auction results published by Bank Indonesia (Operasi Moneter).",
    )

    for i, path_rel in enumerate(all_links, start=1):
        slug = path_rel.rsplit("/", 1)[-1].replace(".aspx", ".html")
        dest = RAW / "bi_auctions" / "pages" / slug
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://www.bi.go.id{path_rel}"
            raw_bytes = get(url, cache=True, timeout=30.0, pause=0.12)
            dest.write_bytes(raw_bytes)
        if i % 40 == 0 or i == len(all_links):
            print(f"  SRBI auction pages saved: {i}/{len(all_links)}")


def _pull_bi_macro() -> None:
    """Download BI Rate history, BI Monetary Operations daily ZIP, and JISDOR spot reference."""
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History (2016-2026)",
        BI_RATE_URL,
        "bi/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
        pause=0.4,
    )
    _fetch_file(
        "Bank Indonesia Monetary Operations Position (daily SRBI by tenor, 2021-2026)",
        BI_MONOPS_ZIP_URL,
        "bi/posisi_operasi_moneter_20261201.zip",
        terms_note="Public statistical data published by Bank Indonesia (Operasi Moneter).",
        pause=0.4,
        timeout=60.0,
    )
    _fetch_file(
        "Bank Indonesia JISDOR Exchange Rate (latest snapshot cross-check)",
        BI_JISDOR_URL,
        "fx/bi_jisdor_latest.html",
        terms_note="Public JISDOR reference exchange rate published by Bank Indonesia.",
        pause=0.4,
    )


def _pull_djppr_benchmarks() -> None:
    """Download DJPPR daily primary-dealer benchmark price & yield files (SUN & SBSN, 2023-2026)."""
    raw_json = get(DJPPR_BENCH_PAGE, cache=True, timeout=45.0, pause=0.4)
    (RAW / "benchmarks" / "djppr_benchmark_catalog.json").parent.mkdir(parents=True, exist_ok=True)
    (RAW / "benchmarks" / "djppr_benchmark_catalog.json").write_bytes(raw_json)
    payload = json.loads(raw_json)
    live = json.loads(payload["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_items(live, items)

    targets = [
        ("SUN", 2023, "xlsx"),
        ("SUN", 2024, "xlsx"),
        ("SUN", 2025, "pdf"),
        ("SUN", 2026, "pdf"),
        ("SBSN", 2023, "pdf"),
        ("SBSN", 2024, "pdf"),
        ("SBSN", 2025, "pdf"),
        ("SBSN", 2026, "pdf"),
    ]
    for kind, yr, ext in targets:
        pat = f"Daftar Kuotasi Harga {kind} Seri Benchmark {yr}"
        match = next((it for it in items if pat.lower() in str(it.get("@judul", "")).lower()), None)
        if match is None:
            raise RuntimeError(f"Could not find DJPPR benchmark file matching: {pat}")
        url = str(match["@link"]).strip()
        desc = str(match.get("@deskripsi") or "").strip()
        _fetch_file(
            f"DJPPR {kind} Benchmark Daily Quotes {yr} ({desc})",
            url,
            f"benchmarks/djppr_{kind.lower()}_{yr}.{ext}",
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
            pause=0.5,
        )

    _fetch_file(
        "AsianBondsOnline Indonesia LCY Government Bond Yield Curve Snapshots",
        ABO_YIELD_CURVE_URL,
        "benchmarks/abo_yield_curve_id.html",
        terms_note="AsianBondsOnline / ADB yield curve snapshots (Bloomberg LP underlying).",
        pause=0.4,
    )
    _fetch_file(
        "PHEI IGSYC & Benchmark SBN Snapshot (Today & Yesterday)",
        PHEI_YIELD_URL,
        "benchmarks/phei_igsyc_snapshot.html",
        terms_note="Public daily curve snapshot published by PT Penilai Harga Efek Indonesia (PHEI).",
        pause=0.4,
    )


def _pull_fx_and_seki() -> None:
    """Download USD/IDR daily reference series (Frankfurter/ECB) and BI SEKI BOP/Base Money tables."""
    _fetch_file(
        "USD/IDR Daily Reference Rate (ECB via Frankfurter API, open fallback for BI JISDOR)",
        FRANKFURTER_USDIDR_URL,
        "fx/usdidr_frankfurter.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app (CC0 / open public data).",
        pause=0.3,
    )
    _fetch_file(
        "BI SEKI Table V.7 Financial Account: Portfolio Investment (quarterly Central Bank foreign debt flows)",
        SEKI_BOP_PORTFOLIO_URL,
        "bi/seki_tabel5_7.pdf",
        terms_note="Indonesian Economic and Financial Statistics (SEKI), Bank Indonesia.",
        pause=0.4,
    )
    _fetch_file(
        "BI SEKI Table I.2 Analytical Balance Sheet of Monetary Authority (monthly private-sector BI securities)",
        SEKI_BASE_MONEY_URL,
        "bi/seki_tabel1_2.pdf",
        terms_note="Indonesian Economic and Financial Statistics (SEKI), Bank Indonesia.",
        pause=0.4,
    )
    _fetch_file(
        "BI SEKI Table I.25 Interest Rate, Discount, Rate of Return (monthly SRBI/SukBI rates)",
        SEKI_RATES_URL,
        "bi/seki_tabel1_25_1.pdf",
        terms_note="Indonesian Economic and Financial Statistics (SEKI), Bank Indonesia.",
        pause=0.4,
    )


def main() -> None:
    _pull_srbi_auctions()
    _pull_bi_macro()
    _pull_djppr_benchmarks()
    _pull_fx_and_seki()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}")


if __name__ == "__main__":
    main()
