# supertuxkart-server

Slim, stateless, MTU-patched headless [SuperTuxKart](https://supertuxkart.net/) LAN server Docker image (`linux/amd64` and `linux/arm64`), built with `-DSERVER_ONLY=ON` and published to `ghcr.io/schlomo/supertuxkart-server`.

## Why this image exists

Stock SuperTuxKart's bundled ENet library hardcodes `ENET_HOST_DEFAULT_MTU = 1400`, which causes race-start packets (~1463 bytes) to be dropped over VPNs that enforce a 1280-byte MTU without forwarding IP fragments—such as Cloudflare Zero Trust / WARP (see [supertuxkart/stk-code#5615](https://github.com/supertuxkart/stk-code/issues/5615)).

This image patches `ENET_HOST_DEFAULT_MTU` to `1200` on the server. Because ENet negotiates `peer->mtu` during connection setup, **unmodified stock Android, Chromebook, macOS, Windows, and Linux clients** work out of the box.

## Features

- **Patched MTU (`1200` bytes)** verified in CI by running an actual race with network AI clients and asserting with `tcpdump` that every UDP IPv4 packet on port `2759` is `<= 1280` bytes and unfragmented.
- **Slim & stateless**: Built with `-DSERVER_ONLY=ON`, stripped of client-only music, sound effects, textures, shaders, skins, fonts, and translations. Runs as non-root (`uid 1000`) with `read_only: true`.
- **Built-in no-auth family config** (`/etc/stk/server_config.xml`):
  - LAN mode (`wan-server=false`), no password (authentication delegated to VPN / Cloudflare Zero Trust).
  - First player to join becomes lobby owner (`owner-less=false`, `server-configurable=true`) and can choose game mode and difficulty in the normal STK UI.
  - `official-tracks-threshold=0.7` so stock Android APK clients can join.
- **Tracks upstream releases**: Daily GitHub Actions check opens a PR whenever `supertuxkart/stk-code` publishes a new release.

## Quick Start (Synology NAS / Docker Compose)

```yaml
services:
  stk-server:
    image: ghcr.io/schlomo/supertuxkart-server:latest
    container_name: stk-server
    restart: unless-stopped
    read_only: true
    tmpfs:
      - /tmp
      - /home/stk/.config/supertuxkart
      - /home/stk/.local/share/supertuxkart
    ports:
      - "2759:2759/udp"
      - "2757:2757/udp"
```

To customize settings, mount your own config over `/etc/stk/server_config.xml:ro`.

---

*Initial repository setup generated with the assistance of Gemini (AI assistant).*
