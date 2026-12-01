# Data source recon log

Fill this in during Phase 0.5 (plan section 3). A source is **GO** only once a raw file has been downloaded and parsed.

| # | Source | URL / access | Format | History depth | Blockers | Fallback | Status | Studies |
|---|---|---|---|---|---|---|---|---|
| S1 | IDX stock summary | | | | | | TODO | 1, 4, 7, 10, 12 |
| S2 | IDX new listings / e-IPO | | | | | | TODO | 1 |
| S3 | Prospectus / KSEI float at listing | | | | manual extraction | | TODO | 1 |
| S4 | IDX announcements (UMA, suspension, special board, index changes) | | | | | | TODO | 1, 10, 12 |
| S5 | IHSG + IDX-IC sector indices | | | | | | TODO | 4, 14 |
| S6 | DJPPR SBN ownership | | | | | | TODO | 5 |
| S7 | DJPPR SUN/SBSN auction results | | | | | | TODO | 8 |
| S8 | BI SRBI auction results | | | | | | TODO | 2 |
| S9 | BI Rate history | | | | | | TODO | 2, 11 |
| S10 | PHEI IGSYC / ICBYC | | | | access? | DJPPR/BI benchmark yields | TODO | 2, 11, 13, 14 |
| S11 | US Treasury par yield curve | home.treasury.gov CSV | CSV | | | FRED | TODO | 11 |
| S12 | BPS CPI | | | | API key? | | TODO | 11 |
| S13 | USD/IDR JISDOR | | | | | | TODO | 2, 5, 7 |
| S14 | Bybit v5 public | api.bybit.com | JSON | | rate limits | | TODO | 3, 6 |
| S15 | Binance USDⓈ-M public | fapi.binance.com | JSON | | geo-block? | | TODO | 3, 6 |
| S16 | Exchange proof-of-reserves | | | | comparability | | TODO | 9 |
| S17 | Retail SBN terms, LPS rate, tax rates | | | | verify current tax rates | | TODO | 15 |
| S18 | MSCI index review announcements | | | | | | TODO | 12 |
| S19 | IHSG valuation (P/E, DY) | | | | | | TODO | 14 |
