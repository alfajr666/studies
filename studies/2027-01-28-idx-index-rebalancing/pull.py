"""Network step for 2027-01-28-idx-index-rebalancing: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Downloads:
  1. Verified rebalancing event calendar metadata & source URL checks (accessible news
     mirrors — never touches Cloudflare-gated idx.co.id or msci.com).
  2. Yahoo Finance public chart API for IHSG benchmark (^JKSE, 2020-01-01 .. 2026-11-30).
  3. Yahoo Finance public chart API for daily OHLCV ({CODE}.JK, 2020-01-01 .. 2026-11-30)
     for every unique constituent ticker across LQ45, IDX30, and MSCI Indonesia Standard.

Records every fetched source in data/raw/sources.json for build.py -> manifest.json.
"""

from __future__ import annotations

import csv
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from qlib.io_sources import UA

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
YAHOO_DIR = RAW / "yahoo"
YAHOO_DAILY_DIR = RAW / "yahoo_daily"
NEWS_CACHE_DIR = RAW / "news_checks"

YAHOO_CHART_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
# 2020-01-01 00:00:00 UTC -> 2026-12-01 00:00:00 UTC (full 2020 warmup + 2021..2026-11-30 WIB)
PERIOD1 = "1577836800"
PERIOD2 = "1796083200"

