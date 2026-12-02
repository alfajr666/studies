# SUN & SBSN Auction Demand: Reading the Stress Signals

Study slug: `2027-01-12-sbn-auction-demand` · Category: `bonds`

## Question
What do bid-to-cover ratios, awarded-vs-target amounts, and awarded yields vs the secondary sovereign curve say about primary-market demand for Indonesian government debt (SUN and SBSN) from 2023 through November 2026?

## Why it matters (role signal)
*Treasury and risk.* Primary auction clearing metrics—bid-to-cover, target shortfalls, and auction tails (awarded weighted-average yield minus secondary benchmark yield)—are early funding-stress indicators that desk analysts monitor before secondary spreads fully reprice.

## Hypotheses
- **H1:** Bid-to-cover ratios fell during the 2026 stress months (especially around the mid-2026 rupiah/rate tightening shock and late-2026 yield repricing).
- **H2:** The Ministry of Finance awarded below its indicative target more often in stress months (and on SBSN vs SUN).
- **H3:** Awarded weighted-average yields came in above the interpolated secondary benchmark curve (positive "auction tails") during stress episodes.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| DJPPR SUN & SBSN Auction Results (`Hasil Lelang`) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page/filter` & `.../page?url=...` | JSON + HTML tables | `2023-01-01` → `2026-11-30` |
| DJPPR Auction Pre-Announcements (`Rencana Lelang`) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page/filter` & `.../page?url=...` | JSON + HTML text (`Target Indikatif` & `Target Maksimal`) | `2023-01-01` → `2026-11-30` |
| DJPPR Daily Primary-Dealer Benchmark Quotes (`S10` fallback) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | Annual XLSX (`2023–2024` SUN) & PDF (`2025–2026` SUN, `2023–2026` SBSN) | `2023-01-02` → `2026-11-27` |
| Bank Indonesia BI-Rate History (`S9`, event context) | `https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx` | HTML / embedded chart JSON | `2023-01-01` → `2026-11-30` |
| USD/IDR Reference Rate (`S13` open fallback, context) | `https://api.frankfurter.app/2023-01-01..2026-11-30?from=USD&to=IDR` | JSON | `2023-01-01` → `2026-11-30` |

Cutoff: `2026-11-30` · Window: `2023-01-01` → `2026-11-30` (Timezone: `Asia/Jakarta`)

## Simulator
- **What the reader controls (inputs):** Period/year/regime selector, instrument filter (`All / SUN / SBSN`), and stress threshold sliders for minimum bid-to-cover (`BTC`) and minimum awarded-to-indicative-target ratio (`Awarded / Target`).
- **What updates (outputs):** Live summary KPIs (median/mean BTC, awarded vs target ratio, median/max auction tail in bps, count and share of stressed auctions), interactive auction timeline, and filtered worst-auctions table.
- **Frozen files it reads:** `data/frozen/auctions_summary.csv`, `data/frozen/auction_series.csv`, `data/frozen/auctions_monthly.csv`, `data/frozen/worst_auctions.csv`.

## Story (narrative piece)
- **Hook / opening scene:** The specific 2026 auction days where incoming demand thinned out and the government awarded below target or paid a steep tail above the secondary curve.
- **Tension:** Headline bond auctions look routine when total issuance stays on track, masking sharp drops in bid-to-cover and selective series rejections.
- **Turn (what the data reveals):** How SUN vs SBSN demand diverged, where tails widened before/during stress months, and how tenor appetite shifted into short SPN/SPN-S vs belly FR/PBS series.
- **Landing (so what):** Why primary auction internals give a cleaner early-warning read on sovereign funding pressure than headline fiscal targets alone.

## Case study (practitioner piece)
- **Context:** Primary sovereign issuance mechanics under PMK 168/PMK.08/2019 (SUN) and PMK 195/PMK.08/2020 (SBSN) via Bank Indonesia's auction system.
- **Problem:** Separating routine auction noise from genuine funding-stress regimes across conventional SUN and Islamic SBSN tenders.
- **Approach:** Auction-level and series-level panel (`2023–2026`), matching each fixed-rate/PBS series's weighted-average yield (WAY) against linear interpolation of DJPPR's official daily primary-dealer benchmark curve (`2Y/4Y/13Y/25Y` SBSN; `5Y/10Y/15Y/20Y` SUN) on the auction date.
- **Key results (with numbers):**
  - `188` primary auctions (`95` SUN, `93` SBSN, `2023-01-03` → `2026-11-24`): total indicative target `Rp 3,237.0 T`, incoming bids `Rp 8,463.6 T`, awarded `Rp 3,312.0 T`.
  - **H1:** Median BTC fell from `3.12x` in 2025 to `2.03x` in 2026 ($p = 4.6 \times 10^{-8}$); within 2026, stress months (`2026-03`, `2026-05`, `2026-06`) cleared at `1.64x` median BTC vs `2.18x` in non-stress months ($p = 0.0020$).
  - **H2:** Stress-month auctions missed indicative target `46.7%` (`28/60`) vs `15.6%` (`20/128`) in calm months (Fisher OR = `4.72`, $p = 1.1 \times 10^{-5}$). In 2026, `4/5` June auctions missed (`80%` fill), and `2026-10-27` SUN cleared `68.8%` (`Rp 20.65 T` of `Rp 30.0 T`).
  - **H3:** Weighted auction tails correlate inversely with BTC ($r = -0.413$, Spearman $\rho = -0.461$, $p < 10^{-10}$), widened from `+0.09 bps` (2025 median) to `+1.55 bps` (2026 median, $p = 0.0025$), and coincided with short-bill (`<=1.5Y`) bid share rising from `18.3%` in 2025 to `32.6%` in 2026 (`50.5%` in Nov 2026).
- **What a desk / treasury should do:** Pair `Awarded/Target` with `BTC` and `Weighted Tail` to distinguish issuer rate-cap discipline (late 2023) from genuine demand stress (May–June & Oct 2026), and monitor short-bill bid share as a duration-aversion gauge.

## Checklist
- [x] `pull.py` run, raw files saved in `data/raw/`
- [x] `build.py` → frozen data + manifest; `just check 2027-01-12-sbn-auction-demand` passes
- [x] Simulator works on frozen data, mobile-friendly
- [x] Story drafted (`800–1,500` words, 3 Plotly charts)
- [x] Case study drafted (`1,500–3,000` words, 5 Plotly charts + worst-10 table)
- [x] Limitations (4) + "What would change my view" in case study
- [x] Hero image `1200×630` exported to `figures/hero.png`
- [x] `just check`, `ruff check`, and `quarto render` verified
