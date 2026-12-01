"""Network step for __SLUG__: download raw source files into data/raw/.

This is the ONLY script in the study allowed to use the network.
Record every URL you fetch in SOURCES so build.py can write them to the manifest.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from qlib.io_sources import download  # noqa: F401

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
RAW.mkdir(parents=True, exist_ok=True)

SOURCES: list[dict] = []


def fetch(name: str, url: str, dest: str, params: dict | None = None) -> None:
    download(url, RAW / dest, params=params)
    SOURCES.append({"name": name, "url": url, "retrieved_at": datetime.now(timezone.utc).isoformat(), "file": dest})


def main() -> None:
    # fetch("IDX stock summary 2026-11-30", "https://...", "stock_summary_20261130.xlsx")
    (RAW / "sources.json").write_text(json.dumps(SOURCES, indent=2))
    print(f"pulled {len(SOURCES)} files into {RAW}")


if __name__ == "__main__":
    main()
