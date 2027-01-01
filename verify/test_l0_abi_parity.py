#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify/test_l0_abi_parity.py -- L0 <-> C module <-> slot_c emulator ABI parity gate.

The Z8 C-module brick (2027-01-01, expdb cluster: data fault at amb_ext_valid+4,
FAR=x4 residue 0xffff7ffe at EVT_FASTBOOT_LOGO) happened because the emulators
hand-coded an environment that matched the module's OWN assumptions instead of
the L0 loader's actual behavior: the v64 dispatch stubs set only x0..x3 and NEVER
pass a SlotUiExt in x4. This gate makes that class of drift a hard red:

  1. Slot arena RW window constants must be IDENTICAL in all three consumers:
     - L0 asm source of truth: core/v24_patches.py SLOT_ARENA_RW_OFF/LEN
     - C module ABI: slot_c/include/lk_l1_api.h LK_SLOT_RW_SCRATCH_OFF/LEN
     - emulator: slot_c/build_slot_c.py (must import the v24 constants, not re-type them)
  2. Dispatch discipline: every L0 slot_entry dispatch site sets x0..x3; x4 is
     either left as residue (must be ignored by the module) or carries a small
     integer (boot mode) -- never a pointer the module may dereference. We assert
     the set of dispatched events and that no dispatch site assigns x4 except
     the documented integer cases.
  3. Module side: the C dispatch must never dereference `arg` as a pointer on
     v64 (LK_FORGE_RW_EXT builds): spot-assert the RW-ext resolve exists and the
     logo/tick/banner handlers route through it.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.v24_patches import SLOT_ARENA_ALLOC_LEN, SLOT_ARENA_RW_LEN, SLOT_ARENA_RW_OFF  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name:<58s} {detail}")
    if not ok:
        FAILS.append(name)


def main() -> int:
    print("L0 ABI PARITY (L0 asm <-> C module <-> slot_c emulator)")

    # ---- 1. RW window constants: C header must match the L0 source of truth ----
    hdr = (ROOT / "slot_c" / "include" / "lk_l1_api.h").read_text(encoding="utf-8")
    m_off = re.search(r"#define\s+LK_SLOT_RW_SCRATCH_OFF\s+(0x[0-9A-Fa-f]+)u", hdr)
    m_len = re.search(r"#define\s+LK_SLOT_RW_SCRATCH_LEN\s+(0x[0-9A-Fa-f]+)u", hdr)
    check("lk_l1_api.h defines LK_SLOT_RW_SCRATCH_OFF", m_off is not None)
    check("lk_l1_api.h defines LK_SLOT_RW_SCRATCH_LEN", m_len is not None)
    if m_off and m_len:
        check("RW window OFF matches L0 (v24_patches)",
              int(m_off.group(1), 16) == SLOT_ARENA_RW_OFF,
              f"C={m_off.group(1)} L0=0x{SLOT_ARENA_RW_OFF:X}")
        check("RW window LEN matches L0 (v24_patches)",
              int(m_len.group(1), 16) == SLOT_ARENA_RW_LEN,
              f"C={m_len.group(1)} L0=0x{SLOT_ARENA_RW_LEN:X}")

    # ---- 2. Emulator must IMPORT the constants (no re-typed magic numbers) ----
    emu = (ROOT / "slot_c" / "build_slot_c.py").read_text(encoding="utf-8")
    check("emulator imports SLOT_ARENA_RW_OFF/LEN from core.v24_patches",
          "from core.v24_patches import SLOT_ARENA_RW_OFF, SLOT_ARENA_RW_LEN" in emu)
    stray = [ln for ln in emu.splitlines()
             if re.search(r"BASE \+ 0x200000\b", ln) and "SLOT_ARENA_RW_OFF" not in ln]
    check("emulator has no re-typed RW-window literals", not stray, "; ".join(stray[:2]))

    # ---- 3. L0 dispatch discipline (v24_patches asm source) ----
    l0 = (ROOT / "core" / "v24_patches.py").read_text(encoding="utf-8")
    evts = sorted({int(m, 16) for m in re.findall(r"mov\s+w3,\s*#(\d+)", l0)})
    # L0 dispatches EVT_EARLY_INIT(1), LOGO(2), TICK(3), BANNER(4), FASTBOOT_BOOT(5), TICKET(6)
    check("L0 dispatch event set == {1,2,3,4,5,6}", evts == [1, 2, 3, 4, 5, 6], f"found={evts}")
    x4_assigns = re.findall(r"mov\s+w?x?4,\s*(\w+)", l0)
    # Only the documented integer pass-through is allowed (banner: boot_mode int)
    ok_x4 = all(a.strip() in ("w0", "w19", "xzr") for a in x4_assigns)
    check("L0 never passes a pointer in x4 (only documented int/NULL cases)",
          ok_x4, f"x4 assignments in L0 asm: {sorted(set(x4_assigns))}")
    check("L0 arena alloc len consistent with RW window",
          SLOT_ARENA_ALLOC_LEN == SLOT_ARENA_RW_OFF + SLOT_ARENA_RW_LEN,
          f"alloc=0x{SLOT_ARENA_ALLOC_LEN:X} off=0x{SLOT_ARENA_RW_OFF:X} len=0x{SLOT_ARENA_RW_LEN:X}")

    # ---- 4. Module side: v64 must never dereference arg; resolve RW ext ----
    csrc = (ROOT / "slot_c" / "src" / "slot_universal.c").read_text(encoding="utf-8")
    check("C: slot_resolve_ext (RW window) exists",
          "slot_resolve_ext(uintptr_t base)" in csrc)
    check("C: RW ext init uses LK_SLOT_RW_SCRATCH_OFF",
          "base + LK_SLOT_RW_SCRATCH_OFF" in csrc)
    bad_deref = re.findall(r"handle_fastboot_\w+\(api, arg\)", csrc)
    check("C: logo/tick handlers no longer dereference raw arg",
          not bad_deref, "; ".join(bad_deref[:2]))
    hdr_fb = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((ROOT / "slot_c" / "include" / "ambient").glob("*.h"))
    )
    check("C: banner v64 entry takes the mode INTEGER (not a pointer)",
          "amb_on_boot_banner_arg(const L1ApiTable *api, SlotUiExt *ext, uint32_t arg_mode)" in hdr_fb)

    print()
    if FAILS:
        print(f"L0-ABI-PARITY: FAIL ({len(FAILS)} mismatches)")
        return 1
    print("L0-ABI-PARITY: PASS (L0 <-> C <-> emulator share one truth)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
