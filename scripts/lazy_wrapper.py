#!/usr/bin/env python3
"""Zero-copy lazy-sleep entrypoint for headless SuperTuxKart server.

While idle, binds STK's UDP port(s) and waits for any incoming datagram.
If the wake packet is a LAN server discovery query (`stk-server` or
`stk-server-port`), immediately replies with a valid STK 1.5 discovery
response so the server shows up on the client's Find Server screen on the
very first refresh while `supertuxkart` boots in parallel.
Then immediately closes its sockets and launches `supertuxkart` so STK
handles all networking directly with zero packet proxying overhead.
Monitors STK's stdout for peer count (`There are now N peers.`) and stops
STK once 0 peers have been connected for IDLE_TIMEOUT_SECONDS.
"""

from __future__ import annotations

import os
import re
import select
import signal
import socket
import subprocess
import sys
import time
from typing import Any, Callable

PEER_RE = re.compile(r"There are now (\d+) peers\.")
XML_ROOT_VER_RE = re.compile(r'<server-config\b[^>]*\bversion="(\d+)"')
XML_TAG_VAL_RE = re.compile(r'<([a-z0-9-]+)\b[^>]*\bvalue="([^"]*)"')


def parse_peer_count(line: str) -> int | None:
    """Extract peer count from an STKHost log line, or return None."""
    m = PEER_RE.search(line)
    return int(m.group(1)) if m else None


def encode_stk_string(value: str) -> bytes:
    """Encode a string matching STK's BareNetworkString::encodeString (uint8 len + UTF-8)."""
    raw = value.encode("utf-8")[:255]
    return bytes([len(raw)]) + raw


def decode_stk_string(data: bytes) -> str | None:
    """Decode a leading STK BareNetworkString (uint8 len + UTF-8), or None if malformed."""
    if not data:
        return None
    length = data[0]
    if len(data) < 1 + length:
        return None
    return data[1 : 1 + length].decode("utf-8", errors="replace")


def extract_server_config_path(argv: list[str]) -> str | None:
    """Find --server-config=<path> or --server-config <path> in CLI args."""
    for i, arg in enumerate(argv):
        if arg.startswith("--server-config="):
            return arg.split("=", 1)[1]
        if arg == "--server-config" and i + 1 < len(argv):
            return argv[i + 1]
    return None


