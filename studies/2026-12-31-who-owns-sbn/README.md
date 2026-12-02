# Who Owns SBN Now?

Study slug: `2026-12-31-who-owns-sbn` · Category: `bonds`

## Question
How has ownership of tradable Indonesian government securities (SBN) shifted across foreign investors, Bank Indonesia, commercial banks, and domestic non-bank institutions from 2019 through November 2026 — and what does that structural handover mean for market depth, concentration risk, and rupiah sensitivity?

## Why it matters (role signal)
*Treasury and risk.* The investor base of a sovereign bond market determines how liquidity behaves under stress. A market anchored by foreign real money reprices quickly through global risk-off and FX channels; a market anchored by the central bank and domestic banks trades with lower day-to-day foreign-flow volatility, but concentrates absorption capacity onto two closely linked balance sheets. Reading holder composition, maturity structure, and monetary-operations crowding is core sovereign-risk and treasury-desk work.

## Hypotheses
- **H1:** Bank Indonesia's share of tradable domestic SBN rose to a structural high in 2025–2026 while foreign ownership fell to multi-year lows.
- **H2:** Remaining foreign SBN holdings have shifted toward shorter maturities (`<=5Y`) and away from long-end (`>10Y`) duration.
- **H3:** Commercial bank SBN share moved inversely with BI's SRBI expansion (balance-sheet crowding between SRBI and SBN, alongside the wind-down of Reverse Repo SBN).

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| DJPPR Tradable Domestic SBN Ownership (`S6`) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=kepemilikansbndomestikyangdapatdiperdagangkan` | 6 annual XLSX (2019–2024) + 23 monthly PDF (Jan 2025–Nov 2026) | 2019-01-02 → 2026-11-30 (daily) |
| DJPPR Investor Update (`S6` maturity mix) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=updateinvestorsbn` | Presentation PDFs (vector stacked-bar tenor share) | 2022–2026 (monthly, subject to vector availability) |
| USD/IDR daily reference rate (`S13`, Frankfurter/ECB open fallback) | `https://api.frankfurter.app/2019-01-01..2026-11-30?from=USD&to=IDR` | JSON (daily) | 2019-01-01 → 2026-11-30 |
| Bank Indonesia Monetary Operations Position (`S8` supplement) | `https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/Posisi-Operasi-Moneter%20-%2001122026.zip` | ZIP → XLSX (daily SRBI, Reverse Repo SBN, Repo, OPT) | 2021-01-04 → 2026-11-30 |

Cutoff: `2026-11-30` · Window: `2019-01-02 → 2026-11-30` · Timezone: `Asia/Jakarta`

## Simulator
- **What the reader controls (inputs):**
  - Foreign outflow shock (% of current foreign SBN holdings exiting, `0%` → `50%`)
  - Domestic absorption rule (`Proportional to domestic shares`, `BI-heavy backstop (70% BI / 30% domestic)`, `Banks-heavy absorption (70% Banks / 30% other domestic)`)
- **What updates (outputs):**
  - Post-shock holdings (`Rp T`) and ownership shares (`%`) across all 7 holder buckets
  - Implied `BI + Banks` combined concentration `%` and holder HHI before vs after shock
  - Required domestic absorption (`Rp T`) benchmarked against historical peak annual net buying by BI and Banks
- **Frozen files it reads:** `data/frozen/ownership_latest.csv`, `data/frozen/annual_flows.csv`, `data/frozen/ownership_monthly.csv`

## Story (narrative piece)
- **Hook / opening scene:** Contrast the early-2019 sovereign bond market — when foreign investors held nearly two-fifths of tradable rupiah SBN — with November 2026, when the entire market is roughly three times larger and foreign ownership sits near 13%.
- **Tension:** Common wisdom assumes fewer foreign bondholders automatically makes Indonesia's bond market safer and less fragile.
- **Turn (what the data reveals):** The exit of foreign share was not absorbed evenly across private long-term savings; Bank Indonesia and domestic banks now dominate marginal absorption, while the remaining foreign base has shortened its maturity profile and banks faced competition from SRBI.
- **Landing (so what):** Lower foreign share dampened one kind of FX-driven fire-sale risk, but replaced it with domestic balance-sheet concentration and policy-transmission sensitivity.

## Case study (practitioner piece)
- **Context:** Sovereign debt management, domestic bank treasury desks, and fixed-income risk teams evaluating market depth and absorption capacity in Indonesia's Rp ~7,000 T tradable SBN market.
- **Problem:** Headline foreign-ownership decline masks two structural risks: holder concentration (BI + Banks share and HHI) and shifting marginal-buyer behavior across SBN, Reverse Repo SBN, and SRBI.
- **Approach:** Reconstruct the full daily 2019–2026 SBN ownership panel (distinguishing BI net vs gross and monetary-ops repo), decompose annual nominal growth by holder, extract foreign maturity mix, compute concentration indices, and test weekly/monthly co-movement of foreign SBN flows against USD/IDR and bank SBN share against SRBI outstanding.
- **Key results (with numbers):**
  - Tradable SBN tripled from `Rp 2,368.5 T` (`2019-01-02`) to `Rp 7,118.8 T` (`2026-11-30`), diluting foreign share from `39.4%` peak (`2019-07-17`) to `13.2%` (`Rp 943.2 T`, `+Rp 49.7 T` vs Jan 2019).
  - BI (net) rose from `7.6%` to `24.8%` (`Rp 1,762.7 T`, peak `30.2%` in Jun 2026); `BI + Banks = 44.0%`; `BI + Banks + Ins&Pen = 64.3%`; 7-bucket HHI fell from `2,403` to `1,768`.
  - Foreign `<=5Y` maturity share rose from `32.1%` to `43.5%` (`2022-01` → `2026-11`, `+2.36 pp/yr`, $p < 10^{-7}$), while `>10Y` fell from `29.5%` to `15.1%` (`-2.55 pp/yr`, $p < 10^{-17}$); foreign sovereign/CB share of foreign stock rose from `18.3%` to `32.5%`.
  - SRBI outstanding (`Rp 872.5 T` at cutoff, peak `Rp 1,096.9 T`) correlated at `r = -0.963` with bank SBN share and `r = -0.609` in monthly first differences ($\Delta\text{SRBI}$ vs $\Delta\text{Banks SBN}$, $p = 3.8 \times 10^{-5}$).
  - Monthly USD/IDR co-movement with foreign SBN flows attenuated from `r = -0.669` (`R² = 0.447`, 2019–2021) to `r = -0.280` (`R² = 0.078`, 2022–2026; weekly `r = -0.086`, $p = 0.173$).
- **What a desk / treasury team should do:** Monitor BI gross-vs-net gap, bank SBN+SRBI combined duration/liquidity allocation, foreign `<5Y` roll-off concentration, and stress absorption capacity against historical annual absorption ceilings.

## Checklist
- [x] `pull.py` run, raw files saved
- [x] `build.py` → frozen data + manifest; `just check 2026-12-31-who-owns-sbn` passes
- [x] simulator works on frozen data, mobile-friendly
- [x] story drafted (800–1,500 words, 3 Plotly charts)
- [x] case study drafted (1,500–3,000 words, 5 Plotly charts, 5 limitations, "what would change my view")
- [x] `index.qmd` updated with real numbers and launch dates (`2026-12-31` / `2027-01-02`)
- [x] hero image `figures/hero.png` generated (1200×630)
- [x] `ruff check` and `quarto render` pass cleanly
