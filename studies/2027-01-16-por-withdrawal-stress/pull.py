"""Network step for 2027-01-16-por-withdrawal-stress: download DefiLlama CEX transparency data into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL fetched in data/raw/sources.json so build.py can write them into manifest.json.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from qlib.io_sources import download

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

# Top 12 dedicated centralized crypto exchanges on DefiLlama with usable tokensInUsd breakdowns.
# Robinhood (US multi-asset brokerage) is excluded; Coinbase, Kraken, Upbit, Bithumb report $0 TVL
# on DefiLlama due to lack of public wallet address feeds (all documented in build.py from protocols.json).
EXCHANGES: list[tuple[str, str]] = [
    ("binance-cex", "Binance"),
    ("okx", "OKX"),
    ("bitfinex", "Bitfinex"),
    ("bybit", "Bybit"),
    ("bitget", "Bitget"),
    ("gate", "Gate"),
    ("gemini", "Gemini"),
    ("mexc", "MEXC"),
    ("bitstamp", "Bitstamp"),
    ("htx", "HTX"),
    ("kucoin", "KuCoin"),
    ("deribit", "Deribit"),
]

SOURCES: list[dict] = []


def fetch(name: str, url: str, dest: str, *, terms_note: str = "") -> Path:
    path = download(url, RAW / dest, cache=True, timeout=45.0, pause=0.4)
    SOURCES.append(
        {
            "name": name,
            "url": url,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "file": dest,
            "terms_note": terms_note,
        }
    )
    return path


def main() -> None:
    # 1. Full DefiLlama protocol directory (documents the 84-CEX universe and exclusions)
    fetch(
        "DefiLlama Protocols Directory (CEX universe & exclusions)",
        "https://api.llama.fi/protocols",
        "protocols.json",
        terms_note="DefiLlama public API (free research & transparency use); on-chain wallets only.",
    )

    # 2. Individual protocol JSONs for the top 12 dedicated crypto CEXes
    for slug, label in EXCHANGES:
        fetch(
            f"DefiLlama CEX Transparency — {label}",
            f"https://api.llama.fi/protocol/{slug}",
            f"protocol_{slug}.json",
            terms_note="DefiLlama CEX Transparency public API; includes tokensInUsd, tvl, and chainTvls.OwnTokens.",
        )

    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"Pulled {len(SOURCES)} raw JSON files into {RAW}")


if __name__ == "__main__":
    main()
