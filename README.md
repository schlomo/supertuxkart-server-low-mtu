# supertuxkart-server-low-mtu

A slim, stateless, MTU-patched headless [SuperTuxKart](https://supertuxkart.net/) LAN server image (`linux/amd64`, `linux/arm64`) published to `ghcr.io/schlomo/supertuxkart-server-low-mtu`.

## Why This Image Exists

Stock SuperTuxKart bundles ENet with a hardcoded `ENET_HOST_DEFAULT_MTU = 1400`. When a race starts, the server sends a ~1463-byte packet whose first ENet fragment (~1400 bytes) exceeds the 1280-byte tunnel MTU of VPNs like **Cloudflare Zero Trust (WARP)**, WireGuard, or IPv6-encapsulated tunnels. Because edge UDP proxies like Cloudflare WARP drop fragmented or oversized inner UDP packets, remote players join the lobby and then time out the moment the race starts (see [supertuxkart/stk-code#5615](https://github.com/supertuxkart/stk-code/issues/5615)).

## Key Features

1. **Works with 100% stock clients**: Patches both `ENET_HOST_DEFAULT_MTU` (`1400` → `1150`, leaving headroom under `cloudflared`'s 1200-byte QUIC datagram ceiling) **and** ENet's server-side `enet_protocol_handle_connect()` (`lib/enet/protocol.c`) to clamp incoming client `connect.mtu` to `host->mtu`. Stock Play Store Android, Chromebook, and desktop clients honor the lower `verifyConnect.mtu` automatically.
2. **Zero-copy lazy on-demand sleep + instant LAN discovery**:
   - While idle, a tiny Python wrapper binds UDP `2759` (game) and `2757` (LAN discovery) using ~0% CPU and ~15 MB RAM.
   - When a client opens *Find Server* (which only waits 1 second for LAN replies) or queries the server port, the wrapper **immediately replies** (< 5 ms) with a valid STK 1.5 response built from `server_config.xml`, closes its sockets, and launches `supertuxkart` in parallel. The server shows up on the **very first refresh**, and once awake, STK handles 100% of UDP packets directly with zero proxying overhead.
   - After 1 hour with 0 connected players (`IDLE_TIMEOUT_SECONDS=3600`; set `0` for always-on), the wrapper stops STK and goes back to sleep.
3. **Slim image with natively quiet logs (0-byte texture hardlinks)**:
   - Compiled with `-DSERVER_ONLY=ON` and stripped of client-only audio, shaders, and translations (~385 MB).
   - Instead of deleting `.png`/`.jpg`/`.webp` textures (which triggers ~1,000 missing-texture startup errors because STK's `FileManager::searchTexture()` checks filename existence before creating a `ServerDummyTexture`), every stripped texture is replaced by a **0-byte hardlink** to a single empty `.dummy` inode—0 bytes of payload and zero log spam without masking real errors.
4. **Stateless, read-only, non-root, health-checked**: No SQLite database, no writable volumes required, built-in `HEALTHCHECK` verifying UDP `2759` is bound (whether sleeping or awake), `STOPSIGNAL SIGTERM` for clean shutdown, and automatic add-on symlinking when overriding `user:` / `HOME`.
5. **Meaningful version tags**: Every build publishes `:latest`, `:<stk_version>` (e.g. `:1.5`), and an immutable sortable tag `:<stk_version>-<YYYYMMDD>.<rev_count>` (e.g. `:1.5-20261231.23`) alongside full OCI labels and startup version logging.
6. **Verified by TDD & live `tcpdump` on native `amd64` + `arm64` runners**: Every push runs unit tests plus a live 2-AI race capturing UDP packets with `tcpdump` to prove zero IPv4 UDP packets exceed `1280` bytes or fragment.
7. **Tracks upstream STK releases**: Daily GitHub Actions check opens a PR when `supertuxkart/stk-code` ships a new release.

## Quick Start

### Docker Compose

```yaml
services:
  stk-server:
    image: ghcr.io/schlomo/supertuxkart-server-low-mtu:latest
    container_name: stk-server
    restart: unless-stopped
    read_only: true
    network_mode: host
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    stop_grace_period: 15s
    environment:
      - IDLE_TIMEOUT_SECONDS=3600
    tmpfs:
      - /tmp:rw,noexec,nosuid,size=64m
      - /home/stk/.config/supertuxkart:rw,noexec,nosuid,size=16m
```

### Podman + systemd (Raspberry Pi / Linux server)

```ini
[Unit]
Description=SuperTuxKart Low-MTU LAN Server
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
Restart=on-failure
RestartSec=5s
TimeoutStartSec=300
TimeoutStopSec=30

ExecStartPre=-podman rm -f stk-server
ExecStartPre=-podman pull ghcr.io/schlomo/supertuxkart-server-low-mtu:latest
ExecStart=podman run --rm \
  --name stk-server \
  --log-driver=none \
  --network=host \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --tmpfs /home/stk/.config/supertuxkart:rw,noexec,nosuid,size=16m \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  ghcr.io/schlomo/supertuxkart-server-low-mtu:latest
ExecStop=-podman stop -t 10 stk-server

[Install]
WantedBy=multi-user.target
```

Mount a custom file over `/etc/stk/server_config.xml:ro` only if you want to override defaults.

## Connecting Clients

- **On the same LAN**: Open *Online → LAN → Find Server* — the server wakes and appears on the first refresh.
- **Remote over VPN (e.g. Cloudflare WARP / Tailscale / WireGuard)**: Open *Online → LAN → Enter server address* and enter `<host>:2759`. Access control is delegated to your VPN, so no in-game password is required.

## Key `server_config.xml` Settings

| Setting | Value | Why |
| :--- | :--- | :--- |
| `wan-server` | `false` | Private LAN mode; no dependency on `online.supertuxkart.net` or public server list. |
| `private-server-password` | `""` | No in-game password; access is gated by VPN / LAN. |
| `owner-less` / `server-configurable` | `false` / `true` | First player in the lobby becomes owner and picks game mode & difficulty in STK's UI. |
| `official-tracks-threshold` | `0.7` | Stock Android APKs omit some official tracks; higher values silently reject Android players. |
| `ipv6-connection` | `false` | Keeps traffic on IPv4 (WARP drops inner IPv6 fragments; CGNAT path is IPv4). Binary still compiles with `USE_IPV6=ON` for custom configs. |
| `high-ping-workaround` | `true` | Keeps cross-region play (e.g. 60–80 ms RTT) smooth. |
| `sql-management` | `false` | Keeps the container fully stateless and read-only. |

## Adding Add-Ons (One-Line Change)

Official **Hacienda** (`data/tracks/hacienda`) is already bundled in core STK 1.5 and verified in CI.

To bake additional community tracks, arenas, or karts into the image, add **one line** to `addons.txt`:

```text
tracks/old-hacienda
# Or pin a direct zip URL (works even if online.supertuxkart.net is offline):
tracks/my-track https://example.com/my-track.zip
```

### How to find `<type>/<id>` for `addons.txt`
1. **STK Add-ons catalog XML**: Open `https://online.supertuxkart.net/dl/xml/online_assets.xml`, search for the track/arena/kart name, and copy its `id="..."` attribute (and optionally its `file="..."` zip URL).
2. **STK website**: On `https://online.supertuxkart.net/addons.php?type=tracks&name=<id>`, the `name=` query parameter is `<id>` (`type` is `tracks`, `arenas`, or `karts`).
3. **Installed STK client**: Check your local add-ons folder (`~/Library/Application Support/SuperTuxKart/Addons/tracks/` on macOS, `~/.local/share/supertuxkart/addons/tracks/` on Linux)—each subfolder name is the exact `<id>`.

> **Note**: STK servers do not push add-on files to clients—every player must also install the add-on in their own STK client (*Add-ons* menu) to vote for and race on it.

---

*Authored with Gemini (AI assistant).*
