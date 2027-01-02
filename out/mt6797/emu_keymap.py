#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""out/mt6797/emu_keymap.py -- behaviour probe: normalized slot keys -> board raw codes.

The slot key ABI is normalized (1=VolUp / 2=VolDn / 3=Power). The ARM32 mirror's
adapter_key_pressed translates those to this board's raw mtk_detect_key codes. On the
mt6797 the raw codes are 0 / 9 / 8 (RE sec 10.2, real-device reads), which the profile now
declares via [mirror].key_code_vol_up / vol_dn / power.

This probe runs the REAL product bytes: it fills the L1 table via init_l1_api, reads
L1[+0x48] (key_pressed), then calls the adapter with codes 1..4 and captures the argument
actually handed to mtk_detect_key (stubbed to `bx lr`). Expected: 0, 9, 8, 4 (unknown codes
pass through unchanged). Identity builds (keys 1/2/3) must show 1, 2, 3, 4.

Usage:
  python out/mt6797/emu_keymap.py --stock <lk.img> --img out/mt6797/lk-banner-v2.img
  python out/mt6797/emu_keymap.py --stock <lk.img> --img out/mt6797/lk-banner-check.img --expect 1,2,3,4
"""
from __future__ import annotations

import argparse
import pathlib
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import unicorn.arm_const as _arm  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_SP  # noqa: E402

from core.arm32_mirror import Arm32MirrorConfig, build_arm32_mirror  # noqa: E402
from core.profile_loader import load_profile  # noqa: E402
from emu_menu3 import MenuRun, SENTINEL, STACK_VA  # noqa: E402

PROFILE = (pathlib.Path(__file__).resolve().parents[2] / "profiles" / "devices" / "generic"
           / "mt6797-wuxga" / "fw" / "lk-stock-a4366a80.toml")
FAILS: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILS.append(label)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stock", required=True)
    ap.add_argument("--img", default=str(pathlib.Path(__file__).resolve().parent / "lk-banner-v2.img"))
    ap.add_argument("--profile", default=str(PROFILE))
    ap.add_argument("--expect", default="0,9,8,4", help="expected raw codes for slot keys 1,2,3,4")
    ap.add_argument("--identity", action="store_true",
                    help="use the identity key codes (1/2/3) so meta matches an identity image")
    a = ap.parse_args(argv)

    prof = load_profile(pathlib.Path(a.profile))
    cfg = Arm32MirrorConfig.from_profile(prof)
    if a.identity:
        import dataclasses
        cfg = dataclasses.replace(cfg, key_code_vol_up=1, key_code_vol_dn=2, key_code_power=3)
    stock = pathlib.Path(a.stock).read_bytes()
    image = pathlib.Path(a.img).read_bytes()
    want = [int(x, 0) for x in a.expect.split(",")]
    _, meta = build_arm32_mirror(cfg)

    run = MenuRun(cfg, stock, image, plan=[], puts_va=meta["selfdraw"]["console_puts"],
                  traped={}, tick=False, pace=False)
    uc = run.uc

    captured: list[int] = []
    kd = cfg.funcs["mtk_detect_key"] & ~1

    def grab(_uc, addr, _size, _ud):
        if addr == kd:
            captured.append(uc.reg_read(UC_ARM_REG_R0))

    uc.hook_add(UC_HOOK_CODE, grab, begin=kd, end=kd + 1)

    uc.reg_write(UC_ARM_REG_SP, STACK_VA - 0x300)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    init_va = meta["selfdraw"]["init_l1_api"] & ~1
    uc.emu_start(init_va, SENTINEL, count=2_000_000)
    # ARMv7 L1ApiTable: uintptr_t entries = 4 B each; key_pressed is field #9 (+0x24).
    kp_off = 9 * 4
    kp = struct.unpack("<I", bytes(uc.mem_read(cfg.api_tbl_va + kp_off, 4)))[0]
    check(cfg.mirror_va <= (kp & ~1) < cfg.mirror_va + cfg.mirror_size,
          f"L1[+0x{kp_off:x}] key_pressed points into the mirror", hex(kp))

    got: list[int] = []
    for code in (1, 2, 3, 4):
        captured.clear()
        uc.reg_write(UC_ARM_REG_R0, code)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(kp & ~1, SENTINEL, count=1_000_000)
        got.append(captured[-1] if captured else -999)

    check(got == want, f"slot keys 1/2/3/4 -> mtk_detect_key args {want}", f"got {got}")
    print()
    if FAILS:
        print(f"RESULT: FAIL ({len(FAILS)})")
        return 1
    print("RESULT: PASS (keymap: normalized slot keys translated on real product bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
