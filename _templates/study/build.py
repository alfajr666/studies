"""Offline step for __SLUG__: raw files -> frozen Parquet/CSV + manifest.json.

Must not use the network. Re-running on the same raw files must give identical output.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import polars as pl  # noqa: F401

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"

CUTOFF = date(2026, 11, 30)        # last observation included
WINDOW_START = date(2021, 1, 1)
WINDOW_END = CUTOFF


def main() -> None:
    fz = Freezer(HERE, slug="__SLUG__", data_cutoff=CUTOFF, window_start=WINDOW_START, window_end=WINDOW_END)
    for s in json.loads((RAW / "sources.json").read_text()):
        fz.add_source(s["name"], s["url"], datetime.fromisoformat(s["retrieved_at"]))

    # df = parsers.<source>(RAW / "file.xlsx").filter(pl.col("date") <= CUTOFF)
    # fz.write(df, "main")                  # main.parquet + main.csv (simulator reads the csv)

    print(f"wrote {fz.finalize()}")


if __name__ == "__main__":
    main()
