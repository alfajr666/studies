"""Network step for 2027-01-12-sbn-auction-demand: download raw source files into data/raw/.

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
from tenacity import retry, stop_after_attempt, wait_exponential

from qlib.io_sources import UA, download

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

DJPPR_PAGE_API = "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
DJPPR_FILTER_API = "https://api-djppr.kemenkeu.go.id/web/api/v1/page/filter"
DJPPR_BENCH_PAGE = f"{DJPPR_PAGE_API}?url=daftarkuotasihargasbnseribenchmarkmingguan"
DJPPR_PENGUMUMAN_PAGE = f"{DJPPR_PAGE_API}?url=pengumuman"

BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
FRANKFURTER_USDIDR_URL = (
    "https://api.frankfurter.app/2023-01-01..2026-11-30?from=USD&to=IDR"
)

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
    pause: float = 0.25,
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


def _extract_year_hint(title: str, slug: str, pub_date: str) -> int | None:
    """Extract the auction year from title/slug first (since DPublishedID can be backfilled)."""
    for txt in (title, slug):
        m = re.search(r"(20\d{2})", txt)
        if m:
            return int(m.group(1))
    m_pub = re.search(r"(20\d{2})", pub_date or "")
    return int(m_pub.group(1)) if m_pub else None


def _is_primary_sbn_auction(title: str, slug: str) -> bool:
    t = title.lower()
    s = slug.lower()
    bad = (
        "debt switch",
        "debtswitch",
        "pembelian kembali",
        "pembeliankembali",
        "dibatalkan",
        "valas",
        "penukaran",
        "ritel",
        "clone",
    )
    if any(b in t or b in s for b in bad):
        return False
    return (
        "surat utang negara" in t
        or "surat berharga syariah negara" in t
        or "sukuk negara" in t
        or "sun" in t.split()
        or "sbsn" in t.split()
        or "suratutangnegara" in s
        or "suratberhargasyariahnegara" in s
    )


def _safe_filename(slug: str) -> str:
    clean = slug.strip().lstrip("/")
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", clean)
    return clean[:150]


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, min=1, max=15))
def _client_get(client: httpx.Client, url: str, params: dict | None = None) -> bytes:
    r = client.get(url, params=params)
    r.raise_for_status()
    return r.content


def _query_filter_all(client: httpx.Client, keyword: str) -> list[dict]:
    rows: list[dict] = []
    pg = 1
    while True:
        url = f"{DJPPR_FILTER_API}?operators=AND&pageNumber={pg}&pageSize=50&sort=-dpublished"
        r = client.post(
            url,
            json=[
                {"Name": "Title", "Value": keyword, "Condition": "contains"},
                {"Name": "Lang", "Value": "id", "Condition": "is"},
            ],
        )
        r.raise_for_status()
        j = r.json()
        data = j.get("Data") or []
        if not data:
            break
        rows.extend(data)
        total_pages = j.get("TotalPage") or 1
        if pg >= total_pages:
            break
        pg += 1
        time.sleep(0.08)
    return rows


def _collect_auction_catalog(client: httpx.Client) -> tuple[list[dict], list[dict]]:
    """Collect unique 2023-2026 SUN/SBSN Hasil Lelang & Rencana Lelang page URLs."""
    hasil_map: dict[str, dict] = {}
    rencana_map: dict[str, dict] = {}

    for kw, bucket in [("Hasil Lelang", hasil_map), ("Rencana Lelang", rencana_map)]:
        rows = _query_filter_all(client, kw)
        for row in rows:
            slug = str(row.get("UrlPath") or "").strip().lstrip("/")
            title = str(row.get("Title") or "").strip()
            pub = str(row.get("DPublishedID") or "").strip()
            if not slug or not _is_primary_sbn_auction(title, slug):
                continue
            yr = _extract_year_hint(title, slug, pub)
            if yr is None or yr < 2023 or yr > 2026:
                continue
            bucket.setdefault(slug, {"title": title, "slug": slug, "published": pub})

    raw_peng = _client_get(client, DJPPR_PENGUMUMAN_PAGE)
    (RAW / "auctions" / "djppr_pengumuman_catalog.json").parent.mkdir(parents=True, exist_ok=True)
    (RAW / "auctions" / "djppr_pengumuman_catalog.json").write_bytes(raw_peng)
    live_peng = json.loads(json.loads(raw_peng)["Data"]["PageContentLive"])
    peng_items: list[dict] = []
    _walk_djppr_items(live_peng, peng_items)
    for it in peng_items:
        title = str(it.get("@judul") or "").strip()
        slug = str(it.get("@link") or "").strip().lstrip("/")
        pub = str(it.get("@tanggal") or "").strip()
        if not slug or slug.startswith("http") or not _is_primary_sbn_auction(title, slug):
            continue
        yr = _extract_year_hint(title, slug, pub)
        if yr is None or yr < 2023 or yr > 2026:
            continue
        tl = title.lower()
        if "hasil lelang" in tl:
            hasil_map.setdefault(slug, {"title": title, "slug": slug, "published": pub})
        elif "rencana lelang" in tl:
            rencana_map.setdefault(slug, {"title": title, "slug": slug, "published": pub})

    hasil_list = sorted(hasil_map.values(), key=lambda x: x["slug"])
    rencana_list = sorted(rencana_map.values(), key=lambda x: x["slug"])
    return hasil_list, rencana_list


def _pull_djppr_auctions(client: httpx.Client) -> None:
    hasil_list, rencana_list = _collect_auction_catalog(client)
    cat_path = RAW / "auctions" / "auction_catalog.json"
    cat_path.write_text(json.dumps({"hasil": hasil_list, "rencana": rencana_list}, indent=2))
    print(f"Discovered {len(hasil_list)} Hasil Lelang and {len(rencana_list)} Rencana Lelang pages (2023-2026).", flush=True)

    _record_source(
        "DJPPR SUN & SBSN Auction Results Press Releases (Hasil Lelang, 2023-2026)",
        f"{DJPPR_FILTER_API}?operators=AND&sort=-dpublished",
        "auctions/auction_catalog.json",
        terms_note="Public auction results published by DJPPR, Ministry of Finance.",
    )
    _record_source(
        "DJPPR SUN & SBSN Auction Pre-Announcements (Rencana Lelang Targets, 2023-2026)",
        DJPPR_PENGUMUMAN_PAGE,
        "auctions/djppr_pengumuman_catalog.json",
        terms_note="Public indicative & maximum auction targets published by DJPPR, Ministry of Finance.",
    )

    hasil_dir = RAW / "auctions" / "hasil"
    hasil_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir = RAW / "auctions" / "pdfs"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    for i, item in enumerate(hasil_list, start=1):
        slug = item["slug"]
        fname = _safe_filename(slug)
        dest = hasil_dir / f"{fname}.json"
        if not dest.exists():
            raw_bytes = _client_get(client, DJPPR_PAGE_API, params={"url": slug})
            dest.write_bytes(raw_bytes)
            time.sleep(0.05)
        else:
            raw_bytes = dest.read_bytes()

        # Check if @Konten has an HTML table; if not, also fetch attached PDF
        try:
            payload = json.loads(raw_bytes)
            live_str = (payload.get("Data") or {}).get("PageContentLive") or ""
            if "<table" not in live_str.lower():
                live_obj = json.loads(live_str) if live_str else []
                pdf_links: list[str] = []

                def _find_files(o: object, out: list[str] = pdf_links) -> None:
                    if isinstance(o, dict):
                        lf = o.get("@link-file")
                        if isinstance(lf, str) and "media/" in lf:
                            out.append(lf.strip())
                        for v in o.values():
                            _find_files(v, out)
                    elif isinstance(o, list):
                        for x in o:
                            _find_files(x, out)

                _find_files(live_obj)
                for j, plink in enumerate(pdf_links):
                    pdest = pdf_dir / f"{fname}_{j}.pdf"
                    if not pdest.exists():
                        pbytes = _client_get(client, plink)
                        pdest.write_bytes(pbytes)
                        time.sleep(0.05)
        except Exception:
            pass

        if i % 40 == 0 or i == len(hasil_list):
            print(f"  Hasil Lelang pages saved: {i}/{len(hasil_list)}", flush=True)

    rencana_dir = RAW / "auctions" / "rencana"
    rencana_dir.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate(rencana_list, start=1):
        slug = item["slug"]
        fname = _safe_filename(slug)
        dest = rencana_dir / f"{fname}.json"
        if not dest.exists():
            raw_bytes = _client_get(client, DJPPR_PAGE_API, params={"url": slug})
            dest.write_bytes(raw_bytes)
            time.sleep(0.05)
        if i % 40 == 0 or i == len(rencana_list):
            print(f"  Rencana Lelang pages saved: {i}/{len(rencana_list)}", flush=True)


def _pull_djppr_benchmarks(client: httpx.Client) -> None:
    """Download DJPPR daily primary-dealer benchmark price & yield files (SUN & SBSN, 2023-2026)."""
    raw_json = _client_get(client, DJPPR_BENCH_PAGE)
    bdir = RAW / "benchmarks"
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "djppr_benchmark_catalog.json").write_bytes(raw_json)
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
        dest = f"benchmarks/djppr_{kind.lower()}_{yr}.{ext}"
        path = RAW / dest
        if not path.exists():
            path.write_bytes(_client_get(client, url))
            time.sleep(0.1)
        _record_source(
            f"DJPPR {kind} Benchmark Daily Quotes {yr} ({desc})",
            url,
            dest,
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
        )
    print(f"  Downloaded {len(targets)} DJPPR benchmark files.", flush=True)


def _pull_macro_context() -> None:
    """Download BI Rate history and ECB/Frankfurter USD/IDR daily reference series for event context."""
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History (2016-2026)",
        BI_RATE_URL,
        "macro/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
        pause=0.25,
    )
    _fetch_file(
        "USD/IDR Daily Reference Rate (ECB via Frankfurter API, 2023-2026)",
        FRANKFURTER_USDIDR_URL,
        "macro/usdidr_frankfurter.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app (CC0 / open public data).",
        pause=0.25,
    )
    print("  Downloaded BI Rate and USD/IDR context files.", flush=True)


def main() -> None:
    with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
        _pull_djppr_auctions(client)
        _pull_djppr_benchmarks(client)
    _pull_macro_context()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}", flush=True)


if __name__ == "__main__":
    main()