def load_server_metadata(
    config_path: str | None,
    default_port: int = 2759,
) -> dict[str, Any]:
    """Read LAN discovery fields from STK's server_config.xml (python3-minimal safe)."""
    meta: dict[str, Any] = {
        "version": 6,
        "name": "Family STK Server",
        "max_players": 8,
        "port": default_port,
        "difficulty": 1,
        "mode": 3,
        "has_password": False,
    }
    if not config_path or not os.path.isfile(config_path):
        return meta
    try:
        with open(config_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return meta

    m_ver = XML_ROOT_VER_RE.search(text)
    if m_ver:
        meta["version"] = int(m_ver.group(1))

    values = dict(XML_TAG_VAL_RE.findall(text))
    if values.get("server-name"):
        meta["name"] = values["server-name"]
    for xml_tag, key in (
        ("server-max-players", "max_players"),
        ("server-port", "port"),
        ("server-difficulty", "difficulty"),
        ("server-mode", "mode"),
    ):
        raw = values.get(xml_tag)
        if raw is not None:
            try:
                meta[key] = int(raw)
            except ValueError:
                pass
    if "private-server-password" in values:
        meta["has_password"] = bool(values["private-server-password"])
    return meta


def build_lan_discovery_reply(meta: dict[str, Any]) -> bytes:
    """Build a raw UDP reply matching STKHost::handleDirectSocketRequest (STK 1.5)."""
    return (
        int(meta["version"]).to_bytes(4, "big")
        + encode_stk_string(str(meta["name"]))
        + bytes([int(meta["max_players"]) & 0xFF, 0])
        + (int(meta["port"]) & 0xFFFF).to_bytes(2, "big")
        + bytes([
            int(meta["difficulty"]) & 0xFF,
            int(meta["mode"]) & 0xFF,
            1 if meta.get("has_password") else 0,
            0,  # game_started = 0 (WAITING_FOR_START_GAME)
        ])
        + encode_stk_string("")  # current_track
    )


def build_port_reply(port: int) -> bytes:
    """Build a raw UDP reply for STK's `stk-server-port` query."""
    return (int(port) & 0xFFFF).to_bytes(2, "big")


def parse_ports(port_str: str, discovery_str: str) -> list[int]:
    ports: list[int] = []
    for raw in (port_str, discovery_str):
        val = int(raw.strip())
        if val > 0 and val not in ports:
            ports.append(val)
    if not ports:
        raise ValueError("At least one UDP port must be > 0")
    return ports


def wait_for_udp_wake(
    ports: list[int],
    bind_host: str = "0.0.0.0",
    should_stop: Callable[[], bool] = lambda: False,
    poll_interval: float = 0.5,
    server_meta: dict[str, Any] | None = None,
) -> int | None:
    """Bind UDP ports, block until a datagram arrives, reply if discovery, close sockets."""
    sockets: list[tuple[int, socket.socket]] = []
    try:
        for port in ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, port))
            sock.setblocking(False)
            sockets.append((port, sock))

        print(
            f"[lazy-wrapper] Sleeping on UDP ports {ports} (waiting for first packet)...",
            flush=True,
        )
        raw_socks = [s for _, s in sockets]
        while not should_stop():
            readable, _, _ = select.select(raw_socks, [], [], poll_interval)
            if readable:
                woke_sock = readable[0]
                try:
                    data, addr = woke_sock.recvfrom(2048)
                    woke_port = next(p for p, s in sockets if s is woke_sock)
                    cmd = decode_stk_string(data)
                    if server_meta is not None and cmd == "stk-server":
                        try:
                            woke_sock.sendto(build_lan_discovery_reply(server_meta), addr)
                            print(
                                f"[lazy-wrapper] Wake LAN query from {addr[0]}:{addr[1]} on UDP/{woke_port} "
                                "(sent instant discovery reply)",
                                flush=True,
                            )
                        except OSError:
                            pass
                    elif server_meta is not None and cmd == "stk-server-port":
                        try:
                            woke_sock.sendto(build_port_reply(server_meta["port"]), addr)
                            print(
                                f"[lazy-wrapper] Wake port query from {addr[0]}:{addr[1]} on UDP/{woke_port} "
                                "(sent instant port reply)",
                                flush=True,
                            )
                        except OSError:
                            pass
                    else:
                        print(
                            f"[lazy-wrapper] Wake packet ({len(data)}B) from {addr[0]}:{addr[1]} on UDP/{woke_port}",
                            flush=True,
                        )
                    return woke_port
                except OSError:
                    continue
        return None
    finally:
        for _, sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


def terminate_process(proc: subprocess.Popen[Any], grace_seconds: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)


