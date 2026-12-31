#!/usr/bin/env python3
"""Install SuperTuxKart add-ons declared in addons.txt into the server image."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ASSETS_XML_URL = os.environ.get(
    "STK_ASSETS_XML_URL",
    "https://online.supertuxkart.net/dl/xml/online_assets.xml",
)
AUDIO_EXTENSIONS = {".ogg", ".opus", ".wav", ".mp3"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
VALID_TYPES = {"tracks", "arenas", "karts"}


def parse_addons_file(path: Path) -> list[tuple[str, str, str | None]]:
    """Return list of (addon_type, addon_id, optional_direct_url)."""
    entries: list[tuple[str, str, str | None]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) not in (1, 2):
            raise ValueError(f"{path}:{lineno}: expected '<type>/<id> [url]', got {raw!r}")
        spec = parts[0]
        if "/" not in spec:
            raise ValueError(f"{path}:{lineno}: expected '<type>/<id>', got {spec!r}")
        addon_type, addon_id = spec.split("/", 1)
        if addon_type not in VALID_TYPES or not addon_id:
            raise ValueError(
                f"{path}:{lineno}: invalid type/id {spec!r} (type must be in {sorted(VALID_TYPES)})"
            )
        url = parts[1] if len(parts) == 2 else None
        entries.append((addon_type, addon_id, url))
    return entries


def load_catalog(url: str) -> dict[tuple[str, str], str]:
    """Download and index online_assets.xml as {(type, id): file_url}."""
    with urllib.request.urlopen(url, timeout=30) as resp:
        root = ET.fromstring(resp.read())
    catalog: dict[tuple[str, str], str] = {}
    tag_map = {"track": "tracks", "arena": "arenas", "kart": "karts"}
    for elem in root.iter():
        mapped = tag_map.get(elem.tag)
        if not mapped:
            continue
        aid = elem.attrib.get("id")
        file_url = elem.attrib.get("file")
        if aid and file_url:
            catalog[(mapped, aid)] = file_url
    return catalog


def _safe_extract(zf: zipfile.ZipFile, target_dir: Path) -> None:
    """Extract zip members while rejecting path traversal (Zip Slip)."""
    root = target_dir.resolve()
    for info in zf.infolist():
        dest = (target_dir / info.filename).resolve()
        if root != dest and root not in dest.parents:
            raise RuntimeError(f"Unsafe path in add-on archive: {info.filename!r}")
    zf.extractall(target_dir)


def install_zip(zip_path: Path, target_dir: Path, addon_type: str) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        _safe_extract(zf, target_dir)

    # Flatten single top-level directory if zip wrapped files inside one folder
    children = [p for p in target_dir.iterdir() if p.name != "__MACOSX"]
    if len(children) == 1 and children[0].is_dir():
        nested = children[0]
        for item in nested.iterdir():
            shutil.move(str(item), str(target_dir / item.name))
        nested.rmdir()

    expected_xml = "kart.xml" if addon_type == "karts" else "track.xml"
    if not (target_dir / expected_xml).is_file():
        raise RuntimeError(
            f"Installed add-on at {target_dir} is missing required {expected_xml}"
        )

    # Slim add-on: delete audio files and replace textures with 0-byte hardlinks
    # so SERVER_ONLY builds see the filenames without missing-texture log errors.
    dummy: Path | None = None
    for f in target_dir.rglob("*"):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext in AUDIO_EXTENSIONS:
            f.unlink()
        elif ext in IMAGE_EXTENSIONS:
            if dummy is None:
                dummy = target_dir / ".dummy"
                dummy.write_bytes(b"")
            f.unlink()
            os.link(dummy, f)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"Usage: {argv[0]} <addons.txt> <dest_addons_dir>", file=sys.stderr)
        return 2

    manifest = Path(argv[1])
    dest_root = Path(argv[2])
    dest_root.mkdir(parents=True, exist_ok=True)

    entries = parse_addons_file(manifest)
    if not entries:
        print("No external add-ons listed in addons.txt; nothing to download.")
        return 0

    catalog: dict[tuple[str, str], str] | None = None
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for addon_type, addon_id, direct_url in entries:
            url = direct_url
            if not url:
                if catalog is None:
                    print(f"Fetching add-on catalog from {ASSETS_XML_URL}")
                    catalog = load_catalog(ASSETS_XML_URL)
                url = catalog.get((addon_type, addon_id))
                if not url:
                    raise RuntimeError(
                        f"Add-on {addon_type}/{addon_id} not found in {ASSETS_XML_URL}"
                    )

            # STK stores arenas under addons/tracks/
            subdir = "karts" if addon_type == "karts" else "tracks"
            target_dir = dest_root / subdir / addon_id
            zip_file = tmp_path / f"{addon_id}.zip"
            print(f"Installing {addon_type}/{addon_id} from {url} -> {target_dir}")
            urllib.request.urlretrieve(url, zip_file)
            install_zip(zip_file, target_dir, addon_type)

    print(f"Installed {len(entries)} add-on(s) successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
