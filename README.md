# supertuxkart-server-low-mtu

A slim, stateless, MTU-patched headless [SuperTuxKart](https://supertuxkart.net/) LAN server image (`linux/amd64`, `linux/arm64`) published to `ghcr.io/schlomo/supertuxkart-server-low-mtu`.

## Intent & Problem Solved

Stock SuperTuxKart bundles ENet with a hardcoded `ENET_HOST_DEFAULT_MTU = 1400`. When a race starts, the server sends a ~1463-byte packet whose first ENet fragment (~1400 bytes) exceeds the 1280-byte tunnel MTU of VPNs like **Cloudflare Zero Trust (WARP)**. Because Cloudflare's edge UDP proxy drops fragmented/oversized inner UDP packets, remote players connect to the lobby and then time out the moment the race starts (see [supertuxkart/stk-code#5615](https://github.com/supertuxkart/stk-code/issues/5615)).

## Design Goals

1. **100% stock clients**: Family members play on unmanaged Android phones and Chromebooks. Patching `ENET_HOST_DEFAULT_MTU` to `1200` on the **server alone** works with unmodified Play Store / desktop clients because ENet negotiates `peer->mtu` down during connection setup.
2. **Lazy on-demand sleep (zero packet proxying)**: A tiny wrapper binds UDP `2759`/`2757` while idle, immediately releases the ports and launches `supertuxkart` on the first packet (so STK handles all race networking directly), and stops STK after 1 hour with 0 connected players (`IDLE_TIMEOUT_SECONDS=3600`; set `0` to keep always-on).
3. **Zero-config, stateless, read-only**: Safe to run on a Synology NAS (`schapnas`) alongside an existing `cloudflared` tunnel—no database, no writable state, ~60 MB RAM.
3. **Slim image**: Compiled with `-DSERVER_ONLY=ON` and stripped of client-only audio, textures, shaders, skins, fonts, and translations.
4. **Verified by TDD in CI**: Every build runs static config tests plus a live 2-AI race with `tcpdump` asserting zero IPv4 UDP packets exceed `1280` bytes or fragment.
5. **Tracks upstream releases**: Daily GitHub Actions check opens a PR when `supertuxkart/stk-code` ships a new release.

## Usage Context (`schapnas:2759`)

Designed for a private family LAN server hosted on a Synology NAS already connected via `cloudflared` private networking:
- **At home (LAN)** and **remote (DE / IL over Cloudflare WARP CGNAT)**: everyone connects to `schapnas:2759` (*Online → Enter server address*).
- **Access control**: Handled by Cloudflare Zero Trust enrollment, so the STK server itself requires no password.

```yaml
services:
  stk-server:
    image: ghcr.io/schlomo/supertuxkart-server-low-mtu:latest
    container_name: stk-server
    restart: unless-stopped
    read_only: true
    environment:
      - IDLE_TIMEOUT_SECONDS=3600
    tmpfs:
      - /tmp
      - /home/stk/.config/supertuxkart
    ports:
      - "2759:2759/udp"
      - "2757:2757/udp"
```

Mount a custom file over `/etc/stk/server_config.xml:ro` only if you want to override defaults.

## Key `server_config.xml` Settings

| Setting | Value | Why |
| :--- | :--- | :--- |
| `wan-server` | `false` | Private LAN mode; no dependency on `online.supertuxkart.net` or public server list. |
| `private-server-password` | `""` | No in-game password; access is gated by Cloudflare Zero Trust / LAN. |
| `owner-less` / `server-configurable` | `false` / `true` | First player in the lobby becomes owner and picks game mode & difficulty in STK's normal UI. |
| `official-tracks-threshold` | `0.7` | Stock Android APKs omit some official tracks; higher values silently reject Android players. |
| `ipv6-connection` | `false` | Keeps traffic on IPv4 (WARP drops inner IPv6 fragments; CGNAT path is IPv4). Binary still compiles with `USE_IPV6=ON` for custom configs. |
| `high-ping-workaround` | `true` | Keeps cross-region play (e.g. DE ↔ IL, ~60–75 ms) smooth. |
| `sql-management` | `false` | Keeps the container fully stateless and read-only. |

## Adding Add-Ons (One-Line Change)

Official **Hacienda** (`data/tracks/hacienda`) is already bundled in core STK 1.5 and verified in CI.

To bake additional community tracks, arenas, or karts into the image, add **one line** to `addons.txt`:

```text
tracks/old-hacienda
# Or pin a direct zip URL (works even if online.supertuxkart.net is offline):
tracks/my-track https://example.com/my-track.zip
```

### How to find the right `<type>/<id>` to put in `addons.txt`
1. **From the STK Add-ons catalog XML**: Open `https://online.supertuxkart.net/dl/xml/online_assets.xml`, search for the track/arena/kart name, and copy its `id="..."` attribute (and optionally its `file="..."` zip URL).
2. **From the STK website**: On `https://online.supertuxkart.net/addons.php?type=tracks&name=<id>`, the `name=` query parameter is the `<id>` (`type` is `tracks`, `arenas`, or `karts`).
3. **From an already-installed STK client**: Check your local add-ons folder (`~/Library/Application Support/SuperTuxKart/Addons/tracks/` on macOS, `~/.local/share/supertuxkart/addons/tracks/` on Linux)—each subfolder name is the exact `<id>`.

> **Note**: STK servers do not push add-on files to clients—every player must also install the add-on in their own STK client (*Add-ons* menu) to vote for and race on it.

---

*Initial repository setup authored with Gemini (AI assistant).*
