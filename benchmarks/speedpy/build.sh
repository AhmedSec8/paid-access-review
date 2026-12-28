#!/usr/bin/env bash
# Build speedpy at a pinned commit into the local image par-speedpy:<commit>.
#   benchmarks/speedpy/build.sh [commit] [work-dir]
set -euo pipefail
COMMIT="${1:-c3df646}"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${2:-${PAR_WORK:-$HOME/.cache/paid-access-review}}"
SRC="$WORK/speedpy"
CTX="$WORK/builds/speedpy-$COMMIT"
[ -d "$SRC/.git" ] || git clone --quiet https://github.com/speedpy/speedpy.git "$SRC"
git -C "$SRC" cat-file -e "$COMMIT^{commit}" 2>/dev/null || git -C "$SRC" fetch --quiet origin
rm -rf "$CTX" && mkdir -p "$CTX/src"
git -C "$SRC" archive "$COMMIT" | tar -x -C "$CTX/src"
cp "$HERE/Dockerfile.par" "$CTX/Dockerfile"
CA="${PAR_BUILD_CA:-${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}}"
docker build -q --network host --secret id=ca,src="$CA" \
  --build-arg HTTPS_PROXY="${HTTPS_PROXY:-}" --build-arg https_proxy="${HTTPS_PROXY:-}" \
  -t "par-speedpy:$COMMIT" "$CTX" >/dev/null
git -C "$SRC" rev-parse "$COMMIT" > "$CTX/commit.txt"
echo "built par-speedpy:$COMMIT ($(cat "$CTX/commit.txt"))"
