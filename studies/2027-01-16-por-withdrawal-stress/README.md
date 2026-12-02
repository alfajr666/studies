# Proof of Reserves & Withdrawal Stress

Study slug: `2027-01-16-por-withdrawal-stress` · Category: `crypto`

## Question
Given publicly visible on-chain reserve snapshots, how well could major centralized exchanges cover a 10%, 20%, or 30% same-day client outflow from haircut, non-native liquid assets, and how much do own-token holdings flatter headline reserve totals?

## Why it matters (role signal)
*Treasury, risk, and exchange operations.* Assessing liquidity coverage under synchronized withdrawal stress is core treasury risk management—equivalent to a Basel III Liquidity Coverage Ratio (LCR) adapted for centralized crypto venues. Separating immediate cash-like liquidity (stablecoins and BTC/ETH) from correlated native exchange tokens and long-tail altcoins shows whether a venue can meet rapid outflows without forced fire sales or self-referential collateral spirals.

> **Tone & framing discipline:** All results are strictly factual and conditioned on explicit haircut and outflow assumptions applied to publicly visible on-chain wallet snapshots. Off-chain fiat balances, prime-brokerage/custodial cold wallets not publicly disclosed, and undisclosed off-chain liabilities are not visible in on-chain PoR trackers. No finding implies that any named exchange is insolvent or unsafe.

## Hypotheses
- **H1 (Own-token & illiquidity haircut drag):** Headline on-chain reserve totals fall materially once exchange-native tokens (`BNB`, `OKB`, `LEO`, `BGB`, `GT`, `KCS`, `MX`, `HT`/`HTX`, `MNT`) and long-tail altcoins are subjected to liquidity haircuts.
- **H2 (Liquid core drives stress resilience):** Non-native high-liquidity share (`Stablecoins + BTC + ETH`) is the primary determinant of stressed Liquidity Coverage Ratio (LCR) across 10%, 20%, and 30% withdrawal scenarios.
- **H3 (Methodology non-comparability):** Public Proof-of-Reserves (PoR) frameworks diverge sharply across exchanges—ranging from monthly zero-knowledge Merkle sum trees with non-negative balance proofs to regulatory financial audits without public cryptographic liability proofs—meaning headline reserve figures are not directly comparable across venues.

## Data

| Source | URL | Format | Window |
|---|---|---|---|
| DefiLlama CEX Protocol Directory | `https://api.llama.fi/protocols` | JSON | Snapshot as of `2026-11-30` UTC (84 CEX entries) |
| DefiLlama CEX Transparency per-exchange series | `https://api.llama.fi/protocol/{slug}` (12 exchanges) | JSON (`tokensInUsd`, `tvl`, `chainTvls.OwnTokens`) | `2025-12-01` → `2026-11-30` UTC (12 months) |
| Public Exchange PoR Attestation Documentation | Official exchange PoR disclosures & regulatory filings (Binance, OKX, Bybit, Bitfinex, Bitget, Gate, Gemini, Bitstamp, HTX, MEXC, Deribit, KuCoin) | Verified public methodology metadata | As of `2026-11-30` UTC |

Cutoff: `2026-11-30` UTC · Window: `2025-12-01` → `2026-11-30` UTC · Timezone: `UTC`

### Universe & Exclusions
- **Included (Top 12 dedicated centralized crypto exchanges on DefiLlama by tracked reserves with usable `tokensInUsd` breakdowns):** Binance (`binance-cex`), OKX (`okx`), Bitfinex (`bitfinex`), Bybit (`bybit`), Bitget (`bitget`), Gate (`gate`), Gemini (`gemini`), MEXC (`mexc`), Bitstamp (`bitstamp`), HTX (`htx`), KuCoin (`kucoin`), and Deribit (`deribit`).
- **Notable exclusions (documented factually):**
  - **Robinhood (`robinhood`):** Excluded as a multi-asset US retail brokerage (equities, options, fiat cash, and crypto across 4 chains) rather than a dedicated crypto exchange with a PoR program.
  - **Coinbase (`coinbase`):** Listed at `$0` TVL on DefiLlama; relies on SEC 10-K/10-Q audited financial statements rather than public wallet address disclosures.
  - **Kraken (`kraken`):** Listed at `$0` TVL on DefiLlama; publishes periodic third-party Merkle-tree attestations without publishing complete public wallet address lists.
  - **Upbit (`upbit`) & Bithumb (`bithumb`):** Listed at `$0` TVL on DefiLlama; publish periodic Korean accounting audit confirmations without public on-chain wallet address feeds.
  - **Crypto.com (`crypto-com`):** Ranked #13 among dedicated crypto CEXes on DefiLlama (`~$1.9B`), immediately outside the top-12 cutoff.

