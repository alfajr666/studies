# Free Float at IPO: Does Float Size Predict the Pop and the Crash?

Study slug: `2026-12-15-ipo-free-float` · Category: `stocks`

## Question

Do IDX IPOs with a smaller free float at listing have bigger first-day pops, longer consecutive-ARA streaks, worse post-listing liquidity, higher UMA/special-board incidence, and deeper 180-day drawdowns afterwards?

## Why it matters (role signal)

*Listings/BD and exchange ops.* Float at listing is a market-design choice. If small floats reliably produce pump-then-dump trajectories followed by illiquidity and surveillance flags, that is empirical evidence for listing-committee screening standards and for the 15% minimum public-shareholding reform. It extends the Delomite free-float trilogy from ongoing compliance to IPO quality at issuance.

## Hypotheses

- **H1:** Lower float % at listing → higher day-1 return (close vs offer price) and longer consecutive-ARA streaks.
- **H2:** Lower float % at listing → larger peak-to-180d drawdown and more ARB streaks.
- **H3:** Lower float % at listing → worse liquidity (higher Amihud illiquidity, lower turnover) after the first 30 trading days.
- **H4:** Lower float % at listing → higher likelihood of a UMA notice or placement on the Special Monitoring Board (*Papan Pemantauan Khusus* / FCA) within 12 months of listing.
- **H5:** Price and volume react more strongly around lock-up expiry (`[-5, +10]` trading days) for low-float IPOs.

## Data & Staging Status

**Cutoff:** `2026-11-30` · **IPO cohort window:** `2021-01-01 → 2026-05-31` (ensuring ≥180 calendar / ~120+ trading days of post-listing observation before cutoff; full KSEI panel spans `2020-12-30 → 2026-11-30` so Jan 2021 entrants are identified against the Dec 2020 baseline).

| # | Source | Access / URL | Format | Status | Role in Study 1 |
|---|---|---|---|---|---|
| S3 (KSEI) | KSEI Monthly Ownership (`BalanceposEfek`) & Static Securities (`StatisEfek`) | `https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek`, `.../statik-efek` → `storage/Download/{BalanceposEfek,StatisEfek}YYYYMMDD*.zip` | Pipe-delimited `.txt` inside `.zip` | **GO (Automated in `pull.py`)** | Full monthly equity universe, official listing dates, issuer/ISIN/sector, total shares, scripless ratio, 9-category Local/Foreign investor breakdown, month-end closing prices (`2020-12 → 2026-11`). |
| S5 (Benchmark) | IHSG (`^JKSE`) daily index | Yahoo Finance public chart API (`^JKSE`) | JSON (cached in `data/raw/yahoo/`) | **GO (Automated in `pull.py`)** | Daily benchmark returns for 30/90/180-day BHAR and hot-market dummy. |
| S2 / S3 (Prospectus) | IDX New Listings / e-IPO / IPO Prospectuses | `idx.co.id`, `e-ipo.co.id` (Cloudflare 403 to automated HTTP) | Manual CSV drop-in (`data/raw/manual_ipo_register.csv`) | **MANUAL DROP-IN REQUIRED** | Exact IPO offer price, prospectus public float %, board (`Main`/`Development`/`Acceleration`/`New Economy`), offer size (Rp), oversubscription ratio, lead underwriter, lock-up expiry date, exclusion flag. |
| S1 (Daily OHLCV) | IDX Daily Stock Summary (or broker/IDX export) | `idx.co.id` (Cloudflare 403 to automated HTTP) | Manual drop-in (`data/raw/idx_daily/*.csv` or `*.xlsx`) | **MANUAL DROP-IN REQUIRED** | Daily OHLCV, traded value (Rp), frequency, foreign buy/sell, ARA/ARB streak counts, Amihud illiquidity, post-IPO BHAR and lock-up event study. |
| S4 (Surveillance) | IDX Announcements: UMA, Suspensions, Special Monitoring Board | `idx.co.id` (Cloudflare 403 to automated HTTP) | Manual CSV drop-in (`data/raw/manual_events.csv`) | **MANUAL DROP-IN REQUIRED** | Event dates for UMA notices, suspensions, and *Papan Pemantauan Khusus* / FCA placements within 12 months of listing (H4). |

