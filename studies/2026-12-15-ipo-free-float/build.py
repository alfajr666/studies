"""Offline step for 2026-12-15-ipo-free-float: raw files -> frozen Parquet/CSV + manifest.json.

Must not use the network. Re-running on the same raw files produces identical output.

Stage 1 (KSEI + IHSG backfill):
  - Parses all KSEI BalanceposEfek*.zip and StatisEfek*.txt.zip in data/raw/ksei/
  - Parses IHSG (^JKSE) daily benchmark in data/raw/yahoo/jkse_daily.json (if present)
  - Freezes:
      * ksei_monthly_equities.{parquet,csv}
      * ksei_new_entrants.{parquet,csv}
      * ksei_entrant_paths.{parquet,csv}
      * ihsg_monthly.{parquet,csv}
  - Writes editable template data/raw/manual_ipo_register_template.csv

Stage 2 (when manual drop-in CSVs are placed in data/raw/):
  - Automatically detects and merges data/raw/manual_ipo_register.csv (and
    optional data/raw/manual_events.csv) into ksei_new_entrants.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from qlib.freeze import Freezer

HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
KSEI_DIR = RAW / "ksei"
YAHOO_JKSE_PATH = RAW / "yahoo" / "jkse_daily.json"
MANUAL_REGISTER_PATH = RAW / "manual_ipo_register.csv"
MANUAL_EVENTS_PATH = RAW / "manual_events.csv"
MANUAL_TEMPLATE_PATH = RAW / "manual_ipo_register_template.csv"

CUTOFF = date(2026, 11, 30)
WINDOW_START = date(2020, 12, 30)  # Dec 2020 baseline to detect Jan 2021 IPOs
WINDOW_END = CUTOFF
COHORT_START = date(2021, 1, 1)
COHORT_END = date(2026, 5, 31)     # >= 180 calendar days before 2026-11-30 cutoff

BAL_COLS = [
    "date_str", "code", "type", "sec_num", "price",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]

INT_COLS = [
    "sec_num",
    "local_is", "local_cp", "local_pf", "local_ib", "local_id",
    "local_mf", "local_sc", "local_fd", "local_ot", "local_total",
    "foreign_is", "foreign_cp", "foreign_pf", "foreign_ib", "foreign_id",
    "foreign_mf", "foreign_sc", "foreign_fd", "foreign_ot", "foreign_total",
]


def _read_first_txt_from_zip(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return zf.read(zf.namelist()[0]).decode("latin-1", errors="replace")


def _load_balancepos_equities() -> pl.DataFrame:
    zips = sorted(KSEI_DIR.glob("BalanceposEfek*.zip"))
    if not zips:
        raise FileNotFoundError(f"No BalanceposEfek*.zip files found in {KSEI_DIR}. Run pull.py first.")

    frames: list[pl.DataFrame] = []
    for zp in zips:
        raw = _read_first_txt_from_zip(zp)
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            new_columns=BAL_COLS,
            schema_overrides={c: pl.Utf8 for c in BAL_COLS},
            truncate_ragged_lines=True,
            quote_char=None,
        )
        frames.append(df.filter(pl.col("type").str.strip_chars() == "EQUITY"))

    bal = pl.concat(frames).with_columns(
        pl.col("date_str").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("date"),
        pl.col("code").str.strip_chars().str.to_uppercase(),
        pl.col("price").str.strip_chars().cast(pl.Float64, strict=False),
        *[pl.col(c).str.strip_chars().cast(pl.Int64, strict=False).fill_null(0) for c in INT_COLS],
    )

    bal = (
        bal.filter(pl.col("date").is_not_null() & (pl.col("date") <= CUTOFF))
        .with_columns(
            (pl.col("local_total") + pl.col("foreign_total")).alias("total_scripless"),
        )
        .with_columns(
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("total_scripless") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("scripless_pct"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("local_id") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("local_id_pct"),
            pl.when(pl.col("total_scripless") > 0)
            .then(100.0 * pl.col("local_id") / pl.col("total_scripless"))
            .otherwise(None)
            .round(4)
            .alias("local_id_share_of_scripless"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("local_cp") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("local_cp_pct"),
            pl.when(pl.col("sec_num") > 0)
            .then(100.0 * pl.col("foreign_total") / pl.col("sec_num"))
            .otherwise(None)
            .round(4)
            .alias("foreign_pct"),
            (pl.col("price") * pl.col("sec_num").cast(pl.Float64)).alias("implied_mcap_idr"),
        )
        .select(
            "date", "code", "sec_num", "price", "implied_mcap_idr",
            "total_scripless", "local_total", "foreign_total",
            "local_id", "local_cp", "local_mf", "local_is", "local_pf", "local_ib", "local_sc",
            "foreign_id", "foreign_cp", "foreign_mf", "foreign_is", "foreign_pf", "foreign_ib", "foreign_sc",
            "scripless_pct", "local_id_pct", "local_id_share_of_scripless", "local_cp_pct", "foreign_pct",
        )
        .sort("code", "date")
    )
    return bal


def _load_statis_metadata() -> pl.DataFrame:
    zips = sorted(KSEI_DIR.glob("StatisEfek*.zip"))
    if not zips:
        raise FileNotFoundError(f"No StatisEfek*.zip files found in {KSEI_DIR}. Run pull.py first.")

    frames: list[pl.DataFrame] = []
    for zp in zips:
        raw = _read_first_txt_from_zip(zp)
        df = pl.read_csv(
            io.StringIO(raw),
            separator="|",
            has_header=True,
            infer_schema_length=0,
            truncate_ragged_lines=True,
            quote_char=None,
        )
        frames.append(
            df.filter(pl.col("Type").str.strip_chars() == "EQUITY").select(
                pl.col("Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("obs_date"),
                pl.col("Code").str.strip_chars().str.to_uppercase().alias("code"),
                pl.col("Issuer").str.strip_chars().alias("issuer"),
                pl.col("Isin Code").str.strip_chars().alias("isin"),
                pl.col("Stock Exchange").str.strip_chars().alias("exchange"),
                pl.col("Listing Date").str.strip_chars().str.to_date("%d-%b-%Y", strict=False).alias("listing_date"),
                pl.col("Sector").str.strip_chars().alias("sector"),
                pl.col("Nominal Value").str.strip_chars().cast(pl.Float64, strict=False).alias("nominal_value_idr"),
            )
        )

    stat = (
        pl.concat(frames)
        .filter(pl.col("obs_date").is_not_null() & (pl.col("obs_date") <= CUTOFF))
        .sort("obs_date")
        .group_by("code")
        .agg(
            pl.col("issuer").filter(pl.col("issuer") != "").last().alias("issuer"),
            pl.col("isin").filter(pl.col("isin") != "").last().alias("isin"),
            pl.col("exchange").filter(pl.col("exchange") != "").last().alias("exchange"),
            pl.col("listing_date").drop_nulls().first().alias("listing_date"),
            pl.col("sector").filter(pl.col("sector") != "").last().alias("sector"),
            pl.col("nominal_value_idr").drop_nulls().first().alias("nominal_value_idr"),
        )
        .sort("code")
    )
    return stat


def _load_ihsg_monthly(ksei_dates: list[date]) -> pl.DataFrame:
    if not YAHOO_JKSE_PATH.exists():
        return pl.DataFrame(schema={"date": pl.Date, "ihsg_close": pl.Float64, "ihsg_trade_date": pl.Date})

    payload = json.loads(YAHOO_JKSE_PATH.read_text())
    res = payload["chart"]["result"][0]
    timestamps = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]

    rows = []
    for ts, cl in zip(timestamps, closes, strict=True):
        if cl is None:
            continue
        # Yahoo daily timestamps for Jakarta are market open UTC (02:00 UTC = 09:00 WIB same date).
        d = datetime.fromtimestamp(ts, tz=UTC).date()
        if d <= CUTOFF:
            rows.append({"ihsg_trade_date": d, "ihsg_close": round(float(cl), 2)})

    daily = pl.DataFrame(rows).unique(subset=["ihsg_trade_date"], keep="last").sort("ihsg_trade_date")
    grid = pl.DataFrame({"date": sorted(ksei_dates)}).sort("date")
    monthly = grid.join_asof(daily, left_on="date", right_on="ihsg_trade_date", strategy="backward")
    return monthly


def _assign_scripless_bucket(expr: pl.Expr) -> pl.Expr:
    return (
        pl.when(expr < 15.0).then(pl.lit("<15%"))
        .when(expr < 20.0).then(pl.lit("15–20%"))
        .when(expr < 30.0).then(pl.lit("20–30%"))
        .when(expr < 50.0).then(pl.lit("30–50%"))
        .otherwise(pl.lit("≥50% (incl. 100% scripless)"))
    )


def _build_entrants_and_paths(
    monthly: pl.DataFrame,
    ihsg_monthly: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Derive 2021-01..2026-05 IDX new-entrant register and m0..m12 paths."""
    ksei_bounds = monthly.group_by("code").agg(
        pl.col("date").min().alias("first_ksei_date"),
        pl.col("date").max().alias("last_ksei_date"),
    )

    # Anchor on IDX equities with official KSEI StatisEfek listing_date in [2021-01-01, 2026-05-31],
    # and restrict post-listing observations to KSEI month-ends >= listing_date (excludes pre-IPO
    # placeholder rows where Price == 1.0 on the month-end prior to listing).
    post = (
        monthly.filter(
            (pl.col("exchange") == "IDX")
            & (pl.col("listing_date") >= COHORT_START)
            & (pl.col("listing_date") <= COHORT_END)
            & (pl.col("date") >= pl.col("listing_date"))
        )
        .sort("code", "date")
        .with_columns((pl.cum_count("date").over("code") - 1).alias("month_idx"))
        .join(ihsg_monthly.select("date", "ihsg_close"), on="date", how="left")
    )

    # First post-listing month-end (m0) baseline per code.
    m0 = post.filter(pl.col("month_idx") == 0).select(
        "code",
        "issuer",
        "isin",
        "sector",
        "exchange",
        "listing_date",
        pl.col("listing_date").dt.year().alias("listing_year"),
        pl.col("date").alias("first_post_listing_date"),
        pl.col("price").alias("price_m0"),
        pl.col("sec_num").alias("sec_num_m0"),
        pl.col("total_scripless").alias("total_scripless_m0"),
        pl.col("implied_mcap_idr").alias("implied_mcap_m0_idr"),
        (pl.col("implied_mcap_idr") / 1e12).round(4).alias("implied_mcap_m0_t"),
        ((pl.col("price") * pl.col("total_scripless").cast(pl.Float64)) / 1e9)
        .round(2)
        .alias("implied_scripless_val_m0_b"),
        pl.col("scripless_pct").alias("scripless_pct_m0"),
        _assign_scripless_bucket(pl.col("scripless_pct")).alias("scripless_bucket"),
        pl.col("local_id_pct").alias("local_id_pct_m0"),
        pl.col("local_id_share_of_scripless").alias("local_id_share_of_scripless_m0"),
        pl.col("local_cp_pct").alias("local_cp_pct_m0"),
        pl.col("foreign_pct").alias("foreign_pct_m0"),
        (pl.col("local_id_pct") + pl.col("foreign_pct")).round(4).alias("retail_plus_foreign_pct_m0"),
        pl.col("ihsg_close").alias("ihsg_m0"),
    )

    # Build normalized paths over m0..m12 with running peak and drawdown.
    paths = (
        post.filter(pl.col("month_idx") <= 12)
        .join(
            m0.select("code", "listing_year", "scripless_bucket", "price_m0", "ihsg_m0"),
            on="code",
            how="inner",
        )
        .sort("code", "month_idx")
        .with_columns(
            (100.0 * pl.col("price") / pl.col("price_m0")).round(2).alias("rel_price"),
            pl.col("price").cum_max().over("code").alias("cum_peak_price"),
            pl.when(pl.col("ihsg_m0").is_not_null() & (pl.col("ihsg_m0") > 0))
            .then((100.0 * pl.col("ihsg_close") / pl.col("ihsg_m0")).round(2))
            .otherwise(None)
            .alias("ihsg_rel"),
        )
        .with_columns(
            (100.0 * (pl.col("price") / pl.col("cum_peak_price") - 1.0)).round(2).alias("drawdown_from_peak_pct"),
        )
        .select(
            "code", "listing_date", "listing_year", "scripless_bucket",
            "month_idx", "date", "price", "rel_price", "drawdown_from_peak_pct",
            "scripless_pct", "local_id_pct", "foreign_pct", "ihsg_rel",
        )
    )

    # Extract 1m, 3m, 6m, 12m snapshots and 6m peak/trough/drawdown metrics.
    def _at_month(k: int, cols: dict[str, str]) -> pl.DataFrame:
        return post.filter(pl.col("month_idx") == k).select(
            "code",
            *[pl.col(src).alias(dst) for src, dst in cols.items()],
        )

    m1 = _at_month(1, {"price": "price_m1"})
    m3 = _at_month(3, {"price": "price_m3"})
    m6 = _at_month(6, {
        "date": "date_m6",
        "price": "price_m6",
        "scripless_pct": "scripless_pct_m6",
        "local_id_pct": "local_id_pct_m6",
        "foreign_pct": "foreign_pct_m6",
        "ihsg_close": "ihsg_m6",
    })
    m12 = _at_month(12, {"price": "price_m12"})

    dd6 = (
        paths.filter(pl.col("month_idx") <= 6)
        .group_by("code")
        .agg(
            pl.col("price").max().alias("peak_price_6m"),
            pl.col("price").min().alias("trough_price_6m"),
            pl.col("drawdown_from_peak_pct").min().alias("max_drawdown_6m_pct"),
        )
    )

    obs_counts = post.group_by("code").agg(pl.len().alias("months_observed_post"))

    entrants = (
        m0.join(ksei_bounds, on="code", how="left")
        .join(obs_counts, on="code", how="left")
        .join(m1, on="code", how="left")
        .join(m3, on="code", how="left")
        .join(m6, on="code", how="left")
        .join(m12, on="code", how="left")
        .join(dd6, on="code", how="left")
        .with_columns(
            (100.0 * (pl.col("price_m1") / pl.col("price_m0") - 1.0)).round(2).alias("ret_1m_pct"),
            (100.0 * (pl.col("price_m3") / pl.col("price_m0") - 1.0)).round(2).alias("ret_3m_pct"),
            (100.0 * (pl.col("price_m6") / pl.col("price_m0") - 1.0)).round(2).alias("ret_6m_pct"),
            (100.0 * (pl.col("price_m12") / pl.col("price_m0") - 1.0)).round(2).alias("ret_12m_pct"),
            (100.0 * (pl.col("price_m6") / pl.col("peak_price_6m") - 1.0)).round(2).alias("peak_to_m6_drawdown_pct"),
            (pl.col("scripless_pct_m6") - pl.col("scripless_pct_m0")).round(4).alias("delta_scripless_pct_6m"),
            (pl.col("local_id_pct_m6") - pl.col("local_id_pct_m0")).round(4).alias("delta_local_id_pct_6m"),
            pl.when(pl.col("ihsg_m0").is_not_null() & pl.col("ihsg_m6").is_not_null() & (pl.col("ihsg_m0") > 0))
            .then((100.0 * (pl.col("ihsg_m6") / pl.col("ihsg_m0") - 1.0)).round(2))
            .otherwise(None)
            .alias("ihsg_ret_6m_pct"),
            (pl.col("price_m6") < pl.col("price_m0")).alias("below_m0_at_6m"),
            (pl.col("first_ksei_date") < pl.col("listing_date")).alias("had_pre_listing_ksei_row"),
        )
        .with_columns(
            (pl.col("ret_6m_pct") - pl.col("ihsg_ret_6m_pct")).round(2).alias("excess_ret_6m_vs_ihsg_pct"),
        )
        .sort("listing_date", "code")
    )

    return entrants, paths


