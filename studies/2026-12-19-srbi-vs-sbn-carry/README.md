# SRBI vs SBN: Where the Carry Went in 2026

Study slug: `2026-12-19-srbi-vs-sbn-carry` · Category: `bonds`

## Question
How did SRBI auction yields move against SBN secondary benchmark yields and BI Rate through 2026, and did foreign portfolio flows and rupiah moves track the spread?

## Why it matters (role signal)
*Treasury and risk.* Shows how to read central bank liquidity instruments (Bank Indonesia Rupiah Securities / SRBI), sovereign short-end carry compression/expansion, FX hedging breakevens, and foreign hot-money sensitivity — core daily work on a bank treasury, ALM, or EM macro risk desk.

## Hypotheses
- **H1:** The 12M SRBI yield premium over short-dated SBN (and over BI Rate) widened sharply during H1–mid 2026 tightening/FX stress and compressed once policy stabilized.
- **H2:** Foreign net inflows into Central Bank debt securities (BI BOP Financial Account) and non-bank private SRBI holdings tracked the SRBI carry premium and auction demand.
- **H3:** Rupiah depreciation (`ΔUSD/IDR`) preceded or coincided with upward repricing in SRBI awarded yields at subsequent auctions.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| BI SRBI Auction Results (`S8`) | `https://www.bi.go.id/id/publikasi/lelang/operasi-moneter/default.aspx` | HTML (auction-level) | `2023-09-15` → `2026-11-30` |
| BI Monetary Operations Position (`S8`) | `https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/Posisi-Operasi-Moneter%20-%2001122026.zip` | ZIP/XLSX (daily) | `2023-09-15` → `2026-11-30` |
| BI Rate History (`S9`) | `https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx` | HTML/JSON | `2023-01-01` → `2026-11-30` |
| DJPPR Daily SUN & SBSN Benchmarks (`S10` fallback) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | XLSX/PDF (daily 2Y SBSN, 5Y/10Y SUN) | `2023-09-15` → `2026-11-27` |
| AsianBondsOnline & PHEI Snapshots (`S10` supplement) | `https://asianbondsonline.adb.org/charts/government_bond_yields.php?economies=ID`, `https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil` | HTML (1Y–30Y curve snapshots) | End-2025 & Nov–Dec 2026 |
| USD/IDR Reference Rate (`S13` open fallback) | `https://api.frankfurter.app/2023-09-01..2026-11-30?from=USD&to=IDR` | JSON (daily) | `2023-09-01` → `2026-11-30` |
| BI SEKI Balance of Payments & Base Money (`H2`) | `https://www.bi.go.id/SEKI/tabel/TABEL5_7.pdf`, `TABEL1_2.pdf`, `TABEL1_25_1.pdf` | PDF (quarterly BOP / monthly private BI paper) | `2023` → `2026-10` |

Cutoff: `2026-11-30` · Window: `2023-09-15 → 2026-11-30` (Asia/Jakarta)

## Simulator
- **What the reader controls (inputs):** Instrument & tenor (`SRBI 6M`, `SRBI 9M`, `SRBI 12M`, `SBN 2Y Benchmark`, `SBN 5Y Benchmark`, `SBN 10Y Benchmark`), entry period / auction regime (`Latest Nov 2026`, `Jun 2026 Peak`, `End-2025 Low`, `Full-Sample Median`, or custom yield slider), holding period (months), assumed USD/IDR depreciation/appreciation (%), and annualized FX hedge cost (%).
- **What updates (outputs):** IDR gross return, USD unhedged return, USD hedged return, annualized carry pickup vs SBN 2Y & BI Rate, breakeven USD/IDR move (%), and empirical percentile against historical rolling USD/IDR moves (`2023-09` → `2026-11`) plus a yield-vs-spread timeline chart.
- **Frozen files it reads:** `data/frozen/srbi_auctions.csv`, `data/frozen/daily_macro.csv`, `data/frozen/carry_benchmarks.csv`.

## Story (narrative piece)
- **Title:** *The Year Bank Indonesia's Own Paper Paid More Than the Government's*
- **Hook / opening scene:** Bank Indonesia launching SRBI in September 2023 to defend the rupiah and absorb liquidity — and how by 2026 its short-term paper inverted the normal sovereign curve.
- **Tension:** Treasury desks and global funds expected short-term central bank bills to sit near BI Rate and well below government bonds; instead, auction yields repriced violently above BI Rate and above 2Y–10Y SBN.
- **Turn (what the data reveals):** The 12M SRBI spread over SBN and BI Rate, the H1 2026 surge and subsequent compression, and how foreign flows (Q2 2026 surge) followed the carry while FX volatility could erase months of coupon in days.
- **Landing (so what):** Carry in IDR instruments is never "risk-free yield" — it is compensation for FX and liquidity-absorption regime risk, testable directly in the simulator.

## Case study (practitioner piece)
- **Title:** *Reading SRBI Auctions as a Treasury Desk: Spread, Demand and Foreign Flows*
- **Context:** Post-2023 Indonesian money-market plumbing: SRBI as BI's primary liquidity-absorption and FX-stabilization instrument alongside SBN.
- **Problem:** How should a treasury or EM fixed-income desk read SRBI auction clearing yields, bid-to-cover, auction frequency shifts, and spread-to-SBN as real-time signals of policy tightening, FX pressure, and foreign capital flows?
- **Approach:** Auction-level panel (`2023-09` → `2026-11-30`) matched to daily DJPPR 2Y/5Y/10Y SBN benchmarks, BI Rate, BI MonOps SRBI outstanding by tenor, Frankfurter USD/IDR, and BI SEKI quarterly BOP Central Bank debt flows + monthly private-sector BI-paper holdings.
- **Key results (with numbers):** Filled dynamically from frozen Parquet files.
- **What a desk should do:** Track SRBI–SBN 2Y spread, 12M bid-to-cover, and auction-day FX momentum as leading indicators of domestic liquidity tightening rather than relying solely on headline BI Rate announcements.

## Checklist
- [x] `pull.py` run, raw files saved in `data/raw/`
- [x] `build.py` → frozen Parquet/CSV + `manifest.json` + `figures/hero.png`; `just check 2026-12-19-srbi-vs-sbn-carry` passes
- [x] `simulator.qmd` works on frozen data, mobile-friendly
- [x] `story.qmd` drafted (800–1,500 words, 2–3 Plotly charts)
- [x] `case-study.qmd` drafted (1,500–3,000 words, 4–5 Plotly charts, ≥3 limitations, "What would change my view", disclaimer)
- [x] `index.qmd` updated (`date: 2026-12-19`)
- [x] `uv run ruff check studies/2026-12-19-srbi-vs-sbn-carry` & `quarto render studies/2026-12-19-srbi-vs-sbn-carry` pass
