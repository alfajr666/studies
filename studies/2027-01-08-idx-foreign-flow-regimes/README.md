# Foreign Flow Regimes on the IDX

Study slug: `2027-01-08-idx-foreign-flow-regimes` · Category: `stocks`

## Question
Are there identifiable foreign-flow regimes in IDX equities, and how do they line up with rupiah moves, domestic SBN/SRBI flows, and forward index returns?

## Why it matters (role signal)
*Risk and treasury.* Cross-asset flow reading is how risk desks anticipate liquidity stress, FX pressure, and sovereign/equity correlation spikes—while separating persistent regime shifts from one-off block crossings.

## Hypotheses
- **H1 (Persistence & regimes):** Monthly split-adjusted foreign net equity flows are persistent and cluster into identifiable regimes (2-state and 3-state Markov-switching models and explicit rolling-flow thresholds).
- **H2 (Cross-asset alignment):** Equity outflow regimes coincide with rupiah depreciation (`ΔUSD/IDR > 0`), foreign SBN outflows (DJPPR), and shifts in foreign SRBI/BOP portfolio flows.
- **H3 (Concentration):** Foreign equity flow is structurally concentrated—a small handful of large-cap names (led by big banks) carry most of the gross and net flow each month.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| KSEI Monthly Ownership (`BalanceposEfek`) | `https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek` | 72 monthly ZIPs | `2020-12-30` → `2026-11-30` (71 flow months) |
| KSEI Static Metadata (`StatisEfek`) | `https://www.ksei.co.id/id/publikasi/data-dan-statistik/statik-efek` | 72 monthly ZIPs | `2020-12-30` → `2026-11-30` |
| DJPPR SBN Ownership (Non-Resident) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=kepemilikansbndomestikyangdapatdiperdagangkan` | 5 annual XLSXs + 23 PDFs | `2020-12` → `2026-11` |
| BI Monetary Operations Position (SRBI) | `https://www.bi.go.id/id/fungsi-utama/moneter/operasi-moneter/Documents/Posisi-Operasi-Moneter%20-%2001122026.zip` | Daily XLSX in ZIP | `2021-01` → `2026-11` |
| BI SEKI Table V.7 (BOP Portfolio) | `https://www.bi.go.id/SEKI/tabel/TABEL5_7.pdf` | Quarterly PDF | `2021-Q1` → `2026-Q3` |
| Yahoo Finance IHSG (`^JKSE`) | `https://query1.finance.yahoo.com/v8/finance/chart/%5EJKSE` | Daily JSON | `2020-12-01` → `2026-11-30` |
| Frankfurter FX (`USD/IDR`, S13 fallback) | `https://api.frankfurter.app/2020-12-01..2026-11-30?from=USD&to=IDR` | Daily JSON | `2020-12-01` → `2026-11-30` |

Cutoff: `2026-11-30` · Window: `2021-01-01` → `2026-11-30` (71 monthly flow periods from `2020-12-30` baseline).

*Note on S1:* Daily IDX broker flow (`idx.co.id`) is Cloudflare-blocked; per workspace policy, Study 7 uses official KSEI split-adjusted monthly equity foreign flows $\Delta(\text{foreign\_total}_i / \text{sec\_num}_i) \times \text{mcap}_{i,t}$ covering 100% of listed IDX equities.

## Simulator
- **What the reader controls (inputs):** Rolling flow window (`1M`, `3M`, `6M`) and regime threshold (`Rp T`, symmetric ± band defining `Inflow / Neutral / Outflow`).
- **What updates (outputs):** Shaded cumulative foreign equity flow timeline, empirical regime transition matrix & average duration, per-regime USD/IDR move & SBN flow alignment, and forward 1M/3M IHSG return distributions.
- **Frozen files it reads:** `data/frozen/monthly_flows.csv`

## Story (narrative piece)
- Title: *"Following the foreign money out of Jakarta, and back"* (`800–1,500` words, 2–3 Plotly charts)
- Narrative arc: How foreign money rotates in and out of Jakarta in multi-month waves, why a handful of blue chips carry the tide, and how equity flows interact with bonds and the rupiah.

## Case study (practitioner piece)
- Title: *"Flow regimes as a cross-asset risk input"* (`1,500–3,000` words, 5 Plotly charts per spec 7.7)
- Practitioner structure: Markov-switching vs threshold regime detection, transition matrix & duration, concentration HHI/Top-10 share, cross-asset equity/SBN/SRBI/USD-IDR alignment, forward IHSG returns with Newey-West/bootstrap CIs and explicit anti-timing caution, ≥3 concrete limitations, "What would change my view", disclaimer.

## Checklist
- [x] `pull.py` run, raw files saved
- [x] `build.py` → frozen data + manifest; `just check 2027-01-08-idx-foreign-flow-regimes` passes
- [x] simulator works on frozen data, mobile-friendly
- [x] story drafted
- [x] case study drafted
- [x] limitations + "what would change my view" in case study
- [x] hero image 1200×630
- [x] `uv run ruff check` & `quarto render` pass cleanly