def _write_manual_template(entrants: pl.DataFrame) -> None:
    """Write editable manual drop-in CSV template into data/raw/."""
    template = entrants.select(
        "code",
        "listing_date",
        "issuer",
        "isin",
        "sector",
        "first_post_listing_date",
        "price_m0",
        "sec_num_m0",
        "scripless_pct_m0",
        "local_id_pct_m0",
        "foreign_pct_m0",
        "ret_1m_pct",
        "ret_3m_pct",
        "ret_6m_pct",
        "max_drawdown_6m_pct",
    ).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("offer_price_idr"),
        pl.lit(None, dtype=pl.Int64).alias("shares_offered"),
        pl.lit(None, dtype=pl.Int64).alias("total_shares_post_ipo"),
        pl.lit(None, dtype=pl.Float64).alias("prospectus_float_pct"),
        pl.lit(None, dtype=pl.Float64).alias("offer_size_idr"),
        pl.lit("", dtype=pl.Utf8).alias("board"),
        pl.lit(None, dtype=pl.Float64).alias("oversubscription_x"),
        pl.lit("", dtype=pl.Utf8).alias("lead_underwriter"),
        pl.lit("", dtype=pl.Utf8).alias("lockup_expiry_date"),
        pl.lit(None, dtype=pl.Float64).alias("lockup_shares_pct"),
        pl.lit(False, dtype=pl.Boolean).alias("exclude_flag"),
        pl.lit("", dtype=pl.Utf8).alias("exclude_reason"),
        pl.lit("", dtype=pl.Utf8).alias("source_url"),
    )
    template.write_csv(MANUAL_TEMPLATE_PATH)


