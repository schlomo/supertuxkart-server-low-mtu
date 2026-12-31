# AGENTS.md — supertuxkart-server-low-mtu

Operational guide for AI agents and contributors maintaining this repository.

## Problem & Core Invariants

- **Root bug**: [supertuxkart/stk-code#5615](https://github.com/supertuxkart/stk-code/issues/5615) — STK's bundled ENet hardcodes `ENET_HOST_DEFAULT_MTU = 1400`, which breaks over 1280-byte MTU VPNs that drop IP fragments (notably Cloudflare Zero Trust / WARP).
- **Fix invariant**: `Dockerfile` MUST compile with `-DSERVER_ONLY=ON -DUSE_SYSTEM_ENET=OFF` and run `scripts/patch_enet_mtu.py` to (1) patch `ENET_HOST_DEFAULT_MTU` to `${ENET_MTU}` (default `1150`, safely below `cloudflared`'s 1200B QUIC datagram limit) in `lib/enet/include/enet/enet.h`, and (2) clamp incoming client `connect.mtu` to `host->mtu` in `lib/enet/protocol.c` (`enet_protocol_handle_connect()`).
- **Stock client invariant**: Never require client-side patches. With server-side `host->mtu` clamping, the server echoes the lower `verifyConnect.mtu`, which stock clients already honor in `enet_protocol_handle_verify_connect()`.
- **Clean-log slimming invariant**: Delete audio files, and replace stripped image textures (`.png`/`.jpg`/`.jpeg`/`.webp`) with **0-byte hardlinks** to a single `.dummy` file. In `SERVER_ONLY`, `STKTexManager` never decodes image bytes (`ServerDummyTexture`) and only checks filename existence via `FileManager::searchTexture()`, so 0-byte hardlinks give 0 payload bytes and zero missing-texture startup errors without filtering logs.
- **Stateless/read-only invariant**: Container runs as non-root `stk` (UID 1000) with `--read-only`, `STOPSIGNAL SIGTERM`, UDP port `HEALTHCHECK`, and `tmpfs` only on `/tmp` and `/home/stk/.config/supertuxkart`. Never mount `tmpfs` over `/home/stk/.local/share/supertuxkart`—baked-in add-ons live under `/home/stk/.local/share/supertuxkart/addons` (and `lazy_wrapper.py` auto-symlinks them into `$HOME` when running under an alternate UID/`HOME`).
- **Versioning invariant**: CI tags images with `:<stk_version>-<YYYYMMDD>.<rev_count>` (plus `:<stk_version>` and `:latest`), passes `IMAGE_VERSION` as a build-arg, and uses a workflow `concurrency` group so older builds cannot overwrite `:latest`.

## Repository Layout

- `STK_VERSION`: Single-line upstream `supertuxkart/stk-code` release tag (e.g. `1.5`).
- `Dockerfile`: Multi-stage `debian:bookworm-slim` build; resolves upstream `*-src.tar.*` asset, invokes `scripts/patch_enet_mtu.py`, slims assets with 0-byte texture hardlinks, bakes add-ons, sets `HEALTHCHECK` and `STOPSIGNAL SIGTERM`.
- `scripts/patch_enet_mtu.py`: Dedicated, unit-tested patcher for `lib/enet/include/enet/enet.h` and `lib/enet/protocol.c`.
- `server_config.xml`: Default no-auth LAN config baked into `/etc/stk/server_config.xml`.
- `addons.txt` + `scripts/install_addons.py`: One-line declarative add-on installer with Zip Slip protection and 0-byte texture hardlinks (each entry commented with in-game name & URL). Arenas map to `addons/tracks/`.
- `docker-compose.yml`: Hardened reference Docker Compose deployment (`network_mode: host`, `cap_drop: ALL`, `no-new-privileges`, bounded `tmpfs`).
- `scripts/lazy_wrapper.py`: Zero-copy lazy-sleep entrypoint (`python3-minimal` safe; binds UDP `2759`/`2757` while idle, sends instant STK 1.5 `stk-server` / `stk-server-port` replies from `server_config.xml` on wake, auto-links baked add-ons for alternate `HOME`, releases ports and spawns `supertuxkart`, tracks peers via unbuffered `os.read()`, and sleeps after `IDLE_TIMEOUT_SECONDS` at 0 peers).
- `tests/test_lazy_wrapper.py`: Unit tests for peer-count parsing, `server_config.xml` metadata loading, instant LAN discovery reply wire format, UDP wake + socket release, burst-line peer tracking, and alternate-`HOME` add-on symlinking.
- `tests/test_static.py`: Fast stdlib unit tests for config, Dockerfile invariants, `patch_enet_mtu.py`, compose, add-on parser/hardlink slimmer, and Zip Slip rejection.
- `tests/test_server.sh`: Live integration test (core track check, baked-in config boot check, lazy-sleep wake/re-sleep check, 2-AI race with `tcpdump` verifying every IPv4 UDP packet on port 2759 is `<= 1280` bytes and unfragmented).
- `.github/workflows/build-test-publish.yml`: Native `ubuntu-latest` (`amd64`) + `ubuntu-24.04-arm` (`arm64`) matrix with SHA-pinned Actions, `concurrency` guard, per-arch live tests, digest push, and manifest merge.
- `.github/workflows/track-upstream.yml` & `.github/dependabot.yml`: Daily upstream STK release check + weekly grouped Dependabot PRs.

## TDD & Verification Workflow

Follow red-then-green TDD and run all checks locally before pushing:

1. **Static & wrapper unit tests (always run locally with `-W error`)**:
   ```bash
   python3 -W error -m unittest discover -s tests -p 'test_*.py' -v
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

- **KISS & fail loudly**: Missing upstream tarballs, failed `sed` MTU patches, Zip Slip archives, or missing `track.xml`/`kart.xml` in add-ons must abort the build immediately.
- **No AI code upstream to `supertuxkart/stk-code`**: Upstream's PR agreement explicitly forbids AI-generated code. Keep this repo cleanly separated; any upstream PR must be hand-written by a human.
- **GitHub Actions workflows**: Keep `.github/workflows/*.yml` valid YAML; note that GitHub Apps without the `workflows` permission cannot push workflow files directly.
