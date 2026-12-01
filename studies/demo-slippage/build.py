"""Demo study: SYNTHETIC orderbooks for three liquidity profiles.

Proves the pipeline (build -> freeze -> simulator/story/case study). Delete this
study (or set draft: true) before launching the first real one.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from qlib.freeze import Freezer

HERE = Path(__file__).parent
CUTOFF = date(2026, 12, 1)

PROFILES = {
    # name: (spread_bps, usd depth at top level, depth decay per level)
    "Deep": (1.0, 400_000, 0.985),
    "Medium": (8.0, 12_000, 0.95),
    "Thin": (25.0, 8_000, 0.93),
}


def make_book(name: str, spread_bps: float, top_usd: float, decay: float, rng, mid: float = 100.0, levels: int = 200):
    rows = []
    tick_bps = max(spread_bps / 2, 0.5)
    for side, sgn in (("ask", 1), ("bid", -1)):
        for i in range(levels):
            px = mid * (1 + sgn * (spread_bps / 2 + i * tick_bps) / 1e4)
            usd = top_usd * decay**i * rng.lognormal(0, 0.35)
            rows.append({"token": name, "side": side, "level": i, "price": round(px, 6), "qty": usd / px, "mid": mid})
    return rows


def main() -> None:
    rng = np.random.default_rng(42)
    rows = []
    for name, (sp, top, dec) in PROFILES.items():
        rows += make_book(name, sp, top, dec, rng)
    book = pl.DataFrame(rows)

    fz = Freezer(HERE, slug="demo-slippage", data_cutoff=CUTOFF, window_start=CUTOFF, window_end=CUTOFF,
                 tz="UTC", synthetic=True, notes="Synthetic orderbooks generated with seed 42. Not market data.")
    fz.write(book, "book")
    print(f"wrote {fz.finalize()}")


if __name__ == "__main__":
    main()
