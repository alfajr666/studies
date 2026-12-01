# Quant Snapshot Studies — Master Plan

**Owner:** Fajar (Delomite)
**Plan date:** 1 Dec 2026
**Format:** Standalone research posts, each frozen at a stated data cutoff, hosted on GitHub Pages
**Cadence:** One post every 2–4 days (2 days for light posts, 4 days for heavy ones)
**Run:** 15 studies (simulator + story + case study each), 15 Dec 2026 → 11 Feb 2027

> **Format update (2 Dec 2026): one simulator + two posts per study.**
> Every study now ships as three pieces under `studies/<slug>/`:
> - **Simulator** (`simulator.qmd`): an interactive page on GitHub Pages using Observable JS. It runs in the browser on the study's frozen CSVs, with no server.
> - **Story** (`story.qmd`): narrative, 800–1,500 words, for general readers. Cross-post to delomite.com.
> - **Case study** (`case-study.qmd`): structured practitioner write-up, 1,500–3,000 words, for hiring managers and desks.
>
> Default rhythm: **simulator + story on day D, case study on D+2, next study on D+4.** That gives one piece every ~2 days. The full run of 15 studies takes **15 Dec 2026 → 11 Feb 2027**. Sections 6 and 6A below replace the earlier calendar. The repo README is the authoritative scaffold reference; section 2's tree is superseded by `studies/<slug>/`.

---

## Table of contents

