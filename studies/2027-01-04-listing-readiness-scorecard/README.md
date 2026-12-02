# Listing Readiness Scorecard: Which Tokens Can Actually Absorb Size?

Study slug: `2027-01-04-listing-readiness-scorecard` · Category: `crypto`

## Question
Using 14 days of high-frequency historical orderbook depth snapshots (`±1%` to `±5%` every ~25 seconds) and hourly price/volume data across ~50 active Binance USDⓈ-M USDT perpetuals (with Bybit cross-venue volume/spread context), how do tokens score on depth, estimated slippage, stability, and shock resilience—and how wide is the gap between headline 24h volume and real executable liquidity?

## Why it matters (role signal)
*Listings/BD and exchange ops.* Listing committees routinely screen candidates on 24-hour reported volume and market cap, yet post-listing execution quality—whether a `$250k` or `$1M` clip clears cleanly without blowing out the book—depends on resting orderbook depth, stability across sessions, and whether market makers keep quoting when price moves. This scorecard operationalizes an exchange-grade liquidity readiness framework (`Ready` / `Conditional` / `Not ready`) with transparent metrics, published thresholds, and weight-sensitivity checks.

## Hypotheses
- **H1 (Volume ≠ depth):** Reported 24h USD volume is a noisy, weak predictor of resting `±2%` orderbook depth outside the top 10 contracts; volume-to-depth ratios vary by an order of magnitude across mid-caps and high-turnover alts.
- **H2 (Session concentration):** Resting orderbook depth varies systematically across UTC hours (Asia / EU / US sessions), creating predictable thin-book windows during off-peak hours.
- **H3 (Quote pull-back under stress):** During `|1h return| >= 1%` price shocks, mid-cap and thin-book contracts lose a larger fraction of resting `±2%` depth than mega caps as passive liquidity providers widen or pull quotes.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| Binance Vision USDⓈ-M Daily `bookDepth` | `https://data.binance.vision/data/futures/um/daily/bookDepth/{SYM}/{SYM}-bookDepth-{YYYY-MM-DD}.zip` | ZIP CSV (~25s snapshots, `±1%`–`±5%` depth & notional) | `2026-11-17` → `2026-11-30` (14 full UTC days) |
| Binance Vision USDⓈ-M Monthly `1h` Klines | `https://data.binance.vision/data/futures/um/monthly/klines/{SYM}/1h/{SYM}-1h-2026-11.zip` | ZIP CSV (hourly OHLCV & quote volume) | `2026-11-17` → `2026-11-30` (14 full UTC days) |
| Binance USDⓈ-M Exchange Info & 24h Ticker | `https://fapi.binance.com/fapi/v1/exchangeInfo`, `/ticker/24hr` | REST JSON | Cutoff snapshot (`2026-12-02` UTC) for universe verification |
| Bybit v5 Linear Tickers | `https://api.bybit.com/v5/market/tickers?category=linear` | REST JSON | Cutoff snapshot (`2026-12-02` UTC) for cross-venue 24h volume & BBO spread context |

Cutoff: `2026-11-30` (UTC) · Window: `2026-11-17` → `2026-11-30` (14 full UTC days)

## Simulator
- **What the reader controls (inputs):** Metric weight sliders (`±2% Depth`, `Execution / Slippage`, `Depth Stability`, `Shock Resilience`, `Volume/Depth Sanity`), order size selector (`$50k`, `$250k`, `$1M`, `$5M`), and `Ready` / `Conditional` tier cutoff sliders.
- **What updates (outputs):** Live re-ranked leaderboard and tier counts (`Ready` / `Conditional` / `Not ready`), interactive Volume vs `±2%` Depth log-log scatter colored by live tier, and searchable/sorted token table with exact slippage at the selected order size.
- **Frozen files it reads:** `data/frozen/token_scorecard.csv`, `data/frozen/slippage_curves.csv`, `data/frozen/weight_sensitivity.csv`

## Story (narrative piece)
- **Angle:** *Volume says yes, the order book says no.*
- **Hook / opening scene:** Contrast high-volume mid-cap/meme contracts posting hundreds of millions in daily turnover against their thin resting `±2%` books.
- **Tension:** Listing teams and retail dashboards default to 24h volume rankings, assuming turnover equals absorbable liquidity.
- **Turn (what the data reveals):** Across 14 full days of ~25-second orderbook snapshots on ~50 active perpetuals, volume-to-depth ratios diverge dramatically, slippage for a `$250k`–`$1M` clip spikes on high-turnover alts, and depth thins further during `>1%` hourly shocks.
- **Landing (so what):** Volume measures trading activity, not execution capacity; orderbook depth, stability, and shock resilience separate tokens that can absorb institutional size from tokens that only look liquid on a ticker tape.

## Case study (practitioner piece)
- **Angle:** *A depth-based listing framework with published thresholds.*
- **Context:** How exchange listing committees, market-maker BD desks, and risk teams evaluate whether a perpetual contract has durable, absorbable liquidity.
- **Problem:** Headline 24h volume can be churned with thin resting books; a defensible listing gate needs transparent orderbook metrics, explicit impact modeling, and sensitivity testing.
- **Approach:** 14-day historical `bookDepth` + `1h` klines panel across ~50 Binance USDⓈ-M USDT perpetuals; piecewise-linear cumulative notional slippage model (`$50k` / `$250k` / `$1M` / `$5M`); session heatmap (UTC `0..23`); shock resilience (`|1h ret| >= 1%` vs calm); winsorized z-score composite with 4 alternative weighting schemes (`Baseline`, `Equal`, `Depth-Heavy`, `Resilience-Heavy`, `Execution-Heavy`).
- **Key results (with numbers):** Filled from frozen outputs in `case-study.qmd`.
- **What a desk / exchange should do:** Publish explicit minimum `±2%` thinner-side depth, max `$250k` slippage, stability, and shock-resilience thresholds; use `Conditional` tier for mandatory MM SLA onboarding.

## Checklist
- [ ] `pull.py` run, raw files saved (`data/raw/` gitignored)
- [ ] `build.py` → frozen Parquet/CSV + `manifest.json` + `figures/hero.png`; `just check 2027-01-04-listing-readiness-scorecard` passes
- [ ] `simulator.qmd` works offline on frozen CSVs
- [ ] `story.qmd` drafted (800–1,500 words, 3 Plotly charts)
- [ ] `case-study.qmd` drafted (1,500–3,000 words, 6 Plotly charts + tables + ≥3 limitations + "what would change my view")
- [ ] `index.qmd` updated with headline numbers
- [ ] `just check`, `ruff check`, and `quarto render` pass cleanly
