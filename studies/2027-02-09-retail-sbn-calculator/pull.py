"""Network step for 2027-02-09-retail-sbn-calculator: download raw official files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL fetched in data/raw/sources.json so build.py can write them to manifest.json.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
from selectolax.lexbor import LexborHTMLParser

from qlib.io_sources import UA, download, get

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

LPS_HOME_URL = "https://lps.go.id/"
LPS_PENG9_URL = (
    "https://lps.go.id/peng-9-dspb-2026-penetapan-tingkat-bunga-penjaminan-"
    "untuk-simpanan-di-bank-umum-1-desember-2026-31-januari-2027/"
)
LPS_PENG10_URL = (
    "https://lps.go.id/peng-10-dspb-2026-penetapan-tingkat-bunga-penjaminan-"
    "untuk-simpanan-di-bpr-1-desember-2026-31-januari-2027/"
)
BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
BI_LELANG_URL = "https://www.bi.go.id/id/publikasi/lelang/operasi-moneter/default.aspx"
PHEI_YIELD_URL = "https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil"

DJPPR_API = "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
DJPPR_PAGES = [
    "sbnritel",
    "obligasinegararitel",
    "sukukritel",
    "savingsbondritel",
    "sukuktabungan",
    "siaranpers",
    "daftarkuotasihargasbnseribenchmarkmingguan",
]

# Press release slugs for 2024-2026 retail SBN offerings, results, and coupon resets
DJPPR_PR_SLUGS = [
    "ori025t3danori025t6pilihanberhargauntukpenuhijanjimasadepan",
    "membukatahun2024hasilpenjualanori025t3danori025t6mencapairp23,92triliun",
    "pembukaanmasapenawaransukukritelserisr020",
    "kphasilpenjualansr020",
    "pembukaanmasapenawaransukuktabunganserist012t2danserist012t4",
    "kphasilpenjualanst012",
    "racketfunsbr013dibalikpapan",
    "sbr013t2dansbr013t4mampumenjangkau60.508investor",
    "pembukaanmasapenawaransukukritelserisr021t3danserisr021t5",
    "sr021masihmenjadiidolainvestasi,meraihtotalrp24triliun",
    "sdgtalksdanlikeit-ori026t3danori026t6,pilihanberhargauntuksejahterabersama",
    "hasilpenjualanori026t3danori026t6mencapairp19,36triliun",
    "pembukaanmasapenawaransukuktabunganserist013t2danserist013t4",
    "st013menjadisbnritelpenutupditahun2024,meraihtotalrp20,4triliun",
    "hasilpenjualanori027t3danori027t6mencapairp37,35triliun",
    "pembukaanmasapenawaransukuktabunganserist014",
    "st014menjangkaulebihdari84ribuinvestor",
    "pembukaanmasapenawaransukukritelserisr022t3dansr022t5",
    "hasilpenjualansukukritelserisr022mencapairp27,84triliun",
    "dukunganmasyarakatterhadapsbnritelcapairp14,92triliunmelaluisbr014",
    "hasilpenjualansukukritelserisr023mencapairp18,72triliun",
    "hasilpenjualanori028t3danori028t6sebesarrp15,5triliun",
    "st015akhiripenawaransbnritel2025denganpenjualanmencapairp15triliun",
    "hasilpenjualanori029t3danori029t6sebesarrp14,44triliun",
    "pembukaanmasapenawaransukukritelserisr024t3dansr024t5",
    "hasilpenjualansukukritelserisr024mencapairp17,49triliun",
    "sukuktabunganserist016t2danserist016t4",
    "hasilpenjualanst016mencapairp22triliun",
    "hasilpenjualanori030t3danori030t6mencapairp40triliun",
    "pembukaanmasapenawaransukukritelserisr025t3dansr025t5",
    "hasilpenjualansukukritelserisr025mencapairp29,77triliun",
    "hasilpenjualansbr015mencapairp17triliun",
    "sukuktabunganserist017t2danserist017t4",
    "penyesuaiantingkatimbalanstdanswrnovember2024februari2025",
    "penyesuaiantingkatimbalanstdanswrperiode11agustuss.d.10november2026",
]

# Supplementary DJPPR Memo Info / Simulasi PDFs for exact ORI027 coupon & SBR015 spread
SUPPLEMENTARY_MEDIA = [
    ("DJPPR Memorandum Informasi ORI027T3", "D1EB01AB-CD49-4438-AAFF-77AFEC630764", "djppr/memo_ori027t3.pdf"),
    ("DJPPR Memorandum Informasi ORI027T6", "B3670FF4-5EF8-431C-968E-7A358864B371", "djppr/memo_ori027t6.pdf"),
    ("DJPPR Simulasi Kupon SBR015T2", "533748F4-3628-40BD-9E45-4BC52261E8C4", "djppr/simulasi_sbr015t2.pdf"),
    ("DJPPR Simulasi Kupon SBR015T4", "E3705F46-C8F6-4766-BCA0-9B9896940C59", "djppr/simulasi_sbr015t4.pdf"),
]

SOURCES: list[dict] = []


def _record(name: str, url: str, dest: str, terms_note: str = "") -> None:
    SOURCES.append(
        {
            "name": name,
            "url": url,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "file": dest,
            "terms_note": terms_note,
        }
    )


def _fetch_file(name: str, url: str, dest: str, *, terms_note: str = "", pause: float = 0.25) -> Path:
    path = RAW / dest
    print(f"Fetching {dest}...", flush=True)
    download(url, path, cache=True, timeout=45.0, pause=pause)
    _record(name, url, dest, terms_note)
    return path


def _walk_djppr_media(obj: object, out: list[dict]) -> None:
    if isinstance(obj, dict):
        if "@judul" in obj and "@link" in obj:
            out.append(obj)
        for v in obj.values():
            _walk_djppr_media(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _walk_djppr_media(x, out)


def _pull_lps() -> None:
    _fetch_file(
        "LPS Guarantee Rate Homepage (1 Dec 2026 - 31 Jan 2027)",
        LPS_HOME_URL,
        "lps/lps_home.html",
        terms_note="Indonesia Deposit Insurance Corporation (LPS) public guarantee rates.",
    )
    for label, url, slug in [
        ("LPS PENG-9/DSPB/2026 Commercial Bank IDR/FX Guarantee Rate", LPS_PENG9_URL, "peng9"),
        ("LPS PENG-10/DSPB/2026 BPR IDR Guarantee Rate", LPS_PENG10_URL, "peng10"),
    ]:
        html_path = _fetch_file(label, url, f"lps/{slug}.html", terms_note="Official LPS announcement.")
        doc = LexborHTMLParser(html_path.read_text(encoding="utf-8", errors="ignore"))
        for a in doc.css("a"):
            href = a.attributes.get("href") or ""
            if ".pdf" in href.lower() and "peng-" in href.lower():
                _fetch_file(f"{label} (PDF)", href, f"lps/{slug}.pdf", terms_note="Official LPS PDF announcement.")
                break


def _pull_bi() -> None:
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History (2016-2026)",
        BI_RATE_URL,
        "bi/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
    )

    # Fetch latest Nov 2026 SRBI auction page via BI Operasi Moneter filter
    with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
        r0 = client.get(BI_LELANG_URL)
        r0.raise_for_status()
        doc0 = LexborHTMLParser(r0.text)
        form = {
            inp.attributes.get("name"): inp.attributes.get("value", "")
            for inp in doc0.css("input")
            if inp.attributes.get("name") and (inp.attributes.get("type") or "text").lower() in ("hidden", "text")
        }
        prefix = "ctl00$ctl51$g_7479a363_e1c8_4b39_9580_d8d6eed7b2fe$ctl00$"
        form[prefix + "CheckBoxJenisLaporan$CheckBoxJenisLaporan_1"] = "Lelang SRBI"
        form[prefix + "TextBoxDateStart"] = "01/11/2026"
        form[prefix + "TextBoxDateEnd"] = "01/12/2026"
        form[prefix + "ButtonFilter"] = "Cari"
        r1 = client.post(BI_LELANG_URL, data=form)
        r1.raise_for_status()
        doc1 = LexborHTMLParser(r1.text)
        srbi_links = []
        for a in doc1.css("a"):
            href = a.attributes.get("href") or ""
            if "/Pages/" in href and "srbi" in href.lower():
                path_rel = "/" + href.split("/", 3)[-1] if href.startswith("http") else href
                if path_rel not in srbi_links:
                    srbi_links.append(path_rel)
        if not srbi_links:
            raise RuntimeError("No Nov 2026 SRBI auction link found on BI Operasi Moneter")
        latest_url = f"https://www.bi.go.id{srbi_links[0]}"
        _fetch_file(
            "Bank Indonesia Latest SRBI Auction Result (20 Nov 2026)",
            latest_url,
            "bi/srbi_latest.html",
            terms_note="Public SRBI auction results published by Bank Indonesia.",
        )


def _pull_djppr_and_phei() -> None:
    for page_slug in DJPPR_PAGES:
        url = f"{DJPPR_API}?url={page_slug}"
        _fetch_file(
            f"DJPPR API Page: {page_slug}",
            url,
            f"djppr/page_{page_slug}.json",
            terms_note="Public sovereign retail bond information published by DJPPR, Ministry of Finance.",
            pause=0.2,
        )

    for pr_slug in DJPPR_PR_SLUGS:
        safe = re.sub(r"[^a-z0-9._-]+", "_", pr_slug.lower())[:64]
        url = f"{DJPPR_API}?url={pr_slug}"
        _fetch_file(
            f"DJPPR Press Release: {pr_slug}",
            url,
            f"djppr/pr_{safe}.json",
            terms_note="Official DJPPR press release.",
            pause=0.15,
        )

    for title, mid, dest in SUPPLEMENTARY_MEDIA:
        url = f"https://api-djppr.kemenkeu.go.id/web/api/v1/media/{mid}"
        _fetch_file(title, url, dest, terms_note="Official DJPPR Memorandum Informasi / coupon simulation PDF.")

    # Download 2026 SUN & SBSN Benchmark Quotes PDFs (through 27 Nov 2026)
    bench_json = json.loads((RAW / "djppr" / "page_daftarkuotasihargasbnseribenchmarkmingguan.json").read_text())
    live = json.loads(bench_json["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_media(live, items)
    for kind in ("SUN", "SBSN"):
        pat = f"Daftar Kuotasi Harga {kind} Seri Benchmark 2026"
        match = next((it for it in items if pat.lower() in str(it.get("@judul", "")).lower()), None)
        if match is None:
            raise RuntimeError(f"Could not locate {pat} in DJPPR benchmark catalog")
        url = str(match["@link"]).strip()
        _fetch_file(
            f"DJPPR {kind} Benchmark Daily Quotes 2026 ({match.get('@judul')})",
            url,
            f"benchmarks/djppr_{kind.lower()}_2026.pdf",
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
        )

    _fetch_file(
        "PHEI IGSYC & Benchmark SBN Snapshot (cross-check)",
        PHEI_YIELD_URL,
        "benchmarks/phei_igsyc.html",
        terms_note="Public daily curve snapshot published by PT Penilai Harga Efek Indonesia (PHEI).",
    )
    # Keep tiny raw cache check helper warm if needed
    _ = get


def main() -> None:
    _pull_lps()
    _pull_bi()
    _pull_djppr_and_phei()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}")


if __name__ == "__main__":
    main()
