"""Orderbook snapshot collector for the listing readiness study (plan post 6).

Run continuously for 14–21 days on your machine, a Railway cron service or a VPS
(NOT GitHub Actions). Writes one parquet file per UTC day per venue.

    uv run python tools/orderbook_collector.py --symbols BTCUSDT ETHUSDT SOLUSDT \
        --venues bybit binance --interval 300 --out data/orderbook

Coverage is logged so the study can report % of expected snapshots captured.
"""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from qlib.crypto import orderbook_snapshot, summarize_book


def flush(rows: list[dict], out: Path) -> None:
    if not rows:
        return
    df = pl.DataFrame(rows)
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    for venue in df["venue"].unique():
        part = df.filter(pl.col("venue") == venue)
        fp = out / venue / f"{day}.parquet"
        fp.parent.mkdir(parents=True, exist_ok=True)
        if fp.exists():
            part = pl.concat([pl.read_parquet(fp), part], how="diagonal_relaxed")
        part.write_parquet(fp)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", required=True)
    ap.add_argument("--venues", nargs="+", default=["bybit", "binance"])
    ap.add_argument("--interval", type=int, default=300, help="seconds between rounds")
    ap.add_argument("--out", default="data/orderbook")
    args = ap.parse_args()
    out = Path(args.out)

    while True:
        t0 = time.time()
        rows, errors = [], 0
        for v in args.venues:
            for s in args.symbols:
                try:
                    rows.append(summarize_book(orderbook_snapshot(v, s)))
                except Exception as exc:  # noqa: BLE001 — keep collecting
                    errors += 1
                    print(f"{datetime.now(UTC).isoformat()} ERR {v} {s}: {exc}", flush=True)
        flush(rows, out)
        print(f"{datetime.now(UTC).isoformat()} round ok={len(rows)} err={errors}", flush=True)
        time.sleep(max(0, args.interval - (time.time() - t0)))


if __name__ == "__main__":
    main()
