# IDX Liquidity & Tradability Scorecard

Study slug: `2027-01-20-idx-liquidity-scorecard` · Category: `stocks`

## Question
Which Indonesia Stock Exchange (IDX) stocks can actually be traded in institutional size, and how do liquidity, price-limit hits, and market-microstructure distress flags cluster across the market?

## Why it matters (role signal)
*Exchange operations, listings/BD, and institutional execution.* Headline market capitalization and index membership obscure how thinly traded most listed equities are. An exchange-grade liquidity scorecard—combining traded value, turnover, Amihud price impact, zero-volume dormancy, Corwin-Schultz spread proxies, and limit-hit / floor-price flags—separates stocks that can absorb an institutional clip from stocks that choke on routine order flow.

## Hypotheses
- **H1 (Extreme concentration):** Liquidity on the IDX is heavily concentrated in a small top tier, with the Top 50 stocks capturing the overwhelming majority of total IDR value traded and producing a high Gini coefficient across the listed universe.
- **H2 (Limit-hit friction):** Stocks with frequent *Auto Rejection Atas/Bawah* (ARA/ARB) price-limit hits exhibit **worse** underlying liquidity (higher Amihud price impact and wider Corwin-Schultz spread proxies), not better.
- **H3 (Distress clustering):** Microstructure distress flags—`floor_price_flag` (closing at or below `Rp 50` on `>= 20%` of trading days), `dormant_flag` (zero-volume day share `>= 20%`), and `limit_prone_flag` (top-decile ARA/ARB hit frequency)—cluster disproportionately in the bottom liquidity deciles (`D8–D10`).

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| PT KSEI `BalanceposEfek` | `https://www.ksei.co.id/storage/Download/BalanceposEfekYYYYMMDD.zip` | ZIP (`\|`-delimited TXT) | `2025-12-30` & `2026-11-30` |
| PT KSEI `StatisEfek` | `https://www.ksei.co.id/storage/Download/StatisEfekYYYYMMDD.txt.zip` | ZIP (`\|`-delimited TXT) | `2025-12-30` & `2026-11-30` |
| Yahoo Finance IHSG (`^JKSE`) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | JSON | `2025-12-15 → 2026-11-30` |
| Yahoo Finance Constituent OHLCV (`{CODE}.JK`) | `https://query1.finance.yahoo.com/v8/finance/chart/{CODE}.JK` | JSON | `2025-12-15 → 2026-11-30` (all active KSEI IDX equities) |

Cutoff: `2026-11-30` (`Asia/Jakarta`) · Focus Window: `2026-01-02 → 2026-11-30` (with late-Dec 2025 warmup bars for lag-1 returns and prior closes).

*Source note:* Direct automated scraping of `idx.co.id` (`S1` stock summary and `S4` UMA / *Papan Pemantauan Khusus* announcements) is Cloudflare-blocked (`HTTP 403`). Universe metadata, official KSEI sectors, issued shares (`Sec. Num`), and foreign/local ownership come from PT KSEI; daily OHLCV comes from Yahoo Finance (`{CODE}.JK`); and verifiable microstructure distress flags (`floor_price_flag`, `dormant_flag`, `limit_prone_flag`) are computed directly from the frozen OHLCV + KSEI data.

## Simulator
- **What the reader controls (inputs):** Search/select any matched IDX stock from `idx_scorecard.csv`, set target position size (`Rp 1 B – Rp 500 B`), max daily participation rate (`5% – 30%` of ADV), and square-root market impact coefficient `Y` (`0.3 – 1.0`).
- **What updates (outputs):** Live days-to-exit (`Q / (participation * ADV)`), square-root market impact `Y * sigma_daily * sqrt(Q / ADV)` in bps and `Rp B`, composite score, liquidity decile (`D1–D10`), tradability/distress flags, and an interactive peer scatter (`Median ADV` vs `Composite Score` or `Impact bps`).
- **Frozen files it reads:** `data/frozen/idx_scorecard.csv`, `data/frozen/decile_summary.csv`.

## Story (narrative piece)
- **Angle:** *Most IDX stocks can't absorb a mid-size fund.*
- **Hook / opening scene:** Contrast the headline count of ~900+ listed IDX equities against how many can actually absorb a `Rp 25 B` or `Rp 50 B` institutional clip without taking weeks to exit or paying hundreds of basis points in impact.
- **Tension:** Market participants often equate a large ticker count or high percentage movers with an investable market.
- **Turn (what the data reveals):** Lorenz concentration, Top-10 / Top-50 / Top-100 share of value traded, and how limit-prone and `Rp 50` floor-price names cluster in the illiquid tail.
- **Landing (so what):** Why liquidity screening and exit-horizon sizing matter before entering mid- and small-cap Indonesian equities.

## Case study (practitioner piece)
- **Angle:** *Market quality scoring for an exchange: concentration, limits and flags.*
- **Context:** How an exchange operations, listings, or execution desk evaluates market-wide tradability across every active equity on the IDX.
- **Problem:** Turnover alone can hide wide spreads, zero-volume dormancy, `Rp 50` floor pinning, and limit-hit fragility.
- **Approach:** Universe funnel from KSEI (`2026-11-30`) to Yahoo Finance (`>= 120` trading days in 2026); per-stock ADV, turnover %, Amihud illiquidity, zero-volume share, ARA/ARB limit-hit frequency, Corwin-Schultz spread proxy, and realized volatility; Lorenz curve & Gini coefficient; winsorized z-score composite (`0–100`) and deciles (`D1–D10`) with weight-sensitivity check; H1–H3 tests.
- **Key results (with numbers):** Filled from frozen outputs in `case-study.qmd`.
- **What a desk / exchange should do:** Concrete surveillance, market-making incentive, and execution-sizing practices.

## Checklist
- [x] `pull.py` run, raw files saved (`data/raw/` gitignored)
- [x] `build.py` → frozen Parquet/CSV + `manifest.json` + `figures/hero.png`; `just check 2027-01-20-idx-liquidity-scorecard` passes
- [x] `simulator.qmd` works offline on frozen CSVs
- [x] `story.qmd` drafted (800–1,500 words, 2–3 Plotly charts)
- [x] `case-study.qmd` drafted (1,500–3,000 words, 5 Plotly charts + decile table + >=3 limitations + "What would change my view")
- [x] `index.qmd` updated with headline numbers
- [x] `just check`, `ruff check`, and `quarto render` pass cleanly
