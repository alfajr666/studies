# IHSG Equity Risk Premium vs SBN

Study slug: `2027-02-05-ihsg-equity-risk-premium` · Category: `cross`

## Question
How does the IHSG's earnings yield and dividend yield compare with the 10-year Indonesian government bond (10Y SBN / SUN) yield over 2010–2026, and where did the 2026 market repricing leave Indonesia's equity risk premium (ERP)?

## Why it matters (role signal)
*Cross-asset allocation, treasury, and exchange market structure.* Links the equity and sovereign bond studies into a quantitative asset-allocation framework. For multi-asset desks, pension/insurance CIOs, and treasury teams, the nominal and real spread between equity earnings yields and risk-free 10Y SBN governs whether equities offer a structural margin of safety over sovereign carry — or whether bond yields dominate on a risk-adjusted basis.

## Hypotheses
- **H1:** The equity risk premium (`ERP = 1/PE − 10Y SBN`) widened sharply during the 2026 JCI sell-off (`−46%` drawdown from peak), pushing valuation spreads to multi-year highs.
- **H2:** Historically (`2010–2026`), higher starting ERP levels have been followed by higher forward 12-month IHSG returns, though the relationship is noisy and requires Newey-West (`lag = 12`) HAC standard errors due to overlapping return windows.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| Yahoo Finance IHSG (`^JKSE`) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | JSON (daily) | 2010-01-04 → 2026-11-30 |
| DJPPR Primary-Dealer SUN Benchmarks (`10Y`) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | XLSX (2010–2024) + PDF (2025–2026) | 2010-01-04 → 2026-11-27 |
| WorldPERatio Indonesia (MSCI Indonesia / EIDO P/E) | `https://worldperatio.com/area/indonesia/` | HTML/JS monthly array | 2010-01 → 2026-11 |
| iShares MSCI Indonesia ETF (`EIDO`) Product Page | `https://www.ishares.com/us/products/239661/ishares-msci-indonesia-etf` | HTML snapshot | Cutoff verification (Oct–Nov 2026) |
| Yahoo Finance `EIDO` Prices & Dividends | `https://query1.finance.yahoo.com/v8/finance/chart/EIDO` | JSON (daily + `events=div`) | 2010-05-07 → 2026-11-30 |
| Bank Indonesia Monthly CPI YoY | `https://www.bi.go.id/en/statistik/indikator/data-inflasi.aspx` | ASP.NET paginated HTML | 2010-01 → 2026-09 |
| Bank Indonesia BI-Rate History | `https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx` | HTML `HiddenFieldChartData` | 2016-04 → 2026-11 |
| KSEI Monthly Share Registry (`BalanceposEfek`) | `https://www.ksei.co.id/storage/Download/BalanceposEfek20261130.zip` | ZIP (`\|`-delimited TXT) | 2026-11-30 |
| Yahoo Finance Top-35 IDX Constituents (`{CODE}.JK`) | `https://query1.finance.yahoo.com/v8/finance/chart/` & `fundamentals-timeseries` | JSON (prices, divs, NetIncome) | 2022–2026 |
| NYU Stern Damodaran Country Risk Premiums | `https://www.stern.nyu.edu/~adamodar/pc/datasets/ctryprem.xlsx` | XLSX | Jan/Feb 2026 cross-check |

Cutoff: `2026-11-30` · Window: `2010-01-04 → 2026-11-30` (Asia/Jakarta)

## Simulator
- **What the reader controls (inputs):** Assumed IHSG / MSCI Indonesia P/E (`8×–24×`), Dividend Yield (`2.0%–7.0%`), and 10Y SBN Yield (`5.0%–10.0%`), plus Inflation CPI YoY assumption (`1.5%–6.0%`) for real-yield comparison.
- **What updates (outputs):** Implied Earnings Yield (`1/PE`), Equity Risk Premium (`ERP` in `%` and `bps`), Dividend Spread (`DY − 10Y SBN`), historical percentile gauge across 2010–2026, historical median and IQR forward 12-month IHSG return in the matched ERP quintile, and interactive stocks-vs-bonds comparison charts.
- **Frozen files it reads:** `data/frozen/erp_monthly.csv`, `data/frozen/erp_quintiles.csv`, `data/frozen/erp_summary.csv`.

## Story (narrative piece)
- **Title:** *"Stocks or bonds? What the spread between them says now"*
- **Hook / opening scene:** Late 2026 — after a brutal equity drawdown cut Indonesian large-cap multiples nearly in half while 10Y SBN yields pushed back toward `7.7%`, investors face the classic cross-asset dilemma.
- **Tension:** Everyone argues whether Indonesian stocks are "cheap" on standalone P/E or whether 7.7% risk-free government bonds render equities unattractive. Looking at either side in isolation misses the spread.
- **Turn (what the data reveals):** Across 17 years (`2010–2026`), the earnings yield minus 10Y SBN spread flipped from negative/compressed in the low-rate post-COVID boom to a multi-year wide premium in late 2026 — yet historical forward 12-month returns by ERP quintile show why valuation spreads work slowly and noisily rather than as a short-term timing switch.
- **Landing (so what):** How to use the ERP and dividend spread as a long-horizon tilt and risk-budgeting gauge, plus link to the interactive ERP Gauge & Allocation Lab.

## Case study (practitioner piece)
- **Title:** *"An ERP framework for Indonesian asset allocation"*
- **Context:** Multi-asset allocation across Indonesian equities (IHSG / MSCI Indonesia) and sovereign debt (10Y SBN), linking Study 04 (2026 JCI sell-off) and Study 11 (INDOGB curve lab).
- **Problem:** How to measure and standardize Indonesian equity risk premia cleanly without Cloudflare-gated proprietary terminal feeds, and test whether ERP levels carry predictive power for forward 12-month equity returns once overlapping-window autocorrelation is properly controlled.
- **Approach:** Combine 17 years of official DJPPR 10Y SUN benchmarks (`2010–2026`), MSCI Indonesia / EIDO monthly trailing P/E and rolling 12M dividend yield (cross-checked bottom-up against Top-35 KSEI/Yahoo IDX constituents), BI monthly CPI YoY for real ERP, and quintile + continuous OLS regressions with Newey-West (`lag = 12`) HAC standard errors.
- **Key results (with numbers):** Cutoff ERP, historical percentile, real earnings yield vs real 10Y SBN, Newey-West HAC slope and quintile forward return distributions, dividend spread, and constituent cap-weighted cross-check.
- **What a desk / exchange should do:** Institutional asset-allocation thresholds, sovereign-equity relative-value triggers, and risk-budgeting rules.

## Checklist
- [x] Spec filled in `README.md`
- [x] `pull.py` run, raw files saved
- [x] `build.py` → frozen data + manifest; `just check 2027-02-05-ihsg-equity-risk-premium` passes
- [x] `simulator.qmd` works on frozen data, mobile-friendly
- [x] `story.qmd` drafted (800–1,500 words)
- [x] `case-study.qmd` drafted (1,500–3,000 words)
- [x] Limitations (≥3) + "What would change my view" in `case-study.qmd`
- [x] Hero image 1200×630 (`figures/hero.png`)
- [x] `just check`, `uv run ruff check`, and `quarto render` pass cleanly
