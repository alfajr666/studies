# Index Rebalancing on the IDX: Is There a Free Lunch?

Study slug: `2027-01-28-idx-index-rebalancing` · Category: `stocks`

## Question
Do stocks added to (or removed from) LQ45, IDX30, and MSCI Indonesia Global Standard show abnormal returns and volume between announcement and effective close-auction implementation, and does the price effect reverse afterwards?

## Why it matters (role signal)
*Exchange ops and market structure.* Index rebalances concentrate mechanical passive liquidity demand into a single closing auction. Measuring the pre-implementation drift, close-auction volume multiple, and 20-day post-effective reversal helps exchange operations, market makers, and listings teams calibrate close-auction capacity, order-imbalance absorption, and index-rule design.

## Hypotheses
- **H1:** Additions earn positive cumulative abnormal returns (`CAR[A+1, E_close]`) from announcement to effective implementation, while deletions earn negative `CAR[A+1, E_close]`.
- **H2:** Trading volume spikes on the close-auction implementation day `E_close` (last trading day before official effective open), measured as `vol_t / trailing_60d_median_vol`.
- **H3:** Part of the implementation price pressure reverses over `[E_close+1, E_close+20]`.
- **H4:** MSCI Indonesia Global Standard events generate materially larger abnormal returns, pre-announcement drift, close-auction volume multiples, and post-effective reversals than domestic (`LQ45` and `IDX30`) events due to global passive ETF tracking.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| Yahoo Finance IHSG (`^JKSE`) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | JSON -> daily close/return | `2020-01-02 → 2026-11-30` |
| Yahoo Finance `{CODE}.JK` | `https://query1.finance.yahoo.com/v8/finance/chart/{CODE}.JK` | JSON -> daily OHLCV (`74/76` tickers) | `2020-01-02 → 2026-11-30` |
| Verified Rebalance Calendar (`LQ45`, `IDX30`, `MSCI`) | Public Indonesian financial news archives (Kontan, CNBC Indonesia, Liputan6, Bareksa, Ajaib, Investor.id, IDXChannel, IDN Financials, IndoPremier, BloombergTechnoz, Finansialku, TradingView) | `data/raw/rebalance_events_verified.csv` | `2021-01-01 → 2026-11-30` |

Cutoff: `2026-11-30` · Window: `2021-01-01 → 2026-11-30` (with `2020-01-02 → 2020-12-30` warmup for 60-day trailing median volume) · Timezone: `Asia/Jakarta`

## Simulator
- **What the reader controls (inputs):** Index (`All / LQ45 / IDX30 / MSCI`), action (`Addition / Deletion`), entry trading-day offset relative to announcement `A` or implementation close `E_close`, and exit trading-day offset.
- **What updates (outputs):** Empirical abnormal-return distribution histogram, mean/median CAR, win rate %, and full trade-by-trade event table.
- **Frozen files it reads:** `data/frozen/events_panel.csv`, `data/frozen/event_daily_grid.csv`

## Story (narrative piece)
- **Title:** *Getting into LQ45: is the bump real, and does it last?*
- **Opening scene:** The quiet 15:50–16:00 WIB close auction on MSCI and IDX rebalance days — 20× to 180× normal volume changing hands in minutes.
- **Tension:** Everyone assumes index inclusion is a permanent "free lunch" upgrade; in practice, passive funds buy at a single close and walk away.
- **Turn (what the data reveals):** Domestic additions earn `+3.7%` during `[A+1, E_close]` (`1.45×` median volume on `E_close`), whereas MSCI Global Standard events drive massive pre-announcement drift, a `24.9×` median close-auction shock (`29.8×` on MSCI deletions), and sharp `[E+1, E+20]` mean reversion.
- **Landing (so what):** For market makers and institutional execution desks, index rebalancing is a predictable liquidity-provision event rather than a permanent valuation re-rating.

## Case study (practitioner piece)
- **Title:** *Index-event liquidity demand from an exchange and market-maker view*
- **Context:** Passive ownership structure on IDX (global ETFs benchmarked to MSCI vs domestic mutual funds/ETFs tracking LQ45/IDX30) and the 2024–2026 quarterly shift + 2026 HSC/freeze regime.
- **Problem:** Quantifying predictable close-auction imbalance, pre-announcement leakage, and post-implementation price impact across event types and pre-event ADV.
- **Approach:** Market-adjusted event study (`qlib.stats.event_study` + `bootstrap_ci` `n=5000`) across `[A-5, A+0]`, `[A+1, E_close]`, and `[E_close+1, E_close+20]`, abnormal volume `[E-5, E+5]`, and HC3 cross-sectional OLS (`CAR[A+1, E_close] ~ is_msci + log(pre_ADV) + is_del + year FE`).
- **Key results (with numbers):** Filled dynamically from frozen parquet tables in `case-study.qmd`.
- **What a desk / exchange should do:** Close-auction capacity monitoring, HSC/concentration phase-in windows, and liquidity-adjusted execution scheduling.

## Checklist
- [x] `pull.py` run, raw files saved (`219` verified events, `74/76` `.JK` tickers + `^JKSE`)
- [ ] `build.py` → frozen data + manifest; `just check 2027-01-28-idx-index-rebalancing` passes
- [ ] simulator works on frozen data, mobile-friendly
- [ ] story drafted
- [ ] case study drafted
- [ ] limitations + "what would change my view" in case study
- [ ] hero image 1200×630
- [ ] ruff + quarto render pass
