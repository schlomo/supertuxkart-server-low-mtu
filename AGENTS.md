# AGENTS.md — supertuxkart-server-low-mtu

Operational guide for AI agents and contributors maintaining this repository.

## Problem & Core Invariant

- **Root bug**: [supertuxkart/stk-code#5615](https://github.com/supertuxkart/stk-code/issues/5615) — STK's bundled ENet hardcodes `ENET_HOST_DEFAULT_MTU = 1400`, which breaks over 1280-byte MTU VPNs that drop IP fragments (notably Cloudflare Zero Trust / WARP).
- **Fix invariant**: `Dockerfile` MUST compile with `-DSERVER_ONLY=ON -DUSE_SYSTEM_ENET=OFF` and patch `ENET_HOST_DEFAULT_MTU` to `${ENET_MTU}` (default `1200`) in `lib/enet/include/enet/enet.h`, guarded by a failing `grep` check.
- **Stock client invariant**: Never require client-side patches. ENet negotiates `peer->mtu` down to the server's MTU during `ENetProtocolConnect`.
- **Stateless/read-only invariant**: Container runs as non-root `stk` (UID 1000) with `--read-only` and `tmpfs` only on `/tmp` and `/home/stk/.config/supertuxkart`. Never mount `tmpfs` over `/home/stk/.local/share/supertuxkart`—baked-in add-ons live under `/home/stk/.local/share/supertuxkart/addons`.

## Repository Layout

- `STK_VERSION`: Single-line upstream `supertuxkart/stk-code` release tag (e.g. `1.5`).
- `Dockerfile`: Multi-stage `debian:bookworm-slim` build; dynamically resolves upstream `*-src.tar.*` asset, patches ENet MTU, strips client-only media, bakes add-ons.
- `server_config.xml`: Default no-auth family LAN config baked into `/etc/stk/server_config.xml`.
- `addons.txt` + `scripts/install_addons.py`: One-line declarative add-on installer (supports `<type>/<id>` via `online_assets.xml` or `<type>/<id> <zip_url>`). Arenas map to `addons/tracks/`.
- `docker-compose.yml`: Reference Synology NAS deployment (`schapnas:2759`).
- `scripts/lazy_wrapper.py`: Zero-copy lazy-sleep entrypoint (binds UDP `2759`/`2757` while idle, releases ports and spawns `supertuxkart` on first packet, stops STK after `IDLE_TIMEOUT_SECONDS` at 0 peers via `There are now N peers.` log parsing).
- `tests/test_lazy_wrapper.py`: Unit tests for peer-count parsing, UDP wake + immediate socket release, and active-peer vs idle-timeout behavior.
- `tests/test_static.py`: Fast stdlib unit tests for config, Dockerfile, compose, and add-on parser/slimmer.
- `tests/test_server.sh`: Live integration test (core track check, baked-in config boot check, 2-AI race with `tcpdump` verifying every IPv4 UDP packet on port 2759 is `<= 1280` bytes and unfragmented).
- `.github/workflows/build-test-publish.yml`: Runs static + live tests on PR/push; publishes multi-arch (`linux/amd64,linux/arm64`) to GHCR only on green `main` / manual dispatch.
- `.github/workflows/track-upstream.yml`: Daily upstream release check opening a bump PR.

## TDD & Verification Workflow

Follow red-then-green TDD and run all checks before pushing:

1. **Static tests (always run locally)**:
   ```bash
   python3 -m unittest discover -s tests -p 'test_*.py' -v
   bash -n tests/test_server.sh
   ```
2. **Red control test (proves the test catches the upstream bug)**:
   ```bash
   docker build --build-arg ENET_MTU=1400 -t stk-server:unpatched .
   sudo ./tests/test_server.sh stk-server:unpatched --expect-fail-mtu
   ```
3. **Green integration test**:
   ```bash
   docker build --build-arg ENET_MTU=1200 -t stk-server:patched .
   sudo ./tests/test_server.sh stk-server:patched
   ```

## Conventions & Constraints

- **KISS & fail loudly**: Missing upstream tarballs, failed `sed` MTU patches, or missing `track.xml`/`kart.xml` in add-ons must abort the build immediately.
- **No AI code upstream to `supertuxkart/stk-code`**: Upstream's PR agreement explicitly forbids AI-generated code. Keep this repo cleanly separated; any upstream PR must be hand-written by a human.
- **GitHub Actions workflows**: Keep `.github/workflows/*.yml` valid YAML; note that GitHub Apps without the `workflows` permission cannot push workflow files directly.
