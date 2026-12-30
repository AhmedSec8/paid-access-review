#!/usr/bin/env bash
# One command: build Open SaaS at a pinned commit, run every case, write the report.
#   ./scripts/demo.sh
# Needs Linux (x86_64), Docker with compose, git, curl and uv. The first run
# downloads Node.js, Wasp and npm packages; later runs reuse the built image.
# PAR_REBUILD=1 builds it again.
set -euo pipefail
cd "$(dirname "$0")/.."
for tool in docker git curl uv; do
  command -v "$tool" >/dev/null || { echo "demo.sh: $tool is not installed" >&2; exit 2; }
done
docker info >/dev/null 2>&1 || { echo "demo.sh: Docker is not answering; is it running?" >&2; exit 2; }

WORK="${PAR_WORK:-$HOME/.cache/paid-access-review}"
OUT=demo-results
rm -f "$OUT/results.json" "$OUT"/report.*.html   # never report an older run
uv sync --frozen --quiet
mkdir -p "$OUT"
if [ "${PAR_REBUILD:-}" != 1 ] && docker image inspect par-opensaas:754e3fb >/dev/null 2>&1 \
   && [ -s "$WORK/builds/os-754e3fb/schema.sql" ]; then
  echo "1/3 Open SaaS at 754e3fb is built already"
else
  echo "1/3 Building Open SaaS at 754e3fb"
  benchmarks/open-saas/build.sh 754e3fbc534acc4d91ce5af6faf8fdc8699c6539 "$WORK" > "$OUT/build.log" 2>&1 \
    || { tail -20 "$OUT/build.log" >&2; echo "demo.sh: the build failed; full log in $OUT/build.log" >&2; exit 2; }
fi
echo "2/3 Running every case"
code=0
uv run --frozen par run benchmarks/open-saas/paid-access-review.yaml --out "$OUT" \
  --env OPENSAAS_COMMIT=754e3fb --env "OPENSAAS_SCHEMA=$WORK/builds/os-754e3fb/schema.sql" \
  --label "Open SaaS 754e3fb" || code=$?
# 0: no fault, 1: faults found (expected here). Anything else: the cases did not run.
[ "$code" -le 1 ] || { echo "demo.sh: the run did not finish (exit code $code), so there is no report" >&2; exit "$code"; }
echo "3/3 Writing the report"
uv run --frozen par report "$OUT/results.json" --out "$OUT/report.html"