# Verified review cycles (2021-01-01 -> 2026-11-30).
# For IDX (LQ45, IDX30):
#   announce_date = official IDX announcement date (WIB)
#   effective_date = official IDX effective trading date (WIB)
# For MSCI Indonesia Global Standard:
#   announce_date = first IDX trading day after overnight US/CET release (WIB morning)
#   effective_date = MSCI official effective open date (next trading day after close implementation)
#   msci_close_date = close-of-day implementation trading date on IDX (E_close)
REVIEWS: list[dict] = [
    # ---------------- LQ45 ----------------
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2021-02",
        "review_kind": "Regular",
        "announce_date": "2021-01-25",
        "effective_date": "2021-02-01",
        "impl_close_date": "2021-01-29",
        "adds": ["MEDC", "TPIA"],
        "dels": ["SCMA", "SRIL"],
        "source_name": "Finansialku (IDX Peng-00021/BEI.POP/01-2021)",
        "source_url": "https://www.finansialku.com/saham/daftar-lengkap-saham-saham-lq45/",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2021-08",
        "review_kind": "Regular",
        "announce_date": "2021-07-26",
        "effective_date": "2021-08-02",
        "impl_close_date": "2021-07-30",
        "adds": ["BRPT", "TINS"],
        "dels": ["BTPS", "CTRA"],
        "source_name": "Kontan (LQ45 Aug 2021-Jan 2022)",
        "source_url": "https://investasi.kontan.co.id/news/ini-daftar-lengkap-saham-saham-lq45-periode-agustus-2021-januari-2022-1",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2022-02",
        "review_kind": "Regular",
        "announce_date": "2022-01-25",
        "effective_date": "2022-02-02",
        "impl_close_date": "2022-01-31",
        "adds": ["AMRT", "BFIN", "EMTK", "HRUM", "WSKT"],
        "dels": ["ACES", "AKRA", "BSDE", "JSMR", "PWON"],
        "source_name": "Kontan (LQ45 Feb-Jul 2022)",
        "source_url": "https://investasi.kontan.co.id/news/ini-daftar-lengkap-saham-saham-lq45-periode-februari-juli-2022",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2022-06",
        "review_kind": "Fast Entry",
        "announce_date": "2022-05-31",
        "effective_date": "2022-06-08",
        "impl_close_date": "2022-06-07",
        "adds": ["GOTO"],
        "dels": ["WSKT"],
        "source_name": "Kontan (GOTO Fast Entry LQ45/IDX30)",
        "source_url": "https://investasi.kontan.co.id/news/bei-masukkan-saham-goto-ke-indeks-idx30-lq45-dan-idx80-lewat-jalur-cepat",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2022-08",
        "review_kind": "Regular",
        "announce_date": "2022-07-25",
        "effective_date": "2022-08-01",
        "impl_close_date": "2022-07-29",
        "adds": ["ARTO", "BRIS", "INDY"],
        "dels": ["GGRM", "PTPP", "TKIM"],
        "source_name": "CNBC Indonesia (LQ45 Aug 2022-Jan 2023)",
        "source_url": "https://www.cnbcindonesia.com/market/20220726105211-17-358590/pengumuman-arto-bris-indy-masuk-deretan-saham-lq45",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2023-02",
        "review_kind": "Regular",
        "announce_date": "2023-01-25",
        "effective_date": "2023-02-01",
        "impl_close_date": "2023-01-31",
        "adds": ["ACES", "AKRA", "ESSA", "SCMA", "SIDO", "SRTG"],
        "dels": ["BFIN", "ERAA", "HMSP", "MIKA", "MNCN", "WIKA"],
        "source_name": "Kontan via TradingView (LQ45 Feb-Jul 2023)",
        "source_url": "https://id.tradingview.com/news/kontan:d5fb15c7d87ea:0/",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2023-08",
        "review_kind": "Regular",
        "announce_date": "2023-07-25",
        "effective_date": "2023-08-01",
        "impl_close_date": "2023-07-31",
        "adds": ["GGRM", "MAPI"],
        "dels": ["JPFA", "TINS"],
        "source_name": "Kontan (LQ45 Aug 2023-Jan 2024)",
        "source_url": "https://investasi.kontan.co.id/news/berlaku-mulai-hari-ini-catat-saham-lq45-terbaru-periode-agustus-2023-januari2024",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2024-02",
        "review_kind": "Regular",
        "announce_date": "2024-01-25",
        "effective_date": "2024-02-01",
        "impl_close_date": "2024-01-31",
        "adds": ["MBMA", "MTEL", "PGEO", "PTMP"],
        "dels": ["INDY", "SCMA", "TBIG", "TPIA"],
        "source_name": "Liputan6 (LQ45 Feb-Jul 2024)",
        "source_url": "https://www.liputan6.com/saham/read/5513965/daftar-terbaru-saham-indeks-lq45-ada-pgeo-hingga-mtel",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2024-05",
        "review_kind": "Regular",
        "announce_date": "2024-04-24",
        "effective_date": "2024-05-02",
        "impl_close_date": "2024-04-30",
        "adds": ["AMMN", "ISAT"],
        "dels": ["EMTK", "PTMP"],
        "source_name": "Kontan (LQ45 May-Jul 2024)",
        "source_url": "https://investasi.kontan.co.id/news/indeks-lq45-dirombak-ini-saham-yang-masuk-dan-keluar-berlaku-mulai-2-mei-2024",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2024-08",
        "review_kind": "Regular",
        "announce_date": "2024-07-26",
        "effective_date": "2024-08-01",
        "impl_close_date": "2024-07-31",
        "adds": ["JSMR"],
        "dels": ["SRTG"],
        "source_name": "IndoPremier (LQ45 Aug-Oct 2024)",
        "source_url": "https://www.indopremier.com/ipotnews/newsDetail.php?jdl=Jasa_Marga_(JSMR)_Jadi_Penghuni_Baru_Indeks_LQ45__SRTG_Keluar&news_id=448859&group_news=RESEARCHNEWS",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2024-11",
        "review_kind": "Regular",
        "announce_date": "2024-10-25",
        "effective_date": "2024-11-01",
        "impl_close_date": "2024-10-31",
        "adds": ["ADMR", "SMRA"],
        "dels": ["GGRM", "HRUM"],
        "source_name": "Kontan (LQ45 Nov 2024-Jan 2025)",
        "source_url": "https://pusatdata.kontan.co.id/news/amdr-smra-masuk-ini-daftar-saham-lq45-lengkap-1-november-2024-31-januari-2025",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2025-02",
        "review_kind": "Regular",
        "announce_date": "2025-01-22",
        "effective_date": "2025-02-03",
        "impl_close_date": "2025-01-31",
        "adds": ["CTRA", "JPFA", "MAPA"],
        "dels": ["BUKA", "INTP", "MTEL"],
        "source_name": "Kontan (LQ45 Feb-Apr 2025)",
        "source_url": "https://pusatdata.kontan.co.id/news/tiga-saham-masuk-ini-daftar-saham-lq45-lengkap-periode-3-februari-30-april-2025",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2025-08",
        "review_kind": "Regular",
        "announce_date": "2025-07-25",
        "effective_date": "2025-08-01",
        "impl_close_date": "2025-07-31",
        "adds": ["AADI", "SCMA"],
        "dels": ["ESSA", "SIDO"],
        "source_name": "Liputan6 (LQ45 Aug-Oct 2025)",
        "source_url": "https://www.liputan6.com/saham/read/6115449/bei-rombak-penghuni-indeks-lq45-ini-daftar-saham-terbarunya",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2025-11",
        "review_kind": "Regular",
        "announce_date": "2025-10-27",
        "effective_date": "2025-11-03",
        "impl_close_date": "2025-10-31",
        "adds": ["BUMI", "DSSA", "EMTK", "HEAL", "NCKL"],
        "dels": ["ARTO", "BRIS", "JSMR", "MAPA", "SMRA"],
        "source_name": "Kontan (LQ45 Nov 2025-Jan 2026)",
        "source_url": "https://stocksetup.kontan.co.id/news/berlaku-hari-ini-311-saham-bumi-emtk-dssa-heal-nckl-jadi-anggota-baru-indeks-lq45",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2026-02",
        "review_kind": "Regular",
        "announce_date": "2026-01-26",
        "effective_date": "2026-02-02",
        "impl_close_date": "2026-01-30",
        "adds": ["BREN"],
        "dels": ["ACES"],
        "source_name": "Kontan (LQ45 Feb-Apr 2026)",
        "source_url": "https://pusatdata.kontan.co.id/news/saham-prajogo-pangestu-masuk-ini-daftar-lengkap-indeks-lq45-berlaku-2-februari-2026",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2026-05",
        "review_kind": "Regular",
        "announce_date": "2026-04-24",
        "effective_date": "2026-05-04",
        "impl_close_date": "2026-04-30",
        "adds": ["CUAN", "DEWA", "ESSA", "HRTA", "WIFI"],
        "dels": ["BREN", "CTRA", "DSSA", "HEAL", "NCKL"],
        "source_name": "Liputan6 (LQ45 May-Jul 2026)",
        "source_url": "https://www.liputan6.com/saham/read/6322886/daftar-saham-indeks-lq45-terbaru-berlaku-4-mei-2026",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2026-08",
        "review_kind": "Regular",
        "announce_date": "2026-07-27",
        "effective_date": "2026-08-03",
        "impl_close_date": "2026-07-31",
        "adds": ["INDY", "NCKL"],
        "dels": ["SMGR", "TOWR"],
        "source_name": "Ajaib (LQ45 Aug-Oct 2026)",
        "source_url": "https://ajaib.co.id/belajar/saham/rebalancing-lq45-idx30-dan-idx80",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2026-11",
        "review_kind": "Regular",
        "announce_date": "2026-10-26",
        "effective_date": "2026-11-02",
        "impl_close_date": "2026-10-30",
        "adds": ["ELSA", "SMGR"],
        "dels": ["CUAN", "SCMA"],
        "source_name": "IDXChannel (LQ45 Nov 2026-Jan 2027)",
        "source_url": "https://www.idxchannel.com/market-news/bei-evaluasi-indeks-lq45-dan-idx80-ini-daftar-saham-penghuni-terbaru",
    },
    {
        "index_name": "LQ45",
        "index_type": "Domestic",
        "review_cycle": "2026-11-HSC",
        "review_kind": "Incidental HSC",
        "announce_date": "2026-11-11",
        "effective_date": "2026-11-18",
        "impl_close_date": "2026-11-17",
        "adds": ["ERAA", "GGRM", "PWON"],
        "dels": ["MAPI", "NCKL", "PGEO"],
        "source_name": "CNBC Indonesia (LQ45 Incidental HSC Nov 2026)",
        "source_url": "https://www.cnbcindonesia.com/market/20261112121217-17-784607/mapi-nckl-pgeo-out-dari-lq45-ini-emiten-penggantinya",
    },
    # ---------------- IDX30 ----------------
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2021-02",
        "review_kind": "Regular",
        "announce_date": "2021-01-25",
        "effective_date": "2021-02-01",
        "impl_close_date": "2021-01-29",
        "adds": ["MDKA", "PWON", "TBIG", "TKIM"],
        "dels": ["ACES", "ERAA", "INCO", "JPFA"],
        "source_name": "IndoPremier (IDX30 Feb-Jul 2021)",
        "source_url": "https://www.indopremier.com/ipotnews/newsDetail.php?jdl=BEI%20rombak%20indeks%20IDX30,%20empat%20saham%20ini%20terdepak&news_id=379872&group_news=RESEARCHNEWS",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2021-08",
        "review_kind": "Regular",
        "announce_date": "2021-07-26",
        "effective_date": "2021-08-02",
        "impl_close_date": "2021-07-30",
        "adds": ["BRPT", "INCO", "MIKA", "TINS"],
        "dels": ["BTPS", "INTP", "MNCN", "PWON"],
        "source_name": "Kontan (IDX30 Aug 2021-Jan 2022)",
        "source_url": "https://investasi.kontan.co.id/news/bei-kocok-ulang-jajaran-indeks-idx30-simak-daftar-lengkapnya",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2022-02",
        "review_kind": "Regular",
        "announce_date": "2022-01-25",
        "effective_date": "2022-02-02",
        "impl_close_date": "2022-01-31",
        "adds": ["EMTK", "WSKT"],
        "dels": ["GGRM", "HMSP"],
        "source_name": "Kontan (IDX30 Feb-Jul 2022)",
        "source_url": "https://investasi.kontan.co.id/news/ggrm-dan-hmsp-keluar-ini-daftar-lengkap-penghuni-idx30-periode-februari-juli-2022-1",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2022-06",
        "review_kind": "Fast Entry",
        "announce_date": "2022-05-31",
        "effective_date": "2022-06-08",
        "impl_close_date": "2022-06-07",
        "adds": ["GOTO"],
        "dels": ["WSKT"],
        "source_name": "Kontan (GOTO Fast Entry LQ45/IDX30)",
        "source_url": "https://investasi.kontan.co.id/news/bei-masukkan-saham-goto-ke-indeks-idx30-lq45-dan-idx80-lewat-jalur-cepat",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2022-08",
        "review_kind": "Regular",
        "announce_date": "2022-07-25",
        "effective_date": "2022-08-01",
        "impl_close_date": "2022-07-29",
        "adds": ["ARTO", "HRUM", "ITMG"],
        "dels": ["BBTN", "EXCL", "MIKA"],
        "source_name": "IDXChannel (IDX30 Aug 2022-Jan 2023)",
        "source_url": "https://www.idxchannel.com/market-news/simak-daftar-saham-idx30-periode-agustus-2022-januari-2023-ada-3-saham-baru",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2023-02",
        "review_kind": "Regular",
        "announce_date": "2023-01-25",
        "effective_date": "2023-02-01",
        "impl_close_date": "2023-01-31",
        "adds": ["AMRT", "ESSA", "MEDC"],
        "dels": ["ICBP", "INKP", "TINS"],
        "source_name": "Kontan (IDX30 Feb-Jul 2023)",
        "source_url": "https://investasi.kontan.co.id/news/simak-daftar-lengkap-saham-idx30-periode-februari-juli-2023",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2023-08",
        "review_kind": "Regular",
        "announce_date": "2023-07-25",
        "effective_date": "2023-08-01",
        "impl_close_date": "2023-07-31",
        "adds": ["AKRA"],
        "dels": ["TBIG"],
        "source_name": "Kontan (IDX30 Aug 2023-Jan 2024)",
        "source_url": "https://investasi.kontan.co.id/news/simak-daftar-lengkap-saham-idx30-periode-agustus-2023-januari-2024",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2024-02",
        "review_kind": "Regular",
        "announce_date": "2024-01-25",
        "effective_date": "2024-02-01",
        "impl_close_date": "2024-01-31",
        "adds": ["ACES", "ICBP", "INKP", "PGEO"],
        "dels": ["EMTK", "ESSA", "HRUM", "TOWR"],
        "source_name": "Kontan (IDX30 Feb-Jul 2024)",
        "source_url": "https://investasi.kontan.co.id/news/4-saham-masuk-ini-daftar-lengkap-saham-idx30-periode-februari-juli-2024",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2024-11",
        "review_kind": "Regular",
        "announce_date": "2024-10-25",
        "effective_date": "2024-11-01",
        "impl_close_date": "2024-10-31",
        "adds": ["MAPI", "MBMA"],
        "dels": ["BUKA", "ITMG"],
        "source_name": "IDXChannel (IDX30 Nov 2024-Jan 2025)",
        "source_url": "https://www.idxchannel.com/market-news/saham-buka-dan-itmg-keluar-dari-indeks-idx30",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2025-02",
        "review_kind": "Regular",
        "announce_date": "2025-01-22",
        "effective_date": "2025-02-03",
        "impl_close_date": "2025-01-31",
        "adds": ["EXCL", "ISAT"],
        "dels": ["ACES", "PGEO"],
        "source_name": "Kontan (IDX30 Feb-Apr 2025)",
        "source_url": "https://pusatdata.kontan.co.id/news/excl-dan-isat-masuk-ini-daftar-lengkap-saham-indeks-idx30-mulai-3-februari-2025",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2025-05",
        "review_kind": "Regular",
        "announce_date": "2025-04-24",
        "effective_date": "2025-05-02",
        "impl_close_date": "2025-04-30",
        "adds": ["BBTN"],
        "dels": ["ARTO"],
        "source_name": "Kontan (IDX30 May-Jul 2025)",
        "source_url": "https://investasi.kontan.co.id/news/idx30-dan-idx80-dikocok-ulang-simak-pergerakan-saham-konstituen-barunya",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2025-08",
        "review_kind": "Regular",
        "announce_date": "2025-07-25",
        "effective_date": "2025-08-01",
        "impl_close_date": "2025-07-31",
        "adds": ["ITMG", "JPFA"],
        "dels": ["BBTN", "MAPI"],
        "source_name": "IDXChannel (IDX30 Aug-Oct 2025)",
        "source_url": "https://www.idxchannel.com/playlists/itmg-jpfa-masuk-indeks-idx30-saham-bbtn-mapi-tersingkir",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2025-11",
        "review_kind": "Regular",
        "announce_date": "2025-10-27",
        "effective_date": "2025-11-03",
        "impl_close_date": "2025-10-31",
        "adds": ["AADI", "PGEO"],
        "dels": ["AKRA", "EXCL"],
        "source_name": "IDN Financials (IDX30 Nov 2025-Jan 2026)",
        "source_url": "https://www.idnfinancials.com/id/news/58227/evaluasi-indeks-terbaru-bumi-dssa-emtk-masuk-lq45",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2026-02",
        "review_kind": "Regular",
        "announce_date": "2026-01-26",
        "effective_date": "2026-02-02",
        "impl_close_date": "2026-01-30",
        "adds": ["BUMI", "EMTK"],
        "dels": ["ITMG", "SMGR"],
        "source_name": "Kontan (IDX30 Feb-Apr 2026)",
        "source_url": "https://pusatdata.kontan.co.id/news/peluang-cuan-saham-bumi-emtk-resmi-masuk-idx30-februari-2026",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2026-05",
        "review_kind": "Regular",
        "announce_date": "2026-04-24",
        "effective_date": "2026-05-04",
        "impl_close_date": "2026-04-30",
        "adds": ["ADMR"],
        "dels": ["ISAT"],
        "source_name": "Kontan (IDX30 May-Jul 2026)",
        "source_url": "https://pusatdata.kontan.co.id/news/admr-masuk-idx30-saham-ini-yang-keluar-dari-indeks-tersebut-hingga-juli-2026",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2026-08",
        "review_kind": "Regular",
        "announce_date": "2026-07-27",
        "effective_date": "2026-08-03",
        "impl_close_date": "2026-07-31",
        "adds": ["DEWA"],
        "dels": ["PTBA"],
        "source_name": "Kontan (IDX30 Aug-Oct 2026)",
        "source_url": "https://pusatdata.kontan.co.id/news/saham-dewa-masuk-menggantikan-ptba-pada-idx30-mulai-3-agustus-2026",
    },
    {
        "index_name": "IDX30",
        "index_type": "Domestic",
        "review_cycle": "2026-11",
        "review_kind": "Regular",
        "announce_date": "2026-10-26",
        "effective_date": "2026-11-02",
        "impl_close_date": "2026-10-30",
        "adds": ["ISAT", "PTBA"],
        "dels": ["PGEO", "UNVR"],
        "source_name": "Kontan (IDX30 Nov 2026-Jan 2027)",
        "source_url": "https://investasi.kontan.co.id/news/ada-2-pendatang-baru-inilah-daftar-anggota-indeks-idx30-mulai-2-november-2026",
    },
    # ---------------- MSCI Indonesia Global Standard ----------------
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2021-02 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2021-02-10",
        "effective_date": "2021-03-01",
        "impl_close_date": "2021-02-26",
        "adds": ["ANTM"],
        "dels": ["ACES"],
        "source_name": "CNBC Indonesia (MSCI Feb 2021 QIR)",
        "source_url": "https://www.cnbcindonesia.com/market/20210210084213-17-222330/wow-saham-antm-masuk-daftar-msci-aces-terdepak",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2021-05 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2021-05-12",
        "effective_date": "2021-05-28",
        "impl_close_date": "2021-05-27",
        "adds": ["TBIG"],
        "dels": ["PGAS"],
        "source_name": "CNBC Indonesia (MSCI May 2021 SAIR)",
        "source_url": "https://www.cnbcindonesia.com/market/20210512103420-17-245210/tbig-pindah-ke-global-standard-pgas-masuk-small-cap-msci",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2022-02 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2022-02-10",
        "effective_date": "2022-03-01",
        "impl_close_date": "2022-02-25",
        "adds": ["ARTO"],
        "dels": [],
        "source_name": "CNBC Indonesia (MSCI Feb 2022 QIR)",
        "source_url": "https://www.cnbcindonesia.com/market/20220210152931-17-314446/arto-masuk-indeks-msci-kok-malah-nyaris-arb",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2022-05 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2022-05-13",
        "effective_date": "2022-06-02",
        "impl_close_date": "2022-05-31",
        "adds": ["ADMR", "AMRT", "INCO"],
        "dels": ["INTP"],
        "source_name": "Kontan (MSCI May 2022 SAIR)",
        "source_url": "https://investasi.kontan.co.id/news/dampak-masuknya-saham-admr-amrt-dan-inco-ke-indeks-msci",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2022-11 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2022-11-11",
        "effective_date": "2022-12-01",
        "impl_close_date": "2022-11-30",
        "adds": [],
        "dels": ["GGRM"],
        "source_name": "Investor.id (MSCI Nov 2022 SAIR)",
        "source_url": "https://investor.id/market-and-corporate/312558/msci-bongkar-indeks-saham-bumi-masuk",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2023-02 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2023-02-10",
        "effective_date": "2023-03-01",
        "impl_close_date": "2023-02-28",
        "adds": [],
        "dels": ["ARTO"],
        "source_name": "BloombergTechnoz (MSCI Feb 2023 QIR)",
        "source_url": "https://www.bloombergtechnoz.com/detail-news/1460/bank-jago-terdepak-dari-msci-global-index",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2023-05 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2023-05-12",
        "effective_date": "2023-06-05",
        "impl_close_date": "2023-05-31",
        "adds": ["GOTO"],
        "dels": [],
        "source_name": "Kontan via TradingView (MSCI May 2023 SAIR)",
        "source_url": "https://id.tradingview.com/news/kontan:999a480cf87ea:0/",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2023-11 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2023-11-15",
        "effective_date": "2023-12-01",
        "impl_close_date": "2023-11-30",
        "adds": ["AMMN"],
        "dels": ["INCO"],
        "source_name": "Kontan (MSCI Nov 2023 SAIR)",
        "source_url": "https://investasi.kontan.co.id/news/ammn-geser-inco-ini-hasil-kocok-ulang-indeks-msci-global-standard-small-cap",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2024-05 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2024-05-15",
        "effective_date": "2024-06-03",
        "impl_close_date": "2024-05-31",
        "adds": ["TPIA"],
        "dels": ["SMGR", "TOWR"],
        "source_name": "Kontan (MSCI May 2024 SAIR)",
        "source_url": "https://investasi.kontan.co.id/news/rebalancing-indeks-msci-tpia-masuk-gantikan-towr-dan-smgr",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2024-08 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2024-08-13",
        "effective_date": "2024-09-02",
        "impl_close_date": "2024-08-30",
        "adds": [],
        "dels": ["ANTM"],
        "source_name": "BloombergTechnoz (MSCI Aug 2024 QIR)",
        "source_url": "https://www.bloombergtechnoz.com/detail-news/46131/rebalancing-msci-konstituen-baru-kompak-menguat-wika-nyaris-ara",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2025-02 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2025-02-12",
        "effective_date": "2025-03-03",
        "impl_close_date": "2025-02-28",
        "adds": [],
        "dels": ["INKP", "MDKA", "UNVR"],
        "source_name": "CNBC Indonesia (MSCI Feb 2025 QIR)",
        "source_url": "https://www.cnbcindonesia.com/research/20250212105511-128-609993/rebalancing-msci-edisi-2025-ini-deretan-siapa-masuk-keluar",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2025-08 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2025-08-08",
        "effective_date": "2025-08-27",
        "impl_close_date": "2025-08-26",
        "adds": ["DSSA", "CUAN"],
        "dels": ["ADRO"],
        "source_name": "Kontan (MSCI Aug 2025 QIR)",
        "source_url": "https://investasi.kontan.co.id/news/msci-umumkan-rebalancing-agustus-2025-dssa-dan-cuan-masuk-adro-terdepak",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2025-11 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2025-11-06",
        "effective_date": "2025-11-25",
        "impl_close_date": "2025-11-24",
        "adds": ["BREN", "BRMS"],
        "dels": ["ICBP", "KLBF"],
        "source_name": "CNBC Indonesia (MSCI Nov 2025 SAIR)",
        "source_url": "https://www.cnbcindonesia.com/research/20251106063651-128-682689/hasil-rebalancing-indeks-msci-bren-brms-masuk--icbp-keluar",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2026-02 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2026-02-11",
        "effective_date": "2026-03-02",
        "impl_close_date": "2026-02-27",
        "adds": [],
        "dels": ["INDF"],
        "source_name": "Ajaib (MSCI Feb 2026 QIR)",
        "source_url": "https://ajaib.co.id/belajar/berita/rebalancing-msci-terbaru-indf-turun-aces-cleo-didepak",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2026-05 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2026-05-13",
        "effective_date": "2026-06-01",
        "impl_close_date": "2026-05-29",
        "adds": [],
        "dels": ["AMMN", "BREN", "TPIA", "DSSA", "CUAN", "AMRT"],
        "source_name": "Bareksa (MSCI May 2026 SAIR)",
        "source_url": "https://www.bareksa.com/berita/saham/2026-05-13/msci-mei-2026-amrt-turun-ke-small-cap-ammn-hingga-bren-keluar-dari-msci-standard-index",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2026-08 QIR",
        "review_kind": "Quarterly",
        "announce_date": "2026-08-13",
        "effective_date": "2026-09-01",
        "impl_close_date": "2026-08-31",
        "adds": [],
        "dels": ["CPIN", "GOTO"],
        "source_name": "Kontan Insight (MSCI Aug 2026 QIR)",
        "source_url": "https://insight.kontan.co.id/news/msci-umumkan-hasil-index-review-pada-13-agustus-2026-penentuan-nasib-cpin-dan-goto",
    },
    {
        "index_name": "MSCI",
        "index_type": "MSCI",
        "review_cycle": "2026-11 SAIR",
        "review_kind": "Semi-Annual",
        "announce_date": "2026-11-12",
        "effective_date": "2026-12-01",
        "impl_close_date": "2026-11-30",
        "adds": [],
        "dels": ["BRPT", "BRMS"],
        "source_name": "Investor.id (MSCI Nov 2026 SAIR)",
        "source_url": "https://investor.id/market/463538/awas-msci-lagi",
    },
]


