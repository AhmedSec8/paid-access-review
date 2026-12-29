#!/usr/bin/env bash
# Build one Open SaaS commit into a local Docker image `par-opensaas:<commit>`
# plus `schema.sql`, the database schema of that commit.
#
#   benchmarks/open-saas/build.sh <full 40-character commit SHA> [work-dir]
#
# The commit must be a full SHA: a short id can be matched by another object
# (for example a commit pushed to a pull request) or shadowed by a tag. The
# image and the build directory are named after the first 7 characters.
# PAR_BUILD_VERIFY_ONLY=1 stops after the source check and prints the SHA.
#
# Changes made to the app (documented in docs/decisions.md):
#   * emailSender provider Dummy -> SMTP, because `wasp build` refuses Dummy.
#     The harness runs a local SMTP sink, so emails still "send".
#   * compat.py, for commits older than the published Wasp 0.27.0 binary:
#     build-tool versions and the HttpError import path. It refuses to touch
#     src/payment/stripe. What it changed is written to compat.log.
set -euo pipefail

FULL="${1:?usage: build.sh <full commit SHA> [work-dir]}"
if ! [[ "$FULL" =~ ^[0-9a-f]{40}$ ]]; then
  echo "build.sh: give the full 40-character commit SHA, not '$FULL'" >&2
  exit 2
fi
COMMIT="${FULL:0:7}"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${2:-${PAR_WORK:-$HOME/.cache/paid-access-review}}"
TOOLS="$WORK/tools"
UPSTREAM="$WORK/open-saas"
OUT="$WORK/builds/os-$COMMIT"
mkdir -p "$TOOLS" "$WORK/builds"

# --- Open SaaS source ---------------------------------------------------
if [ ! -d "$UPSTREAM/.git" ]; then
  git clone --quiet https://github.com/wasp-lang/open-saas.git "$UPSTREAM"
fi
if ! git -C "$UPSTREAM" cat-file -e "$FULL^{commit}" 2>/dev/null; then
  # Fetch this one commit by its full SHA (GitHub serves pull-request heads
  # this way too), never every pull-request head.
  git -C "$UPSTREAM" fetch --quiet origin "$FULL"
fi
GOT=$(git -C "$UPSTREAM" rev-parse --verify --quiet "$FULL^{commit}" || true)
if [ "$GOT" != "$FULL" ]; then
  echo "build.sh: commit $FULL not found in $UPSTREAM (got '${GOT}')" >&2
  exit 2
fi
if [ "${PAR_BUILD_VERIFY_ONLY:-}" = 1 ]; then echo "$FULL"; exit 0; fi

NODE_VERSION=26.15.1
NODE_SHA256=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
declare -A WASP_SHA256=(
  [0.27.0]=185cc64747493d1b22e7774763f1d65e6c51331ccd890127f5c43eeebfbac523
  [0.26.2]=c1d68b0d5c501b833a1c1087daa11bc5cd038f43a0b69b396d70c71ea95a2544
)

fetch() { # url dest sha256
  if [ ! -f "$2" ]; then curl -fsSL -o "$2.part" "$1" && mv "$2.part" "$2"; fi
  echo "$3  $2" | sha256sum -c --quiet -
}

# --- Node ---------------------------------------------------------------
NODE_DIR="$TOOLS/node-v$NODE_VERSION-linux-x64"
if [ ! -x "$NODE_DIR/bin/node" ]; then
  fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz" \
        "$TOOLS/node-$NODE_VERSION.tar.xz" "$NODE_SHA256"
  tar -xJf "$TOOLS/node-$NODE_VERSION.tar.xz" -C "$TOOLS"
fi
export PATH="$NODE_DIR/bin:$PATH"

# --- Wasp version the commit asks for -------------------------------------
SPEC=$(git -C "$UPSTREAM" show "$FULL:template/app/main.wasp.ts" 2>/dev/null \
       || git -C "$UPSTREAM" show "$FULL:template/app/main.wasp")
WANT=$(printf '%s' "$SPEC" | grep -oE 'version: *"\^?[0-9]+\.[0-9]+' | head -1 | grep -oE '[0-9]+\.[0-9]+$')
case "$WANT" in
  0.27) WASP_VERSION=0.27.0 ;;
  0.26) WASP_VERSION=0.26.2 ;;
  *) echo "build.sh: no pinned Wasp for version $WANT" >&2; exit 2 ;;
