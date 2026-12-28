#!/usr/bin/env bash
# One command: build Open SaaS at 754e3fb, run every case, write the report.
#   ./scripts/demo.sh
# Needs Linux, Docker (with compose), git, curl and uv. About 10 minutes the
# first time (downloads Node, Wasp and npm packages), then about 3 minutes.
set -euo pipefail
cd "$(dirname "$0")/.."
WORK="${PAR_WORK:-$HOME/.cache/paid-access-review}"
uv sync --frozen
benchmarks/open-saas/build.sh 754e3fbc534acc4d91ce5af6faf8fdc8699c6539 "$WORK"
set +e
uv run par run benchmarks/open-saas/paid-access-review.yaml --out demo-results \
  --env OPENSAAS_COMMIT=754e3fb --env "OPENSAAS_SCHEMA=$WORK/builds/os-754e3fb/schema.sql" \
  --label "Open SaaS 754e3fb"
code=$?
set -e
uv run par report demo-results/results.json --out demo-results/report.html
echo "Report: demo-results/report.ar.html and demo-results/report.en.html"
exit $(( code == 1 ? 0 : code ))
