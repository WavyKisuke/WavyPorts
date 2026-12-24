#!/usr/bin/env python3
"""Fail-closed check for the Storm 4 IPS32 patch and the exact main NSO."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dm" / "tools"))
import exefs_patch  # noqa: E402
import nso  # noqa: E402

EXPECTED_BUILD_ID_PREFIX = "d3016fc0c0402dfb"
EXPECTED_PATCH_SHA256 = "d7a8b8a75da4c61cdc7fd87d5cb45ec18f04fc2430697d552786df290ee81c21"
EXPECTED_RECORDS = 236
EXPECTED_PAYLOAD_BYTES = 996


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: verify_storm4_ips32.py <ExeFS/main> <build-id.ips>")
    main_path, patch_path = map(Path, sys.argv[1:])
    if not main_path.is_file() or not patch_path.is_file():
        raise SystemExit("Storm 4 main executable or IPS32 patch is missing")

    module = nso.cli_read(main_path)
    build_id = module.build_id.hex().lower()
    if not build_id.startswith(EXPECTED_BUILD_ID_PREFIX):
        raise SystemExit(f"wrong Storm 4 main build ID: {build_id}; expected prefix {EXPECTED_BUILD_ID_PREFIX}")
    if not exefs_patch.bid_match(patch_path.stem, build_id):
        raise SystemExit(f"IPS32 filename {patch_path.stem} does not match main build ID {build_id}")

    raw = patch_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != EXPECTED_PATCH_SHA256:
        raise SystemExit(f"IPS32 patch SHA-256 mismatch: {digest}")
    if not raw.startswith(b"IPS32") or not raw.endswith(b"EEOF"):
        raise SystemExit("patch is not a complete IPS32 file with a final EEOF terminator")
    records = exefs_patch.parse_ips(raw)
    if records is None:
        raise SystemExit("IPS32 parser rejected the patch")
    payload_bytes = sum(len(payload) for _, payload in records)
    if len(records) != EXPECTED_RECORDS or payload_bytes != EXPECTED_PAYLOAD_BYTES:
        raise SystemExit(
            f"unexpected IPS32 contents: {len(records)} records / {payload_bytes} bytes; "
            f"expected {EXPECTED_RECORDS} / {EXPECTED_PAYLOAD_BYTES}"
        )
    for offset, payload in records:
        if offset < 0 or offset + len(payload) > len(module.image):
            raise SystemExit(
                f"IPS32 write +{offset:#x}..+{offset + len(payload):#x} exceeds main image {len(module.image):#x}"
            )

    print(
        f"Verified Storm 4 main build ID {build_id}; IPS32 SHA-256 {digest}; "
        f"{len(records)} records, {payload_bytes} bytes; all writes fit the NSO image."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
