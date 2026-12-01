"""IDX trading-day helpers.

IDX holidays (cuti bersama + national holidays) change every year and are set by
government decree / IDX announcement. Fill IDX_HOLIDAYS during data recon from the
official IDX trading calendar; do not guess.
"""

from __future__ import annotations

from datetime import date, timedelta

IDX_HOLIDAYS: set[date] = set()  # populate from the official IDX calendar per year


def idx_trading_days(start: date, end: date, holidays: set[date] | None = None) -> list[date]:
    hol = IDX_HOLIDAYS if holidays is None else holidays
    d, out = start, []
    while d <= end:
        if d.weekday() < 5 and d not in hol:
            out.append(d)
        d += timedelta(days=1)
    return out


def infer_trading_days(observed_dates: list[date]) -> list[date]:
    """Practical fallback: treat dates present in IHSG history as the trading calendar."""
    return sorted(set(observed_dates))
