#!/usr/bin/env python3
"""Unit tests for the zero-copy lazy-sleep UDP wrapper."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import socket
import struct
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

    def test_load_server_metadata_from_repo_config(self) -> None:
        mod = load_wrapper()
        meta = mod.load_server_metadata(str(ROOT / "server_config.xml"))
        self.assertEqual(meta["version"], 6)
        self.assertEqual(meta["name"], "Family STK Server")
        self.assertEqual(meta["max_players"], 8)
        self.assertEqual(meta["port"], 2759)
        self.assertEqual(meta["difficulty"], 1)
        self.assertEqual(meta["mode"], 3)
        self.assertFalse(meta["has_password"])

    def test_instant_lan_discovery_reply_on_wake(self) -> None:
        mod = load_wrapper()
        port = free_udp_port()
        meta = mod.load_server_metadata(str(ROOT / "server_config.xml"))
        result: list[int | None] = []

        t = threading.Thread(
            target=lambda: result.append(
                mod.wait_for_udp_wake(
                    [port],
                    bind_host="127.0.0.1",
                    poll_interval=0.05,
                    server_meta=meta,
                )
            ),
            daemon=True,
        )
        t.start()
        time.sleep(0.15)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(2.0)
            client.sendto(mod.encode_stk_string("stk-server"), ("127.0.0.1", port))
            reply, _ = client.recvfrom(2048)
        t.join(timeout=3.0)

        self.assertEqual(result, [port])
        version = struct.unpack(">I", reply[:4])[0]
        self.assertEqual(version, 6)
        name_len = reply[4]
        name = reply[5 : 5 + name_len].decode("utf-8")
        self.assertEqual(name, "Family STK Server")
        tail = reply[5 + name_len :]
        max_p, cur_p, srv_port, diff, mode, has_pw, started, track_len = struct.unpack(
            ">BBHBBBBB", tail
        )
        self.assertEqual(
            (max_p, cur_p, srv_port, diff, mode, has_pw, started, track_len),
            (8, 0, 2759, 1, 3, 0, 0, 0),
        )

        # Socket MUST be closed so STK can bind the exact same port immediately
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
            check.bind(("127.0.0.1", port))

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
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
            check.bind(("127.0.0.1", port))

    def test_run_server_handles_burst_lines_and_sleeps_when_empty(self) -> None:
        mod = load_wrapper()
        # Write two lines in a single write() to ensure unbuffered os.read() never strands lines
        fake_stk = (
            "import os, time; "
            "os.write(1, b'STKHost: Listening has been started.\\n"
            "STKHost: 127.0.0.1:9999 has just connected. There are now 1 peers.\\n'); "
            "time.sleep(1.2); "
            "os.write(1, b'STKHost: 127.0.0.1:9999 has just disconnected. There are now 0 peers.\\n'); "
            "time.sleep(30)"
        )
        buf = io.StringIO()
        t0 = time.monotonic()
        with contextlib.redirect_stdout(buf):
            reason = mod.run_server_until_idle(
                [sys.executable, "-u", "-c", fake_stk],
                idle_timeout=0.8,
            )
        elapsed = time.monotonic() - t0
        child_out = "\n".join(buf.getvalue().splitlines()[1:])
        self.assertEqual(reason, "idle_timeout")
        self.assertIn("There are now 1 peers.", child_out)
        self.assertIn("There are now 0 peers.", child_out)
        self.assertGreaterEqual(elapsed, 1.9)
        self.assertLess(elapsed, 5.0)

    def test_link_baked_addons_for_alternate_home(self) -> None:
        import os
        import tempfile

        mod = load_wrapper()
        with tempfile.TemporaryDirectory() as tmp:
            baked = Path(tmp) / "baked_addons"
            (baked / "tracks" / "hacienda--edit-_1").mkdir(parents=True)
            alt_home = Path(tmp) / "alt_home"
            alt_home.mkdir()
            linked = mod.link_baked_addons(
                baked_dir=str(baked),
                home_dir=str(alt_home),
                xdg_data_home="",
            )
            self.assertEqual(linked, ["tracks"])
            dst = alt_home / ".local" / "share" / "supertuxkart" / "addons" / "tracks"
            self.assertTrue(os.path.islink(dst))
            self.assertTrue((dst / "hacienda--edit-_1").is_dir())


if __name__ == "__main__":
    unittest.main()
