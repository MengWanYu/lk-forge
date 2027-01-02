#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""out/mt6797/emu_keymap.py -- slot keys (1/2/3) -> this board's raw mtk_detect_key codes.

History: the previous version assembled its OWN mirror fragment, referencing
`lit_ptr_slot_part` (removed from the product), so it tested a copy that no longer existed and
died with FETCH_UNMAPPED. This version runs the REAL bytes of the shipped image and only stubs
the stock primitives.

It also guards against the trap that bit it: if the image was built BEFORE the `KMP!` anchor
existed, the recorded address points INSIDE `adapter_key_pressed` (missing the `push`), and
every call dies with FETCH_UNMAPPED. So the anchor bytes are asserted to be present.

Expected (mt6797 profile declares key_code_vol_up/dn/power = 0/9/8):
    1 (VolUp) -> 0     2 (VolDn) -> 9     3 (Power) -> 8     anything else passes through

Usage:
  python out/mt6797/emu_keymap.py --img out/mt6797/lk-stable-v28.img
  python out/mt6797/emu_keymap.py --stock <lk.img> --expect 1,2,3,4    # identity-mapped build
"""
from __future__ import annotations
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import unicorn.arm_const as ac
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, Uc
from core.arm32_mirror import Arm32MirrorConfig, build_arm32_mirror
from core.profile_loader import load_profile

ROOT = pathlib.Path(__file__).resolve().parents[2]
STACK = 0x47000000
SENT = 0x46E00000
FAILS: list[str] = []


def check(cond, label, detail=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILS.append(label)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="slot keys -> board raw codes (real product bytes)")
    ap.add_argument("--stock", default="", help="accepted for CLI compatibility; unused")
    ap.add_argument("--img", default="out/mt6797/lk-stable-v28.img")
    ap.add_argument("--profile",
                    default="profiles/devices/generic/mt6797-wuxga/fw/lk-stock-stable.toml")
    ap.add_argument("--expect", default="", help="comma list for keys 1..4 (default: from profile)")
    a = ap.parse_args(argv)

    cfg = Arm32MirrorConfig.from_profile(load_profile(ROOT / a.profile))
    image = (ROOT / a.img).read_bytes()
    print(f"  image: {a.img}")
    _, meta = build_arm32_mirror(cfg)
    kv = meta["fetch"].get("key_pressed_va", 0)
    check(bool(kv), "adapter_key_pressed located via KMP! anchor", hex(kv))
    lo = cfg.mirror_off + (kv - 4 - cfg.mirror_va)
    anchor = image[lo:lo + 4]
    check(anchor == b"KMP!", "anchor present in the shipped image (not stale)", anchor.hex())
    if anchor != b"KMP!":
        print()
        print("RESULT: FAIL (1): rebuild the image -- the anchor is missing, addresses are stale")
        return 1

    if a.expect:
        exp = [int(x, 0) for x in a.expect.split(",")]
    else:
        exp = [cfg.key_code_vol_up, cfg.key_code_vol_dn, cfg.key_code_power, 4]
    check(len(exp) == 4, "expectation covers keys 1..4", str(exp))

    thumb = bytes.fromhex("00207047")
    arm = bytes.fromhex("1eff2fe1")
    for i, expect in enumerate(exp, start=1):
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.mem_map(cfg.alias_base, 0xB0000)
        uc.mem_write(cfg.alias_base, image[0x200:0x200 + 0x80000])
        uc.mem_map(cfg.mirror_va, cfg.mirror_size)
        uc.mem_write(cfg.mirror_va, image[cfg.mirror_off:cfg.mirror_off + cfg.mirror_size])
        uc.mem_map(STACK - 0x10000, 0x10000)
        uc.mem_map(SENT & ~0xFFF, 0x1000)
        for _n, va in cfg.funcs.items():
            uc.mem_write(va & ~1, thumb if (va & 1) else arm)
        calls: list[int] = []
        detect = cfg.funcs["mtk_detect_key"] & ~1
        def on_detect(uc2, addr, size, ud, _calls=calls, _d=detect):
            if addr != _d:
                return
            _calls.append(uc2.reg_read(ac.UC_ARM_REG_R0))
            uc2.reg_write(ac.UC_ARM_REG_R0, 0)
            uc2.reg_write(ac.UC_ARM_REG_PC, uc2.reg_read(ac.UC_ARM_REG_LR))
        uc.hook_add(UC_HOOK_CODE, on_detect, begin=detect, end=detect + 1)
        uc.reg_write(ac.UC_ARM_REG_R0, i)
        uc.reg_write(ac.UC_ARM_REG_SP, STACK - 0x200)
        uc.reg_write(ac.UC_ARM_REG_LR, SENT)
        uc.emu_start(kv, SENT, count=200_000)
        check(calls == [expect], f"slot key {i} -> mtk_detect_key({expect})", str(calls))

    print()
    if FAILS:
        print(f"RESULT: FAIL ({len(FAILS)}): " + "; ".join(FAILS))
        return 1
    print("RESULT: PASS (slot keys map to this board's raw codes; unknown passes through)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
