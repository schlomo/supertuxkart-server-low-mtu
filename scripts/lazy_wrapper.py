#!/usr/bin/env python3
"""Zero-copy lazy-sleep entrypoint for headless SuperTuxKart server.

While idle, binds STK's UDP port(s) and waits for any incoming datagram.
On wake, immediately closes its sockets and launches `supertuxkart` so STK
handles all networking directly with zero packet proxying overhead.
Monitors STK's stdout for peer count (`There are now N peers.`) and stops
STK once 0 peers have been connected for IDLE_TIMEOUT_SECONDS, then goes
back to sleep.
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
from typing import Callable

PEER_RE = re.compile(r"There are now (\d+) peers\.")


def parse_peer_count(line: str) -> int | None:
    """Extract peer count from an STKHost log line, or return None."""
    m = PEER_RE.search(line)
    return int(m.group(1)) if m else None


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
) -> int | None:
    """Bind UDP ports, block until a datagram arrives, close sockets, return port."""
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


def terminate_process(proc: subprocess.Popen[str], grace_seconds: float = 5.0) -> None:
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
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    fd = proc.stdout.fileno()

    peers = 0
    zero_since: float | None = clock()

    try:
        while True:
            if should_stop():
                print("[lazy-wrapper] Shutdown signal received; stopping STK.", flush=True)
                terminate_process(proc)
                return "signal"

            if proc.poll() is not None:
                # Drain any remaining output
                for line in proc.stdout:
                    sys.stdout.write(line)
                sys.stdout.flush()
                print(f"[lazy-wrapper] STK exited with code {proc.returncode}.", flush=True)
                return "exited"

            readable, _, _ = select.select([fd], [], [], 0.5)
            if readable:
                line = proc.stdout.readline()
                if line:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    new_peers = parse_peer_count(line)
                    if new_peers is not None:
                        peers = new_peers
                        if peers > 0:
                            zero_since = None
                        elif zero_since is None:
                            zero_since = clock()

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


def main(argv: list[str]) -> int:
    stk_bin = os.environ.get("STK_BIN", "/opt/stk/bin/supertuxkart")
    idle_timeout = float(os.environ.get("IDLE_TIMEOUT_SECONDS", "3600"))
    cmd = [stk_bin, *argv[1:]]

    # Non-server invocations (e.g. --connect-now AI test client) or disabled lazy mode
    if idle_timeout <= 0 or any(a.startswith("--connect-now") for a in argv[1:]):
        os.execv(stk_bin, cmd)

    ports = parse_ports(
        os.environ.get("STK_PORT", "2759"),
        os.environ.get("STK_DISCOVERY_PORT", "2757"),
    )

    stop = False

    def handle_signal(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    while not stop:
        woke = wait_for_udp_wake(ports, should_stop=lambda: stop)
        if woke is None or stop:
            break
        reason = run_server_until_idle(cmd, idle_timeout=idle_timeout, should_stop=lambda: stop)
        if reason == "signal":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
