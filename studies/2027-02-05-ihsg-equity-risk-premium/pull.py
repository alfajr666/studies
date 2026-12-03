"""Network step for 2027-02-05-ihsg-equity-risk-premium: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Never touches Cloudflare-gated idx.co.id.
Records every URL fetched in data/raw/sources.json so build.py can write manifest.json.
"""

from __future__ import annotations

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

# 2010-01-01 UTC -> 2026-12-01 UTC covers through 2026-11-30 close
PERIOD1 = 1262304000
PERIOD2 = 1796169600
CONST_PERIOD1 = 1546300800  # 2019-01-01 UTC for constituent prices & dividends
TS_PERIOD1 = 1640995200     # 2022-01-01 UTC for constituent NetIncome history

DJPPR_BENCH_PAGE = (
    "https://api-djppr.kemenkeu.go.id/web/api/v1/page"
    "?url=daftarkuotasihargasbnseribenchmarkmingguan"
)
YAHOO_JKSE_URL = f"https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE?period1={PERIOD1}&period2={PERIOD2}&interval=1d"
YAHOO_EIDO_URL = f"https://query1.finance.yahoo.com/v8/finance/chart/EIDO?period1={PERIOD1}&period2={PERIOD2}&interval=1d&events=div"
WORLDPERATIO_URL = "https://worldperatio.com/area/indonesia/"
ISHARES_EIDO_URL = "https://www.ishares.com/us/products/239661/ishares-msci-indonesia-etf"
BI_CPI_URL = "https://www.bi.go.id/en/statistik/indikator/data-inflasi.aspx"
BI_RATE_URL = "https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx"
DAMODARAN_URL = "https://www.stern.nyu.edu/~adamodar/pc/datasets/ctryprem.xlsx"
KSEI_BAL_URL = "https://www.ksei.co.id/storage/Download/BalanceposEfek20261130.zip"
FRANKFURTER_USDIDR_URL = "https://api.frankfurter.app/2026-11-01..2026-11-30?from=USD&to=IDR"

TOP_N_CONSTITUENTS = 35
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
    if path.exists() and path.stat().st_size > 0:
        _record_source(name, url, dest, terms_note)
        return path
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


def _pull_djppr_10y_sbn() -> None:
    """Download DJPPR primary-dealer benchmark SUN files covering 2010–2026."""
    cat_path = RAW / "djppr" / "djppr_benchmark_catalog.json"
    cat_path.parent.mkdir(parents=True, exist_ok=True)
    if cat_path.exists() and cat_path.stat().st_size > 1000:
        raw_json = cat_path.read_bytes()
    else:
        raw_json = get(DJPPR_BENCH_PAGE, cache=True, timeout=45.0, pause=0.4)
        cat_path.write_bytes(raw_json)
    _record_source(
        "DJPPR Sovereign Benchmark Series Catalog API",
        DJPPR_BENCH_PAGE,
        "djppr/djppr_benchmark_catalog.json",
        terms_note="Public catalog metadata published by DJPPR, Ministry of Finance.",
    )

    payload = json.loads(raw_json)
    live = json.loads(payload["Data"]["PageContentLive"])
    items: list[dict] = []
    _walk_djppr_items(live, items)

    targets = [
        ("2010 - 2015", "djppr_sun_2010_2015.xlsx", "Daftar Kuotasi Harga Seri Benchmark 2010 - 2015"),
        ("2016", "djppr_sun_2016.xlsx", "Daftar Kuotasi Harga Seri Benchmark 2016"),
        ("2017", "djppr_sun_2017.xlsx", "Daftar Kuotasi Harga Seri Benchmark 2017"),
        ("2018", "djppr_sun_2018.xlsx", "Daftar Kuotasi Harga Seri Benchmark 2018"),
        ("2019", "djppr_sun_2019.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2019"),
        ("2020", "djppr_sun_2020.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2020"),
        ("2021", "djppr_sun_2021.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2021"),
        ("2022", "djppr_sun_2022.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2022"),
        ("2023", "djppr_sun_2023.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2023"),
        ("2024", "djppr_sun_2024.xlsx", "Daftar Kuotasi Harga SUN Seri Benchmark 2024"),
        ("2025", "djppr_sun_2025.pdf", "Daftar Kuotasi Harga SUN Seri Benchmark 2025"),
        ("2026", "djppr_sun_2026.pdf", "Daftar Kuotasi Harga SUN Seri Benchmark 2026"),
    ]
    for label, fname, pat in targets:
        match = next((it for it in items if pat.lower() in str(it.get("@judul", "")).lower()), None)
        if match is None:
            raise RuntimeError(f"Could not find DJPPR file matching: {pat}")
        url = str(match["@link"]).strip()
        desc = str(match.get("@deskripsi") or "").strip()
        _fetch_file(
            f"DJPPR SUN Benchmark Daily Quotes {label}" + (f" ({desc})" if desc else ""),
            url,
            f"djppr/{fname}",
            terms_note="Public primary-dealer benchmark quotes published by DJPPR, Ministry of Finance.",
            pause=0.4,
        )


