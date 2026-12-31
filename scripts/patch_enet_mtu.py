#!/usr/bin/env python3
"""Patch SuperTuxKart's bundled ENet library for low-MTU VPNs (e.g. Cloudflare WARP).

Two changes are required so 100% stock clients (Android/Chromebook/desktop) work:
1. `lib/enet/include/enet/enet.h`: lower `ENET_HOST_DEFAULT_MTU` from 1400 to <mtu>.
2. `lib/enet/protocol.c`: in `enet_protocol_handle_connect()`, clamp incoming
   `command->connect.mtu` to `host->mtu` before assigning `peer->mtu` and echoing
   `verifyConnect.mtu`. Without this, stock 1400-MTU clients override `peer->mtu`
   back to 1400 on the server; with it, stock clients honor the lower
   `verifyConnect.mtu` automatically in `enet_protocol_handle_verify_connect()`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

DEFAULT_MTU_RE = re.compile(r"(ENET_HOST_DEFAULT_MTU[ \t]*=[ \t]*)1400\b")
CONNECT_ASSIGN_OLD = "\n    peer -> mtu = mtu;\n"
CONNECT_ASSIGN_NEW = (
    "\n    if (mtu > host -> mtu)\n"
    "      mtu = host -> mtu;\n"
    "\n    peer -> mtu = mtu;\n"
)


def patch_enet_tree(src_root: Path, mtu: int) -> None:
    if not (576 <= mtu <= 4096):
        raise ValueError(f"ENET_MTU must be between 576 and 4096, got {mtu}")

    enet_h = src_root / "lib" / "enet" / "include" / "enet" / "enet.h"
    protocol_c = src_root / "lib" / "enet" / "protocol.c"

    # 1. Patch ENET_HOST_DEFAULT_MTU in enet.h
    h_src = enet_h.read_text(encoding="utf-8")
    h_new, h_count = DEFAULT_MTU_RE.subn(rf"\g<1>{mtu}", h_src)
    if h_count != 1:
        raise RuntimeError(
            f"Expected 1 ENET_HOST_DEFAULT_MTU = 1400 match in {enet_h}, found {h_count}"
        )
    enet_h.write_text(h_new, encoding="utf-8")

    # 2. Patch server-side connect MTU clamping in protocol.c
    c_src = protocol_c.read_text(encoding="utf-8")
    c_count = c_src.count(CONNECT_ASSIGN_OLD)
    if c_count != 1:
        raise RuntimeError(
            f"Expected 1 server peer->mtu assignment in {protocol_c}, found {c_count}"
        )
    protocol_c.write_text(
        c_src.replace(CONNECT_ASSIGN_OLD, CONNECT_ASSIGN_NEW, 1),
        encoding="utf-8",
    )


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"Usage: {argv[0]} <stk_src_dir> <enet_mtu>", file=sys.stderr)
        return 2
    src_root = Path(argv[1])
    mtu = int(argv[2])
    patch_enet_tree(src_root, mtu)
    print(f"Patched bundled ENet in {src_root} to ENET_HOST_DEFAULT_MTU={mtu} with host->mtu clamping.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
