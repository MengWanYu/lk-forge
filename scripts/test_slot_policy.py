#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for core.slot_policy."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.slot_policy import (  # noqa: E402
    DEFAULT_FALLBACK_SLOT,
    DEFAULT_WORK_SLOT,
    SlotPolicyError,
    load_slot_policy,
    refuse_fallback_write,
    resolve_work_slot,
    validate_pair,
)


def expect_error(fn, *args) -> None:
    try:
        fn(*args)
    except SlotPolicyError:
        return
    raise AssertionError(f"{fn.__name__}{args} should have failed")


def main() -> int:
    policy = load_slot_policy(None)
    assert policy["work"] == DEFAULT_WORK_SLOT == "lk_a"
    assert policy["fallback"] == DEFAULT_FALLBACK_SLOT == "lk_b"
    assert resolve_work_slot(None) == "lk_a"

    profile = ROOT / "profiles" / "z8-v24-public.toml"
    loaded = load_slot_policy(profile)
    assert loaded["work"] == "lk_a"
    assert loaded["fallback"] == "lk_b"
    assert loaded["work_letter"] == "a"

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "device.toml"
        path.write_text(
            '[slot_policy]\nwork = "lk_b"\nfallback = "lk_a"\n',
            encoding="utf-8",
        )
        inverted = load_slot_policy(path)
        assert inverted["work"] == "lk_b"
        assert inverted["fallback"] == "lk_a"
        assert resolve_work_slot(path) == "lk_b"
        expect_error(resolve_work_slot, path, "lk_a")

    expect_error(validate_pair, "lk_a", "lk_a")
    expect_error(validate_pair, "preloader", "lk_b")
    expect_error(refuse_fallback_write, "lk_b", "lk_b")
    refuse_fallback_write("lk_a", "lk_b")

    # Non-A/B lk + lk2 policy positive & negative controls
    with tempfile.TemporaryDirectory() as tmp:
        non_ab = Path(tmp) / "y7s.toml"
        non_ab.write_text(
            '[slot_policy]\n'
            'mode = "non_ab_lk2"\n'
            'work = "lk"\n'
            'fallback = "lk2"\n'
            'auto_fallback = false\n'
            'recovery_method = "brom_vcom"\n'
            '\n'
            '[layout]\n'
            'partition_size = 0x500000\n'
            'mirror_off = 0x4C2000\n'
            'sltx_off = 0x4C8000\n'
            'sltx_max_end = 0x4E8000\n'
            'policy_off = 0x4FC000\n'
            'expdb_ring_off = 0x1200000\n',
            encoding="utf-8",
        )
        pol_nab = load_slot_policy(non_ab)
        assert pol_nab["mode"] == "non_ab_lk2"
        assert pol_nab["work"] == "lk"
        assert pol_nab["fallback"] == "lk2"
        assert pol_nab["work_letter"] == ""
        assert pol_nab["fallback_letter"] == ""
        assert pol_nab["auto_fallback"] is False
        assert pol_nab["recovery_method"] == "brom_vcom"
        assert pol_nab["slot_part"] == "lk"
        assert resolve_work_slot(non_ab) == "lk"
        expect_error(resolve_work_slot, non_ab, "lk2")
        expect_error(resolve_work_slot, non_ab, "lk_a")
        expect_error(resolve_work_slot, non_ab, "preloader")

        bad_sp = Path(tmp) / "bad_sp.toml"
        bad_sp.write_text(
            '[slot_policy]\nmode = "non_ab_lk2"\nwork = "lk"\nfallback = "lk2"\nslot_part = "lk2"\n',
            encoding="utf-8",
        )
        expect_error(load_slot_policy, bad_sp)

        bad_pl = Path(tmp) / "bad_pl.toml"
        bad_pl.write_text(
            '[slot_policy]\nmode = "non_ab_lk2"\nwork = "lk"\nfallback = "lk2"\nslot_part = "preloader"\n',
            encoding="utf-8",
        )
        expect_error(load_slot_policy, bad_pl)

        from core.policy import resolve_policy_off
        from core.profile_loader import load_profile
        from core.slotfmt import layout_from_profile, validate_sltx_bounds

        p_doc = load_profile(non_ab)
        lay = layout_from_profile(p_doc)
        assert lay["partition_size"] == 0x500000
        assert lay["mirror_off"] == 0x4C2000
        assert lay["sltx_off"] == 0x4C8000
        assert lay["sltx_max_end"] == 0x4E8000
        assert lay["policy_off"] == 0x4FC000
        assert lay["expdb_ring_off"] == 0x1200000
        assert resolve_policy_off(p_doc) == 0x4FC000
        assert resolve_policy_off(None) == 0x7F0000
        validate_sltx_bounds(lay["sltx_off"], 0x1000, sltx_max_end=lay["sltx_max_end"], partition_size=lay["partition_size"])
        try:
            validate_sltx_bounds(lay["sltx_off"], 0x30000, sltx_max_end=lay["sltx_max_end"], partition_size=lay["partition_size"])
            raise AssertionError("expected ValueError for OOB SLTX")
        except ValueError:
            pass

    expect_error(refuse_fallback_write, "lk2", "lk2")
    expect_error(refuse_fallback_write, "preloader", "lk2")
    refuse_fallback_write("lk", "lk2")

    # Verify builders embed the declared work slot and not the fallback slot.
    from core.v23_patches import build_smart_fbgate
    from core.v24_patches import build_boot_slot_ui
    from core.fbui_pro import build_fbui_pro_module

    for slot, other in (("lk_a", "lk_b"), ("lk_b", "lk_a")):
        gate = build_smart_fbgate(work_slot=slot)
        assert f"{slot}\x00".encode() in gate and f"{other}\x00".encode() not in gate
        loader, _, _ = build_boot_slot_ui(work_slot=slot)
        assert f"{slot}\x00".encode() in loader and f"{other}\x00".encode() not in loader
        ui = build_fbui_pro_module(work_slot=slot)
        assert f"{slot}\x00".encode() in ui and f"{other}\x00".encode() not in ui

    print("PASS test_slot_policy.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
