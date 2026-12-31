# syntax=docker/dockerfile:1
FROM debian:bookworm-slim AS builder

ARG STK_VERSION=1.5
ARG ENET_MTU=1150

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl jq python3 xz-utils \
    build-essential cmake pkg-config \
    libcurl4-openssl-dev libssl-dev zlib1g-dev libsqlite3-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN set -eux; \
    SRC_URL=""; \
    for ext in tar.gz tar.xz tar.bz2; do \
      CANDIDATE="https://github.com/supertuxkart/stk-code/releases/download/${STK_VERSION}/SuperTuxKart-${STK_VERSION}-src.${ext}"; \
      if curl -fsSLI "${CANDIDATE}" >/dev/null 2>&1; then \
        SRC_URL="${CANDIDATE}"; \
        break; \
      fi; \
    done; \
    if [ -z "${SRC_URL}" ]; then \
      SRC_URL="$(curl -fsSL "https://api.github.com/repos/supertuxkart/stk-code/releases/tags/${STK_VERSION}" \
        | jq -r '.assets[] | select(.name | test("src\\.tar\\.(xz|gz|bz2)$"; "i")) | .browser_download_url' \
        | head -n 1)"; \
    fi; \
    test -n "${SRC_URL}"; \
    echo "Downloading STK source from ${SRC_URL}"; \
    case "${SRC_URL}" in \
      *.tar.gz|*.tgz) TAR_FLAG="-z" ;; \
      *.tar.xz|*.txz) TAR_FLAG="-J" ;; \
      *.tar.bz2|*.tbz2) TAR_FLAG="-j" ;; \
      *) TAR_FLAG="" ;; \
    esac; \
    curl -fsSL "${SRC_URL}" | tar -x ${TAR_FLAG} --strip-components=1

# Patch bundled ENet MTU (default 1400 -> ENET_MTU) AND fix enet_protocol_handle_connect()
# so the server clamps incoming client connect.mtu to host->mtu before echoing verifyConnect.mtu.
# Without the protocol.c patch, stock 1400-MTU clients override peer->mtu back to 1400!
RUN set -eux; \
    sed -i -E "s/(ENET_HOST_DEFAULT_MTU[[:space:]]*=[[:space:]]*)1400/\1${ENET_MTU}/" \
      lib/enet/include/enet/enet.h; \
    grep -Eq "ENET_HOST_DEFAULT_MTU[[:space:]]*=[[:space:]]*${ENET_MTU}" \
      lib/enet/include/enet/enet.h; \
    python3 -c 'from pathlib import Path; p=Path("lib/enet/protocol.c"); s=p.read_text(); old="\n    peer -> mtu = mtu;\n"; new="\n    if (mtu > host -> mtu)\n      mtu = host -> mtu;\n\n    peer -> mtu = mtu;\n"; assert s.count(old)==1; p.write_text(s.replace(old,new,1))'; \
    grep -q "if (mtu > host -> mtu)" lib/enet/protocol.c

# USE_SYSTEM_ENET=OFF guarantees our patched bundled lib/enet is compiled in.
# USE_IPV6=ON keeps the binary IPv6-capable if a user overrides server_config.xml;
# the built-in WARP config disables IPv6 at runtime (ipv6-connection="false").
RUN cmake -B build \
      -DSERVER_ONLY=ON \
      -DUSE_SYSTEM_ENET=OFF \
      -DUSE_IPV6=ON \
      -DCHECK_ASSETS=ON \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/opt/stk \
 && cmake --build build -j"$(nproc)" \
 && cmake --install build \
 && strip /opt/stk/bin/supertuxkart

# Slim server data while keeping logs clean:
# - Delete audio (.ogg/.opus/.wav/.mp3) and client-only shaders/translations/desktop files.
# - Replace textures (.png/.jpg/.jpeg/.webp) with hardlinks to a single 0-byte .dummy file:
#   in SERVER_ONLY builds, STKTexManager never decodes image bytes (it creates a ServerDummyTexture)
#   and only checks filename existence via FileManager::searchTexture(), so 0-byte hardlinks
#   cost 0 payload bytes while eliminating all missing-texture startup errors natively.
RUN set -eux; \
    DATA_DIR="/opt/stk/share/supertuxkart/data"; \
    for d in shaders po; do \
      rm -rf "${DATA_DIR}/${d}"; \
      mkdir -p "${DATA_DIR}/${d}"; \
    done; \
    rm -rf \
      "/opt/stk/share/applications" \
      "/opt/stk/share/icons" \
      "/opt/stk/share/metainfo"; \
    find "${DATA_DIR}" -type f \( \
      -iname '*.ogg' -o -iname '*.opus' -o -iname '*.wav' -o -iname '*.mp3' \
    \) -delete; \
    DUMMY="${DATA_DIR}/.dummy"; \
    : > "${DUMMY}"; \
    find "${DATA_DIR}" -type f \( \
      -iname '*.png' -o -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.webp' \
    \) -exec ln -f "${DUMMY}" {} \;

# Bake declared add-ons into /opt/stk-addons (copied into /home/stk/.local/share/supertuxkart/addons)
COPY addons.txt /tmp/addons.txt
COPY scripts/install_addons.py /tmp/install_addons.py
RUN python3 /tmp/install_addons.py /tmp/addons.txt /opt/stk-addons

FROM debian:bookworm-slim

ARG STK_VERSION=1.5
ARG ENET_MTU=1150
ARG IMAGE_VERSION=dev

RUN apt-get update && apt-get install -y --no-install-recommends \
    libcurl4 libssl3 zlib1g libsqlite3-0 ca-certificates python3-minimal \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 --shell /usr/sbin/nologin stk \
 && mkdir -p /home/stk/.cache/supertuxkart/cached-textures \
      /home/stk/.local/share/supertuxkart/screenshots \
      /home/stk/.local/share/supertuxkart/replay \
      /home/stk/.local/share/supertuxkart/grandprix \
      /home/stk/.local/share/supertuxkart/addons/icons \
      /home/stk/.local/share/supertuxkart/addons/tmp \
 && chown -R stk:stk /home/stk

COPY --from=builder /opt/stk /opt/stk
COPY --from=builder --chown=stk:stk /opt/stk-addons /home/stk/.local/share/supertuxkart/addons
RUN chmod -R a+rX /home/stk/.local/share/supertuxkart/addons
COPY server_config.xml /etc/stk/server_config.xml
COPY scripts/lazy_wrapper.py /opt/stk/bin/lazy_wrapper.py
RUN chmod +x /opt/stk/bin/lazy_wrapper.py

USER stk
ENV HOME=/home/stk \
    IDLE_TIMEOUT_SECONDS=3600 \
    STK_VERSION=${STK_VERSION} \
    ENET_MTU=${ENET_MTU} \
    IMAGE_VERSION=${IMAGE_VERSION}
EXPOSE 2759/udp 2757/udp
STOPSIGNAL SIGTERM

# Healthy whenever UDP/2759 (0x0AC7) is bound by either lazy_wrapper (sleeping) or supertuxkart (awake).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["/usr/bin/python3", "-c", "import sys; p=f':{int(__import__(\"os\").environ.get(\"STK_PORT\",2759)):04X} '; sys.exit(0 if p in open('/proc/net/udp').read() else 1)"]

ENTRYPOINT ["/usr/bin/python3", "-u", "/opt/stk/bin/lazy_wrapper.py"]
CMD ["--server-config=/etc/stk/server_config.xml"]