1. [Principles](#1-principles)
2. [Phase 0 — Scaffold (do this first)](#2-phase-0--scaffold-do-this-first)
3. [Phase 0.5 — Data source recon](#3-phase-05--data-source-recon)
4. [Editorial standard (every post)](#4-editorial-standard-every-post)
5. [Per-post workflow and buffer rule](#5-per-post-workflow-and-buffer-rule)
6. [Publishing calendar](#6-publishing-calendar)
7. [Post specifications (15)](#7-post-specifications)
8. [Cross-posting to delomite.com](#8-cross-posting-to-delomitecom)
9. [Risk register](#9-risk-register)
10. [Definition of done](#10-definition-of-done)
11. [Execution notes for coding agents](#11-execution-notes-for-coding-agents)
12. [Appendix](#12-appendix)

---

## 1. Principles

- **Snapshots, not dashboards.** Every post states its data cutoff in the title block, and its data is frozen in the repo. Nothing auto-refreshes and nothing goes stale silently.
- **Standalone.** Each post must make sense to a reader who lands on it from search. Link related posts, but never depend on them.
- **Reproducible.** Frozen data, the code and a manifest with source URLs and hashes are enough for anyone to rerun the post and get the same charts.
- **Honest.** Every post has a limitations section and a "what would change my view" section. Null results get published.
- **Role signal.** Every post should show at least one of exchange ops, BD/listings, risk or treasury thinking. The "Why this matters" line in each spec says which.
- **Zero-maintenance hosting.** Render locally and publish with `quarto publish gh-pages`. No scheduled GitHub Actions, so there's no Actions-minutes dependency.

---

## 2. Phase 0 — Scaffold (do this first)

**Window:** Wed 2 Dec – Sun 6 Dec 2026
**Exit criteria:** A placeholder "hello" post is live at the final URL with the Delomite theme, cutoff badge, data download and manifest working end to end.

### 2.1 Repository and URL

| Item | Decision |
|---|---|
| Repo | `alfajr666/studies` (public) |
| Default URL | `https://alfajr666.github.io/studies/` |
| Custom domain (recommended) | `research.delomite.com`. Add a CNAME record pointing to `alfajr666.github.io` in Cloudflare and keep it **DNS-only (grey cloud)** until GitHub issues the TLS cert, then optionally proxy it |
| Publish branch | `gh-pages`, written by `quarto publish gh-pages` |
| Source branch | `main` |
| License | Code under MIT. Data stays under each source's own terms. Write-ups under CC BY 4.0 |

### 2.2 Toolchain

| Layer | Choice | Why |
|---|---|---|
| Python | 3.12, managed with `uv` | Fast, lockfile, reproducible |
| Dataframes | Polars (+ pyarrow for parquet) | Matches your existing stack |
| Stats | numpy, scipy, statsmodels | Regressions, event studies, tests |
| Charts | Plotly (interactive HTML) with a custom Delomite template | Hover and zoom on static pages |
| Static site | Quarto website | `.qmd` = Markdown + code, with `freeze` caching |
| Scraping | httpx, selectolax, pdfplumber, openpyxl | Covers DJPPR/BI/IDX HTML, PDF and XLSX |
| Task runner | `just` (or `make`) | One-line commands per step |
| Lint | ruff | Fast |

### 2.3 Directory layout

```
studies/
├── _quarto.yml
├── index.qmd                  # home: post list, newest first
├── about.qmd                  # who, why, methodology standards, disclaimer
├── styles/
│   ├── delomite.scss          # theme tokens
│   └── plotly_delomite.py     # chart template (imported via qlib)
├── _partials/
│   ├── cutoff-badge.html
│   └── disclaimer.md
├── _template/                 # copied for every new post
│   ├── index.qmd
│   ├── pull.py
│   ├── build.py
│   └── README.md
├── src/qlib/                  # shared library
│   ├── __init__.py
│   ├── freeze.py              # write frozen parquet + manifest
│   ├── manifest.py            # schema, hashing, validation
│   ├── io_sources.py          # fetch helpers (retry, cache, UA)
│   ├── idx.py                 # IDX parsers (stock summary, announcements)
│   ├── djppr.py               # DJPPR ownership + auction parsers
│   ├── bi.py                  # BI SRBI auction parsers
│   ├── phei.py                # PHEI curve loaders
│   ├── crypto.py              # Bybit/Binance public endpoints
│   ├── stats.py               # event-study, Amihud, NS fit, bootstrap
│   ├── calendar.py            # IDX trading days, holidays
│   └── charts.py              # theme, formatters, annotation helpers
├── posts/
│   └── 2026-12-15-ipo-free-float/
│       ├── index.qmd
│       ├── pull.py            # raw → data/raw (gitignored)
│       ├── build.py           # raw → data/frozen + manifest
│       ├── data/
│       │   ├── raw/           # gitignored
│       │   └── frozen/        # committed: *.parquet, *.csv, manifest.json
│       └── figures/           # optional static exports for social
├── _freeze/                   # Quarto execution cache — COMMIT this
├── tests/
│   └── test_manifest.py
├── pyproject.toml
├── uv.lock
├── justfile
├── .gitignore
└── README.md
```

### 2.4 Key scaffold files

#### `_quarto.yml`

```yaml
project:
  type: website
  output-dir: _site

website:
  title: "Delomite Research"
  site-url: "https://research.delomite.com"
  description: "Snapshot quant studies on crypto market structure, Indonesian bonds and IDX equities."
  navbar:
    left:
      - href: index.qmd
        text: Studies
      - href: about.qmd
        text: Method & About
    right:
      - icon: github
        href: https://github.com/alfajr666/studies
      - text: "delomite.com"
        href: https://delomite.com
  page-footer:
    center: "Not investment advice. Data frozen at each post's stated cutoff."
  open-graph: true
  twitter-card: true

format:
  html:
    theme:
      dark: [darkly, styles/delomite.scss]
    mainfont: "IBM Plex Sans"
    monofont: "IBM Plex Mono"
    toc: true
    toc-depth: 2
    code-fold: true
    code-summary: "Show code"
    code-tools: true
    smooth-scroll: true
    link-external-newwindow: true
    include-in-header:
      text: |
        <link rel="preconnect" href="https://fonts.googleapis.com">
        <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">

execute:
  freeze: auto        # results cached in _freeze/, re-run only when source changes
  echo: false
  warning: false
```

#### `styles/delomite.scss`

```scss
/*-- scss:defaults --*/
$body-bg: #0e0e10;
$body-color: #e6e6e6;
$primary: #d4a843;          // Delomite gold
$link-color: #d4a843;
$font-family-monospace: "IBM Plex Mono", monospace;
$headings-font-family: "IBM Plex Mono", monospace;
$border-color: #2a2a2e;

/*-- scss:rules --*/
.cutoff-badge {
  display: inline-block;
  font-family: "IBM Plex Mono", monospace;
  font-size: 0.85rem;
  padding: 0.2rem 0.6rem;
  border: 1px solid $primary;
  color: $primary;
  border-radius: 3px;
  margin-bottom: 1rem;
}
.key-finding {
  border-left: 3px solid $primary;
  padding: 0.6rem 1rem;
  background: #16161a;
  margin: 1.2rem 0;
}
```

#### `pyproject.toml`

```toml
[project]
name = "studies"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "polars>=1.0",
  "pyarrow",
  "numpy",
  "scipy",
  "statsmodels",
  "plotly>=5.20",
  "httpx",
  "selectolax",
  "pdfplumber",
  "openpyxl",
  "jupyter",
  "pydantic>=2",
  "tenacity",
]

[tool.uv]
dev-dependencies = ["ruff", "pytest"]

[tool.setuptools.packages.find]
where = ["src"]
```

#### `justfile`

```make
# create a new post from template: just new 2026-12-15-ipo-free-float
new slug:
    cp -r _template posts/{{slug}}
    mkdir -p posts/{{slug}}/data/raw posts/{{slug}}/data/frozen posts/{{slug}}/figures
    @echo "Created posts/{{slug}}"

pull slug:
    uv run python posts/{{slug}}/pull.py

build slug:
    uv run python posts/{{slug}}/build.py

check slug:
    uv run python -m qlib.manifest validate posts/{{slug}}/data/frozen/manifest.json

preview:
    quarto preview

render:
    quarto render

publish slug:
    just check {{slug}}
    quarto publish gh-pages --no-prompt
    git tag post/{{slug}}/v1 && git push --tags
```

#### `src/qlib/manifest.py` (schema)

```python
from datetime import datetime, date
from pydantic import BaseModel, HttpUrl
import hashlib, json, sys
from pathlib import Path

class SourceEntry(BaseModel):
    name: str                 # "DJPPR SBN ownership"
    url: HttpUrl | str
    retrieved_at: datetime    # UTC
    terms_note: str = ""      # licence / ToS reminder

class FileEntry(BaseModel):
    path: str                 # relative to data/frozen
    sha256: str
    rows: int
    columns: list[str]

class Manifest(BaseModel):
    post_slug: str
    data_cutoff: date         # last observation date included
    window_start: date
    window_end: date
    timezone: str = "Asia/Jakarta"
    sources: list[SourceEntry]
    files: list[FileEntry]
    notes: str = ""

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def validate(manifest_path: str) -> None:
    mp = Path(manifest_path)
    m = Manifest.model_validate_json(mp.read_text())
    for fe in m.files:
        actual = sha256_file(mp.parent / fe.path)
        if actual != fe.sha256:
            sys.exit(f"Hash mismatch: {fe.path}")
    if m.window_end > m.data_cutoff:
        sys.exit("window_end after data_cutoff")
    print(f"OK: {m.post_slug} cutoff {m.data_cutoff}")

if __name__ == "__main__":
    if sys.argv[1] == "validate":
        validate(sys.argv[2])
```

#### `src/qlib/freeze.py` (contract)

```python
# freeze(df, name, post_dir, manifest) ->
#   writes data/frozen/{name}.parquet AND {name}.csv (csv for readers without parquet)
#   appends FileEntry(sha256, rows, columns) to manifest
# finalize(manifest, post_dir) -> writes data/frozen/manifest.json
# Rule: build.py must never touch the network; only pull.py does.
```

#### `_template/index.qmd`

```markdown
---
title: "TITLE"
subtitle: "One-sentence question this post answers"
date: 2026-12-15
categories: [stocks]          # crypto | bonds | stocks
description: "≤160 chars for SEO and social cards"
image: figures/hero.png
params:
  cutoff: "2026-11-30"
  window: "2021-01-01 → 2026-11-30"
---

<span class="cutoff-badge">Data as of {{< meta params.cutoff >}} · Window {{< meta params.window >}}</span>

::: {.key-finding}
**TL;DR** — Three bullet findings, each with a number.
:::

## The question

## Why it matters

## Data

Sources, window, universe, exclusions. Link to the frozen files and `manifest.json`.

## Method

## Findings

## Limitations

## What would change my view

## Reproduce this

```bash
git clone https://github.com/alfajr666/studies && cd studies
uv sync
just build POST_SLUG && quarto render posts/POST_SLUG/index.qmd
```

{{< include /_partials/disclaimer.md >}}
```

#### `_partials/disclaimer.md`

```markdown
---
*Research and education only. Not investment advice or an offer to buy or sell any security or digital asset. Data is from public sources as of the stated cutoff and may contain errors; check primary sources before relying on any figure. Views are the author's own and not those of any current or former employer.*
```

#### `.gitignore`

```
.venv/
_site/
**/data/raw/
.quarto/
__pycache__/
*.ipynb_checkpoints
```

### 2.5 Shared library functions to build in Phase 0

| Function | Used by posts |
|---|---|
| `charts.apply_theme(fig)`, `charts.pct_axis`, `charts.annotate_event` | all |
| `calendar.idx_trading_days(start, end)` (with IDX holidays) | 1, 4, 7, 10, 12 |
| `stats.event_study(returns, events, window=(-5, 20), benchmark)` → CAR, BHAR, t-stats | 1, 4, 12 |
| `stats.amihud(ret, value_traded)` | 1, 6, 10 |
| `stats.nelson_siegel_fit(tenors, yields)` (+ Svensson optional) | 11, 13 |
| `stats.bootstrap_ci(x, stat, n=5000)` | all |
| `io_sources.get(url, cache=True)` with retry, polite UA and on-disk cache | all |
| `idx.parse_stock_summary(file)` → daily OHLC, value, freq, foreign buy/sell | 1, 4, 7, 10, 12, 14 |
| `djppr.parse_ownership(xlsx)`, `djppr.parse_auction(pdf/html)` | 5, 8 |
| `bi.parse_srbi_auction(html)` | 2 |
| `phei.load_curve(file)` | 2, 11, 13, 14 |
| `crypto.bybit_funding(sym)`, `crypto.binance_funding(sym)`, `crypto.orderbook_snapshot(venue, sym, depth)` | 3, 6 |

### 2.6 Phase 0 tasks

- [ ] Create public repo `alfajr666/studies`, add MIT license and README
- [ ] `uv init`, add dependencies, commit `uv.lock`
- [ ] Add `_quarto.yml`, theme SCSS, partials, template
- [ ] Build `qlib`: manifest, freeze, charts theme, io_sources first; the rest as the first posts need them
- [ ] Add `tests/test_manifest.py` (hash round-trip, cutoff validation)
- [ ] Write `about.qmd`: who you are, methodology standards (snapshot, reproducible, limitations), disclaimer, contact
- [ ] Hello post: tiny dataset → freeze → chart → render
- [ ] `quarto publish gh-pages`; enable Pages on the `gh-pages` branch
- [ ] Custom domain `research.delomite.com` (CNAME file + Cloudflare DNS), then enforce HTTPS
- [ ] Verify OG/Twitter cards render (hero image, description)
- [ ] Start the **orderbook collector** for post 6 now (see 7.6). It needs 14+ days of snapshots before 31 Dec

---

## 3. Phase 0.5 — Data source recon

**Window:** Thu 3 Dec – Mon 7 Dec 2026, in parallel with the scaffold.
**Goal:** Confirm every source is reachable, find out its format, and note any blockers before the calendar is locked. Record the results in `docs/data-sources.md` in the repo.

| # | Source | Expected format | Verify | Feeds posts |
|---|---|---|---|---|
| S1 | IDX stock summary (daily: OHLC, volume, value, frequency, foreign buy/sell) | XLSX/JSON from idx.co.id | Historic depth, bot blocking, column stability | 1, 4, 7, 10, 12 |
| S2 | IDX new listings / e-IPO (offer price, shares offered, oversubscription, underwriter) | HTML (idx.co.id, e-ipo.co.id) | Coverage back to 2021 | 1 |
| S3 | Prospectus / KSEI ownership for float % at listing | PDF / KSEI | Manual extraction effort per IPO | 1 |
| S4 | IDX announcements: UMA, suspensions, special monitoring board (Papan Pemantauan Khusus), index constituent changes | HTML/PDF | Searchable archive? | 1, 10, 12 |
| S5 | IDX sector indices (IDX-IC) and IHSG history | XLSX / price feed | Daily back to 2021 | 4, 14 |
| S6 | DJPPR SBN ownership by investor type, plus non-resident by maturity | XLSX/PDF via api-djppr media links | Weekly history, URL pattern | 5 |
| S7 | DJPPR SUN/SBSN auction results (incoming bids, awarded, WAY by series, target) | PDF/HTML | Archive back to 2023 | 8 |
| S8 | BI SRBI auction results (per auction, by tenor) | HTML pages on bi.go.id | Scrape pattern across 2023–2026 | 2 |
| S9 | BI Rate history | HTML/XLSX bi.go.id | — | 2, 11 |
| S10 | PHEI IGSYC (government curve) and ICBYC (corporate curve by rating) | phei.co.id downloads | Free access? Historic depth? **Fallback:** benchmark series yields from DJPPR/BI | 2, 11, 13, 14 |
| S11 | US Treasury daily par yield curve | CSV, home.treasury.gov | No key needed | 11 |
| S12 | BPS CPI (YoY) | BPS web/API | API key needed? | 11 |
| S13 | USD/IDR (JISDOR) | BI | — | 2, 5, 7 |
| S14 | Bybit v5 public: funding history, tickers, orderbook | REST JSON | Rate limits | 3, 6 |
| S15 | Binance USDⓈ-M public: fundingRate, premiumIndex, depth | REST JSON | Rate limits, geo-blocks from your IP | 3, 6 |
| S16 | Exchange proof-of-reserves (exchange PoR pages, DefiLlama CEX transparency) | HTML/JSON | Which exchanges publish usable data | 9 |
| S17 | Retail SBN terms (ORI/SR/ST/SBR coupons, tenors), LPS guarantee rate, tax rates | DJPPR/LPS/regulation | **Verify current tax rates** before publishing | 15 |
| S18 | MSCI index review announcements (Indonesia adds/deletes) | Press releases | Date archive | 12 |
| S19 | IHSG valuation (P/E, dividend yield) | IDX statistics / aggregated constituent fundamentals | Monthly history | 14 |

**Decision rule:** If a source fails recon, either swap in a fallback or move the post later in the calendar. Never ship a post on data you can't document in the manifest.

---

## 4. Editorial standard (every post)

### 4.1 Structure (fixed)

1. **Title + subtitle:** the subtitle is the question.
2. **Cutoff badge:** data as of a date, plus the window.
3. **TL;DR box:** 3 findings, each with a number.
4. **The question:** 1 paragraph.
5. **Why it matters:** who should care (exchanges, listings teams, treasury, investors). This is where the role signal goes.
6. **Data:** sources, universe, exclusions, links to frozen files.
7. **Method:** plain language first, formulas in a collapsible callout.
8. **Findings:** 4–7 charts, each with a one-line takeaway written as a sentence.
9. **Limitations:** at least 3 concrete ones.
10. **What would change my view.**
11. **Reproduce this:** commands.
12. **Disclaimer.**

### 4.2 Style rules

- English. Use IDR figures with "Rp ... T" for trillions and say whether amounts are nominal or market value.
- Every chart has a source line and its cutoff in the caption.
- No price targets and no buy/sell language. Present findings as patterns and probabilities.
- Name specific stocks only in aggregate tables or when they're factual examples. Avoid anything that reads like a recommendation.
- Length: 1,200–2,500 words. Heavy posts can run to 3,000.
- Hero image: one chart exported to PNG at 1200×630 for social cards.

### 4.3 Chart conventions

- Gold `#d4a843` for the primary series, then muted greys and one contrast color (teal `#4fb3bf`) for the secondary series.
- Percentages to 1 decimal place. Yields in % with bps for changes.
- Annotate key events (BI Rate decisions, the October 2026 sell-off, auction dates) with `charts.annotate_event`.
- Log scale only when it's stated in the title.

---

## 5. Per-post workflow and buffer rule

### 5.1 Workflow

| Step | Command / action | Output |
|---|---|---|
| 1. Create | `just new <slug>` | Post folder from template |
| 2. Spec | Fill the post's spec from section 7 into the README | Clear question + hypotheses |
| 3. Pull | `just pull <slug>` | `data/raw/` (gitignored) |
| 4. Build | `just build <slug>` | `data/frozen/*.parquet`, `*.csv`, `manifest.json` |
| 5. Analyze | Work in `index.qmd` cells | Charts, tables |
| 6. Write | Prose, TL;DR, limitations | Draft |
| 7. Check | `just check <slug>`, then a self-review against section 10 | Pass |
| 8. Publish | `just publish <slug>` on the scheduled date | Live + git tag `post/<slug>/v1` |
| 9. Distribute | delomite.com summary post (section 8), X/LinkedIn thread | Traffic |

### 5.2 Buffer rule

- **Always keep 2 finished posts ahead** (steps 1–7 done) of the next publish date.
- If the buffer drops to 0, push the calendar back rather than publish a rushed post.
- Batch the data work: do the pull and build for posts N+2 and N+3 together whenever they share sources (e.g. 2 and 11 both use PHEI; 7 and 10 both use the IDX stock summary).

### 5.3 Cutoff rule

- **IDX / bond posts drafted in December:** cutoff = 30 Nov 2026 (last full month).
- **IDX / bond posts drafted in January:** cutoff = 31 Dec 2026.
- **Crypto posts:** cutoff = the day of the data pull (UTC 00:00), stated precisely.
- **Calculator post (15):** "terms as of" date for coupons and tax rates.

---

## 6. Publishing calendar

Study launch = simulator + story. Case study follows 2 days later.

| # | Simulator + story | Case study | Asset | Study |
|---|---|---|---|---|
| 1 | Tue 15 Dec | Thu 17 Dec | Stocks | Free float at IPO |
| 2 | Sat 19 Dec | Mon 21 Dec | Bonds | SRBI vs SBN carry |
| 3 | Wed 23 Dec | Fri 25 Dec | Crypto | Funding & basis, Bybit vs Binance |
| 4 | Sun 27 Dec | Tue 29 Dec | Stocks | Anatomy of the 2026 JCI sell-off |
| 5 | Thu 31 Dec | Sat 02 Jan | Bonds | Who owns SBN now? |
| 6 | Mon 04 Jan | Wed 06 Jan | Crypto | Listing readiness scorecard |
| 7 | Fri 08 Jan | Sun 10 Jan | Stocks | Foreign flow regimes on the IDX |
| 8 | Tue 12 Jan | Thu 14 Jan | Bonds | SUN/SBSN auction demand |
| 9 | Sat 16 Jan | Mon 18 Jan | Crypto | Proof of reserves & withdrawal stress |
| 10 | Wed 20 Jan | Fri 22 Jan | Stocks | IDX liquidity & tradability scorecard |
| 11 | Sun 24 Jan | Tue 26 Jan | Bonds | INDOGB curve lab |
| 12 | Thu 28 Jan | Sat 30 Jan | Stocks | Index rebalancing event study |
| 13 | Mon 01 Feb | Wed 03 Feb | Bonds | Corporate credit spreads by rating |
| 14 | Fri 05 Feb | Sun 07 Feb | Cross | IHSG equity risk premium vs SBN |
| 15 | Tue 09 Feb | Thu 11 Feb | Bonds | Retail SBN after-tax calculator |

**Critical path**
- Study 1 needs the IPO float dataset (manual prospectus extraction). Start 3 Dec.
- Study 6 needs the orderbook collector running by 6 Dec (`just collect BTCUSDT ETHUSDT ...`).
- Keep the two-study buffer: before a study launches, the next two must be through `build` with their simulators working.

## 6A. Simulator, story and case-study angle per study

| # | Study | Simulator | Story angle | Case-study angle |
|---|---|---|---|---|
| 1 | Free float at IPO | IPO float explorer: pick float bucket, board and offer size → historical day-1 return, ARA streak and 180d drawdown distributions; lock-up window slider | The IPO that went limit-up for a week, and why the float made it possible | Float at listing as a listing-quality signal: what a listings desk should screen for |
| 2 | SRBI vs SBN carry | Carry calculator: instrument, tenor, holding period, USD/IDR move and hedge cost → IDR and USD return vs history | The year Bank Indonesia's own paper paid more than the government's | Reading SRBI auctions as a treasury desk: spread, demand and foreign flows |
| 3 | Funding & basis, Bybit vs Binance | Cross-venue carry simulator: symbol, capital, fee tier, entry threshold → net carry path over the frozen history | Two exchanges, one coin, two prices for leverage | Is cross-venue funding still harvestable after costs? |
| 4 | Anatomy of the 2026 JCI sell-off | Drawdown replay: sector or size bucket + entry date → path, max drawdown, days to recover | Five weeks that broke the JCI, told through the stocks that fell first | Stress-period decomposition: breadth, liquidity and flows as early warnings |
| 5 | Who owns SBN now? | Holder shock what-if: foreign outflow % → mechanical absorption by BI, banks and others at current shares | From 40% foreign to 13%: how Indonesia's bond market changed hands | Holder concentration as a market-depth risk for SBN |
| 6 | Listing readiness scorecard | Score your own weights: adjust metric weights and order size → leaderboard and tiers re-rank live | Volume says yes, the order book says no | A depth-based listing framework with published thresholds |
| 7 | Foreign flow regimes on the IDX | Regime explorer: threshold slider defines inflow/outflow regimes → FX and forward-return stats per regime | Following the foreign money out of Jakarta, and back | Flow regimes as a cross-asset risk input |
| 8 | SUN/SBSN auction demand | Auction stress dial: pick a period → bid-to-cover, awarded vs target and tail stats update | The auctions where the government didn't get what it asked for | Auction tails as an early funding-stress indicator |
| 9 | Proof of reserves & withdrawal stress | Bank-run stress tester: exchange, haircut schedule, outflow % → coverage ratio | What happens if 20% of customers withdraw on the same day? | An exchange liquidity coverage ratio built from public reserve data |
| 10 | IDX liquidity & tradability scorecard | Can I exit this position? Stock, position size, % of ADV → days to exit and square-root impact estimate | Most IDX stocks can't absorb a mid-size fund | Market quality scoring for an exchange: concentration, limits and flags |
| 11 | INDOGB curve lab | Curve builder: pick a date, shock level/slope/curvature → curve shape and bond portfolio P&L (duration + convexity) | How Indonesia's yield curve bent in 2026 | Level, slope, curvature: factor decomposition of the INDOGB curve |
| 12 | Index rebalancing event study | Rebalance replay: event type, entry and exit offsets → return distribution across past events | Getting into LQ45: is the bump real, and does it last? | Index-event liquidity demand from an exchange and market-maker view |
| 13 | Corporate credit spreads by rating | Spread pickup vs default: rating, tenor, recovery → breakeven annual default rate | What a BBB bond is really paying you for | Rating-bucket stress betas for IDR credit |
| 14 | IHSG equity risk premium vs SBN | ERP gauge: your P/E and SBN yield assumptions → ERP percentile and historical forward returns at that level | Stocks or bonds? What the spread between them says now | An ERP framework for Indonesian asset allocation |
| 15 | Retail SBN after-tax calculator | The calculator is the simulator: ORI/SR/ST vs deposits and funds, after tax | Should your savings go into ORI or a deposit? | After-tax yield comparison across retail fixed-income options |

---

## 7. Post specifications

Each spec lists: slug · question · why it matters · hypotheses · data · universe/window · method · charts · tables · limitations · effort · reuse.

---

### 7.1 Post 1 — Free float at IPO: does float size predict the pop and the crash?

- **Slug:** `2026-12-15-ipo-free-float`
- **Question:** Do IDX IPOs with a smaller float at listing have bigger first-day pops, longer ARA streaks and deeper drawdowns afterwards?
- **Why it matters:** *Listings/BD and exchange ops.* Float at listing is a design choice. If small floats reliably produce pump-then-dump paths, that's evidence for listing standards and for the 15% minimum public-shareholding reform. It builds on your free float trilogy by moving from compliance to IPO quality.
- **Hypotheses**
  - H1: Lower float % → higher day-1 return and longer consecutive-ARA streaks.
  - H2: Lower float % → larger peak-to-180d drawdown and more ARB streaks.
  - H3: Lower float % → worse liquidity (higher Amihud, lower turnover) after the first 30 days.
  - H4: Lower float % → higher likelihood of a UMA notice or a move to the special monitoring board within 12 months.
  - H5: Price and volume react more strongly at lock-up expiry for low-float IPOs.
- **Data:** S2 (offer details), S3 (float % at listing, lock-up dates), S1 (daily prices and value), S4 (UMA and board events), IHSG for the benchmark.
- **Universe/window:** All IDX IPOs from 1 Jan 2021 to 31 May 2026, so every name has ≥180 trading days of history before the 30 Nov 2026 cutoff. Exclude warrants-only listings, relistings and backdoor listings, and document each exclusion.
- **Method**
  - Float buckets: quintiles of float %, and also regulatory bands (<15%, 15–20%, 20–30%, >30%). Confirm the band edges against the rules.
  - Returns: day-1 (close vs offer), and 30/90/180-day BHAR vs IHSG.
  - ARA/ARB streak counts. Model the price-limit rules by regime, since auto-rejection limits changed over the window.
  - Cross-sectional OLS: `day1_ret ~ log(float%) + log(offer size) + oversubscription + board (Main/Development/Acceleration) + year FE + hot-market dummy`. Use robust SEs.
  - Logistic regression for P(UMA or special board within 12m).
  - Lock-up event study: CAR over (-5, +10) around unlock dates, split by float bucket.
  - Robustness: drop the top 1% of returns, run within boards, and use offer size as an alternative "float value" measure.
- **Charts (6):** day-1 return by float bucket (box) · ARA streak distribution by bucket · BHAR paths 0–180d by bucket · drawdown vs float % (scatter + LOWESS) · lock-up CAR by bucket · UMA/special-board incidence by bucket.
- **Tables:** sample construction waterfall · regression table · summary stats by bucket.
- **Limitations:** manual float extraction errors · survivorship (delisted IPOs need to be included) · ARA/ARB rule changes · oversubscription data gaps · small sample per year.
- **Effort:** Heavy, about 3–4 days. Most of it is building the IPO dataset.
- **Reuse:** IPO dataset → post 10 (liquidity scorecard), and later a possible 2027 post on underwriters.

---

### 7.2 Post 2 — SRBI vs SBN: where the carry went in 2026

- **Slug:** `2026-12-17-srbi-vs-sbn-carry`
- **Question:** How did SRBI auction yields move against SBN secondary yields and BI Rate through 2026, and did foreign holdings follow the spread?
- **Why it matters:** *Treasury and risk.* It shows you can read central bank liquidity tools, carry and foreign hot-money behavior, which is a treasury desk's daily job.
- **Hypotheses**
  - H1: The 12M SRBI premium over 1Y SBN widened in H1 2026 and compressed after the June peak.
  - H2: Changes in foreign SRBI holdings track that spread with a short lag.
  - H3: Rupiah weakness preceded the SRBI yield spikes.
- **Data:** S8 (every SRBI auction: tenor, incoming, awarded, weighted-average yield), S10 (1Y SBN yield) or a DJPPR fallback, S9 (BI Rate), S13 (JISDOR), BI monthly SRBI ownership data (foreign/bank/non-bank).
- **Window:** Sep 2023 (first SRBI) → 30 Nov 2026. 2026 is the focus.
- **Method**
  - Build an auction-level panel. Compute the SRBI–SBN spread at matched tenors (6M/9M/12M against interpolated SBN).
  - Bid-to-cover ratio and awarded-to-incoming ratio.
  - Lead-lag: cross-correlation of the spread vs Δ foreign SRBI holdings, and of ΔUSD/IDR vs the next auction's yield.
  - Mark BI Rate decisions and the changes in auction frequency (twice a week from Feb 2026, back to weekly later).
- **Charts (5):** SRBI 6/9/12M yields vs 1Y SBN vs BI Rate · spread with BI decision markers · bid-to-cover over time · foreign SRBI holdings vs spread · USD/IDR vs 12M SRBI yield.
- **Limitations:** matched-tenor interpolation · monthly ownership vs auction-level yields · cross-correlation isn't causation.
- **Effort:** Light, about 1.5 days.
- **Reuse:** SRBI panel → post 5. PHEI curve → posts 11, 13, 14.

---

### 7.3 Post 3 — Funding & basis: Bybit vs Binance

- **Slug:** `2026-12-19-funding-basis-bybit-binance`
- **Question:** How large and how persistent are funding-rate differences between Bybit and Binance on major perps, and what's left after costs?
- **Why it matters:** *Exchange ops and risk.* Funding shows positioning and venue microstructure. Cross-venue spreads after costs show you understand capital efficiency, which is your funding-arb bot experience presented as research without revealing the strategy.
- **Hypotheses**
  - H1: Funding is positively autocorrelated (regimes last days).
  - H2: The cross-venue funding spread is mean-reverting, with occasional large dislocations during volatility.
  - H3: Most of the naive spread is consumed by fees, slippage and capital lock-up.
- **Data:** S14, S15. Funding history (8h settlements), mark/index price for premium, and spot for basis.
- **Universe/window:** BTC, ETH, SOL, plus 3–5 liquid alts. Use the last 12 months to the pull date.
- **Method**
  - Annualize funding (`rate × 3 × 365`). Compute cross-venue spread, half-life (AR(1)), and percentiles.
  - Regime split by BTC realized vol tercile.
  - Cost model: taker/maker fees at the public VIP0 tier, an assumed slippage, and the capital split across two venues. Net carry = spread − costs.
  - Report how often the spread exceeds the cost threshold and how long those episodes last.
- **Charts (5):** annualized funding per venue (BTC, ETH) · cross-venue spread histogram · half-life by symbol · spread vs BTC vol regime · gross vs net carry waterfall.
- **Limitations:** VIP0 fees overstate costs for real desks · ignores borrow and transfer delays · funding formula differences between venues · survivorship in the alt choice.
- **Effort:** Light, about 1–1.5 days.
- **Reuse:** `crypto.py` endpoints → posts 6, 9.

---

### 7.4 Post 4 — Anatomy of the 2026 JCI sell-off and rebound

- **Slug:** `2026-12-23-jci-selloff-anatomy`
- **Question:** How deep, how broad and how fast was the 2026 drawdown, and which sectors and liquidity buckets led the recovery?
- **Why it matters:** *Risk.* Stress-period analysis is risk work: drawdown decomposition, breadth, liquidity dry-up and how halts or limits behaved.
- **Hypotheses**
  - H1: Breadth collapsed before the index trough (the % of stocks above their 50-day average led the index).
  - H2: Illiquid small caps fell further and recovered more slowly than LQ45 names.
  - H3: Foreign net selling clustered in large-cap banks, while domestic flows absorbed it.
  - H4: Days with many ARB hits showed volatility clustering (GARCH-type persistence).
- **Data:** S5 (IHSG and IDX-IC sectors), S1 (constituent prices, value, foreign flow), S4 (trading halts and special-board events, if any), S13.
- **Window:** 1 Jan 2026 → 30 Nov 2026. Define the drawdown window objectively as peak → trough → recovery to 50%.
- **Method**
  - Drawdown table: depth, days to trough, days to 50% recovery, for the index, each sector and size buckets.
  - Breadth: % above MA50, advance/decline line, daily count of ARB hits.
  - Liquidity: Amihud and turnover before, during and after, by size bucket.
  - Foreign flow decomposition by sector.
  - Optional: GARCH(1,1) on IHSG daily returns to show the volatility regime.
- **Charts (6):** IHSG with drawdown shading · sector drawdown bars · breadth vs index · ARB hit count per day · liquidity before/during/after · cumulative foreign flow by sector.
- **Limitations:** the event window is chosen with hindsight · halt data completeness · sector reclassification.
- **Effort:** Heavy, about 2.5–3 days.
- **Reuse:** Breadth and ARB counters → posts 7 and 10.

---

### 7.5 Post 5 — Who owns SBN now?

- **Slug:** `2026-12-27-who-owns-sbn`
- **Question:** How has SBN ownership shifted among foreigners, Bank Indonesia, banks and other domestic holders, and what does that mean for market depth and FX sensitivity?
- **Why it matters:** *Treasury and risk.* The mix of holders determines how a market behaves under stress. A central bank as marginal buyer means different liquidity than foreign real money.
- **Hypotheses**
  - H1: BI's share rose to a structural high in 2026 while the foreign share fell to multi-year lows.
  - H2: Foreign holdings have shifted toward shorter maturities.
  - H3: The bank share is inversely linked to SRBI attractiveness (crowding between instruments).
- **Data:** S6 (ownership by holder type, weekly, plus non-resident by maturity bucket), S13, SRBI ownership (from post 2).
- **Window:** 2019 → 30 Nov 2026, so the long foreign decline is visible.
- **Method**
  - Stacked share over time. Annual change decomposition by holder type.
  - Foreign maturity mix over time (share <1y, 1–5y, 5–10y, >10y).
  - Correlation of weekly Δ foreign SBN with ΔUSD/IDR and with Δ foreign SRBI. Test for substitution.
  - Concentration view: the share held by the top holder types as a fragility proxy.
- **Charts (5):** stacked ownership share · foreign Rp and % with key events · foreign maturity mix · Δ foreign SBN vs Δ foreign SRBI · BI vs banks absolute holdings.
- **Limitations:** nominal vs market value · classification changes in DJPPR tables · weekly granularity.
- **Effort:** Light, about 1.5 days.

---

### 7.6 Post 6 — Listing readiness scorecard: which tokens can actually absorb size?

- **Slug:** `2026-12-31-listing-readiness-scorecard`
- **Question:** Using live orderbook snapshots, how do the top ~50 perp/spot tokens score on depth, spread, slippage and resilience, and how wide is the gap between headline volume and real liquidity?
- **Why it matters:** *Listings/BD and exchange ops.* This is the core of a listings desk's work, built on your MM/LP evaluation framework (LiquidityReadinessAssessor).
- **Hypotheses**
  - H1: Reported 24h volume is a weak predictor of ±2% depth outside the top 10.
  - H2: Depth is concentrated in a few hours of the day (by session: Asia/EU/US).
  - H3: Several mid-caps show spoof-like book behavior: high quoted depth that disappears when price moves.
- **Data:** S14/S15 orderbook snapshots (depth to ±2%) **collected by your own script**, every 5 minutes for 14–21 days, plus 24h tickers.
- **Collector (start in Phase 0)**
  - Python script that writes daily parquet files, run on your machine, a Railway cron, or a cheap VPS. Not GitHub Actions.
  - Store: timestamp, venue, symbol, bids/asks to ±2% (aggregated by bps bands: 10/25/50/100/200 bps), mid, spread.
  - Target: ≥14 full days ending at the cutoff.
- **Method**
  - Metrics per token: median spread (bps), depth at ±0.5/1/2% (USD), slippage for $10k/$50k/$250k market orders, depth stability (CV), recovery after shocks (depth refill time after a >1% move), and volume-to-depth ratio.
  - Composite score: z-scored metrics with weights published in the post and a sensitivity table.
  - Tier output: Ready / Conditional / Not ready, using thresholds similar to what an exchange listing committee would use.
- **Charts (6):** score leaderboard · volume vs depth scatter (log-log) · slippage curves for selected tokens · depth by hour of day heatmap · depth stability vs score · weight sensitivity.
- **Limitations:** short collection window · snapshot frequency misses sub-minute dynamics · two venues only · score weights are a judgment call (all disclosed).
- **Effort:** Heavy, about 3 days of analysis plus the collection window.
- **Reuse:** Scorecard logic → post 10 (equity version).

---

### 7.7 Post 7 — Foreign flow regimes on the IDX

- **Slug:** `2027-01-02-idx-foreign-flow-regimes`
- **Question:** Are there identifiable foreign-flow regimes in IDX equities, and how do they line up with rupiah moves and SBN/SRBI flows?
- **Why it matters:** *Risk and treasury.* Cross-asset flow reading is how risk teams anticipate liquidity stress.
- **Hypotheses**
  - H1: Daily foreign net flow is persistent (rolling 20-day sums form regimes).
  - H2: Equity outflow regimes coincide with rupiah weakness and SBN outflows.
  - H3: Foreign flow is concentrated: a handful of large caps carry most of the net flow.
- **Data:** S1 (foreign buy/sell per stock per day), S13, S6 and SRBI (from posts 2 and 5).
- **Window:** 2021 → 31 Dec 2026.
- **Method**
  - Aggregate net foreign flow, plus rolling 20d and 60d sums.
  - Regime detection: a 2–3 state Gaussian HMM on 20d flow, or threshold-based. Report both.
  - Concentration: share of absolute net flow from the top 10 stocks, plus a Herfindahl index.
  - Cross-asset: monthly flows (equities vs SBN vs SRBI) against ΔUSD/IDR.
  - Distinguish regular-market from negotiated-market flows where the data allows. Large crossings distort the totals.
- **Charts (5):** cumulative foreign flow with regime shading · regime transition matrix · top-10 concentration over time · equity vs bond flows vs USD/IDR · flow vs next-20d IHSG return (scatter, with a caution note).
- **Limitations:** negotiated-market trades distort the flow · nominee accounts blur the foreign/domestic split · regimes are only identified in hindsight.
- **Effort:** Light, about 1.5–2 days.

---

### 7.8 Post 8 — SUN/SBSN auction demand: reading the stress signals

- **Slug:** `2027-01-04-sbn-auction-demand`
- **Question:** What do bid-to-cover ratios, awarded-vs-target amounts and the awarded yield vs the secondary curve say about demand for Indonesian government debt in 2026?
- **Why it matters:** *Treasury and risk.* Auction tails are an early warning of funding stress that few retail-facing analysts chart.
- **Hypotheses**
  - H1: Bid-to-cover fell during the 2026 stress months.
  - H2: The government awarded below target more often in stress months.
  - H3: Awarded yields came in above the secondary curve (a positive "tail") during stress.
- **Data:** S7 (each auction: series, incoming, awarded, target, WAY), S10 (secondary curve on the auction date), greenshoe/private placement notes if available.
- **Window:** 2023 → 31 Dec 2026.
- **Method**
  - Auction-level panel for SUN and SBSN separately.
  - Bid-to-cover, awarded/target, and tail = WAY − interpolated secondary yield at matching tenor.
  - Monthly aggregates. Highlight the worst 10 auctions.
  - Compare conventional vs sukuk demand.
- **Charts (5):** bid-to-cover over time (SUN vs SBSN) · awarded vs target bars · auction tail distribution and timeline · incoming bids by tenor bucket · stress months highlighted.
- **Limitations:** matching auction yields to secondary interpolation · target amounts are sometimes indicative · greenshoe effects.
- **Effort:** Light, about 1.5 days. PDF parsing may push it up.

---

### 7.9 Post 9 — Proof of reserves & withdrawal stress test

- **Slug:** `2027-01-08-por-withdrawal-stress`
- **Question:** Given published reserve data, how many exchanges could meet a 10/20/30% client outflow from liquid, non-native assets, and how much do own-token holdings flatter the reported ratios?
- **Why it matters:** *Treasury, risk and exchange ops.* This is a liquidity coverage ratio for exchanges, and it draws directly on your OTC treasury experience.
- **Hypotheses**
  - H1: Headline reserve ratios fall materially once own-token and illiquid assets are haircut.
  - H2: Stablecoin and BTC/ETH share is the main driver of stress resilience.
  - H3: PoR methodologies differ so much that the ratios aren't directly comparable. This is itself a finding.
- **Data:** S16 (exchange PoR reports and DefiLlama CEX transparency or equivalent), plus market depth (from post 6) for liquidation haircuts.
- **Universe:** 8–12 exchanges that publish usable reserve data. List them and the reasons any were excluded.
- **Method**
  - Normalize asset composition (BTC, ETH, stablecoins, own token, other).
  - Haircut schedule: stablecoins 0–2%, BTC/ETH 5–10%, large caps 15–25%, own token 50–100%, others 30–60%. Publish it and run sensitivity.
  - Liquidity coverage = haircut liquid assets ÷ stressed outflow (scenarios at 10/20/30% of liabilities, or of the reported total where liabilities aren't disclosed).
  - Methodology quality score: auditor, Merkle tree, liabilities included, frequency, negative balances handled.
- **Charts (5):** asset composition stacked bars · headline vs haircut ratio · coverage under each scenario · methodology quality matrix · haircut sensitivity.
- **Limitations:** PoR is a point-in-time attestation · off-chain liabilities can't be seen · on-chain labeling errors · liability data often missing.
- **Effort:** Heavy, about 2.5–3 days.
- **Caution:** Keep the tone strictly factual. Don't imply that any named exchange is insolvent. Present results as "under these assumptions".

---

### 7.10 Post 10 — IDX liquidity & tradability scorecard

- **Slug:** `2027-01-10-idx-liquidity-scorecard`
- **Question:** Which IDX stocks can actually be traded in size, and how do liquidity, price-limit hits and regulatory flags cluster across the market?
- **Why it matters:** *Exchange ops and listings.* It's the equity counterpart of post 6 and shows you think about market quality the way an exchange does.
- **Hypotheses**
  - H1: Liquidity is extremely concentrated (top 50 stocks ≈ most of value traded).
  - H2: Stocks with frequent ARA/ARB hits have worse liquidity measures, not better.
  - H3: Special monitoring board and UMA names cluster in the bottom liquidity decile.
- **Data:** S1, S4, the IPO dataset from post 1.
- **Universe/window:** All listed stocks with ≥120 trading days in 2026, up to the 31 Dec 2026 cutoff.
- **Method**
  - Metrics: ADV (Rp), turnover, Amihud, zero-volume day share, price-limit hit frequency, and a spread proxy (Corwin-Schultz high-low estimator).
  - Composite score and deciles, using the same z-score framework as post 6.
  - Overlay flags: special monitoring board, UMA, suspension days.
  - Lorenz curve and Gini coefficient for value traded.
- **Charts (5):** Lorenz curve of value traded · score distribution with flag overlays · ARA/ARB frequency vs Amihud · zero-volume share by board · decile table.
- **Limitations:** the spread proxy is approximate without quote data · negotiated trades skew ADV · board rules changed during the window.
- **Effort:** Light, about 1.5–2 days.

---

### 7.11 Post 11 — INDOGB curve lab

- **Slug:** `2027-01-12-indogb-curve-lab`
- **Question:** How did the shape of Indonesia's government curve (level, slope, curvature) change in 2026, and how did its spread to UST and its real yield behave?
- **Why it matters:** *Risk and treasury.* Factor decomposition of a curve is CFA/FRM territory, applied to the local market.
- **Hypotheses**
  - H1: Most 2026 curve movement was in level (parallel shift), driven by BI Rate and the rupiah.
  - H2: The INDOGB–UST 10Y spread widened in stress months.
  - H3: Real 10Y yield (vs CPI YoY) stayed high by EM standards.
- **Data:** S10 (IGSYC tenors), S11, S12, S9.
- **Window:** 2019 → 31 Dec 2026, with 2026 as the focus.
- **Method**
  - Daily Nelson-Siegel fit → β0 (level), β1 (slope), β2 (curvature). Report fit RMSE.
  - PCA on daily tenor changes as a cross-check (PC1/PC2/PC3 variance explained).
  - Spread to UST at 2Y, 5Y and 10Y. Real yield = nominal − CPI YoY (state the simple ex-post method).
  - Event markers: BI decisions, the October 2026 sell-off.
- **Charts (6):** curve snapshots (start of 2026, peak stress, cutoff) · NS factors over time · PCA variance bars · 10Y INDOGB vs UST and the spread · real 10Y yield · 2s10s slope.
- **Limitations:** NS fit at the short end · ex-post real yield · data vendor curve methodology.
- **Effort:** Light, about 1.5 days.

---

### 7.12 Post 12 — Index rebalancing on the IDX: is there a free lunch?

- **Slug:** `2027-01-16-idx-index-rebalancing`
- **Question:** Do stocks added to (or removed from) LQ45, IDX30 and MSCI Indonesia show abnormal returns and volume between announcement and effective date, and does the effect reverse afterwards?
- **Why it matters:** *Exchange ops and market structure.* Index events create predictable liquidity demand. Understanding them matters to exchanges, market makers and listings teams.
- **Hypotheses**
  - H1: Additions earn positive CAR from announcement to effective date, and deletions earn negative CAR.
  - H2: Volume spikes on the effective date (close auction).
  - H3: Part of the price effect reverses within 20 trading days after the effective date.
  - H4: MSCI events have larger effects than domestic index events.
- **Data:** S4 (IDX index constituent announcements), S18 (MSCI review results), S1 (prices, value).
- **Window:** 2019 → 31 Dec 2026.
- **Method**
  - Event calendar with announcement date (A) and effective date (E).
  - CAR over [A−5, A+0], [A+1, E], and [E+1, E+20] against IHSG or a size-matched benchmark.
  - Abnormal volume = volume ÷ trailing 60-day median.
  - Cross-sectional regression of CAR on size, liquidity and index type.
  - Bootstrap confidence intervals.
- **Charts (5):** CAR paths for additions vs deletions · domestic vs MSCI comparison · abnormal volume around E · reversal magnitude distribution · CAR vs pre-event liquidity.
- **Limitations:** overlapping events · small number of MSCI events · leakage before announcement · some IDX constituent changes are highly anticipated.
- **Effort:** Heavy, about 2.5–3 days.

---

### 7.13 Post 13 — Corporate credit spreads by rating

- **Slug:** `2027-01-18-idr-credit-spreads`
- **Question:** How did IDR corporate spreads over SBN behave by rating (AAA → BBB) through 2026, and did lower ratings widen disproportionately during stress?
- **Why it matters:** *Risk.* Credit spread analysis and the stress beta of credit quality.
- **Hypotheses**
  - H1: Spreads widened in stress months, with BBB widening most (convex response).
  - H2: AAA spreads are compressed by bank demand and barely react.
  - H3: Spread dispersion (BBB−AAA) is a usable domestic risk-appetite gauge.
- **Data:** S10 (ICBYC by rating and tenor, plus IGSYC).
- **Window:** 2019 → 31 Dec 2026.
- **Method**
  - Spread = corporate yield − government yield at matching tenors (3Y, 5Y).
  - Stress beta: regress Δspread on Δ10Y SBN and ΔUSD/IDR by rating.
  - BBB−AAA dispersion time series against equity drawdowns (from post 4).
- **Charts (4):** spread by rating over time · stress beta by rating · BBB−AAA dispersion vs IHSG drawdown · term structure of spreads at the cutoff.
- **Limitations:** curve-based spreads, not actual trades · thin corporate market liquidity · rating migration isn't modeled.
- **Effort:** Light, about 1 day. Depends on the PHEI access from recon.

---

### 7.14 Post 14 — IHSG equity risk premium vs SBN

- **Slug:** `2027-01-20-ihsg-equity-risk-premium`
- **Question:** How does the IHSG's earnings yield and dividend yield compare with the 10Y SBN yield over time, and where did 2026 leave the equity risk premium?
- **Why it matters:** *Cross-asset and treasury.* It links the stock and bond posts and shows asset allocation reasoning.
- **Hypotheses**
  - H1: The ERP (earnings yield − 10Y SBN) widened after the 2026 sell-off.
  - H2: Historically, a high ERP has been followed by better forward 12-month IHSG returns (weak, noisy relationship).
- **Data:** S19 (IHSG P/E, dividend yield), S10 (10Y SBN), S5.
- **Window:** As long as valuation history allows (aim for 2010 → 31 Dec 2026).
- **Method**
  - ERP = 1/PE − 10Y SBN. Dividend spread = DY − 10Y SBN.
  - Percentile of the current ERP. Forward 12-month return by ERP quintile, using overlapping windows with Newey-West standard errors.
  - Real ERP variant using CPI.
- **Charts (4):** earnings yield vs 10Y SBN · ERP with percentile bands · forward return by ERP quintile · dividend spread.
- **Limitations:** trailing vs forward P/E · index composition changes · overlapping-window inference · small effective sample.
- **Effort:** Light, about 1 day.

---

### 7.15 Post 15 — Retail SBN after-tax calculator

- **Slug:** `2027-01-24-retail-sbn-calculator`
- **Question:** After tax, how do retail SBN (ORI, SR, ST, SBR) returns compare with bank deposits within the LPS guarantee, and with holding SRBI or tradable SBN through a fund?
- **Why it matters:** *Delomite audience and treasury basics.* It's evergreen, interactive and shareable. It's also the one post with lasting traffic value.
- **Format:** A static page with an interactive calculator. Use Quarto + Observable JS cells (`{ojs}`), which run in the browser with no server.
- **Inputs:** amount, tenor, instrument (current series coupons pre-filled with the "terms as of" date), deposit rate, and tax rates. Pre-fill the tax rates from regulation and **verify them during recon**.
- **Outputs:** net annualized return, total net IDR, breakeven deposit rate, and notes on floating-coupon instruments (floor mechanics), early redemption and tradability.
- **Charts (2):** net return comparison bars · cumulative IDR over tenor.
- **Limitations:** coupon terms change with each series · floating-rate assumptions · individual tax situations differ.
- **Effort:** Light, about 1–1.5 days.

---

## 8. Cross-posting to delomite.com

Every study gets a short summary post (400–700 words) on delomite.com that links to the full study. Use the existing frontmatter schema exactly:

```yaml
---
title: "Free Float at IPO: Does Float Size Predict the Pop and the Crash?"
description: "A snapshot study of IDX IPOs 2021–2026: how float at listing relates to day-1 returns, ARA streaks, drawdowns and lock-up behavior."
pubDate: 2026-12-15
author: "Fajaranz"
tags: ["research", "idx", "ipo", "free-float", "market-structure"]
image:
  url: "/api/images/ipo-free-float.png"
  alt: "Day-1 return distribution by free float bucket for IDX IPOs"
---
```

**Summary post structure:** the question → 3 findings with numbers → 1 chart → "Read the full study, data and code →" link → disclaimer line.

**Social:** an X/LinkedIn thread of 5–7 posts: hook stat → 3 findings → chart → link. Schedule it with Buffer on publish day.

---

## 9. Risk register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| IDX/DJPPR/BI site changes or blocks scraping | Med | High | Cache raw files; polite rate limits; manual download fallback; recon in Phase 0.5 |
| PHEI curve data not freely available | Med | Med (posts 2, 11, 13, 14) | Fallback to DJPPR/BI benchmark series yields; drop post 13 if no rating curves |
| IPO float extraction takes longer than planned | High | High (post 1 is the flagship) | Start 3 Dec; cap the sample at 2022–2026 if needed; publish the extraction method |
| Orderbook collector gaps | Med | Med (post 6) | Start by 6 Dec; monitor daily; report coverage % in the post |
| Buffer erosion over the holidays | High | Med | Finish drafts 4–8 before 22 Dec; posts 5 and 7 are lighter by design |
| Regulatory or reputational sensitivity (naming exchanges or issuers) | Low-Med | High | "Under these assumptions" framing; no recommendations; disclaimer; aggregate where possible |
| Employer-conflict perception during the job search | Low | Med | Public data only; no non-public data from past roles; disclaimer covers it |
| Wrong rule parameters (ARA/ARB regimes, tax rates, float thresholds) | Med | Med | Rule table with sources in each post; verify during recon |
| Scope creep per post | High | Med | Stick to the spec's chart count; move extras to a "2027 ideas" file |

---

## 10. Definition of done

A post is publishable only when all of these are true:

- [ ] Title, subtitle question, cutoff badge and window are filled in
- [ ] TL;DR has 3 findings, each with a number
- [ ] `manifest.json` validates (hashes, cutoff ≥ window end, sources listed with retrieval timestamps)
- [ ] Frozen data is committed as parquet + CSV; raw data is not committed
- [ ] `build.py` runs offline from raw → frozen with no network calls
- [ ] Every chart has a takeaway sentence, a source and the cutoff in its caption
- [ ] Limitations (≥3) and "what would change my view" are written
- [ ] Reproduce commands tested from a clean clone
- [ ] No buy/sell language; disclaimer included
- [ ] Hero image (1200×630) exported; OG card checked
- [ ] delomite.com summary post drafted with exact frontmatter
- [ ] Social thread drafted
- [ ] Git tag planned: `post/<slug>/v1`

---

## 11. Execution notes for coding agents

Use these when handing work to a coding agent:

- **One post or one scaffold task per brief.** Point to the relevant section of this plan.
- **Hard rules:**
  - `pull.py` is the only file allowed to make network calls. `build.py` and `index.qmd` must run offline.
  - Never commit `data/raw/`.
  - Use Polars, not pandas, unless a library requires pandas (convert at the boundary).
  - All dates are in `Asia/Jakarta` for IDX/bond data and UTC for crypto. Record the timezone in the manifest.
  - Charts go through `qlib.charts.apply_theme`. No ad-hoc styling.
  - Don't invent data. If a source is missing, stop and report it.
- **Acceptance for the scaffold brief:** the hello post is live, the manifest validates, `quarto render` succeeds from a clean clone, and the custom domain resolves over HTTPS.
- **Acceptance for a post brief:** every item in section 10 that doesn't need a human checks out; the agent hands back a list of findings and draft chart captions for you to write the prose from.

---

## 12. Appendix

### 12.1 Naming conventions

- Post folder and slug: `YYYY-MM-DD-kebab-title` (publish date).
- Frozen files: `snake_case.parquet` with matching `.csv`.
- Git tags: `post/<slug>/v1`, and `v2` for a refresh.
- Categories: `crypto`, `bonds`, `stocks`, plus an optional `cross`.

### 12.2 Refresh policy

- Posts are never edited after publishing, except for typo fixes and errata. Errata go in an "Errata" note at the bottom with a date.
- A refresh is a new version (`v2`) with a new cutoff badge and a link back to v1. The v1 tag and page stay up.

### 12.3 Backlog for 2027 (out of scope for this run)

- Underwriter quality and IPO outcomes (reuses the post 1 dataset)
- Stablecoin depeg microstructure
- SBN term premium estimate (ACM-style) for Indonesia
- Sharia (SBSN) vs conventional SUN pricing
- Exchange listing-to-delisting lifecycle study

### 12.4 Phase 0 day-by-day

| Day | Tasks |
|---|---|
| Wed 2 Dec | Repo, uv, Quarto config, theme, template, partials |
| Thu 3 Dec | qlib: manifest, freeze, charts, io_sources · start the IPO float extraction · recon S1–S5 |
| Fri 4 Dec | Hello post end to end · publish to gh-pages · recon S6–S10 |
| Sat 5 Dec | Custom domain + HTTPS · about page · recon S11–S19 · **start the orderbook collector** |
| Sun 6 Dec | Fix recon blockers · lock the calendar · write data-sources.md · begin post 1 pull |
| 7–11 Dec | Post 1 build + analysis + draft (heavy) · post 2 pull |
| 12–14 Dec | Post 2 draft · post 3 pull/draft → buffer = posts 2 and 3 ready before post 1 goes live on 15 Dec |