def _pull_market_and_valuation() -> None:
    """Pull IHSG (^JKSE), EIDO prices + dividends, WorldPERatio P/E, iShares EIDO, Damodaran."""
    _fetch_file(
        "Yahoo Finance IHSG (^JKSE) Daily Prices (2010–2026)",
        YAHOO_JKSE_URL,
        "yahoo/jkse_daily.json",
        terms_note="Public market index OHLCV via Yahoo Finance chart API.",
        pause=0.35,
    )
    _fetch_file(
        "Yahoo Finance iShares MSCI Indonesia ETF (EIDO) Daily Prices & Dividends (2010–2026)",
        YAHOO_EIDO_URL,
        "yahoo/eido_daily_div.json",
        terms_note="Public ETF prices and dividend distribution events via Yahoo Finance chart API.",
        pause=0.35,
    )
    _fetch_file(
        "WorldPERatio Indonesia Monthly Trailing P/E Ratio (MSCI Indonesia / EIDO, 1995–2026)",
        WORLDPERATIO_URL,
        "valuation/worldperatio_indonesia.html",
        terms_note="Public historical market P/E dataset tracking MSCI Indonesia / EIDO.",
        pause=0.4,
    )
    _fetch_file(
        "iShares MSCI Indonesia ETF (EIDO) Official Product Characteristics Snapshot",
        ISHARES_EIDO_URL,
        "valuation/ishares_eido.html",
        terms_note="Public ETF product page published by BlackRock / iShares for cutoff P/E and DY verification.",
        pause=0.4,
    )
    _fetch_file(
        "NYU Stern Damodaran Country Default Spreads & Risk Premiums (ctryprem.xlsx)",
        DAMODARAN_URL,
        "valuation/damodaran_ctryprem.xlsx",
        terms_note="Public academic dataset published by Prof. Aswath Damodaran, NYU Stern.",
        pause=0.4,
    )
    _fetch_file(
        "ECB/Frankfurter USD/IDR Daily Reference Rate (Nov 2026 cutoff)",
        FRANKFURTER_USDIDR_URL,
        "fx/usdidr_nov2026.json",
        terms_note="European Central Bank reference rates via api.frankfurter.app (open public data).",
        pause=0.35,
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
    """Download BI Rate HTML and paginated BI monthly CPI YoY HTML pages back through 2009–2026."""
    _fetch_file(
        "Bank Indonesia BI-Rate Policy Rate History (2016–2026)",
        BI_RATE_URL,
        "bi/bi_rate.html",
        terms_note="Public monetary policy rate published by Bank Indonesia.",
        pause=0.4,
    )

    cpi_dir = RAW / "bi" / "cpi_pages"
    cpi_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(cpi_dir.glob("cpi_page_*.html"))
    if len(existing) >= 22:
        print(f"Loaded {len(existing)} cached BI CPI HTML pages from {cpi_dir}")
    else:
        with httpx.Client(headers={"User-Agent": UA}, timeout=35.0, follow_redirects=True) as client:
            r0 = client.get(BI_CPI_URL)
            r0.raise_for_status()
            html = r0.text
            for page_num in range(1, 23):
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
                    dots = [
                        a
                        for a in doc.css("a")
                        if "DataPagerDataInflasi" in (a.attributes.get("href") or "")
                        and a.text(strip=True) == "..."
                    ]
                    if dots:
                        m = re.search(r"__doPostBack\('([^']+)'", dots[-1].attributes.get("href") or "")
                        if m:
                            target = m.group(1)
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
        "Bank Indonesia Monthly CPI Inflation YoY (2009–2026)",
        BI_CPI_URL,
        "bi/cpi_pages/cpi_page_01.html",
        terms_note="Public monthly headline YoY CPI inflation published by Bank Indonesia.",
    )


