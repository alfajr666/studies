# Funding & Basis: Bybit vs Binance

Study slug: `2026-12-23-funding-basis-bybit-binance` · Category: `crypto`

## Question
How large and how persistent are perpetual funding-rate differences between Bybit and Binance on major USDT contracts, and how much of that cross-venue carry survives fees, slippage, and split-margin capital lock-up?

## Why it matters (role signal)
*Exchange ops and risk.* Perpetual funding rates are a live read on directional leverage and venue microstructure. Comparing funding and perp-to-index basis across Bybit and Binance — and quantifying how much cross-venue carry survives real-world friction — shows how an exchange ops or risk desk evaluates market fragmentation, capital efficiency, and arbitrage pressure without revealing proprietary execution rules.

## Hypotheses
- **H1 (Persistence):** Perpetual funding rates on each venue are positively autocorrelated across 8-hour settlements, so directional leverage regimes persist for days rather than flipping every settlement.
- **H2 (Mean-reversion & volatility dislocations):** The cross-venue funding spread (`Bybit − Binance`, annualized) is strongly mean-reverting around a near-zero level, but widens sharply during elevated BTC realized volatility regimes.
- **H3 (Friction dominates naive carry):** Most — or all — of the naive cross-venue funding spread is consumed by public VIP0 trading fees, execution slippage, and the 2× capital split required to hold hedged legs across two separate exchanges.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| Bybit v5 Linear Funding History | `https://api.bybit.com/v5/market/funding/history` | JSON REST | 2025-12-01 → 2026-11-30 UTC |
| Binance USDⓈ-M Funding Rate History | `https://fapi.binance.com/fapi/v1/fundingRate` | JSON REST | 2025-12-01 → 2026-11-30 UTC |
| Bybit v5 Daily Perp, Index & Premium Klines | `https://api.bybit.com/v5/market/kline`, `/index-price-kline`, `/premium-index-price-kline` | JSON REST | 2025-11-23 → 2026-11-30 UTC |
| Binance USDⓈ-M Daily Perp, Index & Premium Klines | `https://fapi.binance.com/fapi/v1/klines`, `/indexPriceKlines`, `/premiumIndexKlines` | JSON REST | 2025-11-23 → 2026-11-30 UTC |

- **Universe:** 8 major USDT-margined linear perpetual contracts active on both venues throughout the window: `BTCUSDT`, `ETHUSDT`, `SOLUSDT`, `XRPUSDT`, `DOGEUSDT`, `BNBUSDT`, `AVAXUSDT`, `LINKUSDT`.
- **Cutoff:** `2026-11-30` (UTC) · **Window:** `2025-12-01 → 2026-11-30` (12 full months).

## Simulator
- **What the reader controls (inputs):** Symbol (`BTCUSDT` … `LINKUSDT`), total deployed capital (USD), round-trip execution cost (fee tier preset or custom bps slider covering 4 leg executions + slippage), entry spread threshold (annualized %), direction mode (both directions vs single-direction), and capital allocation model (2× split unlevered vs levered notional).
- **What updates (outputs):** Live cumulative gross vs net carry path over the 12-month frozen history, annualized net return (%), total net USD P&L, number of position switches/entries, total fee & slippage drag, and percentage of 8h funding periods active.
- **Frozen files it reads:** `data/frozen/funding_spreads.csv`, `data/frozen/summary_metrics.csv`.

## Story (narrative piece)
- **Angle:** *Two exchanges, one coin, two prices for leverage.*
- **Hook / opening scene:** A trader looks at the same coin on Bybit and Binance at the exact same timestamp; the spot price is virtually identical, yet one venue is charging a sharply different annualized rate to hold leveraged exposure.
- **Tension:** Everyone assumes cross-venue funding arbitrage is an easy "free lunch" — just go long on the cheaper venue and short on the richer one.
- **Turn (what the data reveals):** Spreads do spike during turbulent weeks, especially on alts, and single-venue funding regimes persist for days — yet cross-venue spreads snap back within hours, and once you split collateral across two exchanges and pay retail VIP0 fees plus slippage, most of the headline carry evaporates.
- **Landing (so what):** Why funding convergence works as well as it does (low-fee market makers keep the two venues glued together), and why apparent arbitrage gaps on a screen rarely translate into retail net return.

## Case study (practitioner piece)
- **Angle:** *Is cross-venue funding still harvestable after costs?*
- **Context:** Perpetual futures carry and cross-venue funding convergence across the two largest retail/institutional USDT perp venues (Bybit and Binance).
- **Problem:** Quantifying spread magnitude, mean-reversion speed (AR(1) half-life), volatility-regime sensitivity, and cost-adjusted carry to evaluate whether cross-venue funding dispersion is structural or purely a low-fee market-maker game.
- **Approach:** Align 8h funding settlements in UTC across 8 major USDT perps; compute annualized rates, spreads, AR(1) persistence and half-life with bootstrap CIs; segment spreads by BTC 7-day realized volatility terciles; cross-check perp-vs-index premium on BTC and ETH; decompose gross carry into capital-split drag, public VIP0 taker/maker fees, and execution slippage.
- **Key results (with numbers):**
  - 8,760 matched 8h settlements across 8 USDT perps (`2025-12-01` → `2026-11-30` UTC; zero missing rows, zero 4h switches).
  - Single-venue funding is positively autocorrelated (`φ = 0.29–0.66` Binance, `0.20–0.54` Bybit; daily Binance BTC half-life `2.46` days), whereas cross-venue spreads snap back with half-lives of `3.3–6.0h` (median `5.3h`).
  - `BNBUSDT` shows the widest spreads (`6.90%` mean `|spread|`, max `70.7%`) largely due to a venue formula quirk: Binance sets BNB's interest-rate floor to `0.00%` (`55.5%` of settlements = exact zero) vs Bybit's `+0.01%` (`+10.95%` ann).
  - Extreme `>20%` dislocations triple outside Low BTC vol (`0.27%` Low → `0.99%` Mid / `0.79%` High, and `1.80%` inside the top decile of BTC 7d RV ≥ `61.3%`).
  - Equal-weight 8-coin carry (10% hysteresis threshold, 2× capital split): `+2.08%` gross notional → `+1.04%` gross equity → `-9.87%` net at VIP0 taker + slippage (`29 bps` RT), `-1.97%` at VIP0 maker (`8 bps` RT), and `+0.29%` at institutional MM friction (`2 bps` RT).
- **What a desk / exchange should do:** Venue risk & exchange ops takeaways on funding clamp/interval design, liquidity provider fee-tier economics, and margin-efficiency benchmarks.

## Checklist
- [x] README spec filled
- [x] `pull.py` run, raw files saved in `data/raw/`
- [x] `build.py` → frozen data + manifest; `just check 2026-12-23-funding-basis-bybit-binance` passes
- [x] `simulator.qmd` works on frozen data, mobile-friendly
- [x] `story.qmd` drafted (800–1,500 words, 3 Plotly charts)
- [x] `case-study.qmd` drafted (1,500–3,000 words, 5 Plotly charts, 5 limitations, what would change my view)
- [x] `index.qmd` updated with dates and key finding
- [x] `figures/hero.png` (1200×630) generated
- [x] `ruff check` and `quarto render` pass cleanly
