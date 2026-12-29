# Where it runs

| Needs | Tested with |
|---|---|
| Linux on x86_64 | Ubuntu 24.04 |
| Docker with Compose | Engine 29.10, Compose 5.8 |
| [uv](https://docs.astral.sh/uv/) | 0.11.32; it brings Python 3.12 |
| For the benchmark apps only | git, curl, and about 5 GB of disk for each app version |

The results in this repository come from the `full` workflow on GitHub's own
runners. Every image, download and upstream commit it uses is pinned.

## Not tried

- macOS, Windows and Docker Desktop. The tool binds its services to the gateway
  address of a Linux bridge network; on Docker Desktop that address is inside a
  virtual machine.
- Rootless Docker and Podman.