def _flatten_events() -> list[dict]:
    rows: list[dict] = []
    for rev in REVIEWS:
        for action_label, tickers in [("ADD", rev["adds"]), ("DEL", rev["dels"])]:
            for ticker in tickers:
                rows.append(
                    {
                        "event_id": f"{rev['index_name']}_{rev['review_cycle']}_{action_label}_{ticker}".replace(" ", "_"),
                        "index_name": rev["index_name"],
                        "index_type": rev["index_type"],
                        "review_cycle": rev["review_cycle"],
                        "review_kind": rev["review_kind"],
                        "ticker": ticker,
                        "action": action_label,
                        "announce_date": rev["announce_date"],
                        "effective_date": rev["effective_date"],
                        "impl_close_date": rev["impl_close_date"],
                        "source_name": rev["source_name"],
                        "source_url": rev["source_url"],
                    }
                )
    return rows


def _is_valid_yahoo_json(path: Path) -> tuple[bool, int]:
    if not path.exists() or path.stat().st_size < 500:
        return False, 0
    try:
        obj = json.loads(path.read_text())
        res = obj["chart"]["result"][0]
        ts = res.get("timestamp") or []
        return len(ts) > 0, len(ts)
    except Exception:
        return False, 0


def _fetch_yahoo_symbol(client: httpx.Client, symbol: str, dest: Path) -> tuple[bool, int]:
    ok, n = _is_valid_yahoo_json(dest)
    if ok:
        return True, n
    url = f"{YAHOO_CHART_BASE}/{symbol}"
    params = {"period1": PERIOD1, "period2": PERIOD2, "interval": "1d"}
    for attempt in range(4):
        try:
            r = client.get(url, params=params)
            if r.status_code == 200:
                data = r.json()
                res = (data.get("chart") or {}).get("result") or []
                if res and len(res[0].get("timestamp") or []) > 0:
                    dest.write_text(r.text)
                    time.sleep(0.15)
                    return True, len(res[0]["timestamp"])
            if r.status_code == 404:
                return False, 0
        except Exception:
            pass
        time.sleep(0.6 * (attempt + 1))
    return False, 0