esac
WASP_DIR="$TOOLS/wasp-$WASP_VERSION"
if [ ! -x "$WASP_DIR/wasp-bin" ]; then
  fetch "https://github.com/wasp-lang/wasp/releases/download/v$WASP_VERSION/wasp-linux-x86_64.tar.gz" \
        "$TOOLS/wasp-$WASP_VERSION.tgz" "${WASP_SHA256[$WASP_VERSION]}"
  mkdir -p "$WASP_DIR" && tar -xzf "$TOOLS/wasp-$WASP_VERSION.tgz" -C "$WASP_DIR"
fi
wasp() { waspc_datadir="$WASP_DIR/data" "$WASP_DIR/wasp-bin" "$@"; }

# --- Build ---------------------------------------------------------------
rm -rf "$OUT" && mkdir -p "$OUT"
git -C "$UPSTREAM" archive "$FULL" template/app | tar -x -C "$OUT" --strip-components=2
EMAIL="$OUT/src/server/emailSender.wasp.ts"
[ -f "$EMAIL" ] || EMAIL="$OUT/main.wasp"
sed -i 's/provider: "Dummy"/provider: "SMTP"/; s/provider: Dummy/provider: SMTP/' "$EMAIL"
grep -q 'SMTP' "$EMAIL" || { echo "build.sh: could not switch email provider" >&2; exit 3; }

if [ "$WASP_VERSION" = "0.27.0" ]; then
  python3 "$HERE/compat.py" "$OUT" > "$OUT/compat.log"
else
  echo "no changes" > "$OUT/compat.log"
fi
export WASP_TELEMETRY_DISABLE=1
( cd "$OUT" && wasp install >/dev/null && wasp build >/dev/null )
cd "$OUT/.wasp/out"

if [ "$WASP_VERSION" = "0.27.0" ]; then
  # Same steps as the server-builder stage of Wasp 0.27's Dockerfile.
  npm ci --no-audit --no-fund >/dev/null 2>&1
  ( cd server \
    && npx prisma generate --schema=../db/schema.prisma >/dev/null \
    && npm run bundle >/dev/null \
    && node prepareProduction.ts >/dev/null )
  ( cd server && npx prisma migrate diff --from-empty \
      --to-schema-datamodel ../db/schema.prisma --script ) > "$OUT/schema.sql"
  cp "$HERE/Dockerfile.runtime" server/Dockerfile.par
  docker build -q -f server/Dockerfile.par -t "par-opensaas:$COMMIT" server >/dev/null
else
  # Wasp 0.26's Dockerfile copies files into /app in a different layout and
  # runs `npm install` there; we rebuild that layout on the host.
  STAGE="$OUT/stage"
  rm -rf "$STAGE" && mkdir -p "$STAGE/app/.wasp/out/db"
  cp -r src package.json package-lock.json tsconfig*.json "$STAGE/app/"
  cp -r server sdk types libs "$STAGE/app/.wasp/out/"
  rm -rf "$STAGE/app/.wasp/out/server/node_modules" "$STAGE/app/.wasp/out/server/bundle"
  cp db/schema.prisma "$STAGE/app/.wasp/out/db/"
  ( cd "$STAGE/app" && npm install --no-audit --no-fund >/dev/null 2>&1 \
    && cd .wasp/out/server && npm install --no-audit --no-fund >/dev/null 2>&1 \
    && npx prisma generate --schema=../db/schema.prisma >/dev/null \
    && npm run bundle >/dev/null )
  ( cd "$STAGE/app/.wasp/out/server" && npx prisma migrate diff --from-empty \
      --to-schema-datamodel ../db/schema.prisma --script ) > "$OUT/schema.sql"
  cp "$HERE/Dockerfile.runtime-wasp026" "$STAGE/Dockerfile"
  docker build -q -t "par-opensaas:$COMMIT" "$STAGE" >/dev/null
fi
echo "$FULL" > "$OUT/commit.txt"
# The image holds the app now; keep only what a run reads (saves about 2 GB).
find "$OUT" -mindepth 1 -maxdepth 1 ! -name schema.sql ! -name commit.txt ! -name compat.log -exec rm -rf {} +
echo "built par-opensaas:$COMMIT ($FULL), schema: $OUT/schema.sql"
