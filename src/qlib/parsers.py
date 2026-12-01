"""Source-specific parsers. Implement each during data recon (plan section 3),
once the real file format is confirmed. Each returns a tidy Polars frame and
must work offline on files saved by pull.py.

Contract for every parser:
- input: path to a raw file in studies/<slug>/data/raw/
- output: pl.DataFrame with snake_case columns, typed dates, IDR values as Float64
- raise ValueError with a clear message if the layout has changed
"""

from __future__ import annotations

from pathlib import Path

import polars as pl


def idx_stock_summary(path: Path) -> pl.DataFrame:
    """IDX daily stock summary → [date, ticker, open, high, low, close, volume,
    value, frequency, foreign_buy, foreign_sell, (bid, offer if present)]. Source S1."""
    raise NotImplementedError("Implement after recon of IDX stock summary format (S1)")


def idx_new_listings(path: Path) -> pl.DataFrame:
    """IPO list → [ticker, listing_date, offer_price, shares_offered, board,
    underwriter, oversubscription]. Sources S2/S3."""
    raise NotImplementedError("Implement after recon (S2, S3)")


def idx_announcements(path: Path) -> pl.DataFrame:
    """UMA / suspension / special monitoring board / index constituent events →
    [date, ticker, event_type, detail]. Source S4."""
    raise NotImplementedError("Implement after recon (S4)")


def djppr_ownership(path: Path) -> pl.DataFrame:
    """SBN tradable ownership by holder type → [date, holder, instrument, amount_idr_t]. Source S6."""
    raise NotImplementedError("Implement after recon (S6)")


def djppr_auction(path: Path) -> pl.DataFrame:
    """SUN/SBSN auction results → [auction_date, program, series, tenor_y, incoming_idr_t,
    awarded_idr_t, target_idr_t, way_pct]. Source S7."""
    raise NotImplementedError("Implement after recon (S7)")


def bi_srbi_auction(path: Path) -> pl.DataFrame:
    """SRBI auction result page → [auction_date, series, tenor_m, incoming_idr_t,
    awarded_idr_t, way_pct]. Source S8."""
    raise NotImplementedError("Implement after recon (S8)")


def phei_curve(path: Path) -> pl.DataFrame:
    """PHEI IGSYC / ICBYC → [date, curve, rating, tenor_y, yield_pct]. Source S10."""
    raise NotImplementedError("Implement after recon (S10)")