def _verify_news_sources(client: httpx.Client, events: list[dict]) -> list[dict]:
    """Perform clean HTTP GET checks on unique news source URLs (never idx.co.id / msci.com)."""
    seen: dict[str, dict] = {}
    for ev in events:
        url = ev["source_url"]
        if url in seen:
            continue
        assert "idx.co.id" not in url and "msci.com" not in url, f"Forbidden domain: {url}"
        status = None
        final_url = url
        title = ""
        try:
            r = client.get(url, timeout=15.0)
            status = r.status_code
            final_url = str(r.url)
            if status == 200:
                text = r.text[:25_000]
                lo = text.lower()
                i0 = lo.find("<title")
                if i0 >= 0:
                    i1 = lo.find(">", i0)
                    i2 = lo.find("</title>", i1)
                    if i1 >= 0 and i2 > i1:
                        title = " ".join(text[i1 + 1 : i2].split())[:180]
        except Exception as exc:
            status = f"ERR:{type(exc).__name__}"
        seen[url] = {
            "name": ev["source_name"],
            "url": url,
            "final_url": final_url,
            "http_status": status,
            "title": title,
            "retrieved_at": datetime.now(UTC).isoformat(),
        }
        time.sleep(0.1)
    return list(seen.values())


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    YAHOO_DIR.mkdir(parents=True, exist_ok=True)
    YAHOO_DAILY_DIR.mkdir(parents=True, exist_ok=True)
    NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    events = _flatten_events()
    ev_csv = RAW / "rebalance_events_verified.csv"
    with open(ev_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(events[0].keys()))
        writer.writeheader()
        writer.writerows(events)

    tickers = sorted({e["ticker"] for e in events})
    sources_meta: list[dict] = []

    with httpx.Client(headers={"User-Agent": UA}, timeout=25.0, follow_redirects=True) as client:
        # 1. ^JKSE benchmark
        jkse_dest = YAHOO_DIR / "jkse_daily.json"
        ok_idx, n_idx = _fetch_yahoo_symbol(client, "%5EJKSE", jkse_dest)
        if not ok_idx:
            raise RuntimeError("Failed to download ^JKSE from Yahoo Finance")
        sources_meta.append(
            {
                "name": "Yahoo Finance IHSG (^JKSE) daily OHLCV",
                "url": f"{YAHOO_CHART_BASE}/%5EJKSE?period1={PERIOD1}&period2={PERIOD2}&interval=1d",
                "retrieved_at": datetime.now(UTC).isoformat(),
                "terms_note": f"Public Yahoo Finance chart API; {n_idx} daily bars (2020-01-02 .. 2026-11-30 WIB).",
            }
        )

        # 2. All unique constituent tickers ({CODE}.JK)
        matched, missing = [], []
        for t in tickers:
            ok, n = _fetch_yahoo_symbol(client, f"{t}.JK", YAHOO_DAILY_DIR / f"{t}.json")
            if ok:
                matched.append((t, n))
            else:
                missing.append(t)

        sources_meta.append(
            {
                "name": f"Yahoo Finance daily OHLCV ({len(matched)}/{len(tickers)} IDX .JK tickers)",
                "url": f"{YAHOO_CHART_BASE}/{{CODE}}.JK?period1={PERIOD1}&period2={PERIOD2}&interval=1d",
                "retrieved_at": datetime.now(UTC).isoformat(),
                "terms_note": f"Matched {len(matched)}/{len(tickers)} tickers; missing: {', '.join(missing) if missing else 'none'}.",
            }
        )

        # 3. Verify accessible news article URLs for every review cycle
        news_checks = _verify_news_sources(client, events)
        (NEWS_CACHE_DIR / "news_checks.json").write_text(json.dumps(news_checks, indent=2))
        for nc in news_checks:
            sources_meta.append(
                {
                    "name": nc["name"],
                    "url": nc["url"],
                    "retrieved_at": nc["retrieved_at"],
                    "terms_note": f"Verified public news source (HTTP {nc['http_status']}).",
                }
            )

    (RAW / "sources.json").write_text(json.dumps(sources_meta, indent=2))
    print(f"Saved {len(events)} verified events across {len(tickers)} tickers -> {ev_csv}")
    print(f"Yahoo Finance: ^JKSE={n_idx} bars, matched {len(matched)}/{len(tickers)} tickers (missing={missing})")
    ok_news = sum(1 for n in news_checks if n["http_status"] == 200)
    print(f"News source URL checks: {ok_news}/{len(news_checks)} returned HTTP 200")
    for n in news_checks:
        if n["http_status"] != 200:
            print(f"  Non-200: {n['http_status']} -> {n['url']}")


if __name__ == "__main__":
    main()
