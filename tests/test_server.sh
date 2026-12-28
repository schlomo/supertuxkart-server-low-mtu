#!/usr/bin/env bash
set -euo pipefail

IMAGE="${1:?Usage: $0 <image>}"
MAX_IP_LEN="${MAX_IP_LEN:-1280}"
PORT=2759
WORKDIR="$(mktemp -d)"
PCAP="${WORKDIR}/stk.pcap"
SERVER_LOG="${WORKDIR}/server.log"
CLIENT_LOG="${WORKDIR}/client.log"

cleanup() {
  docker rm -f stk-test-server stk-test-client >/dev/null 2>&1 || true
  if [[ -n "${TCPDUMP_PID:-}" ]]; then
    kill "${TCPDUMP_PID}" >/dev/null 2>&1 || true
    wait "${TCPDUMP_PID}" >/dev/null 2>&1 || true
  fi
  rm -rf "${WORKDIR}"
}
trap cleanup EXIT

cat > "${WORKDIR}/test_server_config.xml" <<'XML'
<?xml version="1.0"?>
<server-config version="6">
    <server-name value="CI Test Server" />
    <server-port value="2759" />
    <server-mode value="3" />
    <server-difficulty value="0" />
    <wan-server value="false" />
    <enable-console value="false" />
    <server-max-players value="4" />
    <private-server-password value="" />
    <track-voting value="false" />
    <voting-timeout value="3" />
    <validating-player value="false" />
    <firewalled-server value="false" />
    <ipv6-connection value="false" />
    <owner-less value="true" />
    <start-game-counter value="2" />
    <min-start-game-players value="2" />
    <official-karts-threshold value="1" />
    <official-tracks-threshold value="0.7" />
    <server-configurable value="false" />
    <sql-management value="false" />
</server-config>
XML

echo "==> Starting packet capture on loopback UDP/${PORT}"
tcpdump -i lo -U -w "${PCAP}" "udp port ${PORT}" >/dev/null 2>&1 &
TCPDUMP_PID=$!
sleep 1

echo "==> Starting STK server container (${IMAGE}) with read_only=true"
docker run -d --name stk-test-server \
  --network host \
  --read-only \
  --tmpfs /tmp \
  --tmpfs /home/stk/.config/supertuxkart \
  --tmpfs /home/stk/.local/share/supertuxkart \
  -v "${WORKDIR}/test_server_config.xml:/etc/stk/test_server_config.xml:ro" \
  "${IMAGE}" --server-config=/etc/stk/test_server_config.xml --connection-debug

for _ in $(seq 1 30); do
  if docker logs stk-test-server 2>&1 | grep -q "Listening has been started"; then
    break
  fi
  sleep 0.5
done

if ! docker logs stk-test-server 2>&1 | grep -q "Listening has been started"; then
  echo "ERROR: Server failed to start listening"
  docker logs stk-test-server
  exit 1
fi

echo "==> Connecting 2 network AI clients to trigger full race start"
docker run -d --name stk-test-client \
  --network host \
  --read-only \
  --tmpfs /tmp \
  --tmpfs /home/stk/.config/supertuxkart \
  --tmpfs /home/stk/.local/share/supertuxkart \
  "${IMAGE}" --connect-now=127.0.0.1:${PORT} --network-ai=2 --no-graphics

RACE_STARTED=0
for _ in $(seq 1 60); do
  if docker logs stk-test-server 2>&1 | grep -q "Max ping from peers"; then
    RACE_STARTED=1
    break
  fi
  sleep 1
done

# Let a few seconds of live race state packets flow
sleep 5

docker logs stk-test-server > "${SERVER_LOG}" 2>&1 || true
docker logs stk-test-client > "${CLIENT_LOG}" 2>&1 || true

kill "${TCPDUMP_PID}" >/dev/null 2>&1 || true
wait "${TCPDUMP_PID}" >/dev/null 2>&1 || true
unset TCPDUMP_PID

if [[ "${RACE_STARTED}" -ne 1 ]]; then
  echo "ERROR: Race did not reach start phase within timeout"
  echo "--- SERVER LOG ---"
  tail -n 100 "${SERVER_LOG}"
  echo "--- CLIENT LOG ---"
  tail -n 60 "${CLIENT_LOG}"
  exit 1
fi

echo "==> Verifying captured UDP packets stay <= ${MAX_IP_LEN} bytes (unfragmented)"
python3 - "${PCAP}" "${MAX_IP_LEN}" <<'PY'
import struct
import sys

pcap_path = sys.argv[1]
max_allowed = int(sys.argv[2])

with open(pcap_path, "rb") as f:
    ghdr = f.read(24)
    if len(ghdr) < 24:
        sys.exit("ERROR: Empty or invalid pcap")
    magic = struct.unpack("<I", ghdr[:4])[0]
    endian = "<" if magic == 0xA1B2C3D4 else ">"
    linktype = struct.unpack(endian + "I", ghdr[20:24])[0]

    count = 0
    max_ip_len = 0
    oversized = []
    fragmented = 0

    while True:
        phdr = f.read(16)
        if len(phdr) < 16:
            break
        _, _, incl_len, _ = struct.unpack(endian + "IIII", phdr)
        pkt = f.read(incl_len)
        if linktype == 1:      # Ethernet (Linux lo)
            offset = 14
        elif linktype == 113:  # Linux SLL
            offset = 16
        elif linktype == 0:    # BSD loopback
            offset = 4
        else:
            sys.exit(f"ERROR: Unsupported pcap linktype {linktype}")

        if len(pkt) < offset + 20:
            continue
        version = pkt[offset] >> 4
        if version != 4:
            continue
        ip_len = struct.unpack("!H", pkt[offset + 2 : offset + 4])[0]
        flags_frag = struct.unpack("!H", pkt[offset + 6 : offset + 8])[0]
        mf = (flags_frag & 0x2000) != 0
        frag_off = flags_frag & 0x1FFF
        count += 1
        if ip_len > max_ip_len:
            max_ip_len = ip_len
        if ip_len > max_allowed:
            oversized.append(ip_len)
        if mf or frag_off != 0:
            fragmented += 1

print(f"Captured IPv4 UDP packets: {count}, max IP length: {max_ip_len} bytes, fragmented: {fragmented}")
if count < 10:
    sys.exit(f"ERROR: Expected at least 10 UDP packets, saw only {count}")
if oversized:
    sys.exit(f"ERROR: Found {len(oversized)} packets exceeding {max_allowed} bytes (max={max(oversized)})")
if fragmented:
    sys.exit(f"ERROR: Found {fragmented} fragmented IPv4 packets")
print(f"PASS: All {count} UDP packets fit within {max_allowed} bytes without fragmentation.")
PY
