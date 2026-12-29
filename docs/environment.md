# Environment (phase 0)

Checked on 2026-12-28 on the machine that ran every result in this repository.

## What works

| Item | Value | How checked |
|---|---|---|
| OS | Ubuntu 24.04.5 LTS, Linux 6.18, x86_64 | `/etc/os-release`, `uname -a` |
| CPU / memory / disk | 4 cores, 15 GiB RAM, no swap, 61 GiB free | `nproc`, `free -h`, `df -h` |
| Docker | Engine 29.10.2 (cgroup v1, overlayfs), Compose v5.8.1 | `docker info`, `docker compose version` |
| Internal networks | a container on a `--internal` network has no DNS and no route out; the host reaches it by IP; it reaches the host on the network gateway | `getent hosts github.com` fails, `/dev/tcp/1.1.1.1/443` "Network is unreachable", TCP to the gateway works |
| Python | 3.12.13 through `uv` 0.11.32 | `uv python find 3.12` |
| Node.js | 26.15.1 from nodejs.org, checksum verified (Wasp 0.27 requires it) | `SHASUMS256.txt` |
| Wasp CLI | 0.27.0 and 0.26.2 from the GitHub release assets | `wasp version` |
| Images | `postgres:17.7`, `node:26.15.1-bookworm`, `alpine/socat:1.8.0.3`, pinned by digest in the files that use them | `docker pull` |
| Stripe Node SDK and a local CA | `stripe` 18.1.0 in Open SaaS accepts our local `api.stripe.com` certificate through `NODE_EXTRA_CA_CERTS` alone; no code change | phase 1 run: 101 API calls answered by the stand-in |

## What does not work, and what we did instead

| Problem | Evidence | What we did |
|---|---|---|
| The Docker daemon was not running | `docker version`: no socket | started `dockerd` |
| `get.wasp.sh` (the Wasp installer) is blocked by this machine's network policy | HTTP 403 from the egress proxy | downloaded the release tarballs from GitHub directly; checksums pinned in `benchmarks/open-saas/build.sh` |
| `RUN npm ci` inside `docker build` has no network here | build containers do not get the proxy | the server is built on the host with the same steps as Wasp's Dockerfile; a small runtime Dockerfile copies the result (D-004) |
| `node:26-bookworm-slim` has no libssl, so Prisma cannot load its engine | `Prisma failed to detect the libssl/openssl version` | full `node:26.15.1-bookworm` image |
| Wasp telemetry host blocked | 403 for `app.posthog.com` | `WASP_TELEMETRY_DISABLE=1` |

## Not tried

- macOS / Docker Desktop and Windows. The tool binds its services to the
  gateway address of a Linux bridge network; on Docker Desktop that address is
  inside a VM. لم يُجرّب.
- Rootless Docker. لم يُجرّب.
- The GitHub Action (`action.yml`) and the workflows on GitHub's runners.
  لم يُجرّب.
- Printing the reports from a web browser. They were checked as A4 PDFs
  rendered with WeasyPrint 66.0 (D-020), not in Chrome or Firefox. لم يُجرّب.
- Dependency advisories from OSV: the network policy here refused
  `api.osv.dev`.
