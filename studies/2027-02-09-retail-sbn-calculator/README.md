# Retail SBN After-Tax Calculator

Study slug: `2027-02-09-retail-sbn-calculator` · Category: `bonds`

## Question
After Indonesian statutory withholding taxes and fund fees, how do retail SBN (`ORI`, `SR`, `SBR`, `ST`) returns compare with bank time deposits within the LPS guarantee cap and with holding tradable SBN or SRBI through a mutual fund?

## Why it matters (role signal)
*Treasury, wealth structuring, and retail fixed-income market design.* Comparing retail sovereign instruments against insured bank deposits and mutual funds requires combining statutory tax incidence (`PP No. 91/2021` vs `PP No. 131/2000` / `PP No. 123/2015` vs `UU PPh` / `UU HPP`), deposit insurance ceilings (`LPS` rate and Rp 2B/bank caps), floating-with-floor coupon convexity, and liquidity/duration trade-offs.

## Hypotheses
- H1: Statutory tax asymmetry (`10%` final PPh on SBN coupons vs `20%` final PPh on bank deposits > Rp 7.5M) creates a mechanical `1.125×` gross-rate hurdle—meaning an LPS-insured commercial bank deposit (`4.25%` cap as of `1 Dec 2026`, `3.40%` net) trails late-2026 retail SBN offerings (`ORI030`, `SR025`, `SBR015`, `ST017`, `6.08%–6.48%` net) by `~268–308 bps` after tax.
- H2: Floating-with-floor instruments (`SBR`/`ST`) delivered asymmetric upside in 2026 when BI Rate rose from `4.75%` (`Nov 2025`) to `5.75%` (`mid-2026`) and `6.00%` (`18 Nov 2026`), lifting `ST016` coupons by `+100 bps` (`Aug 2026`) while protecting earlier `2024–2025` cohorts via their launch floors.
- H3: A fixed-income mutual fund (`RDPT`) enjoys `0%` investor-level redemption tax (`UU PPh Art. 4(3)(i)`), yet still bears `10%` final tax on underlying bond coupons inside the fund plus `~0.75%–1.25%` annual TER—leaving steady-state net carry below direct primary-market retail SBN unless duration/term premium compensates for mark-to-market volatility.

## Data
| Source | URL | Format | Window |
|---|---|---|---|
| DJPPR Retail SBN pages (`sbnritel`, `obligasinegararitel`, `sukukritel`, `savingsbondritel`, `sukuktabungan`) | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=...` | JSON + PDF | 2024–2026 series (`ORI025–030`, `SR020–025`, `SBR013–015`, `ST012–017`) |
| DJPPR Retail SBN press releases & coupon resets | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=siaranpers` | JSON | Jan 2024 – Nov 2026 |
| LPS Guarantee Rates (`PENG-9/DSPB/2026`, `PENG-10/DSPB/2026`) | `https://lps.go.id/` | HTML + PDF | Effective `2026-12-01` – `2027-01-31` |
| Bank Indonesia Policy Rate (`BI-Rate`) | `https://www.bi.go.id/en/statistik/indikator/bi-rate.aspx` | HTML (`HiddenFieldChartData`) | `2016-04-21` – `2026-11-18` (window `2023-01-01` → `2026-12-01`) |
| Bank Indonesia SRBI Latest Auction | `https://www.bi.go.id/id/publikasi/lelang/operasi-moneter/default.aspx` | HTML | `2026-11-20` auction |
| DJPPR SUN & SBSN Benchmark Daily Quotes | `https://api-djppr.kemenkeu.go.id/web/api/v1/page?url=daftarkuotasihargasbnseribenchmarkmingguan` | PDF | Through `2026-11-27` |
| PHEI IGSYC & Benchmark Snapshot (cross-check) | `https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil` | HTML | Latest live snapshot |

Cutoff (terms as of): `2026-12-01` · Window: `2023-01-01 → 2026-12-01` · Timezone: `Asia/Jakarta`