def _rank_top_ksei_equities(zip_path: Path, top_n: int = TOP_N_CONSTITUENTS) -> list[str]:
    """Read KSEI BalanceposEfek20261130.zip and return top N EQUITY codes by sec_num * price."""
    with zipfile.ZipFile(zip_path) as zf:
        txt_name = next(n for n in zf.namelist() if n.lower().endswith(".txt"))
        raw_txt = zf.read(txt_name).decode("utf-8", errors="replace")

    ranked: list[tuple[float, str]] = []
    for line in raw_txt.splitlines()[1:]:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        code = parts[1].strip()
        sec_type = parts[2].strip().upper()
        if sec_type != "EQUITY" or not re.fullmatch(r"[A-Z]{4}", code):
            continue
        try:
            sec_num = float(parts[3])
            price = float(parts[4])
        except ValueError:
            continue
        if sec_num > 0 and price > 0:
            ranked.append((sec_num * price, code))

    ranked.sort(reverse=True)
    return [code for _, code in ranked[:top_n]]


def _pull_ksei_and_constituents() -> None:
    """Download KSEI Nov 2026 BalanceposEfek ZIP and Yahoo prices/divs/NetIncome for top-35 IDX stocks."""
    ksei_path = _fetch_file(
        "KSEI Monthly Securities Balance & Ownership Registry (BalanceposEfek20261130.zip)",
        KSEI_BAL_URL,
        "ksei/BalanceposEfek20261130.zip",
        terms_note="Public monthly central securities depository registry published by KSEI.",
        pause=0.35,
    )
    top_codes = _rank_top_ksei_equities(ksei_path, TOP_N_CONSTITUENTS)
    const_dir = RAW / "yahoo_constituents"
    const_dir.mkdir(parents=True, exist_ok=True)
    (const_dir / "top_codes.json").write_text(json.dumps(top_codes, indent=2))

    with httpx.Client(headers={"User-Agent": UA}, timeout=25.0, follow_redirects=True) as client:
        for code in top_codes:
            chart_dest = const_dir / f"{code}_chart.json"
            if not (chart_dest.exists() and chart_dest.stat().st_size > 200):
                u_chart = (
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.JK"
                    f"?period1={CONST_PERIOD1}&period2={PERIOD2}&interval=1d&events=div"
                )
                rc = client.get(u_chart)
                if rc.status_code == 200:
                    chart_dest.write_bytes(rc.content)
                time.sleep(0.15)

            ts_dest = const_dir / f"{code}_ts.json"
            if not (ts_dest.exists() and ts_dest.stat().st_size > 50):
                u_ts = (
                    f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{code}.JK"
                    f"?type=quarterlyNetIncome,annualNetIncome&period1={TS_PERIOD1}&period2={PERIOD2}"
                )
                rt = client.get(u_ts)
                if rt.status_code == 200:
                    ts_dest.write_bytes(rt.content)
                time.sleep(0.15)

    _record_source(
        f"Yahoo Finance Top-{len(top_codes)} IDX Equity Prices, Dividends & Net Income ({top_codes[0]}..{top_codes[-1]})",
        "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{CODE}.JK",
        "yahoo_constituents/top_codes.json",
        terms_note="Public market price, dividend, and financial statement series via Yahoo Finance API.",
    )


def main() -> None:
    _pull_djppr_10y_sbn()
    _pull_market_and_valuation()
    _pull_bi_macro()
    _pull_ksei_and_constituents()
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} primary source records into {RAW}")


if __name__ == "__main__":
    main()
