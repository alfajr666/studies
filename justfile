set dotenv-load := false

# list commands
default:
    @just --list

# install deps (Python 3.12+ via uv)
setup:
    uv sync

# new study from template: just new 2026-12-15-ipo-free-float "Free Float at IPO" stocks
new slug title category:
    test ! -e studies/{{slug}} || (echo "studies/{{slug}} exists" && exit 1)
    cp -r _templates/study studies/{{slug}}
    mkdir -p studies/{{slug}}/data/raw studies/{{slug}}/data/frozen studies/{{slug}}/figures
    find studies/{{slug}} -type f \( -name "*.qmd" -o -name "*.py" -o -name "*.md" \) -exec sed -i \
        -e 's/__SLUG__/{{slug}}/g' -e 's/__TITLE__/{{title}}/g' -e 's/__CATEGORY__/{{category}}/g' {} +
    @echo "Created studies/{{slug}}: fill README.md spec first"

# network step: raw files into studies/<slug>/data/raw
pull slug:
    uv run python studies/{{slug}}/pull.py

# offline step: raw -> frozen parquet/csv + manifest.json
build slug:
    uv run python studies/{{slug}}/build.py

# re-execute a study's pages after its frozen data changed (clears Quarto's freeze cache)
refresh slug:
    rm -rf _freeze/studies/{{slug}}
    QUARTO_PYTHON=.venv/bin/python quarto render studies/{{slug}}

# verify frozen data hashes and dates
check slug:
    uv run python -m qlib.manifest validate studies/{{slug}}/data/frozen/manifest.json

test:
    uv run pytest -q

lint:
    uv run ruff check src tools tests studies

preview:
    QUARTO_PYTHON=.venv/bin/python quarto preview

render:
    QUARTO_PYTHON=.venv/bin/python quarto render

# render + push to gh-pages + tag (no GitHub Actions minutes used)
publish slug:
    just check {{slug}}
    QUARTO_PYTHON=.venv/bin/python quarto publish gh-pages --no-prompt
    git tag study/{{slug}}/v1
    git push origin study/{{slug}}/v1

# render + deploy static site to Cloudflare Workers (research.delomite.com)
deploy-cf:
    rm -rf _site
    just render
    NODE_OPTIONS=--dns-result-order=ipv4first npx wrangler deploy

# orderbook collector for the listing readiness study
collect *symbols:
    uv run python tools/orderbook_collector.py --symbols {{symbols}} --venues bybit binance --interval 300