## Simulator
- **What the reader controls (inputs):**
  - Investment principal (`Rp 1M` → `Rp 5B`, default `Rp 100M`)
  - Preset 2024–2026 Retail SBN series selector (loaded from `retail_sbn_series.csv`) + custom coupon/tenor/floating override
  - Bank time deposit gross rate (`2.00%–7.50%`, default `4.25%` LPS Bank Umum cap) with live LPS cap (`4.25%` Bank Umum / `6.50%` BPR / `Rp 2B`) badge
  - Fixed-income / money-market fund gross yield (`4.00%–9.00%`) & annual expense ratio (`TER %`, `0.00%–2.50%`)
  - BI Rate shock (`-150 bps` to `+150 bps` around `6.00%`)
  - Statutory tax rate overrides (`10%` SBN, `20%` Deposit, `10%` Fund-level bond tax, `0%` Investor redemption tax)
- **What updates (outputs):**
  - Net annualized after-tax yield (%), monthly net cashflow (Rp), total net Rp profit over tenor, and breakeven gross bank deposit rate
  - Net return comparison bars + cumulative net IDR growth over tenor + BI-rate shock sensitivity curve (`-150` to `+150 bps`)
- **Frozen files it reads:** `data/frozen/retail_sbn_series.csv`, `data/frozen/rate_benchmarks.csv`, `data/frozen/tax_rules.csv`, `data/frozen/bi_rate_history.csv`

## Story (narrative piece)
- Hook / opening scene: On `1 Dec 2026`, Indonesia's deposit insurer (`LPS`) set the commercial-bank IDR guarantee cap at `4.25%` (`3.40%` after `20%` tax) — on the exact same week retail investors could lock in `6.95%–7.05%` floating-with-floor on `ST017` (`6.26%–6.35%` after `10%` tax).
- Tension: Why savers still anchor on headline deposit rates ("4.25% vs 6.95% looks like 270 bps, not 286 bps, and promo deposits at 6.00% look close until tax and LPS rules hit").
- Turn (what the data reveals): The `1.125×` statutory tax wedge + `BI-Rate` floor convexity in `2025–2026` (`ST016` jumping `+100 bps` to `7.05%/7.25%` in Aug 2026, while `ST015` stayed protected at its floor during the late-2025 rate trough).
- Landing (so what): How ordinary savers can compare net yield, liquidity lock-up (`ORI/SR` vs `SBR/ST` early redemption vs `RDPT`), and LPS insurance limits without guesswork.

## Case study (practitioner piece)
- Context: Retail fixed-income landscape in Indonesia at `2026-12-01` (`BI-Rate 6.00%`, `LPS 4.25% / 6.50%`, `ST017` offering closing `2 Dec 2026`, `2Y/5Y SBN 6.93%/7.54%`, `12M SRBI 6.84%`).
- Problem: Headline yield comparisons across retail SBN, bank deposits, and fixed-income/money-market funds distort true after-tax, after-fee, risk-adjusted returns.
- Approach: Parse all 2024–2026 DJPPR retail SBN issuances (`40` tranches across `20` offerings), apply exact statutory tax incidence (`PP 91/2021`, `PP 131/2000` jo. `PP 123/2015`, `UU PPh Art. 4(3)(i)` / `UU HPP`), model quarterly floating-with-floor resets across the 2023–2026 BI Rate cycle, and map liquidity/LPS/duration trade-offs.
- Key results (with numbers): Exact `1.125×` breakeven deposit multiplier (`ST017T2` floor `6.95%` requires `7.82%` gross bank deposit; pro-forma `7.20%` at `6.00%` BI Rate requires `8.10%`), net pickup of `+286 bps` (`floor`) to `+308 bps` (`pro-forma`) over LPS-insured Bank Umum deposits, and `~60–85 bps` annual fee drag on typical `1.00%` TER bond funds vs direct primary retail SBN.
- What a treasury / wealth desk should do: Frame product comparisons on post-tax, post-TER, LPS-adjusted net yield and explicitly separate duration/mark-to-market risk from early-redemption liquidity.

## Checklist
- [x] Spec filled in `README.md`
- [x] `pull.py` run, raw files saved
- [x] `build.py` → frozen data + manifest; `just check 2027-02-09-retail-sbn-calculator` passes
- [x] `simulator.qmd` works on frozen data, mobile-friendly
- [x] `story.qmd` drafted
- [x] `case-study.qmd` drafted
- [x] `index.qmd` updated
- [x] Hero image 1200×630 exported
- [x] `ruff check` and `quarto render` pass cleanly
