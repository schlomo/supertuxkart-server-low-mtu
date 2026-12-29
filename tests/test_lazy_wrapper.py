#!/usr/bin/env python3
"""Unit tests for the zero-copy lazy-sleep UDP wrapper."""

from __future__ import annotations

import importlib.util
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_wrapper():
    spec = importlib.util.spec_from_file_location(
        "lazy_wrapper", ROOT / "scripts" / "lazy_wrapper.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestLazyWrapper(unittest.TestCase):
    def test_parse_peer_count(self) -> None:
        mod = load_wrapper()
        self.assertEqual(
            mod.parse_peer_count("STKHost: 100.96.0.5:34086 has just connected. There are now 2 peers."),
            2,
        )
        self.assertEqual(
            mod.parse_peer_count("STKHost: 100.96.0.5:34086 has just disconnected. There are now 0 peers."),
            0,
        )
        self.assertIsNone(mod.parse_peer_count("ServerLobby: Starting the race loading."))

    def test_wait_for_udp_wake_and_releases_port(self) -> None:
        mod = load_wrapper()
        port = free_udp_port()
        result: list[int | None] = []

        t = threading.Thread(
            target=lambda: result.append(
                mod.wait_for_udp_wake([port], bind_host="127.0.0.1", poll_interval=0.05)
            ),
            daemon=True,
        )
        t.start()
        time.sleep(0.15)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.sendto(b"wake", ("127.0.0.1", port))
        t.join(timeout=3.0)

        self.assertEqual(result, [port])
        # Socket MUST be closed so STK can bind the exact same port immediately
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
            check.bind(("127.0.0.1", port))

    def test_run_server_stays_alive_with_peers_then_sleeps_when_empty(self) -> None:
        mod = load_wrapper()
        # Fake STK: connects 1 peer immediately, holds > idle_timeout (1.2s > 0.8s),
        # then disconnects to 0 peers and waits forever until terminated.
        fake_stk = (
            "import time, sys; "
            "print('STKHost: 127.0.0.1:9999 has just connected. There are now 1 peers.', flush=True); "
            "time.sleep(1.2); "
            "print('STKHost: 127.0.0.1:9999 has just disconnected. There are now 0 peers.', flush=True); "
            "time.sleep(30)"
        )
        t0 = time.monotonic()
        reason = mod.run_server_until_idle(
            [sys.executable, "-u", "-c", fake_stk],
            idle_timeout=0.8,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(reason, "idle_timeout")
        # Must have survived the 1.2s active period AND waited ~0.8s after 0 peers
        self.assertGreaterEqual(elapsed, 1.9)
        self.assertLess(elapsed, 5.0)


if __name__ == "__main__":
    unittest.main()