## Simulator
- **What the reader controls (inputs):**
  - Exchange selector (single exchange focus or all-12 comparison)
  - Outflow shock slider (`5%`–`50%` of tracked reserves, default `20%`)
  - Preset haircut regime selector (Conservative / Base / Severe) plus custom sliders for Stablecoins (`0%–10%`), BTC/ETH (`0%–30%`), Large Caps (`0%–50%`), Own Token (`0%–100%`), and Other Alts (`0%–100%`)
  - Toggle to exclude own tokens completely from stressed liquidity coverage
- **What updates (outputs):**
  - Live stressed Liquidity Coverage Ratio (LCR), Stablecoin-Only coverage, Immediate Cash+Major (`Stablecoins + BTC + ETH`) coverage, and Haircut Liquidity Ratio (headline vs haircut gap)
  - Interactive comparative horizontal bar chart across all 12 exchanges under the user's haircut and outflow settings
  - Asset-bucket breakdown bar (gross vs post-haircut dollar value) for the selected exchange
- **Frozen files it reads:** `data/frozen/exchange_composition.csv`, `data/frozen/methodology_matrix.csv`

## Story (narrative piece)
- **Angle:** *What happens if 20% of customers withdraw on the same day?* (`date: 2027-01-16`, 800–1,500 words)
- **Hook / opening scene:** Comparing two exchanges with identical "100% backed" headlines—one holding mostly stablecoins and BTC/ETH, another carrying a third of its visible balance in its own native token.
- **Tension:** Why a static asset total is not the same as same-day withdrawal liquidity when customers ask for USDT, BTC, or ETH during a panic.
- **Turn (what the data reveals):** Across 12 major exchanges holding over `$200B` in publicly tracked on-chain reserves, applying simple market-liquidity haircuts opens a wide gap between headline reserves and spendable liquidity—and exposes how sharply PoR verification standards diverge.
- **Landing (so what):** What deposit holders and treasury managers should actually check beyond a headline reserve ratio.

## Case study (practitioner piece)
- **Angle:** *An exchange liquidity coverage ratio built from public reserve data* (`date: 2027-01-18`, 1,500–3,000 words)
- **Context:** Post-2022 Proof-of-Reserves adoption solved wallet visibility for some venues while leaving liquidity quality, native-token self-correlation, and methodology fragmentation largely unmeasured.
- **Problem:** Quantifying cross-exchange reserve quality under synchronized 10%/20%/30% withdrawal shocks without overclaiming off-chain solvency.
- **Approach:** Normalize 12 exchanges' `2026-11-30` on-chain holdings into 6 asset buckets (`stablecoins`, `btc`, `eth`, `large_caps`, `own_token`, `other_alts`), reconcile 100% of tracked reserves, apply three haircut regimes (Conservative / Base / Severe), compute LCR and immediate cash+major coverage, track 12-month reserve composition drift (`2025-12` → `2026-11`), and score PoR methodology quality across 5 explicit criteria.
- **Charts (5):**
  1. Asset composition stacked horizontal bars across 12 exchanges
  2. Headline reserve ratio vs Haircut Liquidity Ratio (Base & Severe) showing the own-token & illiquidity drag
  3. Stressed Liquidity Coverage Ratio (LCR) under 10%, 20%, and 30% withdrawal scenarios (plus Stablecoin+Major coverage)
  4. PoR Methodology Quality Matrix heatmap across 5 governance/cryptographic dimensions
  5. Haircut sensitivity across regimes + 12-month reserve composition drift
- **What a desk / exchange should do:** Treasury liquidity buffers, native-token exclusion from LCR denominators, and institutional counterparty due-diligence checklist.

## Checklist
- [ ] `pull.py` run, raw files saved in `data/raw/`
- [ ] `build.py` → frozen Parquet/CSV + `manifest.json`; `just check 2027-01-16-por-withdrawal-stress` passes
- [ ] `simulator.qmd` works offline on frozen CSVs, mobile-friendly
- [ ] `story.qmd` drafted (`date: 2027-01-16`)
- [ ] `case-study.qmd` drafted (`date: 2027-01-18`) with ≥3 concrete limitations and "what would change my view"
- [ ] `index.qmd` updated with real headline numbers
- [ ] `figures/hero.png` generated (1200×630)
- [ ] `uv run ruff check` and `quarto render` pass cleanly
