# Anatomy of the 2026 JCI Sell-off and Rebound

Study slug: `2026-12-27-jci-selloff-anatomy` · Category: `stocks`

## Question
How deep, how broad, and how fast was the 2026 JCI (IHSG) drawdown, and which sectors, market-cap buckets, liquidity metrics, and ownership flows led the sell-off and rebound?

## Why it matters (role signal)
*Risk and exchange operations.* Stress-period decomposition is core market-risk work: separating index-level headline moves from internal market breadth, tracking how Amihud illiquidity and IDX's 15% *Auto Rejection Bawah* (ARB) price limits behave under stress, and testing whether foreign outflows concentrate in large-cap financials while domestic holders absorb supply.

## Hypotheses
- **H1 (Breadth leads price):** Market breadth (% of Top-200 constituents above their 50-day moving average and cumulative Advance/Decline line) peaked and deteriorated before the IHSG index peak or trough.
- **H2 (Liquidity & size gradient):** Smaller, less liquid stocks (Mid Cap `#46–120` and Small Cap `#121–200`) experienced deeper peak-to-trough drawdowns, slower recovery, and sharper Amihud illiquidity spikes during the sell-off than Mega-Large (`Top 45`) names.
- **H3 (Foreign concentration in banks):** Monthly KSEI implied foreign net selling during the drawdown clustered in large-cap Financials / banks, while domestic institutional and retail holders absorbed shares.
- **H4 (ARB hits & volatility clustering):** Days with elevated ARB limit-hit counts exhibited volatility clustering (significant ARCH/GARCH persistence in IHSG squared returns and elevated next-day absolute index moves following high-ARB sessions).

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| Yahoo Finance IHSG (`^JKSE`) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | JSON | `2025-09-01 → 2026-11-30` (2025 warmup for 50d MA) |
| PT KSEI `BalanceposEfek` | `https://www.ksei.co.id/storage/Download/BalanceposEfekYYYYMMDD.zip` | ZIP (`\|`-delimited TXT) | `2025-12-30 → 2026-11-30` (12 month-ends) |
| PT KSEI `StatisEfek` | `https://www.ksei.co.id/storage/Download/StatisEfekYYYYMMDD.txt.zip` | ZIP (`\|`-delimited TXT) | `2025-12-30 → 2026-11-30` (12 month-ends) |
| Yahoo Finance Constituent OHLCV (`{CODE}.JK`) | `https://query1.finance.yahoo.com/v8/finance/chart/{CODE}.JK` | JSON | `2025-09-01 → 2026-11-30` (Top 200 IDX equities by Dec 2025 KSEI market cap) |
| Frankfurter USD/IDR (`S13` open fallback) | `https://api.frankfurter.app/2025-09-01..2026-11-30?from=USD&to=IDR` | JSON | `2025-09-01 → 2026-11-30` |

Cutoff: `2026-11-30` · Focus Window: `2026-01-01 → 2026-11-30` (with `2025-09-01 → 2025-12-30` warmup for trailing 50-day moving averages).

*Source note:* Direct automated scraping of `idx.co.id` (`S1` daily foreign buy/sell and `S5` IDX-IC sector indices) is Cloudflare-blocked (`HTTP 403`). Sector indices are constructed directly from the Top-200 constituent daily panel using official KSEI `StatisEfek` sector labels, and foreign flows are measured via KSEI `BalanceposEfek` monthly foreign share changes (`ΔForeign_shares × month_end_price`).

## Simulator
- **What the reader controls (inputs):** Sector or size bucket selector, entry-date slider across `2026-01-02 → 2026-11-30`, weighting basis (`Cap-weighted` vs `Equal-weighted`), and benchmark toggle (`vs IHSG`).
- **What updates (outputs):** Normalized price path (`entry = 100`) vs IHSG (`^JKSE`), max drawdown from entry and from full-window peak, days to trough, days to 50% recovery, and live cross-sector drawdown comparison bar chart and summary table.
- **Frozen files it reads:** `data/frozen/ihsg_daily.csv`, `data/frozen/sector_paths.csv`, `data/frozen/size_bucket_paths.csv`, `data/frozen/drawdown_summary.csv`.

## Story (narrative piece)
- **Hook / opening scene:** The exact peak, sell-off duration in weeks, and trough of the 2026 IHSG drawdown, contrasted against what was happening beneath the headline index.
- **Tension:** Headline index stability masked internal breadth deterioration (or sector divergence) before the sharpest leg down, and ARB limits compressed single-day exits into multi-day volatility clusters.
- **Turn (what the data reveals):** Which sectors/size buckets cracked first, where Amihud illiquidity jumped, and how KSEI foreign vs domestic holdings shifted across sectors.
- **Landing (so what):** Why headline index monitoring alone misses stress build-up, and how breadth + liquidity + holder composition fit together as a practical risk monitor.

## Case study (practitioner piece)
- **Context:** Stress-period market risk decomposition on the Indonesia Stock Exchange (`2026-01-01 → 2026-11-30`) under the April 2025 15% asymmetric ARB regime.
- **Problem:** Distinguishing broad structural selling from concentrated large-cap/foreign outflows and illiquidity spirals across size tiers.
- **Approach:** Objective peak → trough → 50%-recovery windowing on `^JKSE`; cap- and equal-weighted KSEI sector indices across Top-200 constituents; % above MA50 & A/D breadth; daily 15% ARB limit-hit proxies; regime-based Amihud illiquidity; GARCH(1,1) / Ljung-Box volatility clustering tests; KSEI monthly foreign flow decomposition.
- **Key results (with numbers):** Empirical H1–H4 tables and 6 Plotly charts.
- **What a desk / exchange should do:** Concrete risk-monitoring and surveillance thresholds (without trade recommendations).

## Checklist
- [x] Spec filled in `README.md`
- [x] `pull.py` run, raw files saved (`data/raw/`)
- [x] `build.py` → frozen data + manifest; `just check 2026-12-27-jci-selloff-anatomy` passes
- [x] `simulator.qmd` works on frozen data, mobile-friendly
- [x] `story.qmd` drafted (800–1,500 words, 3 Plotly charts)
- [x] `case-study.qmd` drafted (1,500–3,000 words, 6 Plotly charts, ≥3 limitations, "What would change my view", disclaimer)
- [x] `figures/hero.png` generated (1200×630)
- [x] `ruff check` and `quarto render` verified