**Exclusions (documented per ticker once manual register is finalized):** warrants-only listings, relistings, backdoor listings, and non-IPO corporate-action code changes (e.g., ticker renames or spin-offs without public offering). Delisted 2021–2026 IPOs are **retained** to avoid survivorship bias.

---

## Manual Drop-In Spec (Stage 2 Completion)

Because `idx.co.id` and `e-ipo.co.id` present Cloudflare challenges to automated HTTP requests, **never bypass or scrape them automatically**. Instead, run Stage 1 (`just pull` + `just build`), which generates a pre-populated editable template at `data/raw/manual_ipo_register_template.csv` containing every equity new entrant detected in KSEI (`2021-01 → 2026-05`) with its KSEI listing date, issuer, ISIN, sector, first month-end price, shares, and scripless ownership metrics.

Copy that template to `data/raw/manual_ipo_register.csv`, fill in the manual IDX/e-IPO/prospectus columns below, and re-run `just build 2026-12-15-ipo-free-float` (offline). `build.py` automatically detects and merges any present manual files.

### 1. `data/raw/manual_ipo_register.csv` (Required for full H1–H5)

One row per IDX equity IPO listed between `2021-01-01` and `2026-05-31`.

| Column | Type | Required | Description / Allowed Values |
|---|---|---|---|
| `code` | string | Yes | 4-letter IDX ticker (uppercase, e.g. `AADI`, `GOTO`, `ADCP`). Join key to KSEI tables. |
| `listing_date` | date (`YYYY-MM-DD`) | Yes | Official IDX listing date (pre-filled from KSEI `StatisEfek` where available). |
| `offer_price_idr` | float | Yes | Final IPO offering price in IDR per share (from prospectus / e-IPO). |
| `shares_offered` | int | Yes | Total public shares offered at IPO (primary + secondary if part of public offer). |
| `total_shares_post_ipo` | int | Yes | Total issued & listed shares immediately post-IPO (basis for float %). |
| `prospectus_float_pct` | float | Yes | Exact public free float % at listing (`0–100`, e.g. `15.25`). Must come from prospectus/IDX listing announcement, not KSEI scripless %. |
| `offer_size_idr` | float | Yes | Gross IPO proceeds in IDR (`offer_price_idr * shares_offered`). |
| `board` | string | Yes | Listing board at IPO: `Main`, `Development`, `Acceleration`, or `New Economy`. |
| `oversubscription_x` | float | Optional | Pooling / total oversubscription multiple (e.g. `12.4`; blank if undisclosed). |
| `lead_underwriter` | string | Optional | Lead managing underwriter name(s) (semicolon-separated if joint leads). |
| `lockup_expiry_date` | date (`YYYY-MM-DD`) | Optional | First pre-IPO lock-up expiry date per POJK 25/2017 / prospectus (blank if no lock-up). |
| `lockup_shares_pct` | float | Optional | % of total post-IPO shares unlocking on `lockup_expiry_date` (`0–100`). |
| `exclude_flag` | bool (`true`/`false`) | Yes | `false` for true IPOs; `true` for relistings, backdoor listings, ticker renames, spin-offs without public offering. |
| `exclude_reason` | string | Conditional | Required when `exclude_flag=true` (e.g. `ticker_rename`, `relisting`, `spin_off`, `backdoor`). |
| `source_url` | string | Optional | Primary prospectus / IDX / e-IPO reference URL or filename for audit trail. |

### 2. `data/raw/manual_events.csv` (Required for H4: UMA & Special Monitoring Board)

Long-format event table (zero or more rows per IPO ticker) covering the 12 months following each ticker's `listing_date`.