def _merge_manual_if_present(entrants: pl.DataFrame, fz: Freezer) -> tuple[pl.DataFrame, bool]:
    """Merge data/raw/manual_ipo_register.csv if user has provided it."""
    if not MANUAL_REGISTER_PATH.exists():
        return entrants.with_columns(pl.lit(False).alias("manual_register_merged")), False

    manual = pl.read_csv(MANUAL_REGISTER_PATH, try_parse_dates=True).with_columns(
        pl.col("code").cast(pl.Utf8).str.strip_chars().str.to_uppercase()
    )
    keep_cols = [c for c in manual.columns if c not in entrants.columns or c == "code"]
    merged = entrants.join(manual.select(keep_cols), on="code", how="left").with_columns(
        pl.lit(True).alias("manual_register_merged")
    )
    fz.add_source(
        "Manual IDX / e-IPO / Prospectus IPO Register",
        "local://data/raw/manual_ipo_register.csv",
        datetime.fromtimestamp(MANUAL_REGISTER_PATH.stat().st_mtime, tz=UTC),
        terms_note="Manually extracted from IDX New Listings, e-IPO, and official IPO prospectuses.",
    )
    return merged, True


def main() -> None:
    sources_path = RAW / "sources.json"
    if not sources_path.exists():
        raise FileNotFoundError(f"Missing {sources_path}. Run `just pull 2026-12-15-ipo-free-float` first.")

    bal = _load_balancepos_equities()
    stat = _load_statis_metadata()
    monthly = bal.join(stat, on="code", how="left").sort("code", "date")

    ksei_dates = sorted(monthly["date"].unique().to_list())
    ihsg_monthly = _load_ihsg_monthly(ksei_dates)
    entrants, paths = _build_entrants_and_paths(monthly, ihsg_monthly)

    # Always generate/refresh the editable template in data/raw/
    _write_manual_template(entrants)

    stage_note = (
        "Stage 2: KSEI monthly ownership/static backfill merged with manual IDX/prospectus register."
        if MANUAL_REGISTER_PATH.exists()
        else (
            "Stage 1 (KSEI backfill + IHSG benchmark): 72 monthly KSEI BalanceposEfek & StatisEfek "
            "archives (2020-12-30 to 2026-11-30) covering 260 IDX equity new entrants (2021-01-01 to 2026-05-31). "
            "Awaiting manual IDX/e-IPO/prospectus drop-in (data/raw/manual_ipo_register.csv, "
            "data/raw/manual_events.csv, data/raw/idx_daily/) for offer price, prospectus float %, "
            "daily ARA/ARB streaks, lock-up CAR, and UMA/special-board flags."
        )
    )

    fz = Freezer(
        HERE,
        slug="2026-12-15-ipo-free-float",
        data_cutoff=CUTOFF,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        tz="Asia/Jakarta",
        synthetic=False,
        notes=stage_note,
    )
    for src in json.loads(sources_path.read_text()):
        fz.add_source(
            src["name"],
            src["url"],
            datetime.fromisoformat(src["retrieved_at"]),
            terms_note=src.get("terms_note", ""),
        )

    entrants, merged_flag = _merge_manual_if_present(entrants, fz)

    # Freeze compact monthly equity panel (Parquet + CSV) alongside full entrant register & paths
    monthly_export = monthly.select(
        "date", "code", "listing_date", "exchange",
        "sec_num", "price", "implied_mcap_idr",
        "total_scripless", "local_total", "foreign_total",
        "local_id", "local_cp", "local_mf",
        "scripless_pct", "local_id_pct", "foreign_pct",
    )
    fz.write(monthly_export, "ksei_monthly_equities", csv=True)
    fz.write(entrants, "ksei_new_entrants", csv=True)
    fz.write(paths, "ksei_entrant_paths", csv=True)
    if ihsg_monthly.height > 0:
        fz.write(ihsg_monthly, "ihsg_monthly", csv=True)

    manifest_path = fz.finalize()
    print(
        f"Built {manifest_path}: "
        f"monthly={monthly.height:,} rows ({monthly['code'].n_unique()} equities, {len(ksei_dates)} months), "
        f"entrants={entrants.height} (2021-01..2026-05), "
        f"paths={paths.height:,} rows, manual_merged={merged_flag}"
    )
    print(f"Wrote editable manual drop-in template -> {MANUAL_TEMPLATE_PATH}")


if __name__ == "__main__":
    main()
