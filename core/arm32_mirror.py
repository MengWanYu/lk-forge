#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core/arm32_mirror.py -- ARMv7-A (32-bit) Stage-0 Bootstrap Stub & Mirror Stage-0 builder.

Assembles position-exact ARMv7 machine code purely in Python via `keystone-engine`
(zero external compiler dependency, 100% deterministic for offline CI and builds):
  1. Thumb-2 `BL` hook encoder (`encode_thumb2_bl`)
  2. Thumb-2 Stage-0 Bootstrap Stub (`build_stage0_bootstrap_stub`):
       reads Mirror Stage-0 from work partition @ `mirror_off` into `mirror_va`,
       validates `"LKM0"` magic + version 1, syncs caches via ARM `arch_sync_cache_range` + `ISB`,
       and invokes Mirror entry (failing closed straight to stock `fastboot_init` on any error).
  3. ARM-mode Mirror Stage-0 resident image (`build_arm32_mirror`):
       - 16 B header (`"LKM0"`, ver=1) + 4 exported ARM entry vectors (+0x10..+0x1C)
       - 26-entry frozen 104 B `L1ApiTable` (`magic = 0x31414B4C`, Thumb bit-0 set on Thumb funcs)
       - 64 B `UiState` ABI block
       - 4 AAPCS32 `bio_*` adapter thunks (`partition_get_index`/`partition_read`/`partition_write` +
         on-device write guard refusing `fallback` and `preloader*` writes) + `mtk_halt` + `set_nonrst2`
       - IEEE 802.3 CRC32 verification for fail-closed `POLICY` and `SLTX` loading
       - `oem stg1` fastboot command registration & `mirror_dispatch(event, arg)` ABI bridge.
"""
from __future__ import annotations

import dataclasses
import struct
from typing import Any

from keystone import KS_ARCH_ARM, KS_MODE_ARM, KS_MODE_THUMB, Ks

from core.policy import (
    FLAG_AUTO_BOOT,
    FLAG_FALLBACK_RO,
    FLAG_PRELOADER_RO,
    FLAG_SLOT_EXEC,
    POLICY_MAGIC,
    POLICY_SIZE,
    POLICY_VERSION,
)
from core.slot_policy import load_slot_policy, validate_pair
from core.slotfmt import SLTX_HDR_SIZE, SLTX_MAGIC, SLTX_MAX_BODY, SLTX_VERSION, layout_from_profile

MIRROR_MAGIC_BYTES = b"LKM0"
MIRROR_MAGIC_U32 = 0x304D4B4C  # "LKM0" little-endian
MIRROR_VERSION = 1

API_MAGIC_A32 = 0x31414B4C  # "LKA1"
POLICY_MAGIC_U32 = struct.unpack("<I", POLICY_MAGIC)[0]
SLTX_MAGIC_U32 = struct.unpack("<I", SLTX_MAGIC)[0]

# Fixed runtime data offsets inside the 24 KiB Mirror Stage-0 RAM image (`mirror_va + off`)
MIRROR_ENTRY_FASTBOOT_HOOK = 0x0010
MIRROR_ENTRY_DISPATCH = 0x0014
MIRROR_ENTRY_LOAD_SLOT = 0x0018
MIRROR_ENTRY_OEM_STG1 = 0x001C
MIRROR_ENTRY_EARLY_BOOT = 0x0020
MIRROR_ENTRY_USB_READ = 0x0024

MIRROR_OFF_UI_STATE = 0x4000       # 64 B UiState
MIRROR_OFF_PWR_SEQ = 0x4040        # 4 B power-key counter
MIRROR_OFF_UI_THR_STARTED = 0x4044 # 4 B flag: abl_ui poll thread already spawned
MIRROR_OFF_SLOT_EXT = 0x4080       # 48 B SlotUiExt ("LXE3")
MIRROR_OFF_API_TBL = 0x4100        # 104 B L1ApiTable (26 x 4 B)
MIRROR_OFF_SCRATCH = 0x4200        # 64 B scratch for fn_mirror_load_slot
MIRROR_OFF_GUARD_SCRATCH = 0x4280  # 64 B scratch for write-guard & oem stg1 policy
MIRROR_OFF_RAM_BOOT = 0x4300       # 32 B RamBootState (dynamic fastboot boot)
MIRROR_OFF_SYNTH_AVB0 = 0x4400     # 512 B synthesized AVB0 + AvbHashDescriptor
MIRROR_OFF_VIRT_AVBF = 0x4600      # 64 B virtual/relocated AVBf footer
MIRROR_OFF_USB_TRACK = 0x4680      # 32 B UsbTrackState (chunked USB/flash telemetry)
MIRROR_OFF_USB_ARGS = 0x46C0       # 48 B UsbStatusArgs ("USBS") for EVT_USB_STATUS(8)

USB_STATUS_MAGIC_U32 = 0x53425355  # "USBS"
USB_UI_THROTTLE_MS = 150
USB_READ_CHUNK_SIZE = 0x00200000   # 2 MiB (exact multiple of stock 16 KiB bulk packet)

SLOT_EXT_UI_MAGIC_U32 = 0x3345584C  # "LXE3"
SLOT_EXT_UI_SIZE = 48
AMBA_MAGIC_U32 = 0x41424D41         # "AMBA"
AMBA_VERSION = 2
AMBA_MAX_LEN = 0xC0000

REQUIRED_FUNC_SYMS = (
    "fastboot_info",
    "fastboot_fail",
    "fastboot_okay",
    "fastboot_register",
    "fastboot_init",
    "partition_get_index",
    "partition_read",
    "partition_write",
    "mt_disp_update",
    "mtk_detect_key",
    "get_pllk_log_buf",
    "mtk_arch_reset",
    "mt_power_off",
    "set_clr_fastboot_mode",
    "current_time",
    "video_putc",
    "video_cls",
    "memalign",
    "arch_sync_cache_range",
)

REQUIRED_DATA_SYMS = (
    "gd_ptr",
    "fbbase_ptr",
    "varlist_ptr",
    "log_hdr_ptr",
    "g_boot_arg",
    "video_ctx",
    "wdt_base",
)

OPTIONAL_FUNC_SYMS = (
    "key_vol_up",
    "key_vol_dn",
    "key_power",
    "set_recovery_mode",
    "thread_create",
    "thread_resume",
    "thread_sleep",
    "cmd_flash",
    "cmd_erase",
    "cmd_ultraflash",
    "cmd_continue",
    "partition_get_size_by_name",
    "orange_state_warning",
    "video_printf",
    "cmd_download",
    "usb_read",
)

OPTIONAL_DATA_SYMS = (
    "g_menu_thread_created",
    "g_boot_mode",
)


class Arm32MirrorConfigError(ValueError):
    """Raised when an ARMv7 profile is missing required symbols, hooks, or layout parameters."""


@dataclasses.dataclass(frozen=True)
class Arm32MirrorConfig:
    alias_base: int
    work_part: str
    fallback_part: str
    slot_part: str
    partition_size: int
    mirror_off: int
    mirror_size: int
    mirror_va: int
    sltx_off: int
    sltx_max_end: int
    sltx_va: int
    policy_off: int
    expdb_ring_off: int
    fastboot_init_call_bin: int
    fastboot_init_call_expect: bytes
    stub_term_bin: int
    stub_term_expect: bytes
    stub_slot_bin: int
    stub_slot_max: int
    stub_slot_expect_prefix: bytes
    heap_end_bin: int | None
    heap_end_expect: bytes
    heap_end_value: int | None
    fastboot_logo_call_bin: int | None
    fastboot_logo_call_expect: bytes
    fastboot_logo_target_bin: int | None
    boot_linux_call_bin: int | None
    boot_linux_call_expect: bytes
    boot_linux_target_bin: int | None
    download_usb_read_call_bin: int | None
    download_usb_read_call_expect: bytes
    device_model: str
    device_soc: str
    funcs: dict[str, int]   # call targets with Thumb bit-0 already encoded
    data: dict[str, int]    # data / MMIO VAs

    @property
    def ui_state_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_UI_STATE

    @property
    def slot_ext_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_SLOT_EXT

    @property
    def ram_boot_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_RAM_BOOT

    @property
    def synth_avb0_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_SYNTH_AVB0

    @property
    def virt_avbf_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_VIRT_AVBF

    @property
    def pwr_seq_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_PWR_SEQ

    @property
    def ui_thr_started_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_UI_THR_STARTED

    @property
    def api_tbl_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_API_TBL

    @property
    def scratch_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_SCRATCH

    @property
    def guard_scratch_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_GUARD_SCRATCH

    @property
    def usb_track_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_USB_TRACK

    @property
    def usb_args_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_USB_ARGS

    @classmethod
    def from_profile(cls, prof: dict[str, Any]) -> "Arm32MirrorConfig":
        if not isinstance(prof, dict):
            raise Arm32MirrorConfigError("profile must be a dict")

        soc = prof.get("soc") or {}
        if str(soc.get("arch", "")).lower() != "armv7":
            raise Arm32MirrorConfigError(
                f"Arm32MirrorConfig requires [soc].arch = 'armv7', got {soc.get('arch')!r}"
            )

        img = prof.get("image") or {}
        alias_base = img.get("alias_base")
        if isinstance(alias_base, bool) or not isinstance(alias_base, int) or alias_base <= 0:
            raise Arm32MirrorConfigError(f"invalid [image].alias_base: {alias_base!r}")

        sp = prof.get("slot_policy") or {}
        mode = str(sp.get("mode", "non_ab_lk2")).strip().lower()
        work_raw = str(sp.get("work", "lk")).strip().lower()
        fb_raw = str(sp.get("fallback", "lk2")).strip().lower()
        slot_part_raw = str(sp.get("slot_part", work_raw)).strip().lower()
        work_part, fallback_part = validate_pair(work_raw, fb_raw, mode=mode, slot_part=slot_part_raw)

        lay = layout_from_profile(prof)
        raw_lay = prof.get("layout") or {}
        mirror_size = int(raw_lay.get("mirror_size", 0x6000))
        mirror_va = int(raw_lay.get("mirror_va", 0x4CCC0000))
        sltx_va = int(raw_lay.get("sltx_va", 0x4CCD0000))
        if mirror_size < 0x5000 or (mirror_size % 0x1000) != 0:
            raise Arm32MirrorConfigError(f"invalid mirror_size: 0x{mirror_size:x}")
        if lay["mirror_off"] + mirror_size > lay["sltx_off"]:
            raise Arm32MirrorConfigError(
                f"mirror [0x{lay['mirror_off']:x}, 0x{lay['mirror_off'] + mirror_size:x}) "
                f"overlaps sltx_off 0x{lay['sltx_off']:x}"
            )
        if lay["sltx_max_end"] > lay["policy_off"]:
            raise Arm32MirrorConfigError(
                f"sltx_max_end 0x{lay['sltx_max_end']:x} overlaps policy_off 0x{lay['policy_off']:x}"
            )

        hooks = prof.get("hooks") or {}
        if not isinstance(hooks, dict):
            raise Arm32MirrorConfigError("missing [hooks] table in ARMv7 profile")
        try:
            fb_call_bin = int(hooks["fastboot_init_call_bin"])
            fb_call_expect = bytes.fromhex(str(hooks["fastboot_init_call_expect"]))
            stub_term_bin = int(hooks["stub_term_bin"])
            stub_term_expect = bytes.fromhex(str(hooks["stub_term_expect"]))
            stub_slot_bin = int(hooks["stub_slot_bin"])
            stub_slot_max = int(hooks["stub_slot_max"])
            stub_slot_expect_prefix = bytes.fromhex(str(hooks["stub_slot_expect_prefix"]))
            heap_end_bin = int(hooks["heap_end_bin"]) if "heap_end_bin" in hooks else None
            heap_end_expect = bytes.fromhex(str(hooks["heap_end_expect"])) if "heap_end_expect" in hooks else b""
            heap_end_value = int(hooks["heap_end_value"]) if "heap_end_value" in hooks else None
            fb_logo_call_bin = (
                int(hooks["fastboot_logo_call_bin"]) if "fastboot_logo_call_bin" in hooks else None
            )
            fb_logo_call_expect = (
                bytes.fromhex(str(hooks["fastboot_logo_call_expect"]))
                if "fastboot_logo_call_expect" in hooks
                else b""
            )
            fb_logo_target_bin = (
                int(hooks["fastboot_logo_target_bin"]) if "fastboot_logo_target_bin" in hooks else None
            )
            bl_call_bin = (
                int(hooks["boot_linux_call_bin"]) if "boot_linux_call_bin" in hooks else None
            )
            bl_call_expect = (
                bytes.fromhex(str(hooks["boot_linux_call_expect"]))
                if "boot_linux_call_expect" in hooks
                else b""
            )
            bl_target_bin = (
                int(hooks["boot_linux_target_bin"]) if "boot_linux_target_bin" in hooks else None
            )
            dl_ur_call_bin = (
                int(hooks["download_usb_read_call_bin"])
                if "download_usb_read_call_bin" in hooks
                else None
            )
            dl_ur_call_expect = (
                bytes.fromhex(str(hooks["download_usb_read_call_expect"]))
                if "download_usb_read_call_expect" in hooks
                else b""
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise Arm32MirrorConfigError(f"invalid or incomplete [hooks] table: {exc}") from exc
        if heap_end_bin is not None:
            if len(heap_end_expect) != 4 or heap_end_value is None:
                raise Arm32MirrorConfigError("heap_end_bin requires 4-byte heap_end_expect and heap_end_value")
            if mirror_va < heap_end_value:
                raise Arm32MirrorConfigError(
                    f"mirror_va 0x{mirror_va:x} overlaps shrunk heap_end_value 0x{heap_end_value:x}"
                )
        if fb_logo_call_bin is not None:
            if len(fb_logo_call_expect) != 4 or fb_logo_target_bin is None:
                raise Arm32MirrorConfigError(
                    "fastboot_logo_call_bin requires 4-byte fastboot_logo_call_expect and fastboot_logo_target_bin"
                )
        if bl_call_bin is not None:
            if len(bl_call_expect) != 4 or bl_target_bin is None:
                raise Arm32MirrorConfigError(
                    "boot_linux_call_bin requires 4-byte boot_linux_call_expect and boot_linux_target_bin"
                )

        sym_list = prof.get("sym") or []
        sym_map: dict[str, dict[str, Any]] = {}
        for entry in sym_list:
            if isinstance(entry, dict) and "name" in entry:
                sym_map[str(entry["name"])] = entry

        missing: list[str] = []
        funcs: dict[str, int] = {}
        for name in REQUIRED_FUNC_SYMS:
            ent = sym_map.get(name)
            if not ent or "addr" not in ent:
                missing.append(name)
                continue
            raw_addr = ent["addr"]
            if isinstance(raw_addr, bool) or not isinstance(raw_addr, int):
                raise Arm32MirrorConfigError(f"symbol {name!r} has non-int addr {raw_addr!r}")
            va = raw_addr if raw_addr >= alias_base else (alias_base + raw_addr)
            isa = str(ent.get("isa", "thumb")).strip().lower()
            if isa == "thumb":
                funcs[name] = (va & ~1) | 1
            elif isa == "arm":
                funcs[name] = va & ~1
            else:
                raise Arm32MirrorConfigError(f"symbol {name!r} has unsupported isa {isa!r}")

        data_syms: dict[str, int] = {}
        for name in REQUIRED_DATA_SYMS:
            ent = sym_map.get(name)
            if not ent or "addr" not in ent:
                missing.append(name)
                continue
            raw_addr = ent["addr"]
            if isinstance(raw_addr, bool) or not isinstance(raw_addr, int):
                raise Arm32MirrorConfigError(f"symbol {name!r} has non-int addr {raw_addr!r}")
            data_syms[name] = raw_addr

        for name in OPTIONAL_FUNC_SYMS:
            ent = sym_map.get(name)
            if not ent or "addr" not in ent:
                continue
            raw_addr = ent["addr"]
            if isinstance(raw_addr, bool) or not isinstance(raw_addr, int):
                raise Arm32MirrorConfigError(f"optional symbol {name!r} has non-int addr {raw_addr!r}")
            va = raw_addr if raw_addr >= alias_base else (alias_base + raw_addr)
            isa = str(ent.get("isa", "thumb")).strip().lower()
            if isa == "thumb":
                funcs[name] = (va & ~1) | 1
            elif isa == "arm":
                funcs[name] = va & ~1
            else:
                raise Arm32MirrorConfigError(f"optional symbol {name!r} has unsupported isa {isa!r}")

        for name in OPTIONAL_DATA_SYMS:
            ent = sym_map.get(name)
            if not ent or "addr" not in ent:
                continue
            raw_addr = ent["addr"]
            if isinstance(raw_addr, bool) or not isinstance(raw_addr, int):
                raise Arm32MirrorConfigError(f"optional symbol {name!r} has non-int addr {raw_addr!r}")
            data_syms[name] = raw_addr

        if missing:
            raise Arm32MirrorConfigError(
                f"ARMv7 profile missing {len(missing)} required symbol(s): {', '.join(missing)}"
            )

        if fb_logo_call_bin is not None and "g_menu_thread_created" not in data_syms:
            raise Arm32MirrorConfigError(
                "fastboot_logo_call_bin requires optional global symbol 'g_menu_thread_created'"
            )

        return cls(
            alias_base=alias_base,
            work_part=work_part,
            fallback_part=fallback_part,
            slot_part=slot_part_raw,
            partition_size=lay["partition_size"],
            mirror_off=lay["mirror_off"],
            mirror_size=mirror_size,
            mirror_va=mirror_va,
            sltx_off=lay["sltx_off"],
            sltx_max_end=lay["sltx_max_end"],
            sltx_va=sltx_va,
            policy_off=lay["policy_off"],
            expdb_ring_off=lay["expdb_ring_off"],
            fastboot_init_call_bin=fb_call_bin,
            fastboot_init_call_expect=fb_call_expect,
            stub_term_bin=stub_term_bin,
            stub_term_expect=stub_term_expect,
            stub_slot_bin=stub_slot_bin,
            stub_slot_max=stub_slot_max,
            stub_slot_expect_prefix=stub_slot_expect_prefix,
            heap_end_bin=heap_end_bin,
            heap_end_expect=heap_end_expect,
            heap_end_value=heap_end_value,
            fastboot_logo_call_bin=fb_logo_call_bin,
            fastboot_logo_call_expect=fb_logo_call_expect,
            fastboot_logo_target_bin=fb_logo_target_bin,
            boot_linux_call_bin=bl_call_bin,
            boot_linux_call_expect=bl_call_expect,
            boot_linux_target_bin=bl_target_bin,
            download_usb_read_call_bin=dl_ur_call_bin,
            download_usb_read_call_expect=dl_ur_call_expect,
            device_model=str((prof.get("device") or {}).get("model") or "LK Device").strip(),
            device_soc=str((prof.get("device") or {}).get("soc") or (prof.get("soc") or {}).get("name") or "ARMv7 SoC").strip(),
            funcs=funcs,
            data=data_syms,
        )


def encode_thumb2_bl(pc_va: int, target_va: int) -> bytes:
    """Encode a 4-byte Thumb-2 BL instruction (both pc_va and target_va even, range +/-16 MiB)."""
    if (pc_va & 1) != 0 or (target_va & 1) != 0:
        raise ValueError(f"Thumb-2 BL requires halfword-aligned VAs: pc=0x{pc_va:x}, target=0x{target_va:x}")
    imm = target_va - (pc_va + 4)
    if imm < -(1 << 24) or imm > ((1 << 24) - 2):
        raise ValueError(f"Thumb-2 BL target out of +/-16 MiB range: delta={imm:#x}")
    s = (imm >> 24) & 1
    i1 = (imm >> 23) & 1
    i2 = (imm >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (imm >> 12) & 0x3FF
    imm11 = (imm >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def encode_thumb2_blx(pc_va: int, target_arm_va: int) -> bytes:
    """Encode a 4-byte Thumb-2 BLX (Thumb -> ARM) instruction (range +/-16 MiB)."""
    if (pc_va & 1) != 0 or (target_arm_va & 3) != 0:
        raise ValueError(
            f"Thumb-2 BLX requires even pc and 4-byte-aligned ARM target: "
            f"pc=0x{pc_va:x}, target=0x{target_arm_va:x}"
        )
    base = (pc_va + 4) & ~3
    imm = target_arm_va - base
    if imm < -(1 << 24) or imm > ((1 << 24) - 4):
        raise ValueError(f"Thumb-2 BLX target out of +/-16 MiB range: delta={imm:#x}")
    s = (imm >> 24) & 1
    i1 = (imm >> 23) & 1
    i2 = (imm >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10h = (imm >> 12) & 0x3FF
    imm10l = (imm >> 2) & 0x3FF
    hw1 = 0xF000 | (s << 10) | imm10h
    hw2 = 0xC000 | (j1 << 13) | (j2 << 11) | (imm10l << 1)
    return struct.pack("<HH", hw1, hw2)


def _asm_bytes(asm: str, base_va: int, *, thumb: bool = False) -> bytes:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB if thumb else KS_MODE_ARM)
    enc, _count = ks.asm(asm, base_va)
    if not enc:
        raise RuntimeError(f"Keystone returned empty encoding for base 0x{base_va:08x}")
    return bytes(enc)


def _cstr_bytes_aligned(text: str) -> bytes:
    b = text.encode("ascii") + b"\x00"
    pad = (-len(b)) & 3
    return b + (b"\x00" * pad)


def _bytes_to_asm_words(data: bytes) -> str:
    assert len(data) % 4 == 0
    vals = struct.unpack("<" + "I" * (len(data) // 4), data)
    return "\n".join(f".word 0x{v:08x}" for v in vals)


def build_stage0_bootstrap_stub(cfg: Arm32MirrorConfig) -> bytes:
    """Assemble the compact Thumb-2 Stage-0 Bootstrap Stub placed at `alias_base + stub_slot_bin`.

    Fixed Thumb-2 entry vectors:
      - offset +0: fastboot_init hook (preserves r0/r1, loads Mirror, calls mirror_va+0x10;
                   falls back to stock fastboot_init on any Mirror read/header failure).
      - offset +4: early boot hook when `boot_linux_call_bin` is configured (loads Mirror,
                   calls mirror_va+0x20 smart_fbgate; returns to caller -> fastboot_init on 0,
                   or tail-calls stock boot_linux_from_storage on 1 or Mirror load error).
    """
    stub_va = cfg.alias_base + cfg.stub_slot_bin
    work_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.work_part))
    mirror_entry_va = cfg.mirror_va + MIRROR_ENTRY_FASTBOOT_HOOK
    mirror_early_va = cfg.mirror_va + MIRROR_ENTRY_EARLY_BOOT
    has_early = cfg.boot_linux_call_bin is not None and cfg.boot_linux_target_bin is not None
    boot_linux_va = ((cfg.alias_base + cfg.boot_linux_target_bin) | 1) if has_early else 0

    if has_early:
        vec_and_early = f"""
    b.w     stub_fb_entry
    b.w     stub_early_entry

