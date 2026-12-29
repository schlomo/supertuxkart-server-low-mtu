#!/usr/bin/env bash
set -euo pipefail

IMAGE="${1:?Usage: $0 <image> [--expect-fail-mtu]}"
EXPECT_FAIL_MTU=0
if [[ "${2:-}" == "--expect-fail-mtu" ]]; then
  EXPECT_FAIL_MTU=1
fi

MAX_IP_LEN="${MAX_IP_LEN:-1280}"
PORT=2759
WORKDIR="$(mktemp -d)"
PCAP="${WORKDIR}/stk.pcap"
SERVER_LOG="${WORKDIR}/server.log"
CLIENT_LOG="${WORKDIR}/client.log"

cleanup() {
  docker rm -f stk-test-default stk-test-server stk-test-client >/dev/null 2>&1 || true
  if [[ -n "${TCPDUMP_PID:-}" ]]; then
    kill "${TCPDUMP_PID}" >/dev/null 2>&1 || true
    wait "${TCPDUMP_PID}" >/dev/null 2>&1 || true
  fi
  rm -rf "${WORKDIR}"
}
trap cleanup EXIT

echo "==> [1/3] Checking core tracks (including Hacienda) and baked-in add-ons"
docker run --rm --entrypoint /bin/sh "${IMAGE}" -c '
  test -f /opt/stk/share/supertuxkart/data/tracks/hacienda/track.xml
  test -d /home/stk/.local/share/supertuxkart/addons
'

echo "==> [2/3] Smoke-testing built-in no-auth /etc/stk/server_config.xml (read-only, eager mode)"
docker run -d --name stk-test-default \
  --read-only \
  -e IDLE_TIMEOUT_SECONDS=0 \
  --tmpfs /tmp \
  --tmpfs /home/stk/.config/supertuxkart \
  "${IMAGE}"

DEFAULT_OK=0
for _ in $(seq 1 30); do
  if docker logs stk-test-default 2>&1 | grep -q "Listening has been started"; then
    DEFAULT_OK=1
    break
  fi
  sleep 0.5
done
if [[ "${DEFAULT_OK}" -ne 1 ]]; then
  echo "ERROR: Built-in default config failed to start listening"
  docker logs stk-test-default
  exit 1
fi
docker rm -f stk-test-default >/dev/null

echo "==> [3/3] Testing lazy-sleep wake -> live 2-AI race + MTU <= ${MAX_IP_LEN}B -> idle re-sleep"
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

tcpdump -i lo -U -w "${PCAP}" "udp port ${PORT}" >/dev/null 2>&1 &
TCPDUMP_PID=$!
sleep 1

# Boot in lazy-sleep mode (IDLE_TIMEOUT_SECONDS=6) — STK must NOT start until UDP packet arrives
docker run -d --name stk-test-server \
  --network host \
  --read-only \
  -e IDLE_TIMEOUT_SECONDS=6 \
  --tmpfs /tmp \
  --tmpfs /home/stk/.config/supertuxkart \
  -v "${WORKDIR}/test_server_config.xml:/etc/stk/test_server_config.xml:ro" \
  "${IMAGE}" --server-config=/etc/stk/test_server_config.xml --connection-debug

SLEEPING_OK=0
for _ in $(seq 1 20); do
  if docker logs stk-test-server 2>&1 | grep -q "Sleeping on UDP ports"; then
    SLEEPING_OK=1
    break
  fi
  sleep 0.25
done
if [[ "${SLEEPING_OK}" -ne 1 ]]; then
  echo "ERROR: Wrapper did not enter lazy-sleep mode"
  docker logs stk-test-server
  exit 1
fi
if docker logs stk-test-server 2>&1 | grep -q "Starting STK:"; then
  echo "ERROR: STK started prematurely before any UDP packet arrived"
  docker logs stk-test-server
  exit 1
fi