def run_server_until_idle(
    cmd: list[str],
    idle_timeout: float,
    should_stop: Callable[[], bool] = lambda: False,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Launch STK, stream logs, and stop it after `idle_timeout` seconds at 0 peers."""
    print(f"[lazy-wrapper] Starting STK: {' '.join(cmd)}", flush=True)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = bytearray()

    peers = 0
    zero_since: float | None = clock()

    def process_line(raw_line: bytes) -> None:
        nonlocal peers, zero_since
        line = raw_line.decode("utf-8", errors="replace")
        sys.stdout.write(line)
        sys.stdout.flush()
        new_peers = parse_peer_count(line)
        if new_peers is not None:
            peers = new_peers
            if peers > 0:
                zero_since = None
            elif zero_since is None:
                zero_since = clock()

    def drain_available() -> bool:
        """Read one available chunk from fd and process all complete lines. Returns False on EOF."""
        chunk = os.read(fd, 4096)
        if not chunk:
            if buf:
                process_line(bytes(buf))
                buf.clear()
            return False
        buf.extend(chunk)
        while True:
            nl = buf.find(b"\n")
            if nl < 0:
                break
            process_line(bytes(buf[: nl + 1]))
            del buf[: nl + 1]
        return True

    try:
        while True:
            if should_stop():
                print("[lazy-wrapper] Shutdown signal received; stopping STK.", flush=True)
                terminate_process(proc)
                return "signal"

            readable, _, _ = select.select([fd], [], [], 0.2)
            if readable:
                eof = not drain_available()
                if eof and proc.poll() is not None:
                    print(f"[lazy-wrapper] STK exited with code {proc.returncode}.", flush=True)
                    return "exited"
            elif proc.poll() is not None:
                while True:
                    r, _, _ = select.select([fd], [], [], 0)
                    if not r or not drain_available():
                        break
                if buf:
                    process_line(bytes(buf))
                    buf.clear()
                print(f"[lazy-wrapper] STK exited with code {proc.returncode}.", flush=True)
                return "exited"

            if peers == 0 and zero_since is not None and (clock() - zero_since) >= idle_timeout:
                print(
                    f"[lazy-wrapper] Idle for {idle_timeout:.0f}s with 0 peers; putting STK to sleep.",
                    flush=True,
                )
                terminate_process(proc)
                return "idle_timeout"
    finally:
        if proc.poll() is None:
            terminate_process(proc)
        if proc.stdout is not None:
            proc.stdout.close()


def link_baked_addons(
    baked_dir: str = "/home/stk/.local/share/supertuxkart/addons",
    home_dir: str | None = None,
    xdg_data_home: str | None = None,
) -> list[str]:
    """Expose baked-in add-ons when running with an alternate HOME (e.g. --user 65534 -e HOME=/tmp)."""
    if not os.path.isdir(baked_dir):
        return []
    data_home = (
        xdg_data_home
        if xdg_data_home is not None
        else os.environ.get("XDG_DATA_HOME", "")
    )
    if not data_home:
        home = home_dir if home_dir is not None else os.environ.get("HOME", "")
        if not home:
            return []
        data_home = os.path.join(home, ".local", "share")
    user_addons = os.path.join(data_home, "supertuxkart", "addons")
    if os.path.realpath(user_addons) == os.path.realpath(baked_dir):
        return []

    linked: list[str] = []
    for sub in ("tracks", "karts"):
        src = os.path.join(baked_dir, sub)
        dst = os.path.join(user_addons, sub)
        if os.path.isdir(src) and not os.path.lexists(dst):
            try:
                os.makedirs(user_addons, exist_ok=True)
                os.symlink(src, dst)
                linked.append(sub)
            except OSError:
                pass
    return linked


def main(argv: list[str]) -> int:
    stk_bin = os.environ.get("STK_BIN", "/opt/stk/bin/supertuxkart")
    idle_timeout = float(os.environ.get("IDLE_TIMEOUT_SECONDS", "3600"))
    cmd = [stk_bin, *argv[1:]]

    linked = link_baked_addons()
    if linked:
        print(f"[lazy-wrapper] Linked baked add-ons into active HOME: {', '.join(linked)}", flush=True)

    # Non-server invocations (e.g. --connect-now AI test client) or disabled lazy mode
    if idle_timeout <= 0 or any(a.startswith("--connect-now") for a in argv[1:]):
        os.execv(stk_bin, cmd)

    img_ver = os.environ.get("IMAGE_VERSION", "dev")
    stk_ver = os.environ.get("STK_VERSION", "unknown")
    enet_mtu = os.environ.get("ENET_MTU", "1200")
    print(
        f"[lazy-wrapper] supertuxkart-server-low-mtu {img_ver} "
        f"(STK {stk_ver}, ENet MTU {enet_mtu}, idle timeout {idle_timeout:.0f}s)",
        flush=True,
    )

    default_port = int(os.environ.get("STK_PORT", "2759"))
    ports = parse_ports(
        str(default_port),
        os.environ.get("STK_DISCOVERY_PORT", "2757"),
    )
    server_meta = load_server_metadata(
        extract_server_config_path(argv[1:]),
        default_port=default_port,
    )

    stop = False

    def handle_signal(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    while not stop:
        woke = wait_for_udp_wake(
            ports,
            should_stop=lambda: stop,
            server_meta=server_meta,
        )
        if woke is None or stop:
            break
        reason = run_server_until_idle(
            cmd,
            idle_timeout=idle_timeout,
            should_stop=lambda: stop,
        )
        if reason == "signal":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