stub_early_entry:
    push    {{r4, lr}}
    bl      stub_load_mirror
    cmp     r0, #0
    beq     early_tail_stock
    ldr     r2, lit_mirror_early
    blx     r2
    cmp     r0, #0
    beq     early_enter_fb
early_tail_stock:
    ldr     r2, lit_boot_linux
    pop.w   {{r4, lr}}
    bx      r2
early_enter_fb:
    pop     {{r4, pc}}
"""
        early_lits = f"""
lit_mirror_early:
    .word 0x{mirror_early_va:08x}
lit_boot_linux:
    .word 0x{boot_linux_va:08x}
"""
    else:
        vec_and_early = ""
        early_lits = ""

    asm = f"""
    .syntax unified
{vec_and_early}
stub_fb_entry:
    push    {{r0, r1, r4, r5, r6, lr}}
    mov     r5, r0
    mov     r6, r1
    bl      stub_load_mirror
    cmp     r0, #0
    beq     fail_stock
    mov     r0, r5
    mov     r1, r6
    ldr     r2, lit_mirror_entry
    blx     r2
    add     sp, sp, #8
    pop     {{r4, r5, r6, pc}}
fail_stock:
    mov     r0, r5
    mov     r1, r6
    ldr     r2, lit_fastboot_init
    blx     r2
    add     sp, sp, #8
    pop     {{r4, r5, r6, pc}}