| Column | Type | Required | Description / Allowed Values |
|---|---|---|---|
| `code` | string | Yes | 4-letter IDX ticker (uppercase). |
| `event_date` | date (`YYYY-MM-DD`) | Yes | Announcement or effective date (`Asia/Jakarta`). |
| `event_type` | string | Yes | One of: `UMA`, `SUSPENSION`, `SPECIAL_BOARD_ENTER`, `SPECIAL_BOARD_EXIT`, `DELISTING`. |
| `criteria_note` | string | Optional | E.g. `PPK criteria 1 (price <51)`, `cooling down suspension`, `unusual price increase`. |
| `announcement_ref` | string | Optional | IDX announcement ID or filename (e.g. `Peng-UMA-00123/BEI.WAS/05-2024`). |

### 3. `data/raw/idx_daily/` (Required for H1–H3 & H5 daily metrics)

Drop exported daily OHLCV files into `data/raw/idx_daily/` either as:
- A single consolidated file `data/raw/idx_daily/idx_daily_ohlcv.csv` (or `.parquet`), **or**
- Daily IDX Stock Summary CSV/XLSX exports (`StockSummary_YYYYMMDD.csv` / `.xlsx`).

Expected normalized columns for consolidated `idx_daily_ohlcv.csv`:

| Column | Type | Required | Description |
|---|---|---|---|
| `date` | date (`YYYY-MM-DD`) | Yes | Trading date (`Asia/Jakarta`). |
| `code` | string | Yes | 4-letter IDX ticker (uppercase). |
| `prev_close` | float | Optional | Prior trading day close (IDR); derived if omitted. |
| `open` | float | Yes | Daily open (IDR). |
| `high` | float | Yes | Daily high (IDR). |
| `low` | float | Yes | Daily low (IDR). |
| `close` | float | Yes | Daily close (IDR). |
| `volume` | int | Yes | Shares traded. |
| `value_idr` | float | Yes | Traded value in IDR (required for Amihud illiquidity & turnover). |
| `frequency` | int | Optional | Number of trades. |
| `foreign_buy_idr` | float | Optional | Foreign buy value in IDR (or shares if labeled). |
| `foreign_sell_idr` | float | Optional | Foreign sell value in IDR. |

---

## Method (Full Stage 2 Specification)

- **Float buckets:** quintiles of prospectus float % **and** regulatory bands (`<15%`, `15–20%`, `20–30%`, `>30%`, verified against IDX Listing Rule I-A / I-V and POJK free-float reform thresholds).
- **Returns:** Day-1 return (`close_d1 / offer_price - 1`), plus 30/90/180-trading-day BHAR vs IHSG (`^JKSE`).
- **ARA / ARB streaks:** Regime-aware daily price-limit model reflecting IDX auto-rejection rule changes over 2021–2026 (COVID asymmetric 7% ARB → Jun 2023 15% ARB → Sep 2023 symmetric 35%/25%/20% → Apr 2025 15% ARB adjustment; plus Acceleration Board 10% and FCA 10% rules).
- **Cross-sectional OLS:** `day1_ret ~ log(float%) + log(offer_size_idr) + oversubscription_x + board + year FE + hot_market_dummy` with HC3 heteroskedasticity-robust SEs.
- **Surveillance logit (H4):** Logistic regression for `P(UMA or Special Monitoring Board within 12m)` on `log(float%)`, `log(offer_size_idr)`, `board`, and `day1_ret`.
- **Lock-up event study (H5):** CAR over `[-5, +10]` trading days around `lockup_expiry_date`, split by float bucket, with bootstrap CIs.
- **Robustness:** Drop top 1% of day-1 returns, run within-board regressions, and substitute `log(float_value_idr)` for `float%`.
- **Stage 1 interim metrics (available now from KSEI):** First KSEI month-end total shares, scripless ratio (`Total Scripless / Sec. Num`), Local Individual (`Local ID`) share, Foreign share, implied market cap at first month-end, and 1/3/6-month KSEI month-end return & peak-to-trough drawdown across every new equity entrant (`2021-01 → 2026-05`).

## Target Charts (6) & Tables (3)

