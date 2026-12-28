#!/usr/bin/env bash
# Build speedpy at a pinned commit into the local image par-speedpy:<commit>.
#   benchmarks/speedpy/build.sh [full 40-character commit SHA] [work-dir]
# A short id can be shadowed by a tag of the same name, so only a full SHA is
# taken. The image is named after the first 7 characters.
# PAR_BUILD_VERIFY_ONLY=1 stops after the source check and prints the SHA.
set -euo pipefail
FULL="${1:-c3df64663f545f1667a29d1c5c340f27b2864037}"
if ! [[ "$FULL" =~ ^[0-9a-f]{40}$ ]]; then
  echo "build.sh: give the full 40-character commit SHA, not '$FULL'" >&2
  exit 2
fi
COMMIT="${FULL:0:7}"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${2:-${PAR_WORK:-$HOME/.cache/paid-access-review}}"
SRC="$WORK/speedpy"
CTX="$WORK/builds/speedpy-$COMMIT"
[ -d "$SRC/.git" ] || git clone --quiet https://github.com/speedpy/speedpy.git "$SRC"
git -C "$SRC" cat-file -e "$FULL^{commit}" 2>/dev/null || git -C "$SRC" fetch --quiet origin "$FULL"
GOT=$(git -C "$SRC" rev-parse --verify --quiet "$FULL^{commit}" || true)
if [ "$GOT" != "$FULL" ]; then
  echo "build.sh: commit $FULL not found in $SRC (got '${GOT}')" >&2
  exit 2
fi
if [ "${PAR_BUILD_VERIFY_ONLY:-}" = 1 ]; then echo "$FULL"; exit 0; fi
rm -rf "$CTX" && mkdir -p "$CTX/src"
git -C "$SRC" archive "$FULL" | tar -x -C "$CTX/src"
cp "$HERE/Dockerfile.par" "$CTX/Dockerfile"
CA="${PAR_BUILD_CA:-${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}}"
docker build -q --network host --secret id=ca,src="$CA" \
  --build-arg HTTPS_PROXY="${HTTPS_PROXY:-}" --build-arg https_proxy="${HTTPS_PROXY:-}" \
  -t "par-speedpy:$COMMIT" "$CTX" >/dev/null
echo "$FULL" > "$CTX/commit.txt"
echo "built par-speedpy:$COMMIT ($(cat "$CTX/commit.txt"))"
