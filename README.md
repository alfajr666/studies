# Delomite Research — Snapshot Quant Studies

Standalone research on crypto market structure, Indonesian bonds and IDX equities. Live at **https://research.delomite.com** (GitHub Pages).

Every study ships as three pieces:

| Piece | File | For |
|---|---|---|
| Simulator | `studies/<slug>/simulator.qmd` | Interactive, runs in the browser (Observable JS) on frozen CSVs, no server |
| Story | `studies/<slug>/story.qmd` | Narrative for general readers, cross-posted to delomite.com |
| Case study | `studies/<slug>/case-study.qmd` | Structured practitioner write-up |

Every study states a **data cutoff**. Data is frozen in the repo with a hashed `manifest.json`. Nothing auto-refreshes.

## Quick start

```bash
# prerequisites: uv, quarto (>=1.5), just
uv sync
just test
just render          # builds _site/ from frozen data
just preview         # live preview at localhost
```

## Make a study

```bash
just new 2026-12-15-ipo-free-float "Free Float at IPO" stocks
# 1. fill studies/<slug>/README.md (spec: question, hypotheses, data, simulator, story, case study)
# 2. write pull.py: the ONLY network step → data/raw/ (gitignored)
just pull 2026-12-15-ipo-free-float
# 3. write build.py: offline raw → data/frozen/*.parquet + *.csv + manifest.json
just build 2026-12-15-ipo-free-float
just check 2026-12-15-ipo-free-float
# 4. build the simulator (reads data/frozen/*.csv), then write the story and case study
just refresh 2026-12-15-ipo-free-float   # re-execute pages after frozen data changes
# 5. publish (renders locally, pushes gh-pages, tags the study; no GitHub Actions minutes)
just publish 2026-12-15-ipo-free-float
```

## Layout

```
_quarto.yml            site config (Delomite dark/gold theme)
index.qmd              study list        writing.qmd   story + case-study list
about.qmd              method & disclaimer
styles/                theme SCSS
_partials/             disclaimer
_templates/study/      copied by `just new`
src/qlib/              shared library
  manifest.py          frozen-data manifest schema + validator
  freeze.py            write parquet/csv + manifest
  charts.py            Plotly theme, event markers, shading
  stats.py             event study, Amihud, Corwin-Schultz, Nelson-Siegel, bootstrap
  crypto.py            Bybit/Binance funding + orderbook, book summary, walk_book
  io_sources.py        cached, polite HTTP (pull.py only)
  parsers.py           IDX / DJPPR / BI / PHEI parsers (implement during data recon)
  calendar.py          IDX trading days
tools/orderbook_collector.py   long-running depth collector (listing readiness study)
studies/<slug>/        one folder per study
docs/plan.md           master plan: calendar, specs for all 15 studies
docs/data-sources.md   data recon log
```

## Rules

1. Only `pull.py` touches the network. `build.py` and the `.qmd` pages run offline.
2. `data/raw/` is never committed. `data/frozen/` and `_freeze/` are.
3. Every chart goes through `qlib.charts.apply_theme` and carries its source and cutoff.
4. No buy/sell language. Every study has limitations and "what would change my view".
5. Published studies aren't edited, apart from errata. A refresh is a new version (`study/<slug>/v2`).

## First deploy

1. Create the empty public repo `alfajr666/studies` and push `main`.
2. `just render && quarto publish gh-pages` (creates the `gh-pages` branch).
3. Repo Settings → Pages → Source: `gh-pages` branch, `/ (root)`.
4. Custom domain `research.delomite.com`: add a Cloudflare CNAME `research → alfajr666.github.io` set to **DNS only** (grey cloud) until GitHub issues the certificate, then enable "Enforce HTTPS". Put `research.delomite.com` in a `CNAME` file at the repo root and list it under `project.resources` in `_quarto.yml` so it survives publishes.
5. Delete `studies/demo-slippage/` before the first real study goes live.

## Licence

Code: MIT. Write-ups: CC BY 4.0. Data: each source's own terms (see each study's `manifest.json`).

*Research and education only. Not investment advice.*