# Connect 2 AI clients directly to the sleeping container (wrapper wakes STK and hands off UDP/2759)
docker run -d --name stk-test-client \
  --network host \
  --read-only \
  --tmpfs /tmp \
  --tmpfs /home/stk/.config/supertuxkart \
  "${IMAGE}" --connect-now=127.0.0.1:${PORT} --network-ai=2 --no-graphics

RACE_STARTED=0
for _ in $(seq 1 60); do
  if docker logs stk-test-server 2>&1 | grep -q "Max ping from peers"; then
    RACE_STARTED=1
    break
  fi
  sleep 1
done

sleep 5

docker logs stk-test-client > "${CLIENT_LOG}" 2>&1 || true

# Stop AI clients and verify wrapper puts STK back to sleep after idle timeout
docker rm -f stk-test-client >/dev/null 2>&1 || true

RESLEPT=0
for _ in $(seq 1 40); do
  SLEEP_COUNT="$(docker logs stk-test-server 2>&1 | grep -c "Sleeping on UDP ports" || true)"
  if [[ "${SLEEP_COUNT}" -ge 2 ]]; then
    RESLEPT=1
    break
  fi
  sleep 1
done

docker logs stk-test-server > "${SERVER_LOG}" 2>&1 || true

kill "${TCPDUMP_PID}" >/dev/null 2>&1 || true
wait "${TCPDUMP_PID}" >/dev/null 2>&1 || true
unset TCPDUMP_PID

if [[ "${RACE_STARTED}" -ne 1 ]]; then
  echo "ERROR: Race did not reach start phase after lazy wake"
  tail -n 80 "${SERVER_LOG}"
  tail -n 40 "${CLIENT_LOG}"
  exit 1
fi

if [[ "${RESLEPT}" -ne 1 ]]; then
  echo "ERROR: Wrapper did not return STK to sleep after clients disconnected"
  tail -n 60 "${SERVER_LOG}"
  exit 1
fi
echo "PASS: Lazy-sleep wake, live race, and post-disconnect re-sleep all verified."

python3 - "${PCAP}" "${MAX_IP_LEN}" "${EXPECT_FAIL_MTU}" <<'PY'
import struct
import sys

pcap_path = sys.argv[1]
max_allowed = int(sys.argv[2])
expect_fail = sys.argv[3] == "1"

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
        if linktype == 1:
            offset = 14
        elif linktype == 113:
            offset = 16
        elif linktype == 0:
            offset = 4
        else:
            sys.exit(f"ERROR: Unsupported pcap linktype {linktype}")

        if len(pkt) < offset + 20:
            continue
        if (pkt[offset] >> 4) != 4:
            continue
        ip_len = struct.unpack("!H", pkt[offset + 2 : offset + 4])[0]
        flags_frag = struct.unpack("!H", pkt[offset + 6 : offset + 8])[0]
        mf = (flags_frag & 0x2000) != 0
        frag_off = flags_frag & 0x1FFF
        count += 1
        max_ip_len = max(max_ip_len, ip_len)
        if ip_len > max_allowed:
            oversized.append(ip_len)
        if mf or frag_off != 0:
            fragmented += 1

print(f"Captured IPv4 UDP packets: {count}, max IP length: {max_ip_len}B, oversized(>{max_allowed}B): {len(oversized)}, fragmented: {fragmented}")
if count < 10:
    sys.exit(f"ERROR: Expected at least 10 UDP packets, saw only {count}")

if expect_fail:
    if not oversized:
        sys.exit(f"ERROR (RED TEST): Expected packets > {max_allowed}B on unpatched build, but max was {max_ip_len}B")
    print(f"PASS (RED TEST): Confirmed unpatched build emits oversized packets (max={max_ip_len}B > {max_allowed}B).")
else:
    if oversized:
        sys.exit(f"ERROR: Found {len(oversized)} packets exceeding {max_allowed}B (max={max(oversized)}B)")
    if fragmented:
        sys.exit(f"ERROR: Found {fragmented} fragmented IPv4 packets")
    print(f"PASS: All {count} UDP packets fit within {max_allowed}B without fragmentation.")
PY