stub_load_mirror:
    push    {{r4, lr}}
    sub     sp, sp, #8
    adr     r0, str_work
    ldr     r2, lit_mirror_off
    movs    r3, #0
    ldr     r4, lit_mirror_va
    ldr     r1, lit_mirror_sz
    str     r4, [sp, #0]
    str     r1, [sp, #4]
    ldr     r1, lit_part_read
    blx     r1
    add     sp, sp, #8
    ldr     r1, lit_mirror_sz
    cmp     r0, r1
    blt     lm_fail
    ldr     r0, [r4, #0]
    ldr     r1, lit_magic
    cmp     r0, r1
    bne     lm_fail
    ldr     r0, [r4, #4]
    cmp     r0, #{MIRROR_VERSION}
    bne     lm_fail
    mov     r0, r4
    ldr     r1, lit_mirror_sz
    ldr     r2, lit_sync_cache
    blx     r2
    isb
    movs    r0, #1
    pop     {{r4, pc}}
lm_fail:
    movs    r0, #0
    pop     {{r4, pc}}

    .balign 4
str_work:
{work_words}
lit_mirror_off:
    .word 0x{cfg.mirror_off:08x}
lit_mirror_va:
    .word 0x{cfg.mirror_va:08x}
lit_mirror_sz:
    .word 0x{cfg.mirror_size:08x}
lit_part_read:
    .word 0x{cfg.funcs['partition_read']:08x}
lit_magic:
    .word 0x{MIRROR_MAGIC_U32:08x}
lit_sync_cache:
    .word 0x{cfg.funcs['arch_sync_cache_range']:08x}
lit_mirror_entry:
    .word 0x{mirror_entry_va:08x}
lit_fastboot_init:
    .word 0x{cfg.funcs['fastboot_init']:08x}
{early_lits}
"""
    blob = _asm_bytes(asm, stub_va, thumb=True)
    if len(blob) > cfg.stub_slot_max:
        raise RuntimeError(
            f"Stage-0 bootstrap stub size {len(blob)} B exceeds slot limit {cfg.stub_slot_max} B"
        )
    return blob


def build_logo_skip_stub(cfg: Arm32MirrorConfig, stub_va: int) -> bytes:
    """Assemble a tiny Thumb-2 fail-closed guard stub for the stock fastboot logo draw call.

    Preserves r0..r3 and lr untouched using ip (r12) as scratch:
      - If *g_menu_thread_created != 0 (SLTX active): returns immediately (skips stock logo flash).
      - Otherwise (SLTX disabled/corrupt): tail-calls stock logo target (Thumb) transparently.
    """
    if cfg.fastboot_logo_target_bin is None or "g_menu_thread_created" not in cfg.data:
        raise Arm32MirrorConfigError("logo_skip_stub requires fastboot_logo_target_bin and g_menu_thread_created")
    g_menu_va = cfg.data["g_menu_thread_created"]
    stock_target_va = (cfg.alias_base + cfg.fastboot_logo_target_bin) | 1
    asm = f"""
    .syntax unified
    ldr.w   ip, lit_menu_flag
    ldr.w   ip, [ip]
    cmp     ip, #0
    bne     skip_logo
    ldr.w   ip, lit_stock_logo
    bx      ip
skip_logo:
    bx      lr

    .balign 4
lit_menu_flag:
    .word 0x{g_menu_va:08x}
lit_stock_logo:
    .word 0x{stock_target_va:08x}
"""
    return _asm_bytes(asm, stub_va, thumb=True)


def build_arm32_mirror(cfg: Arm32MirrorConfig) -> tuple[bytes, dict[str, int]]:
    """Build the 24 KiB ARM-mode Mirror Stage-0 image mapped at `cfg.mirror_va`.

    Returns `(mirror_image_bytes, symbol_vas)`.
    """
    mva = cfg.mirror_va
    ui_va = cfg.ui_state_va
    pwr_va = cfg.pwr_seq_va
    api_va = cfg.api_tbl_va
    scr_va = cfg.scratch_va

    work_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.slot_part))
    fallback_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.fallback_part))
    preloader_words = _bytes_to_asm_words(_cstr_bytes_aligned("preloader"))
    oem_cmd_words = _bytes_to_asm_words(_cstr_bytes_aligned("oem stg1"))
    safe_tag_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKM0:ARM32_SAFE"))
    empty_words = _bytes_to_asm_words(_cstr_bytes_aligned(""))
    ui_thr_name_words = _bytes_to_asm_words(_cstr_bytes_aligned("abl_ui"))
    cmd_download_words = _bytes_to_asm_words(_cstr_bytes_aligned("download:"))
    cmd_flash_words = _bytes_to_asm_words(_cstr_bytes_aligned("flash:"))
    cmd_erase_words = _bytes_to_asm_words(_cstr_bytes_aligned("erase:"))
    dl_usbread_call_va = 0
    dl_usbread_expect_u32 = 0
    dl_usbread_blx_u32 = 0
    if (
        cfg.download_usb_read_call_bin is not None
        and len(cfg.download_usb_read_call_expect) == 4
        and cfg.funcs.get("usb_read", 0) != 0
    ):
        dl_usbread_call_va = cfg.alias_base + cfg.download_usb_read_call_bin
        dl_usbread_expect_u32 = struct.unpack("<I", cfg.download_usb_read_call_expect)[0]
        dl_usbread_blx_u32 = struct.unpack(
            "<I",
            encode_thumb2_blx(dl_usbread_call_va, mva + MIRROR_ENTRY_USB_READ),
        )[0]
    cmd_uflash_words = _bytes_to_asm_words(_cstr_bytes_aligned("ultraflash:"))
    cmd_oem_uflash_words = _bytes_to_asm_words(_cstr_bytes_aligned("oem ultraflash:"))
    cmd_boot_words = _bytes_to_asm_words(_cstr_bytes_aligned("boot"))
    arg_slot_words = _bytes_to_asm_words(_cstr_bytes_aligned("slot"))
    arg_policy_words = _bytes_to_asm_words(_cstr_bytes_aligned("policy"))
    arg_assets_words = _bytes_to_asm_words(_cstr_bytes_aligned("assets"))
    arg_remote_words = _bytes_to_asm_words(_cstr_bytes_aligned("remote"))
    str_protected_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: protected partition"))
    str_bad_pkg_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: bad package"))
    str_io_fail_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: io fail"))
    str_reload_fail_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: reload fail"))
    str_usage_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: stg1 [slot|policy|assets|remote hex]"))
    str_slot_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: sltx flashed+reloaded"))
    str_policy_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: policy updated+reloaded"))
    str_policy_off_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: policy saved, sltx off"))
    str_assets_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: assets flashed"))
    dev_model_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.device_model))
    dev_soc_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.device_soc))
    part_read_resume_va = ((cfg.funcs["partition_read"] & ~1) + 8) | 1

    # Note: Keystone ARM mode supports `.word` and label references cleanly.
    # Header is 16 bytes (+0x00..+0x0F), followed by 4 fixed branch vectors (+0x10..+0x1C).
    asm = f"""
    .syntax unified
    @ ---- 16-byte LKM0 Header (+0x00..+0x0F) ----
    .word 0x{MIRROR_MAGIC_U32:08x}
    .word 0x{MIRROR_VERSION:08x}
    .word 0x{cfg.mirror_size:08x}
    .word 0x00000000

    @ ---- 6 Fixed Exported ARM Entry Vectors (+0x10..+0x24) ----
    b       fn_mirror_fastboot_hook   @ +0x10
    b       fn_mirror_dispatch        @ +0x14
    b       fn_mirror_load_slot       @ +0x18
    b       fn_cmd_oem_stg1           @ +0x1C
    b       fn_mirror_early_boot      @ +0x20
    b       fn_usb_read_progress      @ +0x24

    @ =========================================================================
    @ IEEE 802.3 CRC32: r0 = const uint8_t *buf, r1 = size_t len -> r0 = crc32
    @ =========================================================================
fn_crc32:
    push    {{r4, r5, lr}}
    mvn     r2, #0                    @ crc = 0xFFFFFFFF
    ldr     r5, lit_crc_poly          @ 0xEDB88320
crc_byte_loop:
    cmp     r1, #0
    beq     crc_done
    ldrb    r3, [r0], #1
    eor     r2, r2, r3
    mov     r4, #8
crc_bit_loop:
    tst     r2, #1
    lsr     r2, r2, #1
    eorne   r2, r2, r5
    subs    r4, r4, #1
    bne     crc_bit_loop
    subs    r1, r1, #1
    bne     crc_byte_loop
crc_done:
    mvn     r0, r2
    pop     {{r4, r5, pc}}

    @ =========================================================================
    @ Minimal helpers: streq(r0, r1) -> 1 if equal else 0
    @                  str_starts_with(r0=str, r1=prefix) -> 1 if prefix matches
    @ =========================================================================
fn_streq:
    ldrb    r2, [r0], #1
    ldrb    r3, [r1], #1
    cmp     r2, r3
    bne     streq_no
    cmp     r2, #0
    bne     fn_streq
    mov     r0, #1
    bx      lr
streq_no:
    mov     r0, #0
    bx      lr

fn_startswith:
    ldrb    r3, [r1], #1
    cmp     r3, #0
    beq     sw_yes
    ldrb    r2, [r0], #1
    cmp     r2, r3
    beq     fn_startswith
    mov     r0, #0
    bx      lr
sw_yes:
    mov     r0, #1
    bx      lr

    @ =========================================================================
    @ AAPCS32 Adapter Thunks for L1ApiTable (no lib/bio on Y7s MT6768 ARMv7)
    @ =========================================================================
adapter_bio_open:
    push    {{r4, lr}}
    mov     r4, r0
    ldr     ip, lit_part_get_idx
    blx     ip
    cmp     r0, #0
    movlt   r0, #0
    movge   r0, r4
    pop     {{r4, pc}}

adapter_bio_read:
    @ (h=r0, buf=r1, off=r2:r3, len=[sp+0]) -> partition_read(r0, off=r2:r3, [sp+0]=buf, [sp+4]=len)
    push    {{r4, lr}}
    ldr     r4, [sp, #8]
    sub     sp, sp, #8
    str     r1, [sp, #0]
    str     r4, [sp, #4]
    ldr     ip, lit_part_read
    blx     ip
    add     sp, sp, #8
    pop     {{r4, pc}}

adapter_bio_write:
    @ On-device red-line write guard: refuse writes to fallback (`lk2`) or `preloader*`!
    push    {{r4, r5, r6, r7, r8, lr}}
    mov     r4, r0                    @ h (part name)
    mov     r5, r1                    @ buf
    mov     r6, r2                    @ off_lo
    mov     r7, r3                    @ off_hi
    ldr     r8, [sp, #24]             @ len (6 regs pushed = 24 B)
    cmp     r4, #0
    beq     bio_wr_refuse
    mov     r0, r4
    ldr     r1, lit_ptr_fallback_part
    bl      fn_streq
    cmp     r0, #0
    bne     bio_wr_refuse
    mov     r0, r4
    ldr     r1, lit_ptr_preloader_pfx
    bl      fn_startswith
    cmp     r0, #0
    bne     bio_wr_refuse
    sub     sp, sp, #8
    mov     r0, r4
    mov     r2, r6
    mov     r3, r7
    str     r5, [sp, #0]
    str     r8, [sp, #4]
    ldr     ip, lit_part_write
    blx     ip
    add     sp, sp, #8
    pop     {{r4, r5, r6, r7, r8, pc}}
bio_wr_refuse:
    mvn     r0, #0                    @ return -1
    pop     {{r4, r5, r6, r7, r8, pc}}

adapter_bio_close:
    bx      lr

adapter_mtk_halt:
    push    {{r4, lr}}
    cmp     r0, #0
    beq     halt_poweroff
    mov     r0, #1
    ldr     ip, lit_arch_reset
    blx     ip
    pop     {{r4, pc}}
halt_poweroff:
    ldr     ip, lit_power_off
    blx     ip
    pop     {{r4, pc}}

adapter_key_pressed:
    @ (code=r0: 1=Vol+, 2=Vol-, 3=Power) -> board key helper if present, else mtk_detect_key(code)
    push    {{r4, lr}}
    cmp     r0, #1
    bne     kp_chk2
    ldr     ip, lit_key_vol_up
    cmp     ip, #0
    beq     kp_fallback
    blx     ip
    pop     {{r4, pc}}
kp_chk2:
    cmp     r0, #2
    bne     kp_chk3
    ldr     ip, lit_key_vol_dn
    cmp     ip, #0
    beq     kp_fallback
    blx     ip
    pop     {{r4, pc}}
kp_chk3:
    cmp     r0, #3
    bne     kp_fallback
    ldr     ip, lit_key_power
    cmp     ip, #0
    beq     kp_fallback
    blx     ip
    pop     {{r4, pc}}
kp_fallback:
    ldr     ip, lit_key_pressed
    blx     ip
    pop     {{r4, pc}}

adapter_set_nonrst2:
    @ (mode=r0: 0=normal boot, 1=fastboot, 2=recovery)
    push    {{r4, lr}}
    mov     r4, r0
    cmp     r4, #1
    moveq   r0, #1
    movne   r0, #0
    ldr     ip, lit_set_clr_fb
    blx     ip
    ldr     ip, lit_set_recovery
    cmp     ip, #0
    beq     nonrst2_done
    cmp     r4, #2
    moveq   r0, #1
    movne   r0, #0
    blx     ip
nonrst2_done:
    pop     {{r4, pc}}

    @ =========================================================================
    @ fn_init_l1_api(): zero UiState (64 B) and populate 104 B L1ApiTable
    @ =========================================================================
fn_init_l1_api:
    push    {{r4, r5, r6, lr}}
    ldr     r4, lit_ui_state_va
    mov     r0, #0
    mov     r1, #16                   @ 16 * 4 = 64 B UiState
zero_ui_loop:
    str     r0, [r4], #4
    subs    r1, r1, #1
    bne     zero_ui_loop

    ldr     r4, lit_pwr_seq_va
    str     r0, [r4]

    @ Zero & populate SlotUiExt ("LXE3") @ mirror_va + 0x4080
    ldr     r4, lit_slot_ext_va
    mov     r1, #12                   @ 12 * 4 = 48 B
zero_ext_loop:
    str     r0, [r4], #4
    subs    r1, r1, #1
    bne     zero_ext_loop
    ldr     r4, lit_slot_ext_va
    ldr     r1, lit_slot_ext_magic
    str     r1, [r4, #0x00]           @ ext_magic = "LXE3"
    mov     r1, #{SLOT_EXT_UI_SIZE}
    str     r1, [r4, #0x04]           @ size = 48
    ldr     r1, lit_ptr_fallback_part
    str     r1, [r4, #0x08]           @ asset_part = "lk2"
    str     r0, [r4, #0x0C]           @ asset_off = 0
    ldr     r1, lit_ptr_dev_model
    str     r1, [r4, #0x1C]           @ device_model
    ldr     r1, lit_ptr_dev_soc
    str     r1, [r4, #0x20]           @ device_soc

    @ Zero RamBootState.active
    ldr     r4, lit_ram_boot_va
    str     r0, [r4, #0x00]

    ldr     r4, lit_api_tbl_va
    ldr     r0, lit_api_magic
    str     r0, [r4, #0x00]           @ [0]  magic = "LKA1"
    ldr     r0, lit_fb_info
    str     r0, [r4, #0x04]           @ [1]  info (Thumb)
    ldr     r0, lit_ptr_bio_open
    str     r0, [r4, #0x08]           @ [2]  bio_open (ARM)
    ldr     r0, lit_ptr_bio_read
    str     r0, [r4, #0x0C]           @ [3]  bio_read (ARM)
    ldr     r0, lit_ptr_bio_close
    str     r0, [r4, #0x10]           @ [4]  bio_close (ARM)
    ldr     r0, lit_gd_ptr
    str     r0, [r4, #0x14]           @ [5]  gd_ptr
    ldr     r0, lit_fbbase_ptr
    str     r0, [r4, #0x18]           @ [6]  fbbase_ptr
    ldr     r0, lit_disp_update
    str     r0, [r4, #0x1C]           @ [7]  disp_update (Thumb)
    ldr     r0, lit_varlist_ptr
    str     r0, [r4, #0x20]           @ [8]  varlist_ptr
    ldr     r0, lit_ptr_key_pressed
    str     r0, [r4, #0x24]           @ [9]  key_pressed (ARM adapter)
    ldr     r0, lit_pwr_seq_va
    str     r0, [r4, #0x28]           @ [10] pwr_seq_ptr
    ldr     r0, lit_log_hdr_ptr
    str     r0, [r4, #0x2C]           @ [11] log_hdr_ptr

    @ [12] log_buf_ptr: resolve via get_pllk_log_buf() only if *log_hdr_ptr != 0
    mov     r5, #0
    ldr     r1, [r0]
    cmp     r1, #0
    beq     store_log_buf
    ldr     ip, lit_get_log_buf
    blx     ip
    mov     r5, r0
store_log_buf:
    str     r5, [r4, #0x30]           @ [12] log_buf_ptr

    @ [13] boot_reason_ptr: (*(g_boot_arg) + 0x58C8) if *(g_boot_arg) != 0 else 0
    ldr     r0, lit_g_boot_arg
    ldr     r1, [r0]
    mov     r5, #0
    cmp     r1, #0
    beq     store_boot_reason
    ldr     r2, lit_boot_reason_off
    add     r5, r1, r2
store_boot_reason:
    str     r5, [r4, #0x34]           @ [13] boot_reason_ptr

    mov     r0, #0
    str     r0, [r4, #0x38]           @ [14] rc_base (0 on non-A/B)
    ldr     r0, lit_ptr_mtk_halt
    str     r0, [r4, #0x3C]           @ [15] mtk_halt (ARM)
    ldr     r0, lit_ptr_set_nonrst2
    str     r0, [r4, #0x40]           @ [16] set_nonrst2 (ARM)
    ldr     r0, lit_ptr_bio_write
    str     r0, [r4, #0x44]           @ [17] bio_write (ARM)
    ldr     r0, lit_current_time
    str     r0, [r4, #0x48]           @ [18] current_time (Thumb)
    ldr     r0, lit_ui_state_va
    str     r0, [r4, #0x4C]           @ [19] ui_state
    ldr     r0, lit_wdt_base
    str     r0, [r4, #0x50]           @ [20] wdt_base
    ldr     r0, lit_video_putc
    str     r0, [r4, #0x54]           @ [21] video_putc (Thumb)
    ldr     r0, lit_video_cls
    str     r0, [r4, #0x58]           @ [22] video_cls (Thumb)
    ldr     r0, lit_video_ctx
    str     r0, [r4, #0x5C]           @ [23] video_ctx
    ldr     r0, lit_memalign
    str     r0, [r4, #0x60]           @ [24] memalign (Thumb)
    ldr     r0, lit_fb_fail
    str     r0, [r4, #0x64]           @ [25] fastboot_fail (Thumb)
    pop     {{r4, r5, r6, pc}}

    @ =========================================================================
    @ fn_mirror_load_slot(): fail-closed POLICY@policy_off + SLTX@sltx_off loader
    @ Returns r0 = 1 if SLTX loaded and verified, 0 if fail-closed.
    @ =========================================================================
fn_mirror_load_slot:
    push    {{r4, r5, r6, r7, r8, r9, r10, lr}}
    ldr     r4, lit_ui_state_va
    mov     r0, #2                    @ loaded = 2 (disabled until proven valid)
    str     r0, [r4, #0x00]
    mov     r0, #0
    str     r0, [r4, #0x28]           @ slot_entry lo = 0
    str     r0, [r4, #0x2C]           @ slot_entry hi = 0
    str     r0, [r4, #0x30]           @ slot_len = 0
    str     r0, [r4, #0x34]           @ policy_flags = 0
    ldr     r1, lit_sltx_va
    str     r1, [r4, #0x20]           @ slot_base lo = sltx_va
    str     r0, [r4, #0x24]           @ slot_base hi = 0

    @ 1. bio_open(slot_part)
    ldr     r0, lit_ptr_slot_part
    bl      adapter_bio_open
    cmp     r0, #0
    beq     load_fail
    mov     r5, r0                    @ r5 = handle

    @ 2. bio_read(h, scratch, policy_off, 32)
    ldr     r6, lit_scratch_va
    sub     sp, sp, #8
    mov     r0, #{POLICY_SIZE}
    str     r0, [sp, #0]
    mov     r0, r5
    mov     r1, r6
    ldr     r2, lit_policy_off
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, #{POLICY_SIZE}
    bne     load_fail

    @ 3. Verify POLICY magic, version, IEEE CRC32, and FLAG_SLOT_EXEC
    ldr     r0, [r6, #0x00]
    ldr     r1, lit_policy_magic
    cmp     r0, r1
    bne     load_fail
    ldr     r0, [r6, #0x04]
    cmp     r0, #{POLICY_VERSION}
    bne     load_fail
    mov     r0, r6
    mov     r1, #28
    bl      fn_crc32
    ldr     r1, [r6, #0x1C]
    cmp     r0, r1
    bne     load_fail
    ldr     r7, [r6, #0x08]           @ r7 = policy.flags
    tst     r7, #{FLAG_SLOT_EXEC}
    beq     load_fail
    str     r7, [r4, #0x34]           @ ui.policy_flags = flags

    @ 4. bio_read(h, scratch, sltx_off, 32)
    sub     sp, sp, #8
    mov     r0, #{SLTX_HDR_SIZE}
    str     r0, [sp, #0]
    mov     r0, r5
    mov     r1, r6
    ldr     r2, lit_sltx_off
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, #{SLTX_HDR_SIZE}
    bne     load_fail

    @ 5. Verify SLTX header magic, version, hdr_crc32, body_len, entry_off, bounds
    ldr     r0, [r6, #0x00]
    ldr     r1, lit_sltx_magic
    cmp     r0, r1
    bne     load_fail
    ldr     r0, [r6, #0x04]
    cmp     r0, #{SLTX_VERSION}
    bne     load_fail
    mov     r0, r6
    mov     r1, #24
    bl      fn_crc32
    ldr     r1, [r6, #0x18]           @ hdr_crc32
    cmp     r0, r1
    bne     load_fail

    ldr     r8, [r6, #0x0C]           @ r8 = body_len
    ldr     r9, [r6, #0x10]           @ r9 = entry_off
    ldr     r10, [r6, #0x14]          @ r10 = body_crc32
    cmp     r8, #4
    blt     load_fail
    ldr     r0, lit_sltx_max_body
    cmp     r8, r0
    bhi     load_fail
    tst     r8, #3
    bne     load_fail
    cmp     r9, r8
    bhs     load_fail
    tst     r9, #3
    bne     load_fail

    @ Bounds check: sltx_off + 32 + body_len <= sltx_max_end
    ldr     r0, lit_sltx_off
    add     r0, r0, #{SLTX_HDR_SIZE}
    add     r0, r0, r8
    ldr     r1, lit_sltx_max_end
    cmp     r0, r1
    bhi     load_fail

    @ 6. bio_read(h, sltx_va, sltx_off + 32, body_len)
    sub     sp, sp, #8
    str     r8, [sp, #0]
    mov     r0, r5
    ldr     r1, lit_sltx_va
    ldr     r2, lit_sltx_off
    add     r2, r2, #{SLTX_HDR_SIZE}
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, r8
    bne     load_fail

    @ 7. Verify body CRC32 over loaded RAM bytes
    ldr     r0, lit_sltx_va
    mov     r1, r8
    bl      fn_crc32
    cmp     r0, r10
    bne     load_fail

    @ 8. Sync D/I cache + ISB before executing SLTX code
    ldr     r0, lit_sltx_va
    mov     r1, r8
    ldr     ip, lit_sync_cache
    blx     ip
    isb

    @ 9. Commit UiState as loaded=1
    ldr     r0, lit_sltx_va
    add     r1, r0, r9                @ slot_entry = sltx_va + entry_off (ARM mode, bit0=0)
    str     r0, [r4, #0x20]           @ slot_base lo
    str     r1, [r4, #0x28]           @ slot_entry lo
    str     r8, [r4, #0x30]           @ slot_len
    mov     r0, #1
    str     r0, [r4, #0x00]           @ loaded = 1
    pop     {{r4, r5, r6, r7, r8, r9, r10, pc}}

load_fail:
    mov     r0, #0
    str     r0, [r4, #0x28]
    str     r0, [r4, #0x30]
    str     r0, [r4, #0x34]
    mov     r1, #2
    str     r1, [r4, #0x00]
    pop     {{r4, r5, r6, r7, r8, r9, r10, pc}}

    @ =========================================================================
    @ fn_mirror_dispatch(r0=event, r1=arg) -> r0
    @ =========================================================================
fn_mirror_dispatch:
    push    {{r4, r5, r6, lr}}
    ldr     r4, lit_ui_state_va
    ldr     r2, [r4, #0x00]           @ ui.loaded
    cmp     r2, #1
    bne     disp_fail
    ldr     r5, [r4, #0x28]           @ ui.slot_entry
    cmp     r5, #0
    beq     disp_fail
    mov     r3, r0                    @ r3 = event
    mov     r6, r1                    @ r6 = arg (5th param on stack)
    ldr     r0, [r4, #0x20]           @ r0 = base
    ldr     r1, [r4, #0x30]           @ r1 = len
    ldr     r2, lit_api_tbl_va        @ r2 = &L1ApiTable
    sub     sp, sp, #8                @ keep 8-byte stack alignment
    str     r6, [sp, #0]              @ [sp+0] = arg
    blx     r5
    add     sp, sp, #8
    pop     {{r4, r5, r6, pc}}
disp_fail:
    mov     r0, #0
    pop     {{r4, r5, r6, pc}}

    @ =========================================================================
    @ fn_write_guard(r0=part_name) -> r0:
    @   0 = allow
    @   1 = USB_REASON_FALLBACK_RO
    @   2 = USB_REASON_PRELOADER_RO
    @   3 = USB_REASON_POLICY_FAIL (fail-closed when ui.policy_flags == 0)
    @ Red-line guard: refuses fallback (lk2) + preloader* writes when the matching
    @ POLICY RO bit is set, and ALWAYS when ui.policy_flags == 0 (fail-closed).
    @ =========================================================================
fn_write_guard:
    push    {{r4, r5, r6, lr}}
    mov     r4, r0
    ldr     r1, lit_ptr_fallback_part
    bl      fn_streq
    cmp     r0, #0
    bne     guard_chk_fallback
    mov     r0, r4
    ldr     r1, lit_ptr_preloader_pfx
    bl      fn_startswith
    cmp     r0, #0
    bne     guard_chk_preloader
    mov     r0, #0
    pop     {{r4, r5, r6, pc}}
guard_chk_fallback:
    mov     r5, #{FLAG_FALLBACK_RO}
    mov     r6, #1                    @ USB_REASON_FALLBACK_RO
    b       guard_eval
guard_chk_preloader:
    mov     r5, #{FLAG_PRELOADER_RO}
    mov     r6, #2                    @ USB_REASON_PRELOADER_RO
guard_eval:
    ldr     r0, lit_ui_state_va
    ldr     r0, [r0, #0x34]           @ ui.policy_flags (0 = POLICY invalid -> fail-closed)
    cmp     r0, #0
    beq     guard_refuse_pol
    tst     r0, r5
    bne     guard_refuse_bit
    mov     r0, #0
    pop     {{r4, r5, r6, pc}}
guard_refuse_pol:
    mov     r0, #3                    @ USB_REASON_POLICY_FAIL
    pop     {{r4, r5, r6, pc}}
guard_refuse_bit:
    mov     r0, r6
    pop     {{r4, r5, r6, pc}}

    @ =========================================================================
    @ fn_emit_usb_status(r0=(reason<<8)|op, r1=done, r2=total, r3=part_cstr):
    @   Populates UsbStatusArgs @ mirror_va + 0x46C0 and dispatches EVT_USB_STATUS(8)
    @   to SLTX when ui.loaded == 1. Zero side effects when SLTX is disabled.
    @ =========================================================================
fn_emit_usb_status:
    push    {{r4, r5, r6, r7, r8, lr}}
    ldr     r4, lit_ui_state_va
    ldr     r4, [r4, #0x00]           @ ui.loaded
    cmp     r4, #1
    bne     eus_done
    mov     r4, r0                    @ (reason << 8) | op
    mov     r5, r1                    @ done_bytes
    mov     r6, r2                    @ total_bytes
    mov     r7, r3                    @ part_cstr (may be 0)

    @ Compute elapsed_ms = current_time() - usb_track.start_ms (0 for DENIED or start)
    and     r8, r4, #0xFF
    mov     r0, #0
    cmp     r8, #6                    @ USB_OP_DENIED
    beq     eus_have_elapsed
    cmp     r5, #0
    bne     eus_calc_elapsed
    cmp     r8, #1                    @ USB_OP_DOWNLOADING start
    beq     eus_have_elapsed
    cmp     r8, #3                    @ USB_OP_FLASHING start
    beq     eus_have_elapsed
    cmp     r8, #4                    @ USB_OP_ERASING start
    beq     eus_have_elapsed
eus_calc_elapsed:
    ldr     ip, lit_current_time
    blx     ip
    ldr     r1, lit_usb_track_va
    ldr     r1, [r1, #0x04]           @ start_ms
    subs    r0, r0, r1
    movlt   r0, #0
eus_have_elapsed:
    ldr     r1, lit_usb_args_va
    ldr     r2, lit_usb_status_magic
    str     r2, [r1, #0x00]           @ magic = "USBS"
    str     r8, [r1, #0x04]           @ op
    str     r5, [r1, #0x08]           @ done_bytes
    str     r6, [r1, #0x0C]           @ total_bytes
    str     r0, [r1, #0x10]           @ elapsed_ms
    lsr     r2, r4, #8
    and     r2, r2, #0xFF
    str     r2, [r1, #0x14]           @ reason

    @ Copy up to 23 bytes of part_cstr into UsbStatusArgs.part_name[24] (+0x18..+0x2F)
    add     r2, r1, #0x18
    mov     r3, #0
    str     r3, [r2, #0]
    str     r3, [r2, #4]
    str     r3, [r2, #8]
    str     r3, [r2, #12]
    str     r3, [r2, #16]
    str     r3, [r2, #20]
    cmp     r7, #0
    beq     eus_dispatch
    mov     r3, #23
eus_cp_part:
    ldrb    r0, [r7], #1
    strb    r0, [r2], #1
    cmp     r0, #0
    beq     eus_dispatch
    subs    r3, r3, #1
    bne     eus_cp_part
    mov     r0, #0
    strb    r0, [r2]

eus_dispatch:
    mov     r0, #8                    @ EVT_USB_STATUS
    ldr     r1, lit_usb_args_va
    bl      fn_mirror_dispatch
eus_done:
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ Write-guard + live telemetry fastboot wrappers:
    @   handler ABI (r0=part, r1=dl_base, r2=dl_size).
    @ Fail-closed write-guard ALWAYS runs first; telemetry fires only when SLTX loaded.
    @ =========================================================================
fn_guard_flash:
    push    {{r4, r5, r6, r7, lr}}
    mov     r4, r0
    mov     r5, r1
    mov     r6, r2
    bl      fn_write_guard
    cmp     r0, #0
    bne     guard_common_deny
    ldr     ip, lit_current_time
    blx     ip
    ldr     r7, lit_usb_track_va
    mov     r1, #2
    str     r1, [r7, #0x00]           @ active = 2 (flashing)
    str     r0, [r7, #0x04]           @ start_ms
    str     r0, [r7, #0x08]           @ last_ui_ms
    str     r6, [r7, #0x0C]           @ total_bytes
    mov     r1, #0
    str     r1, [r7, #0x10]           @ done_bytes = 0
    mov     r0, #3                    @ USB_OP_FLASHING
    mov     r1, #0
    mov     r2, r6
    mov     r3, r4
    bl      fn_emit_usb_status
    mov     r0, r4
    mov     r1, r5
    mov     r2, r6
    ldr     ip, lit_cmd_flash
    blx     ip
    mov     r1, #0
    str     r1, [r7, #0x00]           @ active = 0
    mov     r0, #5                    @ USB_OP_FLASH_OK
    mov     r1, r6
    mov     r2, r6
    mov     r3, r4
    bl      fn_emit_usb_status
    pop     {{r4, r5, r6, r7, pc}}

fn_guard_erase:
    push    {{r4, r5, r6, r7, lr}}
    mov     r4, r0
    mov     r5, r1
    mov     r6, r2
    bl      fn_write_guard
    cmp     r0, #0
    bne     guard_common_deny
    ldr     ip, lit_current_time
    blx     ip
    ldr     r7, lit_usb_track_va
    mov     r1, #2
    str     r1, [r7, #0x00]
    str     r0, [r7, #0x04]
    str     r0, [r7, #0x08]
    mov     r1, #0
    str     r1, [r7, #0x0C]
    str     r1, [r7, #0x10]
    mov     r0, #4                    @ USB_OP_ERASING
    mov     r1, #0
    mov     r2, #0
    mov     r3, r4
    bl      fn_emit_usb_status
    mov     r0, r4
    mov     r1, r5
    mov     r2, r6
    ldr     ip, lit_cmd_erase
    blx     ip
    mov     r1, #0
    str     r1, [r7, #0x00]
    mov     r0, #5                    @ USB_OP_FLASH_OK (total=0 -> erase done)
    mov     r1, #0
    mov     r2, #0
    mov     r3, r4
    bl      fn_emit_usb_status
    pop     {{r4, r5, r6, r7, pc}}

fn_guard_ultraflash:
    push    {{r4, r5, r6, r7, lr}}
    mov     r4, r0
    mov     r5, r1
    mov     r6, r2
    bl      fn_write_guard
    cmp     r0, #0
    bne     guard_common_deny
    ldr     ip, lit_current_time
    blx     ip
    ldr     r7, lit_usb_track_va
    mov     r1, #2
    str     r1, [r7, #0x00]
    str     r0, [r7, #0x04]
    str     r0, [r7, #0x08]
    str     r6, [r7, #0x0C]
    mov     r1, #0
    str     r1, [r7, #0x10]
    mov     r0, #3                    @ USB_OP_FLASHING
    mov     r1, #0
    mov     r2, r6
    mov     r3, r4
    bl      fn_emit_usb_status
    mov     r0, r4
    mov     r1, r5
    mov     r2, r6
    ldr     ip, lit_cmd_ultraflash
    blx     ip
    mov     r1, #0
    str     r1, [r7, #0x00]
    mov     r0, #5                    @ USB_OP_FLASH_OK
    mov     r1, r6
    mov     r2, r6
    mov     r3, r4
    bl      fn_emit_usb_status
    pop     {{r4, r5, r6, r7, pc}}

guard_common_deny:
    lsl     r0, r0, #8
    orr     r0, r0, #6                @ (reason << 8) | USB_OP_DENIED
    mov     r1, #0
    mov     r2, r6
    mov     r3, r4
    bl      fn_emit_usb_status
    ldr     r0, lit_ptr_str_protected
    ldr     ip, lit_fb_fail
    blx     ip
    pop     {{r4, r5, r6, r7, pc}}

    @ =========================================================================
    @ fn_wrap_download(r0=hex_len_str, r1=dl_base, r2=dl_size):
    @   Wraps stock `download:` to emit start/end EVT_USB_STATUS telemetry.
    @   Mid-transfer chunked byte progress is driven by fn_usb_read_progress
    @   (dynamically linked at cmd_download_standard's usb_read call site).
    @ =========================================================================
fn_wrap_download:
    push    {{r4, r5, r6, r7, r8, lr}}
    mov     r4, r0                    @ hex_len_str
    mov     r5, r1
    mov     r6, r2

    @ Parse hex length string (optional "0x"/"0X" prefix) into r8
    mov     r8, #0
    cmp     r4, #0
    beq     wdl_hex_done
    mov     r1, r4
    ldrb    r2, [r1]
    cmp     r2, #'0'
    bne     wdl_hex_loop
    ldrb    r3, [r1, #1]
    cmp     r3, #'x'
    cmpne   r3, #'X'
    addeq   r1, r1, #2
wdl_hex_loop:
    ldrb    r2, [r1], #1
    cmp     r2, #'0'
    blt     wdl_hex_done
    cmp     r2, #'9'
    suble   r2, r2, #'0'
    ble     wdl_hex_acc
    cmp     r2, #'a'
    blt     wdl_hex_upper
    cmp     r2, #'f'
    bgt     wdl_hex_done
    sub     r2, r2, #('a' - 10)
    b       wdl_hex_acc
wdl_hex_upper:
    cmp     r2, #'A'
    blt     wdl_hex_done
    cmp     r2, #'F'
    bgt     wdl_hex_done
    sub     r2, r2, #('A' - 10)
wdl_hex_acc:
    lsl     r8, r8, #4
    orr     r8, r8, r2
    b       wdl_hex_loop
wdl_hex_done:
    ldr     ip, lit_current_time
    blx     ip
    ldr     r7, lit_usb_track_va
    mov     r1, #1
    str     r1, [r7, #0x00]           @ active = 1 (downloading)
    str     r0, [r7, #0x04]           @ start_ms
    str     r0, [r7, #0x08]           @ last_ui_ms
    str     r8, [r7, #0x0C]           @ total_bytes
    mov     r1, #0
    str     r1, [r7, #0x10]           @ done_bytes = 0
    str     r1, [r7, #0x14]           @ hook_ran = 0
    mov     r0, #1                    @ USB_OP_DOWNLOADING
    mov     r1, #0
    mov     r2, r8
    mov     r3, #0
    bl      fn_emit_usb_status

    mov     r0, r4
    mov     r1, r5
    mov     r2, r6
    ldr     ip, lit_cmd_download
    blx     ip

    mov     r1, #0
    str     r1, [r7, #0x00]           @ active = 0
    ldr     r2, [r7, #0x14]           @ hook_ran?
    cmp     r2, #0
    beq     wdl_emit_ok
    ldr     r1, [r7, #0x10]           @ done_bytes recorded by fn_usb_read_progress
    cmp     r1, r8
    beq     wdl_emit_ok
    mov     r0, #(4 << 8) | 7         @ (USB_REASON_IO_ERROR << 8) | USB_OP_ERROR
    mov     r2, r8
    mov     r3, #0
    bl      fn_emit_usb_status
    pop     {{r4, r5, r6, r7, r8, pc}}
wdl_emit_ok:
    mov     r0, #2                    @ USB_OP_DOWNLOAD_OK
    mov     r1, r8
    mov     r2, r8
    mov     r3, #0
    bl      fn_emit_usb_status
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ fn_usb_read_progress(r0=buf, r1=total_len) -> r0=bytes_read (or <0 on err):
    @   Dynamically called via Thumb-2 BLX from cmd_download_standard (only when
    @   SLTX is loaded). Splits bulk transfer into 2 MiB calls to stock usb_read
    @   (wire-identical multiple of 16 KiB packets) and throttles bottom status
    @   redraws to >= 150 ms so USB throughput is never degraded.
    @ =========================================================================
fn_usb_read_progress:
    push    {{r4, r5, r6, r7, r8, r9, lr}}
    mov     r4, r0                    @ dst buf
    mov     r5, r1                    @ total_len
    mov     r6, #0                    @ done_bytes
    ldr     r7, lit_usb_track_va
    mov     r0, #1
    str     r0, [r7, #0x14]           @ hook_ran = 1
    str     r5, [r7, #0x0C]           @ total_bytes
    str     r6, [r7, #0x10]           @ done_bytes = 0
    ldr     ip, lit_current_time
    blx     ip
    str     r0, [r7, #0x04]           @ start_ms (fresh at USB bulk start)
    str     r0, [r7, #0x08]           @ last_ui_ms
urp_loop:
    cmp     r6, r5
    bhs     urp_ret_done
    sub     r8, r5, r6                @ rem = total - done
    ldr     r9, lit_usb_chunk_sz
    cmp     r8, r9
    movhi   r8, r9                    @ chunk = min(rem, 2 MiB)
    add     r0, r4, r6
    mov     r1, r8
    ldr     ip, lit_usb_read
    blx     ip
    cmp     r0, #0
    ble     urp_ret_err               @ propagate <=0 error verbatim
    add     r6, r6, r0
    str     r6, [r7, #0x10]           @ update done_bytes
    cmp     r0, r8
    bne     urp_ret_done              @ short read -> return done_bytes verbatim
    cmp     r6, r5
    bhs     urp_ret_done              @ final chunk -> caller emits DOWNLOAD_OK
    ldr     ip, lit_current_time
    blx     ip
    ldr     r1, [r7, #0x08]           @ last_ui_ms
    sub     r2, r0, r1
    cmp     r2, #{USB_UI_THROTTLE_MS}
    blo     urp_loop                  @ throttle: skip redraw if < 150 ms
    str     r0, [r7, #0x08]           @ last_ui_ms = now
    mov     r0, #1                    @ USB_OP_DOWNLOADING
    mov     r1, r6
    mov     r2, r5
    mov     r3, #0
    bl      fn_emit_usb_status
    b       urp_loop
urp_ret_done:
    mov     r0, r6
urp_ret_err:
    pop     {{r4, r5, r6, r7, r8, r9, pc}}

    .balign 4
lit_ptr_slot_part:     .word str_slot_part
lit_ptr_fallback_part: .word str_fallback_part
lit_ptr_preloader_pfx: .word str_preloader_pfx
lit_ptr_oem_stg1:      .word str_oem_stg1
lit_ptr_safe_tag:      .word str_safe_tag
lit_ptr_empty:         .word str_empty
lit_ptr_ui_thr_name:   .word str_ui_thr_name
lit_ptr_abl_ui_thread: .word fn_abl_ui_thread
lit_ptr_bio_open:      .word adapter_bio_open
lit_ptr_bio_read:      .word adapter_bio_read
lit_ptr_bio_close:     .word adapter_bio_close
lit_ptr_bio_write:     .word adapter_bio_write
lit_ptr_key_pressed:   .word adapter_key_pressed
lit_ptr_mtk_halt:      .word adapter_mtk_halt
lit_ptr_set_nonrst2:   .word adapter_set_nonrst2
lit_crc_poly:        .word 0xEDB88320
lit_api_magic:       .word 0x{API_MAGIC_A32:08x}
lit_policy_magic:    .word 0x{POLICY_MAGIC_U32:08x}
lit_sltx_magic:      .word 0x{SLTX_MAGIC_U32:08x}
lit_sltx_max_body:   .word 0x{SLTX_MAX_BODY:08x}
lit_boot_reason_off: .word 0x000058C8

lit_ui_state_va:     .word 0x{ui_va:08x}
lit_pwr_seq_va:      .word 0x{pwr_va:08x}
lit_api_tbl_va:      .word 0x{api_va:08x}
lit_scratch_va:      .word 0x{scr_va:08x}
lit_sltx_va:         .word 0x{cfg.sltx_va:08x}
lit_policy_off:      .word 0x{cfg.policy_off:08x}
lit_sltx_off:        .word 0x{cfg.sltx_off:08x}
lit_sltx_max_end:    .word 0x{cfg.sltx_max_end:08x}
lit_oem_stg1_va:     .word 0x{mva + MIRROR_ENTRY_OEM_STG1:08x}

lit_fastboot_init:   .word 0x{cfg.funcs['fastboot_init']:08x}
lit_fb_info:         .word 0x{cfg.funcs['fastboot_info']:08x}
lit_fb_fail:         .word 0x{cfg.funcs['fastboot_fail']:08x}
lit_fb_okay:         .word 0x{cfg.funcs['fastboot_okay']:08x}
lit_fb_register:     .word 0x{cfg.funcs['fastboot_register']:08x}
lit_part_get_idx:    .word 0x{cfg.funcs['partition_get_index']:08x}
lit_part_read:       .word 0x{cfg.funcs['partition_read']:08x}
lit_part_write:      .word 0x{cfg.funcs['partition_write']:08x}
lit_disp_update:     .word 0x{cfg.funcs['mt_disp_update']:08x}
lit_key_pressed:     .word 0x{cfg.funcs['mtk_detect_key']:08x}
lit_get_log_buf:     .word 0x{cfg.funcs['get_pllk_log_buf']:08x}
lit_arch_reset:      .word 0x{cfg.funcs['mtk_arch_reset']:08x}
lit_power_off:       .word 0x{cfg.funcs['mt_power_off']:08x}
lit_set_clr_fb:      .word 0x{cfg.funcs['set_clr_fastboot_mode']:08x}
lit_current_time:    .word 0x{cfg.funcs['current_time']:08x}
lit_video_putc:      .word 0x{cfg.funcs['video_putc']:08x}
lit_video_cls:       .word 0x{cfg.funcs['video_cls']:08x}
lit_memalign:        .word 0x{cfg.funcs['memalign']:08x}
lit_sync_cache:      .word 0x{cfg.funcs['arch_sync_cache_range']:08x}

lit_gd_ptr:          .word 0x{cfg.data['gd_ptr']:08x}
lit_fbbase_ptr:      .word 0x{cfg.data['fbbase_ptr']:08x}
lit_varlist_ptr:     .word 0x{cfg.data['varlist_ptr']:08x}
lit_log_hdr_ptr:     .word 0x{cfg.data['log_hdr_ptr']:08x}
lit_g_boot_arg:      .word 0x{cfg.data['g_boot_arg']:08x}
lit_video_ctx:       .word 0x{cfg.data['video_ctx']:08x}
lit_wdt_base:        .word 0x{cfg.data['wdt_base']:08x}

lit_key_vol_up:      .word 0x{cfg.funcs.get('key_vol_up', 0):08x}
lit_key_vol_dn:      .word 0x{cfg.funcs.get('key_vol_dn', 0):08x}
lit_key_power:       .word 0x{cfg.funcs.get('key_power', 0):08x}
lit_set_recovery:    .word 0x{cfg.funcs.get('set_recovery_mode', 0):08x}
lit_thread_create:   .word 0x{cfg.funcs.get('thread_create', 0):08x}
lit_thread_resume:   .word 0x{cfg.funcs.get('thread_resume', 0):08x}
lit_thread_sleep:    .word 0x{cfg.funcs.get('thread_sleep', 0):08x}
lit_g_menu_thr_created: .word 0x{cfg.data.get('g_menu_thread_created', 0):08x}
lit_g_boot_mode:     .word 0x{cfg.data.get('g_boot_mode', 0):08x}
lit_orange_warn:     .word 0x{cfg.funcs.get('orange_state_warning', 0):08x}
lit_t2_ret0:         .word 0x47702000

lit_ptr_cmd_flash:       .word str_cmd_flash
lit_ptr_cmd_erase:       .word str_cmd_erase
lit_ptr_cmd_uflash:      .word str_cmd_uflash
lit_ptr_cmd_oem_uflash:  .word str_cmd_oem_uflash
lit_ptr_arg_slot:        .word str_arg_slot
lit_ptr_arg_policy:      .word str_arg_policy
lit_ptr_arg_remote:      .word str_arg_remote
lit_ptr_str_protected:   .word str_protected
lit_ptr_str_bad_pkg:     .word str_bad_pkg
lit_ptr_str_io_fail:     .word str_io_fail
lit_ptr_str_reload_fail: .word str_reload_fail
lit_ptr_str_usage:       .word str_usage
lit_ptr_str_slot_ok:     .word str_slot_ok
lit_ptr_str_policy_ok:   .word str_policy_ok
lit_ptr_str_policy_off_ok: .word str_policy_off_ok
lit_fn_guard_flash:      .word fn_guard_flash
lit_fn_guard_erase:      .word fn_guard_erase
lit_fn_guard_ultraflash: .word fn_guard_ultraflash
lit_cmd_flash:       .word 0x{cfg.funcs.get('cmd_flash', 0):08x}
lit_cmd_erase:       .word 0x{cfg.funcs.get('cmd_erase', 0):08x}
lit_cmd_ultraflash:  .word 0x{cfg.funcs.get('cmd_ultraflash', 0):08x}
lit_cmd_continue:    .word 0x{cfg.funcs.get('cmd_continue', 0):08x}
lit_cmd_download:    .word 0x{cfg.funcs.get('cmd_download', 0):08x}
lit_usb_read:        .word 0x{cfg.funcs.get('usb_read', 0):08x}
lit_video_printf:    .word 0x{cfg.funcs.get('video_printf', 0):08x}
lit_ptr_cmd_download:    .word str_cmd_download
lit_fn_wrap_download:    .word fn_wrap_download
lit_usb_track_va:        .word 0x{cfg.usb_track_va:08x}
lit_usb_args_va:         .word 0x{cfg.usb_args_va:08x}
lit_usb_status_magic:    .word 0x{USB_STATUS_MAGIC_U32:08x}
lit_usb_chunk_sz:        .word 0x{USB_READ_CHUNK_SIZE:08x}
lit_part_get_size:   .word 0x{cfg.funcs.get('partition_get_size_by_name', 0):08x}
lit_part_read_resume: .word 0x{part_read_resume_va:08x}
lit_slot_ext_va:     .word 0x{cfg.slot_ext_va:08x}
lit_ram_boot_va:     .word 0x{cfg.ram_boot_va:08x}
lit_synth_avb0_va:   .word 0x{cfg.synth_avb0_va:08x}
lit_virt_avbf_va:    .word 0x{cfg.virt_avbf_va:08x}
lit_slot_ext_magic:  .word 0x{SLOT_EXT_UI_MAGIC_U32:08x}
lit_amba_magic:      .word 0x{AMBA_MAGIC_U32:08x}
lit_amba_max_len:    .word 0x{AMBA_MAX_LEN:08x}
lit_magic_avb0:      .word 0x30425641
lit_magic_avbf:      .word 0x66425641
lit_sha2_w0:         .word 0x32616873
lit_sha2_w1:         .word 0x00003635
lit_boot_w0:         .word 0x746F6F62
lit_t2_ldr_pc:       .word 0xF000F8DF
lit_ptr_str_boot:    .word str_boot
lit_ptr_arg_assets:  .word str_arg_assets
lit_ptr_str_assets_ok: .word str_assets_ok
lit_ptr_dev_model:   .word str_dev_model
lit_ptr_dev_soc:     .word str_dev_soc
lit_fn_cmd_boot:     .word fn_cmd_boot
lit_fn_ram_part_read: .word fn_ram_part_read

    @ =========================================================================
    @ fn_cmd_oem_stg1(r0=arg, r1=dl_base, r2=dl_size): fastboot `oem stg1` handler
    @ Subcommands (arg after "oem stg1" prefix):
    @   ""             -> legacy EVT_LEGACY_STG1 dispatch (safe-tag when SLTX absent)
    @   "slot"         -> verify staged SLTX pkg, flash to slot@sltx_off, hot-reload
    @   "policy"       -> verify staged 32 B POLICY, flash to slot@policy_off, reload
    @   "remote <hex>" -> dispatch EVT_REMOTE_CMD(7) with parsed u32
    @ =========================================================================
fn_cmd_oem_stg1:
    push    {{r4, r5, r6, r7, r8, lr}}
    mov     r4, r0                    @ r4 = arg cursor
    mov     r5, r1                    @ r5 = dl_base
    mov     r6, r2                    @ r6 = dl_size
    cmp     r4, #0                    @ defensive: NULL arg behaves like legacy bare stg1
    beq     stg1_legacy
stg1_skipsp:
    ldrb    r0, [r4]
    cmp     r0, #0x20
    bne     stg1_classify
    add     r4, r4, #1
    b       stg1_skipsp
stg1_classify:
    ldrb    r0, [r4]
    cmp     r0, #0
    beq     stg1_legacy
    mov     r0, r4
    ldr     r1, lit_ptr_arg_slot
    bl      fn_streq
    cmp     r0, #0
    bne     stg1_slot
    mov     r0, r4
    ldr     r1, lit_ptr_arg_policy
    bl      fn_streq
    cmp     r0, #0
    bne     stg1_policy
    mov     r0, r4
    ldr     r1, lit_ptr_arg_assets
    bl      fn_streq
    cmp     r0, #0
    bne     stg1_assets
    mov     r0, r4
    ldr     r1, lit_ptr_arg_remote
    bl      fn_startswith
    cmp     r0, #0
    bne     stg1_remote
    b       stg1_bad

stg1_legacy:
    ldr     r4, lit_ui_state_va
    ldr     r3, [r4, #0x00]
    cmp     r3, #1
    bne     stg1_safe
    mov     r0, #0                    @ EVT_LEGACY_STG1
    mov     r1, #0
    bl      fn_mirror_dispatch
    b       stg1_okay

stg1_slot:
    cmp     r6, #{SLTX_HDR_SIZE + 4}
    blt     stg1_fail_bad
    ldr     r0, [r5, #0x00]
    ldr     r1, lit_sltx_magic
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r0, [r5, #0x04]
    cmp     r0, #{SLTX_VERSION}
    bne     stg1_fail_bad
    mov     r0, r5
    mov     r1, #24
    bl      fn_crc32
    ldr     r1, [r5, #0x18]           @ hdr_crc32
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r7, [r5, #0x0C]           @ r7 = body_len
    cmp     r7, #4
    blt     stg1_fail_bad
    ldr     r0, lit_sltx_max_body
    cmp     r7, r0
    bhi     stg1_fail_bad
    tst     r7, #3
    bne     stg1_fail_bad
    ldr     r0, [r5, #0x10]           @ entry_off
    cmp     r0, r7
    bhs     stg1_fail_bad
    tst     r0, #3
    bne     stg1_fail_bad
    add     r0, r7, #{SLTX_HDR_SIZE}
    cmp     r6, r0                    @ dl_size must cover hdr + body
    blo     stg1_fail_bad
    ldr     r0, lit_sltx_off
    add     r0, r0, #{SLTX_HDR_SIZE}
    add     r0, r0, r7
    ldr     r1, lit_sltx_max_end
    cmp     r0, r1
    bhi     stg1_fail_bad
    add     r0, r5, #{SLTX_HDR_SIZE}
    mov     r1, r7
    bl      fn_crc32
    ldr     r1, [r5, #0x14]           @ body_crc32
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r0, lit_ptr_slot_part
    bl      adapter_bio_open
    cmp     r0, #0
    beq     stg1_fail_io
    mov     r8, r0
    sub     sp, sp, #8
    add     r0, r7, #{SLTX_HDR_SIZE}
    str     r0, [sp, #0]              @ len = hdr + body
    mov     r0, r8
    mov     r1, r5
    ldr     r2, lit_sltx_off
    mov     r3, #0
    bl      adapter_bio_write
    add     sp, sp, #8
    cmp     r0, #0
    blt     stg1_fail_io
    bl      fn_mirror_load_slot       @ re-verify + hot reload from disk
    cmp     r0, #1
    bne     stg1_fail_reload
    ldr     r0, lit_ptr_str_slot_ok
    ldr     ip, lit_fb_info
    blx     ip
    b       stg1_okay

stg1_policy:
    cmp     r6, #{POLICY_SIZE}
    blo     stg1_fail_bad
    ldr     r0, [r5, #0x00]
    ldr     r1, lit_policy_magic
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r0, [r5, #0x04]
    cmp     r0, #{POLICY_VERSION}
    bne     stg1_fail_bad
    mov     r0, r5
    mov     r1, #28
    bl      fn_crc32
    ldr     r1, [r5, #0x1C]
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r0, lit_ptr_slot_part
    bl      adapter_bio_open
    cmp     r0, #0
    beq     stg1_fail_io
    mov     r8, r0
    sub     sp, sp, #8
    mov     r0, #{POLICY_SIZE}
    str     r0, [sp, #0]
    mov     r0, r8
    mov     r1, r5
    ldr     r2, lit_policy_off
    mov     r3, #0
    bl      adapter_bio_write
    add     sp, sp, #8
    cmp     r0, #0
    blt     stg1_fail_io
    bl      fn_mirror_load_slot
    cmp     r0, #1
    bne     stg1_policy_sltx_off
    ldr     r0, lit_ptr_str_policy_ok
    ldr     ip, lit_fb_info
    blx     ip
    b       stg1_okay
stg1_policy_sltx_off:
    ldr     r0, lit_ptr_str_policy_off_ok
    ldr     ip, lit_fb_info
    blx     ip
    b       stg1_okay

stg1_assets:
    @ Gate lk2 asset extension on POLICY FLAG_FALLBACK_RO == 0 (fail-closed by default!)
    ldr     r0, lit_ptr_fallback_part
    bl      fn_write_guard
    cmp     r0, #0
    bne     stg1_fail_protected
    @ Verify AMBA v2 header (16 B: magic="AMBA", ver=2, raw_len, crc32) + body IEEE CRC32
    cmp     r6, #20
    blo     stg1_fail_bad
    ldr     r0, [r5, #0x00]
    ldr     r1, lit_amba_magic
    cmp     r0, r1
    bne     stg1_fail_bad
    ldr     r0, [r5, #0x04]
    cmp     r0, #{AMBA_VERSION}
    bne     stg1_fail_bad
    ldr     r7, [r5, #0x08]           @ r7 = raw_len
    cmp     r7, #4
    blo     stg1_fail_bad
    ldr     r0, lit_amba_max_len
    cmp     r7, r0
    bhi     stg1_fail_bad
    add     r0, r7, #16
    cmp     r6, r0
    blo     stg1_fail_bad
    add     r0, r5, #16
    mov     r1, r7
    bl      fn_crc32
    ldr     r1, [r5, #0x0C]           @ hdr crc32
    cmp     r0, r1
    bne     stg1_fail_bad
    @ Write verified AMBA v2 pack directly to fallback_part@0 (never touches preloader)
    ldr     r0, lit_ptr_fallback_part
    bl      adapter_bio_open
    cmp     r0, #0
    beq     stg1_fail_io
    mov     r8, r0
    sub     sp, sp, #8
    add     r0, r7, #16
    str     r5, [sp, #0]
    str     r0, [sp, #4]
    mov     r0, r8
    mov     r2, #0
    mov     r3, #0
    ldr     ip, lit_part_write
    blx     ip
    add     sp, sp, #8
    cmp     r0, #0
    blt     stg1_fail_io
    @ Invalidate cached AMBA state so next redraw picks up fresh assets
    ldr     r0, lit_slot_ext_va
    mov     r1, #0
    str     r1, [r0, #0x18]           @ asset_state = 0 (unloaded)
    ldr     r0, lit_ptr_str_assets_ok
    ldr     ip, lit_fb_info
    blx     ip
    b       stg1_okay

stg1_fail_protected:
    ldr     r0, lit_ptr_str_protected
    b       stg1_fail_common

stg1_remote:
    add     r4, r4, #6                @ skip "remote"
stg1_rem_sp:
    ldrb    r0, [r4]
    cmp     r0, #0x20
    bne     stg1_rem_pfx
    add     r4, r4, #1
    b       stg1_rem_sp
stg1_rem_pfx:
    ldrb    r0, [r4]
    cmp     r0, #0x30                 @ '0'
    bne     stg1_rem_parse
    ldrb    r0, [r4, #1]
    cmp     r0, #0x78                 @ 'x'
    beq     stg1_rem_skip2
    cmp     r0, #0x58                 @ 'X'
    bne     stg1_rem_parse
stg1_rem_skip2:
    add     r4, r4, #2
stg1_rem_parse:
    mov     r5, #0                    @ value
    mov     r6, #0                    @ ndigits
stg1_rem_loop:
    ldrb    r0, [r4]
    cmp     r0, #0x30
    blo     stg1_rem_done
    cmp     r0, #0x39
    bls     stg1_rem_dec
    orr     r0, r0, #0x20             @ lowercase
    cmp     r0, #0x61
    blo     stg1_rem_done
    cmp     r0, #0x66
    bhi     stg1_rem_done
    sub     r0, r0, #0x57             @ 'a'-'f' -> 10..15
    b       stg1_rem_acc
stg1_rem_dec:
    sub     r0, r0, #0x30
stg1_rem_acc:
    lsl     r5, r5, #4
    orr     r5, r5, r0
    add     r6, r6, #1
    add     r4, r4, #1
    cmp     r6, #8
    bhi     stg1_bad                  @ > 8 hex digits overflows u32
    b       stg1_rem_loop
stg1_rem_done:
    cmp     r6, #0
    beq     stg1_bad
    mov     r0, #7                    @ EVT_REMOTE_CMD
    mov     r1, r5
    bl      fn_mirror_dispatch
    b       stg1_okay

stg1_fail_bad:
    ldr     r0, lit_ptr_str_bad_pkg
    b       stg1_fail_common
stg1_fail_io:
    ldr     r0, lit_ptr_str_io_fail
    b       stg1_fail_common
stg1_fail_reload:
    ldr     r0, lit_ptr_str_reload_fail
stg1_fail_common:
    ldr     ip, lit_fb_fail
    blx     ip
    pop     {{r4, r5, r6, r7, r8, pc}}
stg1_bad:
    ldr     r0, lit_ptr_str_usage
    ldr     ip, lit_fb_fail
    blx     ip
    pop     {{r4, r5, r6, r7, r8, pc}}
stg1_safe:
    ldr     r0, lit_ptr_safe_tag
    ldr     ip, lit_fb_info
    blx     ip
stg1_okay:
    ldr     r0, lit_ptr_empty
    ldr     ip, lit_fb_okay
    blx     ip
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ fn_overlay_range(r0=read_off, r1=read_end, r2=dst, r3=ov_off, [sp+0]=ov_src, [sp+4]=ov_len)
    @ Copies overlap of [read_off, read_end) and [ov_off, ov_off+ov_len) into dst.
    @ Strict byte copy (4-byte aligned accesses not required -> SCTLR.A=1 safe).
    @ =========================================================================
fn_overlay_range:
    push    {{r4, r5, r6, r7, r8, lr}}
    ldr     r4, [sp, #24]             @ ov_src
    ldr     r5, [sp, #28]             @ ov_len
    add     r6, r3, r5                @ ov_end = ov_off + ov_len
    cmp     r0, r3
    movhi   r7, r0
    movls   r7, r3                    @ s = max(read_off, ov_off)
    cmp     r1, r6
    movlo   r8, r1
    movhs   r8, r6                    @ e = min(read_end, ov_end)
    cmp     r7, r8
    bhs     ov_done
    sub     r6, r8, r7                @ n = e - s
    sub     r5, r7, r0                @ dst_off = s - read_off
    add     r2, r2, r5                @ dst_p = dst + dst_off
    sub     r5, r7, r3                @ src_off = s - ov_off
    add     r4, r4, r5                @ src_p = ov_src + src_off
ov_loop:
    ldrb    r5, [r4], #1
    strb    r5, [r2], #1
    subs    r6, r6, #1
    bne     ov_loop
ov_done:
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ fn_ram_part_read: dynamic RAM interceptor patched at partition_read@0x4C44BD50
    @ ONLY activated by fn_cmd_boot right before cmd_continue()!
    @ Serves partition_read("boot", off, dst, len) from RAM download buffer;
    @ all other partitions pass straight through to displaced stock prologue.
    @ =========================================================================
fn_ram_part_read:
    push    {{r0, r1, r2, r3, r12, lr}}
    ldr     r1, lit_ram_boot_va
    ldr     r2, [r1, #0x00]           @ active
    cmp     r2, #0
    beq     ram_pr_pass
    cmp     r0, #0
    beq     ram_pr_pass
    ldr     r1, lit_ptr_str_boot
    bl      fn_streq
    cmp     r0, #0
    beq     ram_pr_pass
    pop     {{r0, r1, r2, r3, r12, lr}}
    b       fn_ram_boot_serve
ram_pr_pass:
    pop     {{r0, r1, r2, r3, r12, lr}}
    @ Exact 3 displaced instructions from stock partition_read@+0..+7 (8 bytes):
    push    {{r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    sub     sp, sp, #0x14
    mov     r7, r3
    ldr     ip, lit_part_read_resume
    bx      ip

fn_ram_boot_serve:
    @ AAPCS32: r0="boot", r2=off_lo, r3=off_hi, [sp+0]=dst, [sp+4]=len
    push    {{r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    ldr     r4, [sp, #36]             @ r4 = dst
    ldr     r5, [sp, #40]             @ r5 = len
    cmp     r5, #0
    moveq   r0, #0
    beq     ram_bs_ret
    cmp     r3, #0                    @ off_hi must be 0 (< 4 GiB)
    bne     ram_bs_err
    cmp     r4, #0                    @ dst != NULL
    beq     ram_bs_err
    ldr     r6, lit_ram_boot_va
    ldr     r7, [r6, #0x0C]           @ r7 = part_size
    adds    r8, r2, r5                @ r8 = read_end = off + len
    bcs     ram_bs_err                @ overflow check
    cmp     r8, r7
    bhi     ram_bs_err                @ out of bounds check

    @ Step 1: Copy overlap of [off, end) with [0, dl_size) from dl_base
    mov     r9, r2                    @ r9 = read_off
    ldr     r10, [r6, #0x08]          @ r10 = dl_size
    mov     r11, #0                   @ r11 = copied
    cmp     r9, r10
    bhs     ram_bs_zero
    cmp     r8, r10
    movlo   r0, r8
    movhs   r0, r10
    sub     r11, r0, r9               @ r11 = copy_len
    ldr     r0, [r6, #0x04]           @ dl_base
    add     r0, r0, r9                @ src = dl_base + read_off
    mov     r1, r4                    @ dst
    mov     r2, r11                   @ n
    orr     r3, r0, r1
    tst     r3, #3
    bne     ram_bs_cp_b
ram_bs_cp_w4:
    cmp     r2, #4
    blo     ram_bs_cp_b
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    sub     r2, r2, #4
    b       ram_bs_cp_w4
ram_bs_cp_b:
    cmp     r2, #0
    beq     ram_bs_zero
    ldrb    r3, [r0], #1
    strb    r3, [r1], #1
    subs    r2, r2, #1
    bne     ram_bs_cp_b

    @ Step 2: Zero-fill [copied, len)
ram_bs_zero:
    sub     r2, r5, r11               @ rem = len - copied
    cmp     r2, #0
    beq     ram_bs_overlays
    add     r1, r4, r11               @ dst_z = dst + copied
    mov     r3, #0
    tst     r1, #3
    bne     ram_bs_z_b
ram_bs_z_w:
    cmp     r2, #4
    blo     ram_bs_z_b
    str     r3, [r1], #4
    sub     r2, r2, #4
    b       ram_bs_z_w
ram_bs_z_b:
    cmp     r2, #0
    beq     ram_bs_overlays
    strb    r3, [r1], #1
    subs    r2, r2, #1
    bne     ram_bs_z_b

    @ Step 3: Overlay synth_avb0 (424 B = 0x1A8) if enabled
ram_bs_overlays:
    ldr     r0, [r6, #0x10]           @ has_synth_avb0
    cmp     r0, #0
    beq     ram_bs_ov_avbf
    sub     sp, sp, #8
    ldr     r0, lit_synth_avb0_va
    str     r0, [sp, #0]
    mov     r0, #0x1A8
    str     r0, [sp, #4]
    mov     r0, r9                    @ read_off
    mov     r1, r8                    @ read_end
    mov     r2, r4                    @ dst
    ldr     r3, [r6, #0x18]           @ avb0_off
    bl      fn_overlay_range
    add     sp, sp, #8

    @ Step 4: Overlay virt_avbf (64 B = 0x40) if enabled
ram_bs_ov_avbf:
    ldr     r0, [r6, #0x14]           @ has_virt_avbf
    cmp     r0, #0
    beq     ram_bs_ok
    sub     sp, sp, #8
    ldr     r0, lit_virt_avbf_va
    str     r0, [sp, #0]
    mov     r0, #0x40
    str     r0, [sp, #4]
    mov     r0, r9
    mov     r1, r8
    mov     r2, r4
    ldr     r3, [r6, #0x1C]           @ avbf_off
    bl      fn_overlay_range
    add     sp, sp, #8

ram_bs_ok:
    mov     r0, r5                    @ return len
    b       ram_bs_ret
ram_bs_err:
    mvn     r0, #0                    @ return -1
ram_bs_ret:
    pop     {{r4, r5, r6, r7, r8, r9, r10, r11, pc}}

    @ =========================================================================
    @ fn_cmd_boot(r0=arg, r1=dl_base, r2=dl_size): RAM `fastboot boot` handler!
    @   1. Dispatches EVT_FASTBOOT_BOOT(5, &{{dl_base, dl_size}}) to SLTX for validation.
    @   2. Queries boot partition size via partition_get_size_by_name("boot") (fallback 64 MiB).
    @   3. Prepares virtual AVBf relocation or minimal AVB0+AVBf synthesis for bare images.
    @   4. Dynamically patches partition_read@+0..+7 in RAM (LDR PC,[PC,#0]; .word fn_ram_part_read)
    @      and syncs D/I cache + ISB.
    @   5. Stops abl_ui thread (ui->loaded = 2) and tail-calls stock cmd_continue!
    @ =========================================================================
fn_cmd_boot:
    push    {{r4, r5, r6, r7, r8, r9, lr}}
    mov     r4, r1                    @ dl_base
    mov     r5, r2                    @ dl_size
    @ 0. Fail-closed immediately when SLTX is not loaded so host never hangs waiting for reply
    ldr     r0, lit_ui_state_va
    ldr     r0, [r0, #0x00]           @ ui.loaded
    cmp     r0, #1
    bne     cmd_boot_oversize

    @ Dispatch EVT_FASTBOOT_BOOT (5) with FastbootBootArgs {{ dl_base, dl_size }} on stack
    sub     sp, sp, #8
    str     r4, [sp, #0]
    str     r5, [sp, #4]
    mov     r0, #5                    @ EVT_FASTBOOT_BOOT
    mov     r1, sp
    bl      fn_mirror_dispatch
    add     sp, sp, #8
    cmp     r0, #1
    bne     cmd_boot_done             @ SLTX already emitted fastboot_fail if invalid

    @ Query boot partition size (fallback 0x4000000 = 64 MiB if symbol absent or error)
    mov     r6, #0x04000000
    ldr     ip, lit_part_get_size
    cmp     ip, #0
    beq     cmd_boot_sz_ok
    ldr     r0, lit_ptr_str_boot
    blx     ip                        @ returns int64_t in r0:r1
    cmp     r1, #0
    bne     cmd_boot_sz_ok
    cmp     r0, #0x00100000
    blo     cmd_boot_sz_ok
    mov     r6, r0                    @ r6 = boot part_size
cmd_boot_sz_ok:
    cmp     r5, r6                    @ dl_size must fit in boot partition size
    bhi     cmd_boot_oversize

    @ Populate RamBootState @ mirror_va + 0x4300
    ldr     r7, lit_ram_boot_va
    mov     r0, #0
    str     r0, [r7, #0x00]           @ active = 0 until ready
    str     r4, [r7, #0x04]           @ dl_base
    str     r5, [r7, #0x08]           @ dl_size
    str     r6, [r7, #0x0C]           @ part_size
    str     r0, [r7, #0x10]           @ has_synth_avb0 = 0
    str     r0, [r7, #0x14]           @ has_virt_avbf = 0
    sub     r8, r6, #0x2000           @ avb0_off = part_size - 0x2000
    sub     r9, r6, #0x40             @ avbf_off = part_size - 0x40
    str     r8, [r7, #0x18]
    str     r9, [r7, #0x1C]

    @ Case A: Full partition image with AVBf already at part_size - 64 -> serve verbatim
    cmp     r5, r6
    bne     cmd_boot_chk_compact_avbf
    add     r0, r4, r9
    ldrb    r1, [r0, #0]
    ldrb    r2, [r0, #1]
    orr     r1, r1, r2, lsl #8
    ldrb    r2, [r0, #2]
    orr     r1, r1, r2, lsl #16
    ldrb    r2, [r0, #3]
    orr     r1, r1, r2, lsl #24
    ldr     r2, lit_magic_avbf
    cmp     r1, r2
    beq     cmd_boot_install_hook

cmd_boot_chk_compact_avbf:
    @ Case B: Compact image with AVBf footer at dl_size - 64 -> mirror 64 B footer to virt_avbf
    add     r0, r4, r5
    sub     r0, r0, #0x40
    ldrb    r1, [r0, #0]
    ldrb    r2, [r0, #1]
    orr     r1, r1, r2, lsl #8
    ldrb    r2, [r0, #2]
    orr     r1, r1, r2, lsl #16
    ldrb    r2, [r0, #3]
    orr     r1, r1, r2, lsl #24
    ldr     r2, lit_magic_avbf
    cmp     r1, r2
    bne     cmd_boot_synth_avb
    ldr     r1, lit_virt_avbf_va
    mov     r2, #0x40
cmd_boot_cp_avbf:
    ldrb    r3, [r0], #1
    strb    r3, [r1], #1
    subs    r2, r2, #1
    bne     cmd_boot_cp_avbf
    mov     r0, #1
    str     r0, [r7, #0x14]           @ has_virt_avbf = 1
    b       cmd_boot_install_hook

cmd_boot_synth_avb:
    @ Case C: Bare mkbootimg image -> synthesize AVB0+AvbHashDescriptor (424 B) + AVBf (64 B)
    cmp     r5, r8                    @ only if dl_size <= part_size - 0x2000
    bhi     cmd_boot_install_hook

    @ Zero synth_avb0 (512 B) and virt_avbf (64 B)
    ldr     r0, lit_synth_avb0_va
    mov     r1, #0
    mov     r2, #128                  @ 128 * 4 = 512 B
cmd_boot_z_avb0:
    str     r1, [r0], #4
    subs    r2, r2, #1
    bne     cmd_boot_z_avb0
    ldr     r0, lit_virt_avbf_va
    mov     r2, #16                   @ 16 * 4 = 64 B
cmd_boot_z_avbf:
    str     r1, [r0], #4
    subs    r2, r2, #1
    bne     cmd_boot_z_avbf

    @ Fill AVB0 header @ synth_avb0 (all 4-byte aligned!)
    ldr     r0, lit_synth_avb0_va
    ldr     r1, lit_magic_avb0
    str     r1, [r0, #0x00]           @ magic = "AVB0"
    mov     r1, #1
    rev     r1, r1
    str     r1, [r0, #0x04]           @ required_libavb_version_major = 1 (BE32)
    mov     r1, #0x100
    rev     r1, r1
    str     r1, [r0, #0x18]           @ auxiliary_data_block_size lo = BE32(0x100) (BE64 @ +0x14)
    mov     r1, #0xA8
    rev     r1, r1
    str     r1, [r0, #0x6C]           @ descriptors_size lo = BE32(0xA8) (BE64 @ +0x68)

    @ Single AvbHashDescriptor @ synth_avb0 + 0x100
    add     r2, r0, #0x100
    mov     r1, #2
    rev     r1, r1
    str     r1, [r2, #0x04]           @ tag = AVB_DESCRIPTOR_TAG_HASH (BE64 @ +0x00)
    mov     r1, #0x98
    rev     r1, r1
    str     r1, [r2, #0x0C]           @ num_bytes_following = 152 (BE64 @ +0x08)
    rev     r3, r5                    @ r3 = BE32(dl_size)
    str     r3, [r2, #0x14]           @ image_size = dl_size (BE64 @ +0x10)
    ldr     r1, lit_sha2_w0           @ "sha2"
    str     r1, [r2, #0x18]
    ldr     r1, lit_sha2_w1           @ "56" (zero-padded)
    str     r1, [r2, #0x1C]
    mov     r1, #4
    rev     r1, r1
    str     r1, [r2, #0x38]           @ partition_name_len = 4 (BE32)
    mov     r1, #32
    rev     r1, r1
    str     r1, [r2, #0x40]           @ digest_len = 32 (BE32)
    ldr     r1, lit_boot_w0           @ "boot"
    str     r1, [r2, #0x84]

    @ Fill 64 B AVBf footer @ virt_avbf (all 4-byte aligned!)
    ldr     r0, lit_virt_avbf_va
    ldr     r1, lit_magic_avbf
    str     r1, [r0, #0x00]           @ magic = "AVBf"
    mov     r1, #1
    rev     r1, r1
    str     r1, [r0, #0x04]           @ version_major = 1 (BE32)
    str     r3, [r0, #0x10]           @ original_image_size = dl_size (BE64 @ +0x0C)
    rev     r1, r8                    @ BE32(avb0_off)
    str     r1, [r0, #0x18]           @ vbmeta_offset = part_size - 0x2000 (BE64 @ +0x14)
    mov     r1, #0x1000
    rev     r1, r1
    str     r1, [r0, #0x20]           @ vbmeta_size = 0x1000 (BE64 @ +0x1C)

    mov     r0, #1
    str     r0, [r7, #0x10]           @ has_synth_avb0 = 1
    str     r0, [r7, #0x14]           @ has_virt_avbf = 1

cmd_boot_install_hook:
    mov     r0, #1
    str     r0, [r7, #0x00]           @ active = 1

    @ Dynamically patch partition_read@+0..+7 in RWX RAM:
    @   +0: 0xF000F8DF (Thumb-2 LDR.W PC, [PC, #0])
    @   +4: fn_ram_part_read (ARM mode, bit0=0)
    ldr     r0, lit_part_read
    bic     r0, r0, #1                @ clear Thumb bit -> exact even VA
    ldr     r1, lit_t2_ldr_pc
    ldr     r2, lit_fn_ram_part_read
    str     r1, [r0, #0]
    str     r2, [r0, #4]
    bic     r0, r0, #31
    mov     r1, #64
    ldr     ip, lit_sync_cache
    blx     ip
    dsb
    isb

    @ Stop abl_ui thread from touching display during Linux handoff
    ldr     r0, lit_ui_state_va
    mov     r1, #2
    str     r1, [r0, #0x00]           @ ui.loaded = 2

    @ Tail-call stock cmd_continue("", dl_base, dl_size) -> fastboot_okay + boot_linux_from_storage!
    ldr     r0, lit_ptr_empty
    mov     r1, r4
    mov     r2, r5
    ldr     ip, lit_cmd_continue
    pop     {{r4, r5, r6, r7, r8, r9, lr}}
    bx      ip

cmd_boot_oversize:
    ldr     r0, lit_ptr_str_bad_pkg
    ldr     ip, lit_fb_fail
    blx     ip
cmd_boot_done:
    pop     {{r4, r5, r6, r7, r8, r9, pc}}
    @ =========================================================================
    @ fn_abl_ui_thread(r0=arg): lightweight LK thread polling EVT_FASTBOOT_TICK
    @ =========================================================================
fn_abl_ui_thread:
    push    {{r4, lr}}
abl_ui_loop:
    mov     r0, #30                   @ 30 ms poll cadence (~33 Hz)
    ldr     ip, lit_thread_sleep
    blx     ip
    mov     r0, #3                    @ EVT_FASTBOOT_TICK
    ldr     r1, lit_slot_ext_va
    bl      fn_mirror_dispatch
    b       abl_ui_loop

    @ =========================================================================
    @ fn_mirror_fastboot_hook(r0=dl_base, r1=dl_size):
    @   1. Initializes L1ApiTable & UiState and attempts fail-closed POLICY + SLTX load
    @   2. If SLTX loaded, sets *g_menu_thread_created = 1 to suppress stock key thread
    @   3. Calls stock fastboot_init(r0, r1) (populates varlist + USB fastboot thread)
    @   4. Registers `oem stg1`
    @   5. If SLTX loaded, dispatches EVT_EARLY_INIT (1), EVT_FASTBOOT_LOGO (2), and
    @      spawns the interactive `abl_ui` key-poll thread via LK thread_create/resume.
    @ =========================================================================
fn_mirror_fastboot_hook:
    push    {{r4, r5, r6, r7, r8, lr}}
    mov     r5, r0                    @ preserve dl_base
    mov     r6, r1                    @ preserve dl_size

    bl      fn_init_l1_api
    bl      fn_mirror_load_slot
    mov     r7, r0                    @ r7 = 1 iff POLICY + SLTX verified & enabled

    cmp     r7, #1
    bne     call_stock_fb_init
    bl      fn_mirror_patch_orange_skip
    bl      fn_mirror_patch_video_mute
    ldr     r0, lit_g_menu_thr_created
    cmp     r0, #0
    beq     call_stock_fb_init
    mov     r1, #1
    str     r1, [r0]                  @ suppress stock fastboot_menu_init selectkeydetect thread

call_stock_fb_init:
    mov     r0, r5
    mov     r1, r6
    ldr     ip, lit_fastboot_init
    blx     ip
    mov     r4, r0                    @ preserve stock fastboot_init return value

    @ fastboot_register("oem stg1", mirror_va + 0x1C, 1, 0)
    @ 4th flag arg = 0 for oem command registration
    ldr     r0, lit_ptr_oem_stg1
    ldr     r1, lit_oem_stg1_va
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip

    @ Register fail-closed write-guard wrappers over stock destructive commands.
    @ Unconditional (even when SLTX is disabled) so lk2/preloader* stay protected;
    @ each wrapper is only registered when the profile carries the stock handler symbol.
    ldr     r1, lit_cmd_flash
    cmp     r1, #0
    beq     reg_guard_erase
    ldr     r0, lit_ptr_cmd_flash
    ldr     r1, lit_fn_guard_flash
    mov     r2, #1
    mov     r3, #1
    ldr     ip, lit_fb_register
    blx     ip
reg_guard_erase:
    ldr     r1, lit_cmd_erase
    cmp     r1, #0
    beq     reg_guard_uflash
    ldr     r0, lit_ptr_cmd_erase
    ldr     r1, lit_fn_guard_erase
    mov     r2, #1
    mov     r3, #1
    ldr     ip, lit_fb_register
    blx     ip
reg_guard_uflash:
    ldr     r1, lit_cmd_ultraflash
    cmp     r1, #0
    beq     reg_guard_done
    ldr     r0, lit_ptr_cmd_uflash
    ldr     r1, lit_fn_guard_ultraflash
    mov     r2, #1
    mov     r3, #1
    ldr     ip, lit_fb_register
    blx     ip
    ldr     r0, lit_ptr_cmd_oem_uflash
    ldr     r1, lit_fn_guard_ultraflash
    mov     r2, #1
    mov     r3, #1
    ldr     ip, lit_fb_register
    blx     ip
reg_guard_done:
    @ Wrap `download:` for live USB status bar telemetry when cmd_download is available
    ldr     r1, lit_cmd_download
    cmp     r1, #0
    beq     reg_dl_done
    ldr     r0, lit_ptr_cmd_download
    ldr     r1, lit_fn_wrap_download
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
reg_dl_done:
    @ Register RAM `fastboot boot` when stock cmd_continue is available in profile
    ldr     r1, lit_cmd_continue
    cmp     r1, #0
    beq     reg_boot_done
    ldr     r0, lit_ptr_str_boot
    ldr     r1, lit_fn_cmd_boot
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
reg_boot_done:

    cmp     r7, #1
    bne     hook_done
    mov     r0, #1                    @ EVT_EARLY_INIT
    mov     r1, #0
    bl      fn_mirror_dispatch
    mov     r0, #2                    @ EVT_FASTBOOT_LOGO
    ldr     r1, lit_slot_ext_va
    bl      fn_mirror_dispatch

    @ Spawn abl_ui poll thread if LK thread primitives are available in profile
    ldr     r8, lit_thread_create
    cmp     r8, #0
    beq     hook_done
    ldr     r0, lit_thread_resume
    cmp     r0, #0
    beq     hook_done
    ldr     r0, lit_thread_sleep
    cmp     r0, #0
    beq     hook_done

    sub     sp, sp, #8
    mov     r0, #0x2000               @ 8 KiB thread stack
    str     r0, [sp, #0]
    ldr     r0, lit_ptr_ui_thr_name
    ldr     r1, lit_ptr_abl_ui_thread
    mov     r2, #0
    mov     r3, #0x10                 @ DEFAULT_PRIORITY (16)
    blx     r8
    add     sp, sp, #8
    cmp     r0, #0
    beq     hook_done
    ldr     ip, lit_thread_resume
    blx     ip
hook_done:
    mov     r0, r4
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ fn_mirror_patch_orange_skip(): dynamically bypass stock 5s Orange State
    @ warning screen in RWX RAM (movs r0,#0; bx lr @ orange_state_warning)
    @ while preserving verifiedbootstate=orange kernel cmdline & Red/Yellow.
    @ =========================================================================
fn_mirror_patch_orange_skip:
    push    {{r4, lr}}
    ldr     r4, lit_orange_warn
    cmp     r4, #0
    beq     orange_skip_done
    bic     r4, r4, #1
    ldr     r1, lit_t2_ret0           @ Thumb: movs r0, #0; bx lr (0x47702000)
    @ Use halfword stores + 32 B cache-line align: Thumb targets may be %4==2 under SCTLR.A=1.
    strh    r1, [r4, #0]
    lsr     r2, r1, #16
    strh    r2, [r4, #2]
    bic     r0, r4, #31
    mov     r1, #64
    ldr     ip, lit_sync_cache
    blx     ip
    dsb
    isb
orange_skip_done:
    pop     {{r4, pc}}

    @ =========================================================================
    @ fn_mirror_patch_video_mute(): ONLY called when POLICY+SLTX takes over UI.
    @   1. Dynamically suppresses stock video_printf & video_cls in RWX RAM
    @      (movs r0,#0; bx lr) so stock "USB Transferring..." / screen wipe
    @      never smears our custom Aurora/Classic UI. Serial dprintf is untouched.
    @   2. Dynamically redirects cmd_download_standard's `bl usb_read` to
    @      fn_usb_read_progress (fail-closed expect-bytes check) for real-time
    @      chunked USB progress. Zero static flash diff; 100% stock when POLICY off.
    @   All Thumb-2 instruction reads/writes use 16-bit halfword ldrh/strh and
    @   32-byte-aligned 64 B cache syncs because ARMv7 LK enables SCTLR.A=1 and
    @   Thumb-2 call sites (e.g. 0x4C42DB1E) are 2-byte aligned and can straddle
    @   a 32-byte cache line boundary.
    @ =========================================================================
fn_mirror_patch_video_mute:
    push    {{r4, r5, lr}}
    ldr     r5, lit_vm_ret0           @ Thumb: movs r0, #0; bx lr (0x47702000)

    ldr     r4, lit_vm_video_printf
    cmp     r4, #0
    beq     vm_chk_cls
    bic     r4, r4, #1
    strh    r5, [r4, #0]
    lsr     r2, r5, #16
    strh    r2, [r4, #2]
    bic     r0, r4, #31
    mov     r1, #64
    ldr     ip, lit_vm_sync_cache
    blx     ip

vm_chk_cls:
    ldr     r4, lit_vm_video_cls
    cmp     r4, #0
    beq     vm_chk_usbread
    bic     r4, r4, #1
    strh    r5, [r4, #0]
    lsr     r2, r5, #16
    strh    r2, [r4, #2]
    bic     r0, r4, #31
    mov     r1, #64
    ldr     ip, lit_vm_sync_cache
    blx     ip

vm_chk_usbread:
    ldr     r4, lit_vm_dl_ur_va
    cmp     r4, #0
    beq     vm_barrier
    ldrh    r0, [r4, #0]
    ldrh    r2, [r4, #2]
    orr     r0, r0, r2, lsl #16
    ldr     r1, lit_vm_dl_ur_exp
    cmp     r0, r1
    bne     vm_barrier                @ fail-closed: skip if stock instruction mismatches
    ldr     r1, lit_vm_dl_ur_blx
    strh    r1, [r4, #0]
    lsr     r2, r1, #16
    strh    r2, [r4, #2]
    bic     r0, r4, #31
    mov     r1, #64
    ldr     ip, lit_vm_sync_cache
    blx     ip

vm_barrier:
    dsb
    isb
    pop     {{r4, r5, pc}}

    .balign 4
lit_vm_ret0:         .word 0x47702000
lit_vm_video_printf: .word 0x{cfg.funcs.get('video_printf', 0):08x}
lit_vm_video_cls:    .word 0x{cfg.funcs.get('video_cls', 0):08x}
lit_vm_sync_cache:   .word 0x{cfg.funcs['arch_sync_cache_range']:08x}
lit_vm_dl_ur_va:     .word 0x{dl_usbread_call_va:08x}
lit_vm_dl_ur_exp:    .word 0x{dl_usbread_expect_u32:08x}
lit_vm_dl_ur_blx:    .word 0x{dl_usbread_blx_u32:08x}

    @ =========================================================================
    @ fn_mirror_early_boot(): Smart Fastboot Gate + Early Boot Splash Overlays
    @ Invoked from mt_boot_init -> boot_linux_from_storage hook.
    @ Returns r0 = 0 to enter fastboot (sets *g_boot_mode = 0x63),
    @      or r0 = 1 to allow stock boot_linux_from_storage().
    @ =========================================================================
fn_mirror_early_boot:
    push    {{r4, r5, r6, r7, r8, lr}}

    @ 1. Physical panic override: Vol-Down pressed -> enter fastboot
    ldr     ip, lit_key_vol_dn
    cmp     ip, #0
    beq     eb_chk_wdt
    blx     ip
    cmp     r0, #0
    bne     eb_enter_fb

    @ 2. Hardware WDT / crash catch: boot_reason == 3 (BR_WDT, not 4=SW reboot)
eb_chk_wdt:
    ldr     r0, lit_g_boot_arg
    ldr     r1, [r0]
    cmp     r1, #0
    beq     eb_read_policy
    ldr     r2, lit_boot_reason_off
    ldr     r0, [r1, r2]
    cmp     r0, #3
    beq     eb_enter_fb

    @ 3. Read & verify 32 B POLICY @ work_slot:policy_off (fail-closed -> fastboot)
eb_read_policy:
    sub     sp, sp, #8
    ldr     r0, lit_ptr_slot_part
    ldr     r2, lit_policy_off
    mov     r3, #0
    ldr     r4, lit_scratch_va
    mov     r1, #{POLICY_SIZE}
    str     r4, [sp, #0]
    str     r1, [sp, #4]
    ldr     ip, lit_part_read
    blx     ip
    add     sp, sp, #8
    cmp     r0, #{POLICY_SIZE}
    blt     eb_enter_fb
    ldr     r0, [r4, #0x00]
    ldr     r1, lit_policy_magic
    cmp     r0, r1
    bne     eb_enter_fb
    ldr     r0, [r4, #0x04]
    cmp     r0, #{POLICY_VERSION}
    bne     eb_enter_fb
    mov     r0, r4
    mov     r1, #28
    bl      fn_crc32
    ldr     r1, [r4, #0x1C]
    cmp     r0, r1
    bne     eb_enter_fb

    @ 4. Channel A: one-shot boot_ticket > 0 -> decrement, re-CRC, persist (fail-closed)
    ldr     r5, [r4, #0x08]           @ policy.flags
    ldr     r6, [r4, #0x10]           @ policy.boot_ticket
    mov     r7, #0                    @ ticket_used = 0
    cmp     r6, #0
    beq     eb_chk_autoboot
    sub     r6, r6, #1
    str     r6, [r4, #0x10]
    mov     r0, r4
    mov     r1, #28
    bl      fn_crc32
    str     r0, [r4, #0x1C]
    sub     sp, sp, #8
    ldr     r0, lit_ptr_slot_part
    ldr     r2, lit_policy_off
    mov     r3, #0
    mov     r1, #{POLICY_SIZE}
    str     r4, [sp, #0]
    str     r1, [sp, #4]
    ldr     ip, lit_part_write
    blx     ip
    add     sp, sp, #8
    cmp     r0, #{POLICY_SIZE}
    blt     eb_enter_fb
    mov     r7, #1
    b       eb_allow_boot

    @ 5. Channel B: FLAG_AUTO_BOOT (bit 1)
eb_chk_autoboot:
    tst     r5, #{FLAG_AUTO_BOOT}
    beq     eb_enter_fb

eb_allow_boot:
    bl      fn_init_l1_api
    bl      fn_mirror_load_slot
    cmp     r0, #1
    bne     eb_ret_allow
    bl      fn_mirror_patch_orange_skip
    mov     r2, #0
    ldr     r3, lit_g_boot_mode
    cmp     r3, #0
    beq     eb_bm_ready
    ldr     r2, [r3]
    and     r2, r2, #0xFF
eb_bm_ready:
    cmp     r7, #0
    orrne   r2, r2, #0x100
    ldr     r4, lit_slot_ext_va
    str     r2, [r4, #0x28]           @ SlotUiExt.ui_sub_sel = boot_mode | (ticket << 8)
    mov     r0, #4                    @ EVT_BOOT_BANNER
    mov     r1, r4
    bl      fn_mirror_dispatch
    mov     r2, #0
    str     r2, [r4, #0x28]
eb_ret_allow:
    mov     r0, #1
    pop     {{r4, r5, r6, r7, r8, pc}}

eb_enter_fb:
    ldr     r3, lit_g_boot_mode
    cmp     r3, #0
    beq     eb_ret_fb
    mov     r2, #0x63
    str     r2, [r3]
eb_ret_fb:
    mov     r0, #0
    pop     {{r4, r5, r6, r7, r8, pc}}

    @ =========================================================================
    @ Literal Pool & Strings (4-byte aligned)
    @ =========================================================================
    .balign 4
str_slot_part:
{work_words}
str_fallback_part:
{fallback_words}
str_preloader_pfx:
{preloader_words}
str_oem_stg1:
{oem_cmd_words}
str_safe_tag:
{safe_tag_words}
str_empty:
{empty_words}
str_ui_thr_name:
{ui_thr_name_words}
str_cmd_download:
{cmd_download_words}
str_cmd_flash:
{cmd_flash_words}
str_cmd_erase:
{cmd_erase_words}
str_cmd_uflash:
{cmd_uflash_words}
str_cmd_oem_uflash:
{cmd_oem_uflash_words}
str_arg_slot:
{arg_slot_words}
str_arg_policy:
{arg_policy_words}
str_arg_remote:
{arg_remote_words}
str_protected:
{str_protected_words}
str_bad_pkg:
{str_bad_pkg_words}
str_io_fail:
{str_io_fail_words}
str_reload_fail:
{str_reload_fail_words}
str_usage:
{str_usage_words}
str_slot_ok:
{str_slot_ok_words}
str_policy_ok:
{str_policy_ok_words}
str_policy_off_ok:
{str_policy_off_ok_words}
str_assets_ok:
{str_assets_ok_words}
str_boot:
{cmd_boot_words}
str_arg_assets:
{arg_assets_words}
str_dev_model:
{dev_model_words}
str_dev_soc:
{dev_soc_words}
"""
    code = _asm_bytes(asm, mva, thumb=False)
    if len(code) > MIRROR_OFF_UI_STATE:
        raise RuntimeError(
            f"ARM32 Mirror code size {len(code)} B overflows MIRROR_OFF_UI_STATE (0x{MIRROR_OFF_UI_STATE:x})"
        )
    padded = code + b"\x00" * (cfg.mirror_size - len(code))
    meta = {
        "code_size": len(code),
        "mirror_va": mva,
        "entry_fastboot_hook": mva + MIRROR_ENTRY_FASTBOOT_HOOK,
        "entry_dispatch": mva + MIRROR_ENTRY_DISPATCH,
        "entry_load_slot": mva + MIRROR_ENTRY_LOAD_SLOT,
        "entry_oem_stg1": mva + MIRROR_ENTRY_OEM_STG1,
        "entry_early_boot": mva + MIRROR_ENTRY_EARLY_BOOT,
        "ui_state_va": ui_va,
        "api_tbl_va": api_va,
        "scratch_va": scr_va,
    }
    return padded, meta
