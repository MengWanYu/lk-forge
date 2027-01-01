#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core/slot_c_build.py -- Build the pure-C slot_c SLTX for opted-in profiles.

Profiles opt in with::

    [features]
    slot_c = true

    [slot_c]
    ui_ext_off = 0x40   # SlotUiExt offset relative to UiState (default 0x80)

MT6991 uses ui_ext_off=0x40 so the 72-byte SlotUiExt lives in the verified
zero run 0x1BA458..0x1BA4D0 (UiState@0x1BA420) without touching the stock
0x1BA414 word or the dead 8-byte `bti c; b .` padding stubs at 0x1BA450,
0x1BA4D0 and 0x1BA550.

Only ARM64 is built here; slot_c/build_slot_c.py remains the cross-architecture
entry point used by the public ARMv7 tests.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Mapping

from core.layout import layout_from_profile
from core.profile_loader import feature_enabled
from core.slotfmt import verify_slot_package

SLOT_C_SRC = Path(__file__).resolve().parents[1] / "slot_c" / "src" / "slot_universal.c"
SLOT_C_MAX_BODY = 0x10000
DEFAULT_UI_EXT_OFF = 0x80


def slot_c_enabled(prof: Mapping[str, Any] | None) -> bool:
    """Return True only when the profile explicitly opts into the C slot."""
    return feature_enabled(prof, "slot_c")


def slot_c_ui_ext_off_from_profile(prof: Mapping[str, Any]) -> int:
    """Read [slot_c].ui_ext_off (default 0x80); fail-closed on bad values."""
    sec = prof.get("slot_c") if isinstance(prof, Mapping) else None
    if sec is None:
        return DEFAULT_UI_EXT_OFF
    if not isinstance(sec, Mapping):
        raise ValueError("[slot_c] must be a table")
    raw = sec.get("ui_ext_off", DEFAULT_UI_EXT_OFF)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"[slot_c].ui_ext_off must be an int, got {raw!r}")
    if raw < 0x40 or raw > 0xF00 or raw % 8:
        raise ValueError(
            f"[slot_c].ui_ext_off must be 8-byte aligned in [0x40, 0xF00], got 0x{raw:X}"
        )
    return raw


def slot_c_extra_defines(prof: Mapping[str, Any], *, style: str) -> list[str]:
    """Compile-time defines for the C slot; style selects the Classic-only variant."""
    if style not in ("ambient", "pro"):
        raise ValueError(f"unsupported slot_c style: {style!r}")
    layout = layout_from_profile(prof)
    defines = [
        f"SLOT_UI_EXT_OFF=0x{slot_c_ui_ext_off_from_profile(prof):X}u",
        f"SLOT_EXPDB_RING_SIZE=0x{layout.expdb_ring_size:X}u",
    ]
    if style == "pro":
        defines.append("SLOT_FORCE_CLASSIC=1")
    return defines


def build_slot_c_body(prof: Mapping[str, Any], *, style: str, work_slot: str) -> bytes:
    """Compile + verify one C slot module and return the raw SLTX body bytes."""
    layout = layout_from_profile(prof)
    extra = slot_c_extra_defines(prof, style=style)
    from slot_c.build_slot_c import compile_arch

    with tempfile.TemporaryDirectory(prefix="lkforge_slotc_") as td:
        body, pkg = compile_arch(
            "arm64",
            SLOT_C_SRC,
            out_dir=Path(td),
            work_part=work_slot,
            policy_off=layout.policy_off,
            expdb_ring_off=layout.expdb_ring_off,
            extra_defines=extra,
        )
    if len(body) > SLOT_C_MAX_BODY:
        raise ValueError(
            f"slot_c body {len(body)} B exceeds SLTX cap {SLOT_C_MAX_BODY} B "
            f"(over by {len(body) - SLOT_C_MAX_BODY} B)"
        )
    v = verify_slot_package(pkg)
    if not v.get("valid"):
        raise RuntimeError(f"slot_c SLTX self-verify failed: {v.get('reason')}")
    return body


__all__ = [
    "DEFAULT_UI_EXT_OFF",
    "SLOT_C_MAX_BODY",
    "SLOT_C_SRC",
    "build_slot_c_body",
    "slot_c_enabled",
    "slot_c_extra_defines",
    "slot_c_ui_ext_off_from_profile",
]
