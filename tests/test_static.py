#!/usr/bin/env python3
"""Static unit tests for repo configuration, Dockerfile invariants, and add-on manifest."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_install_addons():
    spec = importlib.util.spec_from_file_location(
        "install_addons", ROOT / "scripts" / "install_addons.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class TestRepoInvariants(unittest.TestCase):
    def test_stk_version_format(self) -> None:
        version = (ROOT / "STK_VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^[0-9]+\.[0-9]+(\.[0-9]+)?$")

    def test_server_config_invariants(self) -> None:
        root = ET.parse(ROOT / "server_config.xml").getroot()
        values = {child.tag: child.attrib.get("value") for child in root}
        self.assertEqual(values.get("wan-server"), "false")
        self.assertEqual(values.get("private-server-password"), "")
        self.assertEqual(values.get("owner-less"), "false")
        self.assertEqual(values.get("server-configurable"), "true")
        self.assertEqual(values.get("ipv6-connection"), "false")
        self.assertEqual(values.get("high-ping-workaround"), "true")
        self.assertEqual(values.get("sql-management"), "false")
        self.assertLessEqual(float(values["official-tracks-threshold"]), 0.7)

    def test_dockerfile_invariants(self) -> None:
        df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("-DSERVER_ONLY=ON", df)
        self.assertIn("-DUSE_SYSTEM_ENET=OFF", df)
        self.assertIn("patch_enet_mtu.py", df)
        self.assertIn("install_addons.py", df)
        self.assertIn("lazy_wrapper.py", df)
        self.assertIn("IDLE_TIMEOUT_SECONDS=3600", df)
        self.assertIn("IMAGE_VERSION=", df)
        self.assertIn("STOPSIGNAL SIGTERM", df)
        self.assertIn("HEALTHCHECK", df)
        # 0-byte hardlinks keep SERVER_ONLY texture lookup quiet without payload bloat
        self.assertIn('ln -f "${DUMMY}"', df)

    def test_patch_enet_mtu_script(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "patch_enet_mtu", ROOT / "scripts" / "patch_enet_mtu.py"
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            enet_h = root / "lib" / "enet" / "include" / "enet" / "enet.h"
            protocol_c = root / "lib" / "enet" / "protocol.c"
            enet_h.parent.mkdir(parents=True)
            enet_h.write_text("enum { ENET_HOST_DEFAULT_MTU = 1400 };\n", encoding="utf-8")
            protocol_c.write_text(
                "static void handle_connect() {\n"
                "    peer -> mtu = mtu;\n"
                "}\n"
                "static void handle_verify() {\n"
                "    if (mtu < peer -> mtu)\n"
                "      peer -> mtu = mtu;\n"
                "}\n",
                encoding="utf-8",
            )
            mod.patch_enet_tree(root, 1150)
            self.assertIn("ENET_HOST_DEFAULT_MTU = 1150", enet_h.read_text(encoding="utf-8"))
            patched_c = protocol_c.read_text(encoding="utf-8")
            self.assertEqual(patched_c.count("if (mtu > host -> mtu)"), 1)
            # Client verify handler must remain untouched
            self.assertIn("if (mtu < peer -> mtu)\n      peer -> mtu = mtu;", patched_c)

    def test_compose_does_not_mask_baked_addons(self) -> None:
        lines = [
            line.split("#", 1)[0]
            for line in (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines()
        ]
        active = "\n".join(lines)
        self.assertIn("supertuxkart-server-low-mtu", active)
        self.assertNotIn("/home/stk/.local/share/supertuxkart", active)

    def test_addons_manifest_parses_cleanly(self) -> None:
        mod = load_install_addons()
        entries = mod.parse_addons_file(ROOT / "addons.txt")
        self.assertIsInstance(entries, list)

    def test_install_addons_parser_and_zip_slimming(self) -> None:
        mod = load_install_addons()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manifest = tmp_path / "addons.txt"
            manifest.write_text(
                "# comment\ntracks/demo-track\narenas/demo-arena https://example.com/a.zip\n",
                encoding="utf-8",
            )
            parsed = mod.parse_addons_file(manifest)
            self.assertEqual(
                parsed,
                [
                    ("tracks", "demo-track", None),
                    ("arenas", "demo-arena", "https://example.com/a.zip"),
                ],
            )

            # Verify zip flattening + 0-byte texture hardlink + audio deletion + track.xml check
            zpath = tmp_path / "demo.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("wrapped/track.xml", "<track/>")
                zf.writestr("wrapped/quads.xml", "<quads/>")
                zf.writestr("wrapped/preview.png", b"png-bytes-here")
                zf.writestr("wrapped/bgm.ogg", b"ogg-bytes-here")
            out_dir = tmp_path / "out"
            mod.install_zip(zpath, out_dir, "tracks")
            self.assertTrue((out_dir / "track.xml").is_file())
            self.assertTrue((out_dir / "quads.xml").is_file())
            self.assertTrue((out_dir / "preview.png").is_file())
            self.assertEqual((out_dir / "preview.png").stat().st_size, 0)
            self.assertEqual(
                (out_dir / "preview.png").stat().st_ino,
                (out_dir / ".dummy").stat().st_ino,
            )
            self.assertFalse((out_dir / "bgm.ogg").exists())

    def test_install_addons_rejects_zip_slip(self) -> None:
        mod = load_install_addons()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zpath = tmp_path / "evil.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("../escape.txt", b"nope")
            with self.assertRaises(RuntimeError):
                mod.install_zip(zpath, tmp_path / "out", "tracks")

    def test_install_addons_rejects_invalid_type(self) -> None:
        mod = load_install_addons()
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.txt"
            bad.write_text("invalid/foo\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.parse_addons_file(bad)


if __name__ == "__main__":
    unittest.main()
