# Corporate Credit Spreads by Rating

Study slug: `2027-02-01-idr-credit-spreads` · Category: `bonds`

## Question
How are IDR corporate credit spreads priced across ratings (`AAA → BBB`) and tenors (`0.1Y–10Y`) at cutoff, how do market-implied breakeven default rates compare against PEFINDO's empirical 2007–2025 default history, and how did corporate excess returns, primary-issue spreads, and holder structure behave through 2026 stress?

## Why it matters (role signal)
*Credit risk, treasury & fixed-income desk.* Separating credit spread compensation into expected default loss, recovery assumptions, and institutional demand/illiquidity premiums is core credit-risk work — showing whether lower-rated paper (`BBB`) actually pays enough spread over SBN to cover historical Indonesian default experience, and how corporate bonds absorb sovereign and equity stress.

## Hypotheses
- H1: **Convex spread & default cliff across ratings:** Market spreads widen non-linearly from `AAA` to `BBB` at cutoff, and implied breakeven hazard rates only marginally clear PEFINDO's empirical default rates for `BBB` once conservative recovery rates (`30%–40%`) are applied.
- H2: **Institutional demand compresses high-grade spreads:** Domestic banks, insurance companies, and pension funds hold the overwhelming majority of KSEI-custodied IDR corporate bonds, concentrating `INDOBeX Corporate` market value in `AAA–A` (`>98%`) while leaving `BBB` tiny (`~1%`).
- H3: **Short duration & coupon carry cushion stress:** Across 2026's sovereign sell-offs (May–June FX/SRBI shock and Oct–Nov JCI/SBN drawdown), `INDOBeX Corporate` delivered positive total return and low sovereign/equity stress betas relative to `INDOBeX Government`, though primary-market new-issue spreads repriced wider when SBN benchmarks sold off.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| PHEI Credit Spread Matrix & HPW Curve | `https://www.phei.co.id/Data/Credit-Spread-Matrix`, `/Data/HPW-dan-Imbal-Hasil` | HTML tables | Cutoff snapshot (`2026-12-02` / `2026-12-03`) |
| PHEI INDOBeX Daily Total Return Indices | `https://www.phei.co.id/Data/Indeks` (`INDOBex-TR`, `INDOBexG-TR`, `INDOBexC-TR`, `INDOBeXSG-TR`, `INDOBeXSC-TR`) | ASP.NET chart image-map | `2025-12-02` → `2026-12-01` (1Y daily) |
| PHEI INDOBeX & Sucorinvest AAA Fact Sheets | `https://www.phei.co.id/Data/Indeks` (postback PDFs) | PDF | Aug–Oct 2026 monthly portfolio characteristics |
| PEFINDO Default Study (2007–2025) | `https://www.pefindo.com/default-study` | PDF (35 pp., Aug 2026) | `2007` → `2025` empirical default & transition rates |
| KSEI Static & Balance Position Securities | `https://www.ksei.co.id/storage/Download/StatisEfek*.txt.zip`, `BalanceposEfek*.zip` | Pipe-delimited TXT ZIPs | `2021-12` → `2026-11-30` (year-ends + Nov 2026) |
| DJPPR SUN & SBSN Benchmark Daily Quotes | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | XLSX (`2019–2024`) & PDF (`2022–2026`) | `2021-01-04` → `2026-11-27` |
| Yahoo Finance `^JKSE` (IHSG) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | JSON | `2021-01-04` → `2026-12-01` |
| ECB / Frankfurter USD/IDR & BI Rate | `https://api.frankfurter.app/`, `https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx` | JSON / HTML | `2021-01-04` → `2026-12-01` |

Cutoff: `2026-12-01` · Window: `2021-01-04 → 2026-12-01` (note: public PHEI Credit Spread Matrix displays only the live `2026-12-03` / `2026-12-02` snapshot; multi-year historical PHEI ICBYC daily curves require a commercial subscription).

## Simulator
- **What the reader controls (inputs):** Rating (`AAA`, `AA`, `A`, `BBB`), Tenor (`1Y` to `10Y`), Recovery rate (`20%` to `70%`), Tax rate (`0%–20%`, default `10%` per PP 91/2021), and Liquidity/execution haircut (`0–100 bps`).
- **What updates (outputs):** PHEI credit spread over SBN (`bps`), corporate vs IGSYC yield (`%`), implied breakeven annual hazard/default rate $h = s / (1 - R)$ and cumulative $T$-year breakeven default probability vs PEFINDO's historical empirical default rate at that rating & tenor, after-tax net yield pickup over SBN, and interactive term-structure comparison chart.
- **Frozen files it reads:** `data/frozen/credit_spread_matrix.csv`, `data/frozen/breakeven_default_table.csv`

## Story (narrative piece)
- Hook / opening scene: On the surface, a `BBB` Indonesian corporate bond yielding `~10.8%` looks like free money next to a `7.8%` sovereign bond — `+300 bps` of extra spread.
- Tension: Why does `BBB` make up barely `1.2%` (Rp `3.69 T`, just 9 bonds) of the entire `INDOBeX Corporate` index while `AAA–A` dominate `98.8%`?
- Turn (what the data reveals): Matching PHEI's spread matrix against PEFINDO's 2007–2025 empirical default history (`19.34%` 6-year cumulative default rate for `BBB`, vs `0.00%` `AAA`, `0.20%` `AA`, `5.49%` `A`) shows that at a `40%` recovery rate, a `~300 bps` `BBB` spread leaves thin compensation for real-world Indonesian construction/industrial default risk — whereas `2026` `INDOBeX Corporate` beat `INDOBeX Government` (`+2.35%` vs `-2.54%` YTD through Oct, and positive through Dec 1) largely thanks to shorter duration (`2.67` vs `5.93` yrs) and coupon carry.
- Landing (so what): Spread pickup is not free carry; in IDR credit, the steep cliff sits between `A` and `BBB`.

## Case study (practitioner piece)
- Context: IDR corporate bond market structure (`~Rp 313 T` INDOBeX Corporate vs `Rp 5,628 T` SBN), institutional concentration, and 2026 sovereign rate/FX volatility.
- Problem: Public PHEI credit spread curves are snapshot-only (historical ICBYC is commercial); risk desks need a transparent way to benchmark current `AAA–BBB` spreads against empirical default history, primary-market issuance pricing, and 2026 stress betas.
- Approach: Combine PHEI cutoff spread matrix & IGSYC curve, PEFINDO 2007–2025 cumulative default & transition matrices, 1-year daily `INDOBeX Corporate vs Government` total-return stress regressions (`Δ10Y SBN`, `ΔUSD/IDR`, `JCI drawdown`), and KSEI 2021–2026 primary-market fixed-coupon corporate bond spreads (`coupon − matched DJPPR SBN`).
- Key results (with numbers): Exact PHEI `AAA–BBB` spreads (`49–321 bps`), implied vs PEFINDO empirical default rates, `INDOBeXC` vs `INDOBeXG` 2026 return/volatility/stress betas, KSEI primary-issue spreads and investor ownership shares.
- What a desk / exchange should do: Practical risk-budgeting, concentration limits, and spread-decomposition checks for treasury and credit desks.

## Checklist
- [x] Spec filled in `README.md`
- [ ] pull.py run, raw files saved
- [ ] build.py → frozen data + manifest; `just check 2027-02-01-idr-credit-spreads` passes
- [ ] simulator works on frozen data, mobile-friendly
- [ ] story drafted
- [ ] case study drafted
- [ ] limitations + "what would change my view" in case study
- [ ] hero image 1200×630
- [ ] Verification commands pass (`just check`, `ruff check`, `quarto render`)
