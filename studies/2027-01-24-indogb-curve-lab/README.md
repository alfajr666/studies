# INDOGB Curve Lab: Level, Slope, Curvature & Real Yields

Study slug: `2027-01-24-indogb-curve-lab` · Category: `bonds`

## Question
How did the shape of Indonesia's government yield curve (level, slope, curvature) evolve through 2026, and how did its spread to US Treasuries and ex-post real yield behave across macro regimes?

## Why it matters (role signal)
*Risk and treasury.* Daily Nelson-Siegel factor decomposition, PCA on yield changes, sovereign spread tracking, and duration-convexity P&L attribution are core fixed-income risk and ALM desk workflows applied directly to Indonesia's benchmark SBN curve.

## Hypotheses
- **H1:** Most 2026 INDOGB curve variance was driven by a parallel level shift (PC1 / Nelson-Siegel $\beta_0$), tied to Bank Indonesia's tightening cycle and rupiah depreciation.
- **H2:** The INDOGB–UST 10Y (and 5Y) spread widened during mid-2026 FX/yield stress and October 2026 equity/bond volatility, rather than tracking US yields mechanically one-for-one.
- **H3:** Indonesia's ex-post real 10Y yield (`10Y nominal − CPI YoY`) stayed high (>3.5%+) through 2026 as disinflation kept headline CPI contained while nominal yields repriced higher.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| DJPPR SUN Benchmark Quotes (`S10` fallback) | `api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | XLSX (2019–2024) + PDF (2025–2026) | `2019-01-02` → `2026-11-27` (`5Y, 10Y, 15Y, 20Y`) |
| DJPPR SBSN Benchmark Quotes (`S10` fallback) | `api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | PDF (2022–2026) | `2022-01-03` → `2026-11-27` (`2Y, 4Y, 12/13Y, 25Y`) |
| PHEI IGSYC & Benchmark Snapshot (`S10`) | `phei.co.id/Data/HPW-dan-Imbal-Hasil` | HTML | Cutoff cross-check (`0.1Y–30Y`) |
| Bank Indonesia Policy Rate (`S9`) | `bi.go.id/en/statistik/indikator/bi-rate.aspx` | HTML (`HiddenFieldChartData`) | `2019-01-01` → `2026-11-30` |
| Bank Indonesia CPI YoY (`S12`) | `bi.go.id/en/statistik/indikator/data-inflasi.aspx` | HTML paginated table | `2019-01` → `2026-09` (latest published on BI) |
| US Treasury Yields (`S11`) | Yahoo Finance chart API (`^TNX`, `^FVX`, `^TYX`, `^IRX`, `2YY=F`) + `home.treasury.gov/.../yield.xml` cross-check | JSON + XML | `2019-01-02` → `2026-11-30` (`2YY=F` from `2021-12-02`) |
| USD/IDR Reference Rate (`S13` fallback) | `api.frankfurter.app` (ECB daily reference) + BI JISDOR snapshot | JSON + HTML | `2019-01-02` → `2026-11-30` |

Cutoff: `2026-11-30` · Window: `2019-01-02` → `2026-11-30` (multi-tenor `2Y–25Y` NS & PCA window: `2022-01-03` → `2026-11-27`).

## Simulator
- **What the reader controls (inputs):** Historical snapshot date from frozen `curve_daily.csv`, custom parallel level (`Δβ0`), slope (`Δβ1`), and curvature (`Δβ2`) shocks in bps, portfolio maturity mix (Barbell 2Y/20Y, Belly 5Y/10Y, Benchmark 10Y, Long Duration 15Y/20Y, or custom weights), and notional (`Rp B`).
- **What updates (outputs):** Baseline vs shocked Nelson-Siegel yield curve (`1Y–25Y`) alongside actual DJPPR benchmark quotes, portfolio modified duration, convexity, and analytical DV01 / first-order + second-order convexity P&L readout (`Rp B` and `%`).
- **Frozen files it reads:** `data/frozen/curve_daily.csv`, `data/frozen/ns_factors_daily.csv`.

## Story (narrative piece)
- Hook / opening scene: Starting 2026 with a steep 2s10s curve after BI's 2025 easing cycle, then watching the curve shift up and twist during the mid-2026 FX/rate shock and October sell-off.
- Tension: Headline commentary blames "US Treasury yields" or "foreign outflows," but which part of the curve actually moved—parallel level, 2s10s slope, or belly curvature?
- Turn (what the data reveals): Factor decomposition (Nelson-Siegel + PCA) shows how much variance came from parallel shifts vs slope twists, while INDOGB–UST spreads and ex-post real yields shifted regime.
- Landing (so what): Reading the curve through level, slope, curvature, and real yield separates global beta from domestic monetary/FX stress.

## Case study (practitioner piece)
- Context: Multi-year sovereign yield curve dynamics (`2019–2026` long history; `2022–2026` 7–8 tenor curve) across BI easing and 2026 tightening/stress episodes.
- Problem: Decomposing curve risk into Nelson-Siegel factors, validating against daily Δy PCA, measuring spread decoupling vs UST, and tracking real-yield buffer.
- Approach: Daily `nelson_siegel_fit`, daily-change PCA (`2022–2026` and `2026` subsample), INDOGB–UST spread tracking, and ex-post real yield analysis.
- Key results (with numbers): Exact NS RMSE (bps), PC1/PC2/PC3 % variance explained, correlations with Δβ0/Δβ1/Δβ2, 10Y spread ranges, 2s10s slope, and real 10Y yield.
- What a desk / exchange should do: Duration/curve-positioning risk takeaways, hedging against level vs twist risk, monitoring real yields and FX beta.

## Checklist
- [x] pull.py run, raw files saved
- [x] build.py → frozen data + manifest; `just check 2027-01-24-indogb-curve-lab` passes
- [x] simulator works on frozen data, mobile-friendly
- [x] story drafted
- [x] case study drafted
- [x] limitations + "what would change my view" in case study
- [x] hero image 1200×630
- [ ] delomite.com summary + social thread drafted