- **Charts:** (1) Day-1 return by float bucket (box), (2) ARA streak distribution by bucket, (3) BHAR paths 0–180d by bucket, (4) Peak-to-180d drawdown vs float % (scatter + LOWESS), (5) Lock-up CAR `[-5, +10]` by bucket, (6) UMA / Special Monitoring Board incidence by bucket.
- **Tables:** (1) Sample construction waterfall (KSEI entrants → exclusions → final IPO universe), (2) Summary statistics by float bucket, (3) Cross-sectional OLS & logit regression table.

## Simulator (`simulator.qmd`)

- **Stage 1 (live now on frozen KSEI CSVs):** KSEI New-Entrant Ownership & Post-Listing Explorer — filter by listing year, scripless-ratio / public-proxy bucket, Local Individual share threshold, and minimum first-month market cap → inspect cohort count, median 3m/6m KSEI month-end return, 6m drawdown distribution, and scatter of scripless/retail ownership vs post-listing drawdown.
- **Stage 2 (after manual drop-in):** IPO Float Explorer — pick prospectus float bucket, listing board, and offer size → historical day-1 return, ARA streak, and 180d drawdown distributions, plus a lock-up window slider.
- **Frozen files it reads:** `data/frozen/ksei_new_entrants.csv` (Stage 1), plus `data/frozen/ipo_master.csv` & `data/frozen/ipo_paths.csv` (Stage 2).

## Story (`story.qmd`)

- **Angle:** *The IPO that went limit-up for a week, and why the float made it possible.*
- **Hook / opening scene:** A low-float IDX IPO that locked limit-up (ARA) for consecutive sessions before surrendering most of its gains within six months.
- **Tension:** Retail investors treat consecutive ARA days as demand proof; listings mechanics show it can simply be tight supply meeting small order flow.
- **Turn (what the data reveals):** Compare day-1 pops, ARA streaks, 180-day drawdowns, and UMA/FCA flags across float buckets once Stage 2 IDX + prospectus data is merged.
- **Landing:** Why float size at listing is a structural market-quality choice, not trivia.

## Case study (`case-study.qmd`)

- **Angle:** *Float at listing as a listing-quality signal: what a listings desk should screen for.*
- **Context:** IDX IPO wave (2021–2026) and the regulatory push toward a 15% minimum free-float threshold.
- **Problem:** Separating healthy capital formation from structurally thin listings that generate post-IPO crashes and surveillance workload.
- **Approach:** Full cohort waterfall, regime-aware ARA/ARB counting, cross-sectional OLS/logit, and lock-up CAR event study.
- **What a desk / exchange should do:** Concrete float-band, float-value, and lock-up disclosure screens for listing committees and risk teams.

## Limitations (to be documented in full)

1. Manual prospectus float extraction errors and differing definitions between prospectus public offer %, KSEI scripless %, and IDX free-float methodology.
2. Survivorship bias if delisted 2021–2026 IPOs are omitted from price feeds (mitigated by anchoring the universe in monthly historical KSEI files).
3. Multiple IDX ARA/ARB rule-regime changes between 2021 and 2026.
4. Incomplete public oversubscription disclosures for smaller or older IPOs.
5. Small annual sample sizes in 2025–2026 (`n < 30/yr`).

## Checklist

- [x] README spec & Manual Drop-In Spec written
- [x] Stage 1 `pull.py` run: KSEI monthly `BalanceposEfek` + `StatisEfek` (`2020-12 → 2026-11`) + IHSG (`^JKSE`) saved in `data/raw/`
- [x] Stage 1 `build.py` run offline → frozen KSEI tables + `manifest.json` + `manual_ipo_register_template.csv`; `just check 2026-12-15-ipo-free-float` passes
- [x] Stage 1 interim `index.qmd` & working `simulator.qmd` rendered cleanly
- [ ] Stage 2 manual drop-ins placed in `data/raw/` (`manual_ipo_register.csv`, `manual_events.csv`, `idx_daily/`)
- [ ] Stage 2 `build.py` re-run offline with full H1–H5 metrics
- [ ] Story drafted (`story.qmd`)
- [ ] Case study drafted (`case-study.qmd`) with limitations + "what would change my view"
- [ ] Hero image `figures/hero.png` (1200×630) exported
- [ ] `delomite.com` summary + social thread drafted
