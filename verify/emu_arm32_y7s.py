#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify/emu_arm32_y7s.py -- Unicorn ARM32 (Thumb-2 <-> ARM interworking) verification
for vivo Y7s (MT6768 / ARMv7 / non-A/B lk + lk2) Stage-0 Bootstrap Stub, Mirror Stage-0,
L1ApiTable, AAPCS32 bio_* adapters, write guard, fail-closed POLICY/SLTX gates, and diff gate.

Modes:
  1. Self-contained offline mode (default, zero external files, runs in public CI):
       Builds synthetic 5 MiB stock lk images matching the real Y7s 3-tier profile hooks,
       forges safe + slot-enabled images, runs diff_gate (+ true-red --selfcheck), and
       executes full ARM32 Unicorn positive + negative control suites.
       Uses clang-compiled ARMv7 `slot_c/src/slot_universal.c` when LLVM is present,
       and also validates a pure-Keystone ARM32 SLTX module so CI runs without lld.
  2. Real-byte stock mode (`--stock <lk.bin>` or env `LK_FORGE_Y7S_STOCK_IMG`):
       Runs the entire build + diff_gate + Unicorn suite directly on the real stock Y7s lk.bin
       bytes mapped at VA 0x4C400000..0x4C8A7A94, including real stock Thumb-2
       `fastboot_register @ 0x4C426248` + `strlen @ 0x4C432164` linking `oem stg1`
       into stock `cmdlist @ 0x4C94D57C` via stock GOT!
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import os
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

from keystone import KS_ARCH_ARM, KS_MODE_ARM, Ks
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_WRITE,
    UC_MEM_WRITE,
    UC_MODE_ARM,
    Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_CPSR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

def _load_build_arm32_lk():
    spec = importlib.util.spec_from_file_location(
        "_lk_forge_build_arm32_lk",
        ROOT / "build" / "build_arm32_lk.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


_build_arm32_lk = _load_build_arm32_lk()
PAYLOAD_FILE_OFF = _build_arm32_lk.PAYLOAD_FILE_OFF
build_arm32_lk_image = _build_arm32_lk.build_arm32_lk_image
from core.arm32_mirror import (  # noqa: E402
    API_MAGIC_A32,
    MIRROR_ENTRY_DISPATCH,
    MIRROR_ENTRY_OEM_STG1,
    Arm32MirrorConfig,
    Arm32MirrorConfigError,
)
from core.paths import find_llvm_tool  # noqa: E402
from core.fbui_ambient_parts.amba_v2_data import load_amba_v2_payload  # noqa: E402
from core.policy import (  # noqa: E402
    DEFAULT_POLICY_FLAGS,
    FLAG_AOD_DISABLE,
    FLAG_AUTO_BOOT,
    FLAG_DEBUG_LOG,
    FLAG_PRELOADER_RO,
    FLAG_SLOT_EXEC,
    FLAG_UI_CLASSIC,
    decode_policy,
    encode_policy,
)
from core.profile_loader import load_profile  # noqa: E402
from core.slot_policy import load_slot_policy  # noqa: E402
from core.slotfmt import pack_slot_module, verify_slot_package  # noqa: E402
from verify.diff_gate import evaluate as diff_gate_evaluate  # noqa: E402

PROFILE_Y7S = ROOT / "profiles" / "devices" / "vivo" / "y7s" / "fw" / "a11-k68v1.toml"

# Real stock cmdlist / malloc / strlen VAs on Y7s (verified statically from lk.bin)
Y7S_MALLOC_VA = 0x4C431C5C
Y7S_CMDLIST_VA = 0x4C94D57C


def _have_llvm() -> bool:
    for tool in ("clang", "lld", "llvm-objcopy"):
        found, _ = find_llvm_tool(tool)
        if not found:
            return False
    return True


def _build_keystone_arm32_sltx(cfg: Arm32MirrorConfig) -> bytes:
    """Assemble a minimal, self-contained ARM-mode SLTX module via Keystone (CI fallback without lld).

    Implements the frozen `slot_entry(base, len, api, event, arg)` ABI covering:
      - EVT_LEGACY_STG1 (0)   -> api->info("SLTX-C:A32_ALIVE"), returns 1
      - EVT_EARLY_INIT (1)    -> ui->drawn = 0, api->info("SLTX-C:EARLY_INIT"), returns 1
      - EVT_FASTBOOT_LOGO (2) -> ui->drawn = 1, api->info("SLTX-C:LOGO_OK"), returns 1
      - EVT_REMOTE_CMD (7):
          1 (PING)            -> api->info("REMOTE:PONG_A32"), returns 1
          0x100 (EXPDB page0) -> reads 64 B from expdb@expdb_ring_off via bio_open/read/close
    """
    ks = Ks(KS_ARCH_ARM, KS_MODE_ARM)

    def _w(s: str) -> str:
        b = s.encode("ascii") + b"\x00"
        b += b"\x00" * ((-len(b)) & 3)
        return "\n".join(f".word 0x{v:08x}" for v in struct.unpack("<" + "I" * (len(b) // 4), b))

    asm = f"""
    .syntax unified
    @ slot_entry(r0=base, r1=len, r2=api, r3=event, [sp+0]=arg)
    push    {{r4, r5, r6, lr}}
    mov     r4, r2
    mov     r5, r3
    ldr     r6, [sp, #16]
    cmp     r4, #0
    beq     ret_zero
    ldr     r0, [r4, #0]
    ldr     r1, lit_magic
    cmp     r0, r1
    bne     ret_zero

    cmp     r5, #0
    beq     ev_stg1
    cmp     r5, #1
    beq     ev_early
    cmp     r5, #2
    beq     ev_logo
    cmp     r5, #7
    beq     ev_remote
    b       ret_zero

ev_stg1:
    adr     r0, s_alive
    ldr     ip, [r4, #0x04]
    blx     ip
    mov     r0, #1
    pop     {{r4, r5, r6, pc}}

ev_early:
    ldr     r1, [r4, #0x4C]
    mov     r0, #0
    str     r0, [r1, #0x1C]
    adr     r0, s_early
    ldr     ip, [r4, #0x04]
    blx     ip
    mov     r0, #1
    pop     {{r4, r5, r6, pc}}

ev_logo:
    ldr     r1, [r4, #0x4C]
    ldr     r0, [r1, #0x34]
    tst     r0, #1
    beq     ret_zero
    mov     r0, #1
    str     r0, [r1, #0x1C]
    adr     r0, s_logo
    ldr     ip, [r4, #0x04]
    blx     ip
    mov     r0, #1
    pop     {{r4, r5, r6, pc}}

ev_remote:
    cmp     r6, #1
    beq     rem_ping
    cmp     r6, #0x100
    beq     rem_expdb0
    b       ret_zero

rem_ping:
    adr     r0, s_pong
    ldr     ip, [r4, #0x04]
    blx     ip
    mov     r0, #1
    pop     {{r4, r5, r6, pc}}

rem_expdb0:
    adr     r0, s_expdb
    ldr     ip, [r4, #0x08]
    blx     ip
    cmp     r0, #0
    beq     ret_zero
    mov     r5, r0
    sub     sp, sp, #80
    mov     r1, #64
    str     r1, [sp, #0]
    add     r1, sp, #8
    ldr     r2, lit_expdb_off
    mov     r3, #0
    ldr     ip, [r4, #0x0C]
    blx     ip
    mov     r6, r0
    mov     r0, r5
    ldr     ip, [r4, #0x10]
    blx     ip
    cmp     r6, #0
    ble     rem_expdb_fail
    add     r0, sp, #8
    mov     r1, #0
    strb    r1, [r0, r6]
    ldr     ip, [r4, #0x04]
    blx     ip
    add     sp, sp, #80
    mov     r0, #1
    pop     {{r4, r5, r6, pc}}
rem_expdb_fail:
    add     sp, sp, #80
ret_zero:
    mov     r0, #0
    pop     {{r4, r5, r6, pc}}

    .balign 4
lit_magic:     .word 0x{API_MAGIC_A32:08x}
lit_expdb_off: .word 0x{cfg.expdb_ring_off:08x}
s_alive:
{_w("SLTX-C:A32_ALIVE")}
s_early:
{_w("SLTX-C:EARLY_INIT")}
s_logo:
{_w("SLTX-C:LOGO_OK")}
s_pong:
{_w("REMOTE:PONG_A32")}
s_expdb:
{_w("expdb")}
"""
    enc, _ = ks.asm(asm, cfg.sltx_va)
    assert enc
    return pack_slot_module(bytes(enc))


def _build_clang_arm32_sltx(cfg: Arm32MirrorConfig) -> bytes:
    from slot_c.build_slot_c import compile_arch

    with tempfile.TemporaryDirectory(prefix="emu_y7s_slotc_") as td:
        _code, pkg = compile_arch(
            "armv7",
            ROOT / "slot_c" / "src" / "slot_universal.c",
            out_dir=Path(td),
            work_part=cfg.slot_part,
            policy_off=cfg.policy_off,
            expdb_ring_off=cfg.expdb_ring_off,
            # the SLTX body is 65,584 B today, i.e. above the 64 KiB default; the window
            # itself is 0x20000 ([layout].sltx_off..sltx_max_end), so forward the real cap
            max_body=_y7s_cap(),
        )
        return pkg


def _make_synthetic_stock(cfg: Arm32MirrorConfig, prof: dict[str, Any]) -> bytes:
    buf = bytearray(cfg.partition_size)
    # Minimal MTK header magic at file@0
    struct.pack_into("<II", buf, 0, 0x58881688, int(prof["image"]["payload"]["size"]))
    buf[8:10] = b"lk"
    # Populate exact expect_bytes at the 3 hook offsets
    def put(bin_off: int, data: bytes) -> None:
        buf[PAYLOAD_FILE_OFF + bin_off : PAYLOAD_FILE_OFF + bin_off + len(data)] = data

    put(cfg.fastboot_init_call_bin, cfg.fastboot_init_call_expect)
    if cfg.boot_linux_call_bin is not None:
        put(cfg.boot_linux_call_bin, cfg.boot_linux_call_expect)
    if cfg.fastboot_logo_call_bin is not None:
        put(cfg.fastboot_logo_call_bin, cfg.fastboot_logo_call_expect)
    if "orange_state_warning" in cfg.funcs:
        orange_bin = (cfg.funcs["orange_state_warning"] & ~1) - cfg.alias_base
        put(orange_bin, b"\x08\xb5\xed\xf7")
    if "video_printf" in cfg.funcs:
        vp_bin = (cfg.funcs["video_printf"] & ~1) - cfg.alias_base
        put(vp_bin, struct.pack("<I", 0x47702001))  # movs r0, #1; bx lr (unmuted sentinel)
    if "video_cls" in cfg.funcs:
        vc_bin = (cfg.funcs["video_cls"] & ~1) - cfg.alias_base
        put(vc_bin, struct.pack("<I", 0x47702001))  # movs r0, #1; bx lr (unmuted sentinel)
    if cfg.download_usb_read_call_bin is not None and cfg.download_usb_read_call_expect:
        put(cfg.download_usb_read_call_bin, cfg.download_usb_read_call_expect)
    put(cfg.stub_term_bin, cfg.stub_term_expect)
    put(cfg.stub_slot_bin, cfg.stub_slot_expect_prefix.ljust(cfg.stub_slot_max, b"X"))
    if cfg.heap_end_bin is not None and cfg.heap_end_expect:
        put(cfg.heap_end_bin, cfg.heap_end_expect)
    return bytes(buf)


def _check_diff_gate(base: bytes, forged: bytes, declared: list[dict[str, Any]], label: str) -> None:
    rows = []
    for r in declared:
        s, e = r["start"], r["end"]
        if r["coord"] == "bin":
            s += PAYLOAD_FILE_OFF
            e += PAYLOAD_FILE_OFF
        rows.append({"name": r["name"], "kind": r["kind"], "coord": r["coord"], "f_start": s, "f_end": e})
    res = diff_gate_evaluate(base, forged, rows)
    assert res["passed"], f"diff_gate failed for {label}: outside={len(res['outside'])}, stale={res['stale']}"
    # True-red negative control: flip 1 byte outside all declared intervals (e.g. file@0x200)
    bad = bytearray(forged)
    bad[0x200] ^= 0xFF
    neg = diff_gate_evaluate(base, bytes(bad), rows)
    assert not neg["passed"] and 0x200 in neg["outside"], f"diff_gate negative control failed for {label}"


def _run_unicorn_suite(
    cfg: Arm32MirrorConfig,
    forged_slot: bytes,
    forged_safe: bytes,
    sltx_pkg: bytes,
    *,
    is_real_stock: bool,
    full_c_slot: bool,
    label: str,
) -> None:
    BASE = cfg.alias_base  # 0x4C400000
    MEM_SIZE = 0x00900000  # Exact 9 MiB RWX `lk_addr_mb` [0x4C400000, 0x4CD00000) proven on real Y7s hardware!
    HEAP_BASE = 0x59000000
    HEAP_MEM_SIZE = 0x00200000  # 2 MiB isolated LK heap (holds 511 KiB AMBA v2 cache + cmdlist nodes)
    DL_VA = 0x4CB40000
    BOOT_ARG_OBJ = 0x4CB80000
    LOG_HDR_OBJ = 0x4CB90000
    LOG_BUF_VA = 0x4CBA0000
    ARGS_VA = 0x4CBB0000
    GD_OBJ_VA = 0x4CBB4000
    VARLIST_VA = 0x4CBB6000
    FB_VA = 0x58000000
    FB_MEM_SIZE = 0x00A00000  # 10 MiB for 1088 * 2340 * 4 B (exact Y7s 1080x2340 32-px-aligned OVL pitch)
    fb_dump_dir = os.environ.get("LK_FORGE_Y7S_FB_DUMP", "").strip()
    fb_dump_tag = "real" if is_real_stock else "clang"
    STACK_VA = 0x4CC80000
    SENTINEL = 0x4CCBE000

    THUMB_BX_LR = struct.pack("<H", 0x4770)
    ARM_BX_LR = struct.pack("<I", 0xE12FFF1E)

    def _new_emu(
        part_lk_bytes: bytes,
        *,
        use_real_fb_register: bool = False,
        lk2_bytes: bytes | None = None,
        strict_align: bool = True,
    ):
        mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        mu.mem_map(BASE, MEM_SIZE)
        mu.mem_map(FB_VA, FB_MEM_SIZE)
        mu.mem_map(HEAP_BASE, HEAP_MEM_SIZE)
        # Load the `lk` subimage payload (exact Preloader load: file@0x200..0x200+lk_size -> VA 0x4C400000)
        lk_size = struct.unpack_from("<I", part_lk_bytes, 4)[0]
        if lk_size == 0 or lk_size > 0x4B0000:
            lk_size = 0x4A7A94
        mu.mem_write(BASE, part_lk_bytes[PAYLOAD_FILE_OFF : PAYLOAD_FILE_OFF + lk_size])

        # Populate .bss pointers for runtime resolution checks (incl. 1080x2340 GraphicDevice + varlist)
        mu.mem_write(cfg.data["log_hdr_ptr"], struct.pack("<I", LOG_HDR_OBJ))
        mu.mem_write(cfg.data["g_boot_arg"], struct.pack("<I", BOOT_ARG_OBJ))
        mu.mem_write(BOOT_ARG_OBJ + 0x58C8, struct.pack("<I", 0x42))  # synthetic boot_reason
        mu.mem_write(LOG_BUF_VA, b"[0] LK_EMU_LOG_LINE_001\n[1] MT6768_FB_READY\n\x00")

        gd_buf = bytearray(0x60)
        struct.pack_into("<I", gd_buf, 0x0C, FB_VA)  # frameAdrs
        struct.pack_into("<I", gd_buf, 0x2C, 4)      # gdfBytesPP = 4 (BGRA8888)
        struct.pack_into("<I", gd_buf, 0x38, 1080)   # winSizeX
        struct.pack_into("<I", gd_buf, 0x3C, 2340)   # winSizeY
        mu.mem_write(GD_OBJ_VA, bytes(gd_buf))
        mu.mem_write(cfg.data["gd_ptr"], struct.pack("<I", GD_OBJ_VA))
        mu.mem_write(cfg.data["fbbase_ptr"], struct.pack("<I", FB_VA))

        # Populate synthetic fastboot varlist (struct fastboot_var { next, name, value })
        vars_kv = [
            ("product", "y7s_emu"),
            ("version-bootloader", "k68v1_64-emu"),
            ("serialno", "EMU000000001"),
            ("secure", "no"),
            (bytes([0x75, 0x6E, 0x6C, 0x6F, 0x63, 0x6B, 0x65, 0x64]).decode("ascii"), "no"),
            ("version-baseband", "MOLY.LR12A.R3.MP.V1.0"),
            ("battery-voltage", "4235"),
            ("battery-soc-ok", "yes"),
        ]
        str_cur = VARLIST_VA + 0x100
        head_va = 0
        for idx_v, (k_s, v_s) in enumerate(vars_kv):
            node_va = VARLIST_VA + idx_v * 16
            kb = k_s.encode("ascii") + b"\x00"
            vb = v_s.encode("ascii") + b"\x00"
            k_va = str_cur
            mu.mem_write(k_va, kb)
            str_cur += (len(kb) + 3) & ~3
            v_va = str_cur
            mu.mem_write(v_va, vb)
            str_cur += (len(vb) + 3) & ~3
            mu.mem_write(node_va, struct.pack("<III", head_va, k_va, v_va))
            head_va = node_va
        mu.mem_write(cfg.data["varlist_ptr"], struct.pack("<I", head_va))
        if "g_menu_thread_created" in cfg.data:
            mu.mem_write(cfg.data["g_menu_thread_created"], struct.pack("<I", 0))
        if "g_boot_mode" in cfg.data:
            mu.mem_write(cfg.data["g_boot_mode"], struct.pack("<I", 0))

        # Install minimal return stubs on LK function entry VAs (preserving real code at hook sites)
        stub_addrs: dict[str, int] = {}
        for name, target in cfg.funcs.items():
            if use_real_fb_register and name == "fastboot_register":
                continue
            if name in ("orange_state_warning", "video_printf", "video_cls"):
                continue  # keep stock prologue intact to verify dynamic RAM mute/skip vs untouched negative control
            va = target & ~1
            is_thumb = (target & 1) == 1
            mu.mem_write(va, THUMB_BX_LR if is_thumb else ARM_BX_LR)
            stub_addrs[name] = va
        if cfg.boot_linux_target_bin is not None:
            bl_tva = BASE + cfg.boot_linux_target_bin
            mu.mem_write(bl_tva, THUMB_BX_LR)
            stub_addrs["_boot_linux_from_storage"] = bl_tva

        if use_real_fb_register:
            # Real stock fastboot_register calls malloc @ 0x4C431C5C (and real stock strlen @ 0x4C432164!)
            mu.mem_write(Y7S_MALLOC_VA, THUMB_BX_LR)
            mu.mem_write(Y7S_CMDLIST_VA, struct.pack("<I", 0))

        # Partition backing store
        expdb_buf = bytearray(0x1400000)
        sample_log = b"Y7S_EXPDB_RING_0x1200000_OK\n[LK] non_ab_lk2\x00\x01END"
        expdb_buf[cfg.expdb_ring_off : cfg.expdb_ring_off + len(sample_log)] = sample_log

        st: dict[str, Any] = {
            "parts": {
                cfg.work_part: bytearray(part_lk_bytes),
                cfg.fallback_part: bytearray(lk2_bytes) if lk2_bytes is not None else bytearray(0x1000),
                "expdb": expdb_buf,
            },
            "infos": [],
            "fails": [],
            "okays": [],
            "registered": [],
            "syncs": [],
            "fb_init_calls": [],
            "part_writes": [],
            "halts": [],
            "nonrst2": [],
            "recovery": [],
            "disp_updates": [],
            "threads_created": [],
            "threads_resumed": [],
            "cmd_continue_calls": [],
            "cmd_calls": [],
            "usb_read_calls": [],
            "on_cmd_flash": None,
            "boot_linux_calls": [],
            "now_ms": 1000,
            "usb_read_ms_per_chunk": 0,
            "usb_read_cap": 0,
            "keys": {1: 0, 2: 0, 3: 0},
            "heap": HEAP_BASE,
            "thumb_checks": [],
        }

        def read_cstr(uc: Uc, ptr: int, n: int = 96) -> str:
            if ptr == 0:
                return ""
            return bytes(uc.mem_read(ptr, n)).split(b"\x00", 1)[0].decode("ascii", "replace")

        va_to_name = {va: name for name, va in stub_addrs.items()}
        if use_real_fb_register:
            va_to_name[Y7S_MALLOC_VA] = "_stock_malloc"

        def on_code(uc: Uc, addr: int, _size: int, _ud: Any) -> None:
            name = va_to_name.get(addr)
            if name is None:
                return
            t_bit = (uc.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
            if name == "arch_sync_cache_range":
                assert t_bit == 0, f"arch_sync_cache_range MUST execute in ARM mode (T=0), got T={t_bit}"
                r0_va, r1_sz = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
                st["syncs"].append((r0_va, r1_sz))
                if r1_sz > 0:
                    try:
                        uc.ctl_remove_cache(r0_va, r0_va + r1_sz)
                    except Exception:
                        pass
            elif name == "fastboot_init":
                assert t_bit == 1, f"fastboot_init MUST execute in Thumb mode (T=1), got T={t_bit}"
                st["fb_init_calls"].append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
                uc.reg_write(UC_ARM_REG_R0, 0x1337)
            elif name == "fastboot_register":
                assert t_bit == 1
                pfx = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                fn = uc.reg_read(UC_ARM_REG_R1)
                sec = uc.reg_read(UC_ARM_REG_R2)
                allow = uc.reg_read(UC_ARM_REG_R3)
                st["registered"].append((pfx, fn, sec, allow))
            elif name == "_stock_malloc":
                sz = uc.reg_read(UC_ARM_REG_R0)
                cur = (st["heap"] + 7) & ~7
                st["heap"] = cur + max(sz, 8)
                uc.reg_write(UC_ARM_REG_R0, cur)
            elif name == "fastboot_info":
                assert t_bit == 1
                st["infos"].append(read_cstr(uc, uc.reg_read(UC_ARM_REG_R0)))
            elif name == "fastboot_fail":
                assert t_bit == 1
                st["fails"].append(read_cstr(uc, uc.reg_read(UC_ARM_REG_R0)))
            elif name == "fastboot_okay":
                assert t_bit == 1
                st["okays"].append(read_cstr(uc, uc.reg_read(UC_ARM_REG_R0)))
            elif name == "partition_get_index":
                assert t_bit == 1
                pname = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                idx = 1 if pname in st["parts"] else 0xFFFFFFFF
                uc.reg_write(UC_ARM_REG_R0, idx)
            elif name == "partition_read":
                assert t_bit == 1
                # When fn_cmd_boot dynamically patched partition_read with Thumb-2 LDR.W PC,[PC,#0],
                # let Unicorn execute the real trampoline -> fn_ram_part_read instead of mocking!
                if struct.unpack("<I", bytes(uc.mem_read(addr, 4)))[0] == 0xF000F8DF:
                    return
                pname = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                buf_va, length = struct.unpack("<II", bytes(uc.mem_read(sp, 8)))
                pbuf = st["parts"].get(pname)
                if pbuf is None or off < 0 or off + length > len(pbuf):
                    uc.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                else:
                    uc.mem_write(buf_va, bytes(pbuf[off : off + length]))
                    uc.reg_write(UC_ARM_REG_R0, length)
            elif name == "partition_write":
                assert t_bit == 1
                pname = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                buf_va, length = struct.unpack("<II", bytes(uc.mem_read(sp, 8)))
                data = bytes(uc.mem_read(buf_va, length))
                st["part_writes"].append((pname, off, data))
                pbuf = st["parts"].get(pname)
                if pbuf is not None and 0 <= off and off + length <= len(pbuf):
                    pbuf[off : off + length] = data
                    uc.reg_write(UC_ARM_REG_R0, length)
                else:
                    uc.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
            elif name == "get_pllk_log_buf":
                assert t_bit == 1
                uc.reg_write(UC_ARM_REG_R0, LOG_BUF_VA)
            elif name == "mt_disp_update":
                assert t_bit == 1
                st["disp_updates"].append((
                    uc.reg_read(UC_ARM_REG_R0),
                    uc.reg_read(UC_ARM_REG_R1),
                    uc.reg_read(UC_ARM_REG_R2),
                    uc.reg_read(UC_ARM_REG_R3),
                ))
                if st.get("tick_on_disp_ms", 0):
                    st["now_ms"] += int(st["tick_on_disp_ms"])
            elif name == "mtk_detect_key":
                assert t_bit == 1
                k = uc.reg_read(UC_ARM_REG_R0)
                uc.reg_write(UC_ARM_REG_R0, int(st["keys"].get(k, 0)))
            elif name == "key_vol_up":
                assert t_bit == 1
                uc.reg_write(UC_ARM_REG_R0, int(st["keys"].get(1, 0)))
            elif name == "key_vol_dn":
                assert t_bit == 1
                uc.reg_write(UC_ARM_REG_R0, int(st["keys"].get(2, 0)))
            elif name == "key_power":
                assert t_bit == 1
                uc.reg_write(UC_ARM_REG_R0, int(st["keys"].get(3, 0)))
            elif name == "memalign":
                assert t_bit == 1
                align = uc.reg_read(UC_ARM_REG_R0)
                sz = uc.reg_read(UC_ARM_REG_R1)
                cur = st["heap"]
                if align > 0 and (cur % align) != 0:
                    cur = (cur + align - 1) & ~(align - 1)
                st["heap"] = cur + sz
                uc.reg_write(UC_ARM_REG_R0, cur)
            elif name == "mtk_arch_reset":
                assert t_bit == 1
                st["halts"].append(("reset", uc.reg_read(UC_ARM_REG_R0)))
            elif name == "mt_power_off":
                assert t_bit == 1
                st["halts"].append(("poweroff", 0))
            elif name == "set_clr_fastboot_mode":
                assert t_bit == 1
                st["nonrst2"].append(uc.reg_read(UC_ARM_REG_R0))
            elif name == "set_recovery_mode":
                assert t_bit == 1
                st["recovery"].append(uc.reg_read(UC_ARM_REG_R0))
            elif name == "thread_create":
                assert t_bit == 1
                tname = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                entry = uc.reg_read(UC_ARM_REG_R1)
                arg = uc.reg_read(UC_ARM_REG_R2)
                prio = uc.reg_read(UC_ARM_REG_R3)
                sp = uc.reg_read(UC_ARM_REG_SP)
                stack_sz = struct.unpack("<I", bytes(uc.mem_read(sp, 4)))[0]
                st["threads_created"].append((tname, entry, arg, prio, stack_sz))
                uc.reg_write(UC_ARM_REG_R0, 0x4CBCA000)
            elif name == "thread_resume":
                assert t_bit == 1
                st["threads_resumed"].append(uc.reg_read(UC_ARM_REG_R0))
            elif name == "cmd_continue":
                assert t_bit == 1
                st["cmd_continue_calls"].append((
                    read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32),
                    uc.reg_read(UC_ARM_REG_R1),
                    uc.reg_read(UC_ARM_REG_R2),
                ))
            elif name == "_boot_linux_from_storage":
                assert t_bit == 1
                st["boot_linux_calls"].append(1)
                uc.reg_write(UC_ARM_REG_R0, 0xB007)
            elif name == "partition_get_size_by_name":
                assert t_bit == 1
                pname = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                psz = 0x4000000 if pname == "boot" else len(st["parts"].get(pname, b""))
                uc.reg_write(UC_ARM_REG_R0, psz & 0xFFFFFFFF)
                uc.reg_write(UC_ARM_REG_R1, (psz >> 32) & 0xFFFFFFFF)
            elif name == "current_time":
                assert t_bit == 1
                uc.reg_write(UC_ARM_REG_R0, st["now_ms"] & 0xFFFFFFFF)
            elif name in ("cmd_flash", "cmd_erase", "cmd_ultraflash", "cmd_download"):
                assert t_bit == 1
                arg_s = read_cstr(uc, uc.reg_read(UC_ARM_REG_R0), 32)
                r1_v = uc.reg_read(UC_ARM_REG_R1)
                r2_v = uc.reg_read(UC_ARM_REG_R2)
                st["cmd_calls"].append((name, arg_s, r1_v, r2_v))
                cb = st.get("on_cmd_flash")
                if cb is not None and name in ("cmd_flash", "cmd_erase"):
                    cb(uc, name, arg_s, r1_v, r2_v)
            elif name == "usb_read":
                assert t_bit == 1
                buf_va = uc.reg_read(UC_ARM_REG_R0)
                req_len = uc.reg_read(UC_ARM_REG_R1)
                st["usb_read_calls"].append((buf_va, req_len))
                if st["usb_read_ms_per_chunk"] > 0:
                    st["now_ms"] += st["usb_read_ms_per_chunk"]
                cap = st["usb_read_cap"]
                ret_len = min(req_len, cap) if cap > 0 else req_len
                uc.reg_write(UC_ARM_REG_R0, ret_len & 0xFFFFFFFF)

        def on_mem_align(uc: Uc, access: int, address: int, size: int, _value: int, _ud: Any) -> None:
            # Mirror real Y7s ARMv7 LK crt0 `orr r0, r0, #2` (SCTLR.A = 1) strict alignment fault
            if size in (2, 4, 8) and (address & (size - 1)) != 0:
                pc = uc.reg_read(UC_ARM_REG_PC)
                lr = uc.reg_read(UC_ARM_REG_LR)
                rw = "WRITE" if access == UC_MEM_WRITE else "READ"
                raise AssertionError(
                    f"ARMv7 SCTLR.A=1 alignment fault ({rw}): size={size} addr=0x{address:08x} "
                    f"pc=0x{pc:08x} lr=0x{lr:08x}"
                )

        mu.hook_add(UC_HOOK_CODE, on_code, begin=BASE, end=BASE + 0x60000)
        # Mirror real Y7s ARMv7 LK crt0 (SCTLR.A = 1): enforce strict alignment across the entire
        # LK image (.text/.rodata/.data/.bss/Mirror/SLTX/stack: BASE..BASE+MEM_SIZE) plus heap.
        # Only multi-frame 1080x2340 full-screen UI stress loops (T9a/T9c) opt out via strict_align=False
        # because any UC_HOOK_MEM_READ|WRITE disables QEMU TCG's fast TLB path across all 2.5M-pixel writes.
        if strict_align:
            mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, on_mem_align, begin=BASE, end=BASE + MEM_SIZE)
            mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, on_mem_align, begin=HEAP_BASE, end=HEAP_BASE + HEAP_MEM_SIZE)
        return mu, st

    def _run_hook_site(mu: Uc, dl_base: int = 0x50000000, dl_size: int = 0x08000000) -> int:
        # Execute the real 4-byte Thumb-2 BL at fastboot_init_call_bin, returning to call_va + 4
        call_va = BASE + cfg.fastboot_init_call_bin
        ret_va = call_va + 4
        mu.reg_write(UC_ARM_REG_SP, STACK_VA)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL)
        mu.reg_write(UC_ARM_REG_R0, dl_base)
        mu.reg_write(UC_ARM_REG_R1, dl_size)
        mu.emu_start(call_va | 1, ret_va, count=250_000_000)
        return mu.reg_read(UC_ARM_REG_R0)

    def _call_arm(mu: Uc, fn_va: int, r0: int = 0, r1: int = 0, r2: int = 0, r3: int = 0, stack_words: tuple[int, ...] = ()) -> int:
        sp = STACK_VA - 0x40
        for i, w in enumerate(stack_words):
            mu.mem_write(sp + i * 4, struct.pack("<I", w & 0xFFFFFFFF))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL)
        mu.reg_write(UC_ARM_REG_R0, r0 & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R1, r1 & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R2, r2 & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_R3, r3 & 0xFFFFFFFF)
        mu.emu_start(fn_va, SENTINEL, count=250_000_000)
        return mu.reg_read(UC_ARM_REG_R0)

    def _px_count(uc: Uc, x0: int, y0: int, x1: int, y1: int, rgb: int) -> int:
        pat = struct.pack("<I", rgb)
        n = 0
        for py in range(y0, y1):
            n += bytes(uc.mem_read(FB_VA + (py * 1088 + x0) * 4, (x1 - x0) * 4)).count(pat)
        return n

    def _dump_fb(uc: Uc, name: str) -> None:
        """Optional offline visual inspection: LK_FORGE_Y7S_FB_DUMP=<dir> saves the 1080x2340 FB as PNG."""
        if not fb_dump_dir:
            return
        out_path = Path(fb_dump_dir) / f"{name}_{fb_dump_tag}.png"
        try:
            from PIL import Image
        except Exception as exc:  # pragma: no cover - optional tooling
            print(f"[WARN] framebuffer dump skipped (Pillow unavailable: {exc}) -> {out_path}")
            return
        raw = bytes(uc.mem_read(FB_VA, 1088 * 2340 * 4))
        img = Image.frombuffer("RGBA", (1080, 2340), raw, "raw", "BGRA", 1088 * 4, 1)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.convert("RGB").save(out_path)

    def _cmd_fns(uc: Uc, st_cur: dict) -> dict:
        """Map fastboot prefix -> registered handler VA (real stock cmdlist or stub log)."""
        if is_real_stock:
            out = {}
            cur = struct.unpack("<I", bytes(uc.mem_read(Y7S_CMDLIST_VA, 4)))[0]
            hops = 0
            while cur and hops < 16:
                _nxt, pfx_ptr, _plen, _sec, _allow, fn_ptr = struct.unpack(
                    "<IIIIII", bytes(uc.mem_read(cur, 24))
                )
                pfx_s = bytes(uc.mem_read(pfx_ptr, 24)).split(b"\x00", 1)[0].decode("ascii")
                out[pfx_s] = fn_ptr
                cur = _nxt
                hops += 1
            return out
        return {r[0]: r[1] for r in st_cur["registered"]}

    # -------------------------------------------------------------------------
    # T1: Positive control -- Slot-enabled boot via real BL -> Bootstrap Stub -> Mirror -> SLTX
    # -------------------------------------------------------------------------
    mu, st = _new_emu(forged_slot, use_real_fb_register=is_real_stock)
    rc = _run_hook_site(mu, 0x50100000, 0x04000000)
    assert rc == 0x1337, f"expected fastboot_init return 0x1337, got 0x{rc:x}"
    assert st["fb_init_calls"] == [(0x50100000, 0x04000000)], st["fb_init_calls"]
    exp_syncs = 2
    if cfg.funcs.get("orange_state_warning"):
        exp_syncs += 1
    if cfg.funcs.get("video_printf"):
        exp_syncs += 1
    if cfg.funcs.get("video_cls"):
        exp_syncs += 1
    if cfg.download_usb_read_call_bin is not None and len(cfg.download_usb_read_call_expect) == 4:
        exp_syncs += 1
    assert len(st["syncs"]) == exp_syncs, f"expected {exp_syncs} cache syncs (Mirror + SLTX + dynamic RAM patches), got {st['syncs']}"
    assert st["syncs"][0] == (cfg.mirror_va, cfg.mirror_size)
    assert st["syncs"][1][0] == cfg.sltx_va and st["syncs"][1][1] > 0
    for s_va, s_sz in st["syncs"][2:]:
        assert (s_va & 31) == 0 and s_sz == 64, (
            f"dynamic Thumb-2 RAM patch cache sync must be 32 B aligned & 64 B wide, got (0x{s_va:08x}, {s_sz})"
        )

    # Verify dynamic video_printf / video_cls suppression and download usb_read BLX patch when SLTX active
    if cfg.funcs.get("video_printf"):
        vp_va = cfg.funcs["video_printf"] & ~1
        assert struct.unpack("<I", bytes(mu.mem_read(vp_va, 4)))[0] == 0x47702000, "video_printf not muted in RAM"
    if cfg.funcs.get("video_cls"):
        vc_va = cfg.funcs["video_cls"] & ~1
        assert struct.unpack("<I", bytes(mu.mem_read(vc_va, 4)))[0] == 0x47702000, "video_cls not muted in RAM"
    if cfg.download_usb_read_call_bin is not None and len(cfg.download_usb_read_call_expect) == 4:
        ur_va = BASE + cfg.download_usb_read_call_bin
        assert bytes(mu.mem_read(ur_va, 4)) != cfg.download_usb_read_call_expect, "download usb_read BL not redirected"
        assert (ur_va & ~31, 64) in st["syncs"][2:], (
            f"halfword-aligned patch site 0x{ur_va:08x} missing 32 B aligned 64 B cache sync: {st['syncs'][2:]}"
        )

        # True-red self-check for the SCTLR.A=1 Unicorn gate itself: prove unaligned 32-bit
        # READ & WRITE at the exact halfword-aligned LK .text site (0x4C42DB1E) raise cleanly.
        mu_neg, _ = _new_emu(forged_slot, use_real_fb_register=False, strict_align=True)
        probe_rd_va = cfg.mirror_va + 0x3F00
        probe_wr_va = cfg.mirror_va + 0x3F08
        # Separate code addresses so Unicorn TCG cache never aliases the READ and WRITE probes:
        #   probe_rd_va: ldr r0, [r0]; bx lr  (0xE5900000, 0xE12FFF1E)
        #   probe_wr_va: str r1, [r0]; bx lr  (0xE5801000, 0xE12FFF1E)
        mu_neg.mem_write(probe_rd_va, struct.pack("<II", 0xE5900000, 0xE12FFF1E))
        mu_neg.mem_write(probe_wr_va, struct.pack("<II", 0xE5801000, 0xE12FFF1E))
        for rw_tag, p_va in (("READ", probe_rd_va), ("WRITE", probe_wr_va)):
            caught = False
            try:
                _call_arm(mu_neg, p_va, r0=ur_va, r1=0x47702000)
            except AssertionError as exc:
                msg = str(exc)
                assert f"SCTLR.A=1 alignment fault ({rw_tag})" in msg and f"addr=0x{ur_va:08x}" in msg, msg
                caught = True
            assert caught, f"SCTLR.A=1 Unicorn gate failed to trap unaligned 32-bit {rw_tag} at 0x{ur_va:08x}"

    if is_real_stock:
        # Walk REAL stock cmdlist @ 0x4C94D57C: fastboot_register prepends -> newest first.
        entries = []
        cur = struct.unpack("<I", bytes(mu.mem_read(Y7S_CMDLIST_VA, 4)))[0]
        seen_nodes = set()
        while cur:
            assert cur >= HEAP_BASE and cur not in seen_nodes, f"bad cmdlist node 0x{cur:08x}"
            seen_nodes.add(cur)
            _nxt, pfx_ptr, pfx_len, sec_en, allow_sec, fn_ptr = struct.unpack(
                "<IIIIII", bytes(mu.mem_read(cur, 24))
            )
            pfx_s = bytes(mu.mem_read(pfx_ptr, 24)).split(b"\x00", 1)[0].decode("ascii")
            entries.append((pfx_s, pfx_len, sec_en, allow_sec, fn_ptr))
            cur = _nxt
            assert len(entries) <= 10, entries
        exp_entries = [
            ("boot", 4, 1, 0),
        ]
        if cfg.funcs.get("cmd_download"):
            exp_entries.append(("download:", 9, 1, 0))
        exp_entries.extend([
            ("oem ultraflash:", 15, 1, 1),
            ("ultraflash:", 11, 1, 1),
            ("erase:", 6, 1, 1),
            ("flash:", 6, 1, 1),
            ("oem stg1", 8, 1, 0),
        ])
        assert [(e[0], e[1], e[2], e[3]) for e in entries] == exp_entries, entries
        assert entries[-1][4] == cfg.mirror_va + MIRROR_ENTRY_OEM_STG1
        for e in entries[:-1]:
            assert (e[4] & 1) == 0 and cfg.mirror_va <= e[4] < cfg.mirror_va + 0x4000, (
                f"handler must be ARM-mode Mirror code: {e[0]} -> 0x{e[4]:08x}"
            )
        by_pfx = {e[0]: e[4] for e in entries}
        assert len({by_pfx["flash:"], by_pfx["erase:"], by_pfx["ultraflash:"]}) == 3
        assert by_pfx["oem ultraflash:"] == by_pfx["ultraflash:"]
    else:
        exp_reg = [
            ("oem stg1", 1, 0),
            ("flash:", 1, 1),
            ("erase:", 1, 1),
            ("ultraflash:", 1, 1),
            ("oem ultraflash:", 1, 1),
        ]
        if cfg.funcs.get("cmd_download"):
            exp_reg.append(("download:", 1, 0))
        exp_reg.append(("boot", 1, 0))
        assert [(r[0], r[2], r[3]) for r in st["registered"]] == exp_reg, st["registered"]
        assert st["registered"][0][1] == cfg.mirror_va + MIRROR_ENTRY_OEM_STG1
        for pfx, fn, _sec, _allow in st["registered"][1:]:
            assert (fn & 1) == 0 and cfg.mirror_va <= fn < cfg.mirror_va + 0x4000, (pfx, hex(fn))
        assert len({r[1] for r in st["registered"][1:4]}) == 3
        assert st["registered"][3][1] == st["registered"][4][1]

    # Validate 104 B L1ApiTable layout and Thumb/ARM interworking bits
    api_raw = bytes(mu.mem_read(cfg.api_tbl_va, 104))
    api_words = struct.unpack("<26I", api_raw)
    assert api_words[0] == API_MAGIC_A32, hex(api_words[0])
    for idx in (1, 7, 18, 21, 22, 24, 25):
        assert (api_words[idx] & 1) == 1, f"L1ApiTable[{idx}] must be Thumb (bit0=1): 0x{api_words[idx]:08x}"
    for idx in (2, 3, 4, 9, 15, 16, 17):
        assert (api_words[idx] & 1) == 0 and cfg.mirror_va <= api_words[idx] < cfg.mirror_va + 0x4000, (
            f"L1ApiTable[{idx}] must be ARM Mirror adapter: 0x{api_words[idx]:08x}"
        )
    assert api_words[12] == LOG_BUF_VA, f"log_buf_ptr mismatch: 0x{api_words[12]:08x}"
    assert api_words[13] == BOOT_ARG_OBJ + 0x58C8, f"boot_reason_ptr mismatch: 0x{api_words[13]:08x}"
    assert api_words[19] == cfg.ui_state_va
    assert api_words[20] == cfg.data["wdt_base"] == 0x10007000

    # Validate UiState & boot events (EVT_EARLY_INIT + EVT_FASTBOOT_LOGO)
    ui_raw = bytes(mu.mem_read(cfg.ui_state_va, 64))
    loaded, _sel, _do, _dc, _lp, _lvu, _lvd, drawn = struct.unpack_from("<8I", ui_raw, 0)
    assert loaded == 1 and drawn == 1, (loaded, drawn)
    assert st["infos"] == ["SLTX-C:EARLY_INIT", "SLTX-C:LOGO_OK"], st["infos"]

    # Validate stock menu suppression & abl_ui poll thread spawn
    if "g_menu_thread_created" in cfg.data:
        gm = struct.unpack("<I", bytes(mu.mem_read(cfg.data["g_menu_thread_created"], 4)))[0]
        assert gm == 1, f"expected g_menu_thread_created == 1, got {gm}"
    if "thread_create" in cfg.funcs:
        assert len(st["threads_created"]) == 1, st["threads_created"]
        tname, tentry, targ, tprio, tstack = st["threads_created"][0]
        assert tname == "abl_ui" and (tentry & 1) == 0 and cfg.mirror_va < tentry < cfg.mirror_va + 0x4000
        assert targ == 0 and tprio == 0x10 and tstack == 0x2000
        assert st["threads_resumed"] == [0x4CBCA000], st["threads_resumed"]

    if full_c_slot:
        # Verify ABL UI rendered 1080x2340 framebuffer (green START top rule at y=110, x=24) and flushed!
        assert st["disp_updates"] == [(0, 0, 1080, 2340)], st["disp_updates"]
        px_rule = struct.unpack("<I", bytes(mu.mem_read(FB_VA + (110 * 1088 + 24) * 4, 4)))[0]
        assert px_rule == 0xFF00FF00, f"expected START green top rule 0xFF00FF00, got 0x{px_rule:08x}"
        px_bg = struct.unpack("<I", bytes(mu.mem_read(FB_VA + (10 * 1088 + 10) * 4, 4)))[0]
        assert px_bg == 0xFF000000, f"expected pure black background 0xFF000000, got 0x{px_bg:08x}"

        # v6-parity ABL layout: red "Product Info" header (x=24, y=476, scale 3)
        assert _px_count(mu, 24, 476, 420, 524, 0xFFFF0000) > 120, "missing red Product Info header"
        # Row 1 (y=548) PRODUCT_NAME - y7s_emu (white)
        assert _px_count(mu, 24, 548, 480, 596, 0xFFFFFFFF) > 120, "missing PRODUCT_NAME row"
        # Row 2 (y=620) state label - no (white)
        assert _px_count(mu, 24, 620, 420, 668, 0xFFFFFFFF) > 120, "missing device-state row"
        # Row 3 (y=692) BOOTLOADER VERSION - k68v1_64-emu (white)
        assert _px_count(mu, 24, 692, 480, 740, 0xFFFFFFFF) > 120, "missing BOOTLOADER row"
        # Row 4 (y=764) BASEBAND VERSION - ... (white)
        assert _px_count(mu, 24, 764, 480, 812, 0xFFFFFFFF) > 120, "missing BASEBAND row"
        # Row 5 (y=836) SERIAL NUMBER - EMU000000001 (white)
        assert _px_count(mu, 24, 836, 480, 884, 0xFFFFFFFF) > 120, "missing SERIAL NUMBER row"
        # Row 6 (y=908) SECURE BOOT - no (white)
        assert _px_count(mu, 24, 908, 480, 956, 0xFFFFFFFF) > 120, "missing SECURE BOOT row"
        # Row 7 (y=980) BATTERY VOLTAGE - 4235 (sky)
        assert _px_count(mu, 24, 980, 480, 1028, 0xFF38BDF8) > 120, "missing BATTERY VOLTAGE row"
        # Row 8 (y=1052) DEVICE STATE - locked (v6 green #4ADE80)
        assert _px_count(mu, 24, 1052, 480, 1100, 0xFF4ADE80) > 120, "missing DEVICE STATE row"
        # Boot-reason strip (y=1144) RST: COLD [0x00000042] (slate)
        assert _px_count(mu, 24, 1144, 480, 1176, 0xFF94A3B8) > 60, "missing boot-reason strip"
        # DebugLog panel OFF by default -> band y=1236..1268 stays pure black
        assert _px_count(mu, 24, 1236, 700, 1268, 0xFF000000) == (700 - 24) * (1268 - 1236), (
            "DebugLog band must be blank when POLICY_FLAG_DEBUG_LOG is off"
        )
        _dump_fb(mu, "abl_main")

    # -------------------------------------------------------------------------
    # T2: Positive -- `oem stg1`, event dispatch, EXPDB @ 0x1200000, adapters
    # -------------------------------------------------------------------------
    st["infos"].clear()
    st["okays"].clear()
    _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_OEM_STG1, 0, 0, 0)
    assert st["infos"] == ["SLTX-C:A32_ALIVE"] and st["okays"] == [""], (st["infos"], st["okays"])

    # EVT_REMOTE_CMD PING & EXPDB page 0 (must read expdb @ 0x1200000!)
    st["infos"].clear()
    assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 7, 1) == 1
    assert st["infos"] == ["REMOTE:PONG_A32"], st["infos"]

    st["infos"].clear()
    assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 7, 0x100) == 1
    assert st["infos"] and st["infos"][0].startswith("Y7S_EXPDB_RING_0x1200000_OK"), st["infos"]

    if full_c_slot:
        # Full compiled slot_universal.c events: TICK (Vol-/Power/Confirm), BANNER, FBBOOT, ISSUE_TICKET
        st["disp_updates"].clear()
        st["keys"] = {1: 0, 2: 1, 3: 0}  # Vol- press -> sel 0 -> 1 (Restart bootloader, sky blue rule)
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 1
        assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 4)[0] == 1
        px_sky = struct.unpack("<I", bytes(mu.mem_read(FB_VA + (110 * 1088 + 24) * 4, 4)))[0]
        assert px_sky == 0xFF38BDF8, f"expected Restart bootloader sky rule 0xFF38BDF8, got 0x{px_sky:08x}"
        assert len(st["disp_updates"]) == 1

        # Release keys, then press Power -> opens confirm dialog with safe default NO (dlg_choice == 1)
        st["keys"] = {1: 0, 2: 0, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 0
        st["keys"] = {1: 0, 2: 0, 3: 1}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 1
        _ld, sel_v, dlg_open, dlg_choice = struct.unpack_from("<4I", bytes(mu.mem_read(cfg.ui_state_va, 16)), 0)
        assert (sel_v, dlg_open, dlg_choice) == (1, 1, 1), (sel_v, dlg_open, dlg_choice)
        _dump_fb(mu, "abl_confirm")

        # Release, press Vol+ -> toggle confirm choice to YES (0), release, press Power -> executes mode 1 (reboot-bootloader)
        st["keys"] = {1: 0, 2: 0, 3: 0}
        _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0)
        st["keys"] = {1: 1, 2: 0, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 1
        assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 16)), 12)[0] == 0
        st["keys"] = {1: 0, 2: 0, 3: 0}
        _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0)
        st["nonrst2"].clear()
        st["recovery"].clear()
        st["halts"].clear()
        st["keys"] = {1: 0, 2: 0, 3: 1}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 1
        assert st["nonrst2"] == [1] and st["recovery"] == [0] and st["halts"] == [("reset", 1)], (
            st["nonrst2"], st["recovery"], st["halts"]
        )

        # Combo Vol+ + Vol- -> live toggles POLICY_FLAG_DEBUG_LOG (persisted fail-closed to lk@policy_off)
        st["infos"].clear()
        st["part_writes"].clear()
        st["disp_updates"].clear()
        st["keys"] = {1: 1, 2: 1, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 2
        assert st["infos"] == ["SLTX-C:COMBO_VOL"]
        assert len(st["part_writes"]) == 1, st["part_writes"]
        w_part, w_off, w_data = st["part_writes"][0]
        assert w_part == cfg.work_part == "lk" and w_off == cfg.policy_off == 0x4FC000
        dec_dbg = decode_policy(w_data)
        assert dec_dbg["valid"] and (dec_dbg["flags"] & FLAG_DEBUG_LOG), dec_dbg
        ui_flags = struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0x34)[0]
        assert ui_flags & FLAG_DEBUG_LOG, hex(ui_flags)
        assert len(st["disp_updates"]) == 1, st["disp_updates"]
        # DebugLog panel rendered: slate header @ y=1192, sage log lines @ y=1236
        assert _px_count(mu, 24, 1192, 500, 1224, 0xFF94A3B8) > 60, "missing DebugLog header"
        assert _px_count(mu, 24, 1236, 600, 1268, 0xFF7FA896) > 80, "missing DebugLog sage lines"
        _dump_fb(mu, "abl_debuglog")

        # Holding combo does not retrigger the toggle (bit31 latch in UiState.drawn)
        st["infos"].clear(); st["part_writes"].clear(); st["disp_updates"].clear()
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 2
        assert not st["infos"] and not st["part_writes"] and not st["disp_updates"]

        # Release clears latch; second combo toggles DEBUG_LOG back OFF (persisted + redrawn)
        st["keys"] = {1: 0, 2: 0, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 0
        st["infos"].clear(); st["part_writes"].clear(); st["disp_updates"].clear()
        st["keys"] = {1: 1, 2: 1, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 2
        assert st["infos"] == ["SLTX-C:COMBO_VOL"] and len(st["part_writes"]) == 1
        dec_dbg2 = decode_policy(st["part_writes"][0][2])
        assert dec_dbg2["valid"] and (dec_dbg2["flags"] & FLAG_DEBUG_LOG) == 0, dec_dbg2
        ui_flags2 = struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0x34)[0]
        assert (ui_flags2 & FLAG_DEBUG_LOG) == 0, hex(ui_flags2)
        assert _px_count(mu, 24, 1236, 700, 1268, 0xFF000000) == (700 - 24) * (1268 - 1236), (
            "DebugLog band must clear after toggle-off redraw"
        )
        st["keys"] = {1: 0, 2: 0, 3: 0}
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, 0) == 0

        st["infos"].clear()
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 4, 0) == 1
        assert st["infos"] == ["SLTX-C:BANNER_OK"]

        # EVT_FASTBOOT_BOOT positive + negative
        boot_img_b = bytearray(0x1000)
        boot_img_b[0:8] = b"ANDROID!"
        struct.pack_into("<I", boot_img_b, 0x24, 0x800)  # page_size = 2048
        boot_img = bytes(boot_img_b)
        mu.mem_write(DL_VA, boot_img)
        mu.mem_write(ARGS_VA, struct.pack("<II", DL_VA, len(boot_img)))
        st["infos"].clear()
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 5, ARGS_VA) == 1
        assert st["infos"] == ["C-SLOT:FBBOOT_OK"]

        mu.mem_write(DL_VA, b"BADMAGIC" + b"\x00" * (0x1000 - 8))
        st["fails"].clear()
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 5, ARGS_VA) == 0
        assert st["fails"] == ["c-slot:bad-magic"]

        # EVT_ISSUE_TICKET: must read & write "lk" @ 0x4FC000 with valid CRC32!
        st["part_writes"].clear()
        st["infos"].clear()
        assert _call_arm(mu, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 6, 0) == 1
        assert len(st["part_writes"]) == 1
        w_part, w_off, w_data = st["part_writes"][0]
        assert w_part == cfg.work_part == "lk" and w_off == cfg.policy_off == 0x4FC000
        dec = decode_policy(w_data)
        assert dec["valid"] and dec["boot_ticket"] == 1, dec
        assert st["infos"] == ["C-SLOT:TICKET_OK"]

    # -------------------------------------------------------------------------
    # T2b: Write-guard wrappers over flash:/erase:/ultraflash:/oem ultraflash:
    # -------------------------------------------------------------------------
    guard_fns = _cmd_fns(mu, st)
    names_blob = b"lk2\x00preloader\x00preloader1\x00lk\x00boot\x00system\x00"
    mu.mem_write(ARGS_VA, names_blob)
    name_va = {}
    off_n = 0
    for nm in ("lk2", "preloader", "preloader1", "lk", "boot", "system"):
        name_va[nm] = ARGS_VA + off_n
        off_n += len(nm) + 1
    pfx_to_cmd = {
        "flash:": "cmd_flash",
        "erase:": "cmd_erase",
        "ultraflash:": "cmd_ultraflash",
        "oem ultraflash:": "cmd_ultraflash",
    }
    for pfx in ("flash:", "erase:", "ultraflash:", "oem ultraflash:"):
        gfn = guard_fns[pfx]
        for bad in ("lk2", "preloader", "preloader1"):
            st["fails"].clear()
            st["cmd_calls"].clear()
            _call_arm(mu, gfn, name_va[bad], DL_VA, 0x1000)
            assert st["fails"] == ["LKF: protected partition"], (pfx, bad, st["fails"])
            assert not st["cmd_calls"], f"{pfx} must NOT invoke stock handler for {bad}: {st['cmd_calls']}"
        for good in ("lk", "boot", "system"):
            st["fails"].clear()
            st["cmd_calls"].clear()
            _call_arm(mu, gfn, name_va[good], DL_VA, 0x1000)
            assert not st["fails"], (pfx, good, st["fails"])
            assert st["cmd_calls"] == [(pfx_to_cmd[pfx], good, DL_VA, 0x1000)], (pfx, good, st["cmd_calls"])

    # -------------------------------------------------------------------------
    # T2c: Upgraded `oem stg1` — USB SLTX hot-flash, POLICY update, remote dispatch
    # -------------------------------------------------------------------------
    def _stg1(uc, arg, dl_va=DL_VA, dl_sz=0):
        uc.mem_write(ARGS_VA + 0x300, arg + b"\x00")
        return _call_arm(uc, cfg.mirror_va + MIRROR_ENTRY_OEM_STG1, ARGS_VA + 0x300, dl_va, dl_sz)

    assert verify_slot_package(sltx_pkg, max_body=_y7s_cap())["valid"]
    body_len = struct.unpack_from("<I", sltx_pkg, 0x0C)[0]

    # Positive: `oem stg1 slot` verifies staged SLTX, flashes lk@sltx_off, hot-reloads + syncs cache
    st["part_writes"].clear(); st["syncs"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, sltx_pkg)
    _stg1(mu, b" slot", DL_VA, len(sltx_pkg))
    assert st["infos"] == ["LKF: sltx flashed+reloaded"] and st["okays"] == [""] and not st["fails"], (
        st["infos"], st["okays"], st["fails"])
    assert st["part_writes"] == [(cfg.work_part, cfg.sltx_off, sltx_pkg)], st["part_writes"]
    assert st["syncs"] == [(cfg.sltx_va, body_len)], st["syncs"]
    assert bytes(st["parts"][cfg.work_part][cfg.sltx_off : cfg.sltx_off + len(sltx_pkg)]) == sltx_pkg
    assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0)[0] == 1

    def _stage_fail(arg, payload, dl_sz=None):
        st["part_writes"].clear(); st["syncs"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
        mu.mem_write(DL_VA, payload)
        _stg1(mu, arg, DL_VA, len(payload) if dl_sz is None else dl_sz)
        assert st["fails"] == ["LKF: bad package"] and not st["part_writes"] and not st["okays"] and not st["syncs"], (
            arg, st["fails"], st["part_writes"], st["okays"])

    bad_body = bytearray(sltx_pkg); bad_body[-1] ^= 0x01
    _stage_fail(b" slot", bytes(bad_body))                  # body CRC32 mismatch
    _stage_fail(b" slot", sltx_pkg, len(sltx_pkg) - 1)      # truncated download size
    bad_magic = bytearray(sltx_pkg); bad_magic[0] ^= 0xFF
    _stage_fail(b" slot", bytes(bad_magic))                 # bad magic / hdr CRC32

    # Positive: `oem stg1 policy` updates 32 B POLICY (clearing FALLBACK_RO, keeping PRELOADER_RO)
    orig_pol = bytes(st["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32])
    new_flags = FLAG_SLOT_EXEC | FLAG_PRELOADER_RO
    pol_new = encode_policy(flags=new_flags, active_slot=0, boot_ticket=7)
    st["part_writes"].clear(); st["syncs"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, pol_new)
    _stg1(mu, b" policy", DL_VA, len(pol_new))
    assert st["infos"] == ["LKF: policy updated+reloaded"] and st["okays"] == [""] and not st["fails"]
    assert st["part_writes"] == [(cfg.work_part, cfg.policy_off, pol_new)]
    assert st["syncs"] == [(cfg.sltx_va, body_len)]
    ui_state_now = bytes(mu.mem_read(cfg.ui_state_va, 64))
    assert struct.unpack_from("<I", ui_state_now, 0x34)[0] == new_flags
    assert struct.unpack_from("<I", ui_state_now, 0)[0] == 1

    # Write guard honours POLICY bits: FALLBACK_RO cleared -> lk2 allowed; PRELOADER_RO set -> denied
    st["fails"].clear(); st["cmd_calls"].clear()
    _call_arm(mu, guard_fns["flash:"], name_va["lk2"], DL_VA, 0x1000)
    assert st["cmd_calls"] == [("cmd_flash", "lk2", DL_VA, 0x1000)] and not st["fails"]
    st["fails"].clear(); st["cmd_calls"].clear()
    _call_arm(mu, guard_fns["flash:"], name_va["preloader"], DL_VA, 0x1000)
    assert st["fails"] == ["LKF: protected partition"] and not st["cmd_calls"]

    # Negative: corrupt POLICY CRC32 / short download rejected without any write
    bad_pol = bytearray(pol_new); bad_pol[28] ^= 0x01
    _stage_fail(b" policy", bytes(bad_pol))
    _stage_fail(b" policy", pol_new, 31)

    # Valid POLICY with SLOT_EXEC cleared disables SLTX (written; reload reports sltx off)
    pol_off_exec = encode_policy(flags=0, active_slot=0, boot_ticket=7)
    st["part_writes"].clear(); st["syncs"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, pol_off_exec)
    _stg1(mu, b" policy", DL_VA, len(pol_off_exec))
    assert st["infos"] == ["LKF: policy saved, sltx off"] and st["okays"] == [""] and not st["fails"]
    assert st["part_writes"] == [(cfg.work_part, cfg.policy_off, pol_off_exec)]
    assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2
    # Fail-closed write guard: policy_flags == 0 denies lk2/preloader* but allows lk/boot
    for bad in ("lk2", "preloader"):
        st["fails"].clear()
        _call_arm(mu, guard_fns["flash:"], name_va[bad], DL_VA, 0x1000)
        assert st["fails"] == ["LKF: protected partition"], (bad, st["fails"])
    st["fails"].clear(); st["cmd_calls"].clear()
    _call_arm(mu, guard_fns["flash:"], name_va["boot"], DL_VA, 0x1000)
    assert st["cmd_calls"] == [("cmd_flash", "boot", DL_VA, 0x1000)] and not st["fails"]

    # Recovery: `oem stg1 policy` restores the original enabled POLICY while SLTX is disabled
    st["part_writes"].clear(); st["syncs"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, orig_pol)
    _stg1(mu, b" policy", DL_VA, len(orig_pol))
    assert st["infos"] == ["LKF: policy updated+reloaded"] and st["okays"] == [""] and not st["fails"]
    assert st["part_writes"] == [(cfg.work_part, cfg.policy_off, orig_pol)]
    assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0)[0] == 1

    # -------------------------------------------------------------------------
    # T2d: `oem stg1 assets` — lk2 AMBA v2 extension (gated by FLAG_FALLBACK_RO + CRC32)
    # -------------------------------------------------------------------------
    import zlib
    amba_payload = b"AMBA_DEMO_PAYLOAD_V2_" + bytes(range(64))
    amba_crc = zlib.crc32(amba_payload) & 0xFFFFFFFF
    amba_blob = struct.pack("<IIII", 0x41424D41, 2, len(amba_payload), amba_crc) + amba_payload
    st["parts"][cfg.fallback_part] = bytearray(0x10000)

    # Negative: refused while FLAG_FALLBACK_RO is active (orig_pol restored above)
    st["part_writes"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, amba_blob)
    _stg1(mu, b" assets", DL_VA, len(amba_blob))
    assert st["fails"] == ["LKF: protected partition"] and not st["part_writes"], (st["fails"], st["part_writes"])

    # Temporarily clear FLAG_FALLBACK_RO -> bad CRC32 still rejected
    pol_ext_ok = encode_policy(flags=FLAG_SLOT_EXEC | FLAG_PRELOADER_RO, active_slot=0, boot_ticket=0)
    mu.mem_write(DL_VA, pol_ext_ok)
    _stg1(mu, b" policy", DL_VA, len(pol_ext_ok))
    bad_amba = bytearray(amba_blob); bad_amba[-1] ^= 0x80
    _stage_fail(b" assets", bytes(bad_amba))

    # Positive: valid AMBA v2 written to lk2@0 and SlotUiExt.asset_state reset to 0
    mu.mem_write(cfg.slot_ext_va + 0x18, struct.pack("<I", 2))
    st["part_writes"].clear(); st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    mu.mem_write(DL_VA, amba_blob)
    _stg1(mu, b" assets", DL_VA, len(amba_blob))
    assert st["infos"] == ["LKF: assets flashed"] and st["okays"] == [""] and not st["fails"], (
        st["infos"], st["okays"], st["fails"]
    )
    assert st["part_writes"] == [(cfg.fallback_part, 0, amba_blob)], st["part_writes"]
    assert struct.unpack("<I", bytes(mu.mem_read(cfg.slot_ext_va + 0x18, 4)))[0] == 0

    # Restore FLAG_FALLBACK_RO immediately
    mu.mem_write(DL_VA, orig_pol)
    _stg1(mu, b" policy", DL_VA, len(orig_pol))

    # -------------------------------------------------------------------------
    # T2e: RAM `fastboot boot` — dynamic partition_read trampoline + AVB0/AVBf synthesis
    # -------------------------------------------------------------------------
    if full_c_slot and "boot" in guard_fns:
        boot_fn = guard_fns["boot"]
        pr_va = cfg.funcs["partition_read"] & ~1
        pr_orig8 = bytes(mu.mem_read(pr_va, 8))

        # Negative: bad magic leaves partition_read untouched and never calls cmd_continue
        st["fails"].clear(); st["cmd_continue_calls"].clear()
        mu.mem_write(DL_VA, b"BADMAGIC" + b"\x00" * 0xFF8)
        _call_arm(mu, boot_fn, 0, DL_VA, 0x1000)
        assert st["fails"] == ["c-slot:bad-magic"]
        assert not st["cmd_continue_calls"]
        assert bytes(mu.mem_read(pr_va, 8)) == pr_orig8

        # Positive: bare 4 KiB ANDROID! image -> installs dynamic trampoline, synthesizes AVB0+AVBf,
        # stops abl_ui (ui.loaded=2), and tail-calls cmd_continue!
        bare_boot = bytearray(0x1000)
        bare_boot[0:8] = b"ANDROID!"
        struct.pack_into("<I", bare_boot, 0x24, 0x800)  # page_size = 2048
        bare_boot[0x800:0x810] = b"KERNEL_RAM_BOOT!"
        mu.mem_write(DL_VA, bytes(bare_boot))
        st["infos"].clear(); st["fails"].clear(); st["syncs"].clear(); st["cmd_continue_calls"].clear()
        _call_arm(mu, boot_fn, 0, DL_VA, len(bare_boot))
        assert st["infos"] == ["C-SLOT:FBBOOT_OK"] and not st["fails"], (st["infos"], st["fails"])
        assert st["cmd_continue_calls"] == [("", DL_VA, len(bare_boot))], st["cmd_continue_calls"]
        assert struct.unpack_from("<I", bytes(mu.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2
        assert (pr_va & ~31, 64) in st["syncs"], st["syncs"]
        assert struct.unpack("<I", bytes(mu.mem_read(pr_va, 4)))[0] == 0xF000F8DF

        # Now invoke patched partition_read (in Thumb mode!) directly for:
        #  1) "boot" @ 0x0 (header + kernel bytes)
        #  2) "boot" @ 0x3FFE000 (synthesized AVB0 + AvbHashDescriptor)
        #  3) "boot" @ 0x3FFFFC0 (synthesized 64 B AVBf footer)
        #  4) "boot" @ 0x2000 (zero-padded gap)
        out_va = ARGS_VA + 0x400
        mu.mem_write(ARGS_VA + 0x380, b"boot\x00")
        rd1 = _call_arm(mu, pr_va | 1, ARGS_VA + 0x380, 0, 0, 0, stack_words=(out_va, 0x810))
        assert rd1 == 0x810, rd1
        got1 = bytes(mu.mem_read(out_va, 0x810))
        assert got1[0:8] == b"ANDROID!" and got1[0x800:0x810] == b"KERNEL_RAM_BOOT!"

        rd_gap = _call_arm(mu, pr_va | 1, ARGS_VA + 0x380, 0, 0x2000, 0, stack_words=(out_va, 0x40))
        assert rd_gap == 0x40 and bytes(mu.mem_read(out_va, 0x40)) == b"\x00" * 0x40

        rd_avb0 = _call_arm(mu, pr_va | 1, ARGS_VA + 0x380, 0, 0x3FFE000, 0, stack_words=(out_va, 0x1A8))
        assert rd_avb0 == 0x1A8, rd_avb0
        avb0_got = bytes(mu.mem_read(out_va, 0x1A8))
        assert avb0_got[0:4] == b"AVB0"
        assert struct.unpack_from(">I", avb0_got, 0x04)[0] == 1
        assert struct.unpack_from(">Q", avb0_got, 0x14)[0] == 0x100
        assert struct.unpack_from(">Q", avb0_got, 0x68)[0] == 0xA8
        assert struct.unpack_from(">Q", avb0_got, 0x100)[0] == 2       # AVB_DESCRIPTOR_TAG_HASH
        assert struct.unpack_from(">Q", avb0_got, 0x110)[0] == 0x1000  # image_size == dl_size
        assert avb0_got[0x118:0x11E] == b"sha256" and avb0_got[0x184:0x188] == b"boot"

        rd_avbf = _call_arm(mu, pr_va | 1, ARGS_VA + 0x380, 0, 0x3FFFFC0, 0, stack_words=(out_va, 0x40))
        assert rd_avbf == 0x40, rd_avbf
        avbf_got = bytes(mu.mem_read(out_va, 0x40))
        assert avbf_got[0:4] == b"AVBf"
        assert struct.unpack_from(">Q", avbf_got, 0x0C)[0] == 0x1000    # original_image_size
        assert struct.unpack_from(">Q", avbf_got, 0x14)[0] == 0x3FFE000 # vbmeta_offset
        assert struct.unpack_from(">Q", avbf_got, 0x1C)[0] == 0x1000    # vbmeta_size

        # Also verify compact AVBf relocation (image with AVBf at dl_size - 64 -> relocated to part_size - 64)
        mu.mem_write(cfg.ui_state_va, struct.pack("<I", 1))
        compact_boot = bytearray(0x2000)
        compact_boot[0:8] = b"ANDROID!"
        struct.pack_into("<I", compact_boot, 0x24, 0x800)
        compact_boot[0x1FC0:0x1FC4] = b"AVBf"
        compact_boot[0x1FC4:0x1FC8] = struct.pack(">I", 1)
        compact_boot[0x1FCC:0x1FD4] = struct.pack(">Q", 0x1800)
        mu.mem_write(DL_VA, bytes(compact_boot))
        st["infos"].clear(); st["fails"].clear(); st["cmd_continue_calls"].clear()
        _call_arm(mu, boot_fn, 0, DL_VA, len(compact_boot))
        assert st["infos"] == ["C-SLOT:FBBOOT_OK"] and not st["fails"]
        rd_c_avbf = _call_arm(mu, pr_va | 1, ARGS_VA + 0x380, 0, 0x3FFFFC0, 0, stack_words=(out_va, 0x40))
        assert rd_c_avbf == 0x40
        c_avbf_got = bytes(mu.mem_read(out_va, 0x40))
        assert c_avbf_got[0:4] == b"AVBf" and struct.unpack_from(">Q", c_avbf_got, 0x0C)[0] == 0x1800

        # Verify non-"boot" partition passes straight through displaced prologue to partition_read+8 (T=1)!
        pr_orig_tail = bytes(mu.mem_read(pr_va + 8, 8))
        # Thumb epilogue at pr_va+8: add sp, #0x14 (0xB005); movs r0, #0x42 (0x2042); pop.w {r4-r11, pc} (0xE8BD 0x8FF0)
        mu.mem_write(pr_va + 8, struct.pack("<HHHH", 0xB005, 0x2042, 0xE8BD, 0x8FF0))
        mu.mem_write(ARGS_VA + 0x390, b"vbmeta\x00")
        rd_pass = _call_arm(mu, pr_va | 1, ARGS_VA + 0x390, 0, 0x100, 0, stack_words=(out_va, 0x20))
        assert rd_pass == 0x42, f"non-boot passthrough failed: got 0x{rd_pass:x}"

        # Restore original partition_read stub & flush Unicorn TCG TB cache
        mu.mem_write(pr_va, pr_orig8)
        mu.mem_write(pr_va + 8, pr_orig_tail)
        try:
            mu.ctl_remove_cache(pr_va, pr_va + 32)
        except Exception:
            pass
        mu.mem_write(cfg.ram_boot_va, struct.pack("<I", 0))
        mu.mem_write(cfg.ui_state_va, struct.pack("<I", 1))
    # `oem stg1 remote <hex>` dispatches EVT_REMOTE_CMD (7) incl. expdb page pull
    st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    _stg1(mu, b" remote 1")
    assert st["infos"] == ["REMOTE:PONG_A32"] and st["okays"] == [""] and not st["fails"]
    st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    _stg1(mu, b" remote 0x100")
    assert st["infos"] and st["infos"][0].startswith("Y7S_EXPDB_RING_0x1200000_OK") and st["okays"] == [""] and not st["fails"]
    st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    _stg1(mu, b" remote 0X1")
    assert st["infos"] == ["REMOTE:PONG_A32"] and not st["fails"]
    for bad_arg in (b" remote", b" remote zz", b" remote 0x123456789", b" bogus"):
        st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
        _stg1(mu, bad_arg)
        assert st["fails"] == ["LKF: stg1 [slot|policy|assets|remote hex]"] and not st["okays"] and not st["infos"], (
            bad_arg, st["fails"], st["okays"], st["infos"])

    # Bare/whitespace-only args behave as legacy `oem stg1`
    st["infos"].clear(); st["okays"].clear(); st["fails"].clear()
    _stg1(mu, b"   ")
    assert st["infos"] == ["SLTX-C:A32_ALIVE"] and st["okays"] == [""] and not st["fails"]

    # Exercise mtk_halt and set_nonrst2 adapters directly via L1ApiTable (modes 0, 1, 2)
    st["halts"].clear()
    st["nonrst2"].clear()
    st["recovery"].clear()
    _call_arm(mu, api_words[15], 0, 0)
    _call_arm(mu, api_words[15], 1, 0)
    assert st["halts"] == [("poweroff", 0), ("reset", 1)], st["halts"]
    _call_arm(mu, api_words[16], 0)
    _call_arm(mu, api_words[16], 1)
    _call_arm(mu, api_words[16], 2)
    assert st["nonrst2"] == [0, 1, 0], st["nonrst2"]
    if "set_recovery_mode" in cfg.funcs:
        assert st["recovery"] == [0, 0, 1], st["recovery"]

    # -------------------------------------------------------------------------
    # T3: Negative control -- On-device bio_write guard refuses `lk2` & `preloader`
    # -------------------------------------------------------------------------
    st["part_writes"].clear()
    mu.mem_write(ARGS_VA, b"lk2\x00preloader\x00\x00\x00\x00\x00DATA")
    r_lk2 = _call_arm(mu, api_words[17], ARGS_VA, ARGS_VA + 16, 0, 0, stack_words=(4,))
    r_pl = _call_arm(mu, api_words[17], ARGS_VA + 4, ARGS_VA + 16, 0, 0, stack_words=(4,))
    assert r_lk2 == 0xFFFFFFFF and r_pl == 0xFFFFFFFF and not st["part_writes"], (hex(r_lk2), hex(r_pl), st["part_writes"])

    # -------------------------------------------------------------------------
    # T4: Negative control -- Safe image (FLAG_SLOT_EXEC=0) fails closed cleanly
    # -------------------------------------------------------------------------
    mu_safe, st_safe = _new_emu(forged_safe, use_real_fb_register=is_real_stock)
    assert _run_hook_site(mu_safe) == 0x1337
    assert len(st_safe["syncs"]) == 1  # Mirror synced, SLTX NOT synced
    assert struct.unpack_from("<I", bytes(mu_safe.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2
    assert not st_safe["infos"]
    assert not st_safe["threads_created"]
    if "g_menu_thread_created" in cfg.data:
        gm_safe = struct.unpack("<I", bytes(mu_safe.mem_read(cfg.data["g_menu_thread_created"], 4)))[0]
        assert gm_safe == 0, f"safe image must NOT suppress stock menu thread: {gm_safe}"
    # Negative control: stock video_printf, video_cls, and download usb_read BL MUST stay untouched when SLTX disabled
    if cfg.funcs.get("video_printf"):
        vp_va = cfg.funcs["video_printf"] & ~1
        assert struct.unpack("<I", bytes(mu_safe.mem_read(vp_va, 4)))[0] != 0x47702000, "safe mode mutated video_printf"
    if cfg.funcs.get("video_cls"):
        vc_va = cfg.funcs["video_cls"] & ~1
        assert struct.unpack("<I", bytes(mu_safe.mem_read(vc_va, 4)))[0] != 0x47702000, "safe mode mutated video_cls"
    if cfg.download_usb_read_call_bin is not None and len(cfg.download_usb_read_call_expect) == 4:
        ur_va = BASE + cfg.download_usb_read_call_bin
        assert bytes(mu_safe.mem_read(ur_va, 4)) == cfg.download_usb_read_call_expect, "safe mode mutated usb_read BL"
    # Write-guard wrappers are registered unconditionally (even when SLTX disabled)
    safe_cmd = _cmd_fns(mu_safe, st_safe)
    exp_safe_cmds = {"oem stg1", "flash:", "erase:", "ultraflash:", "oem ultraflash:", "boot"}
    if cfg.funcs.get("cmd_download"):
        exp_safe_cmds.add("download:")
    assert set(safe_cmd) == exp_safe_cmds, safe_cmd
    # Safe-mode negative: fastboot boot fails closed when POLICY=0 without touching partition_read
    st_safe["fails"].clear(); st_safe["cmd_continue_calls"].clear()
    _call_arm(mu_safe, safe_cmd["boot"], 0, DL_VA, 0x1000)
    assert st_safe["fails"] == ["LKF: bad package"] and not st_safe["cmd_continue_calls"], st_safe["fails"]
    mu_safe.mem_write(ARGS_VA, b"lk2\x00preloader\x00boot\x00")
    st_safe["fails"].clear(); st_safe["cmd_calls"].clear()
    _call_arm(mu_safe, safe_cmd["flash:"], ARGS_VA, DL_VA, 0x100)
    assert st_safe["fails"] == ["LKF: protected partition"] and not st_safe["cmd_calls"]
    _call_arm(mu_safe, safe_cmd["flash:"], ARGS_VA + 4, DL_VA, 0x100)
    assert st_safe["fails"] == ["LKF: protected partition", "LKF: protected partition"] and not st_safe["cmd_calls"]
    st_safe["fails"].clear(); st_safe["cmd_calls"].clear()
    _call_arm(mu_safe, safe_cmd["flash:"], ARGS_VA + 14, DL_VA, 0x100)
    assert st_safe["cmd_calls"] == [("cmd_flash", "boot", DL_VA, 0x100)] and not st_safe["fails"]
    _call_arm(mu_safe, cfg.mirror_va + MIRROR_ENTRY_OEM_STG1, 0, 0, 0)
    assert st_safe["infos"] == ["LKM0:ARM32_SAFE"] and st_safe["okays"] == [""]
    # Fail-closed logo hook: SLTX disabled -> stock vivo fastboot logo still drawn
    if cfg.fastboot_logo_call_bin is not None:
        logo_site = BASE + cfg.fastboot_logo_call_bin
        logo_target = BASE + cfg.fastboot_logo_target_bin
        mu_safe.mem_write(logo_target, THUMB_BX_LR)
        safe_logo_calls = []
        def _on_safe_logo(uc, addr, _sz, _ud):
            safe_logo_calls.append(addr)
        mu_safe.hook_add(UC_HOOK_CODE, _on_safe_logo, begin=logo_target, end=logo_target + 4)
        mu_safe.reg_write(UC_ARM_REG_SP, STACK_VA)
        mu_safe.reg_write(UC_ARM_REG_LR, logo_site + 4)
        mu_safe.reg_write(UC_ARM_REG_R0, 0x11112222)
        mu_safe.emu_start(logo_site | 1, logo_site + 4, count=10000)
        assert safe_logo_calls == [logo_target], f"safe image must fall back to stock logo: {safe_logo_calls}"
        assert mu_safe.reg_read(UC_ARM_REG_R0) == 0x11112222

    # -------------------------------------------------------------------------
    # T5: Negative control -- Corrupt POLICY CRC32 fails closed
    # -------------------------------------------------------------------------
    bad_pol = bytearray(forged_slot)
    bad_pol[cfg.policy_off + 0x10] ^= 0x01
    mu_bp, st_bp = _new_emu(bytes(bad_pol))
    assert _run_hook_site(mu_bp) == 0x1337
    assert len(st_bp["syncs"]) == 1 and not st_bp["infos"]
    assert struct.unpack_from("<I", bytes(mu_bp.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2

    # -------------------------------------------------------------------------
    # T6: Negative control -- Corrupt SLTX header CRC32 & body CRC32 fail closed
    # -------------------------------------------------------------------------
    bad_sh = bytearray(forged_slot)
    bad_sh[cfg.sltx_off + 0x18] ^= 0x80
    mu_sh, st_sh = _new_emu(bytes(bad_sh))
    assert _run_hook_site(mu_sh) == 0x1337
    assert len(st_sh["syncs"]) == 1 and not st_sh["infos"]
    assert struct.unpack_from("<I", bytes(mu_sh.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2

    bad_sb = bytearray(forged_slot)
    bad_sb[cfg.sltx_off + 32] ^= 0x01
    mu_sb, st_sb = _new_emu(bytes(bad_sb))
    assert _run_hook_site(mu_sb) == 0x1337
    assert len(st_sb["syncs"]) == 1 and not st_sb["infos"]
    assert struct.unpack_from("<I", bytes(mu_sb.mem_read(cfg.ui_state_va, 64)), 0)[0] == 2

    # -------------------------------------------------------------------------
    # T7: Negative control -- Corrupt Mirror magic in Stage-0 Bootstrap Stub -> stock fastboot_init
    # -------------------------------------------------------------------------
    bad_m = bytearray(forged_slot)
    bad_m[cfg.mirror_off] ^= 0xFF
    mu_bm, st_bm = _new_emu(bytes(bad_m))
    assert _run_hook_site(mu_bm, 0x51110000, 0x02000000) == 0x1337
    assert st_bm["fb_init_calls"] == [(0x51110000, 0x02000000)]
    assert not st_bm["syncs"] and not st_bm["registered"] and not st_bm["infos"]

    # -------------------------------------------------------------------------
    # T8: Fastboot logo hook — skips stock vivo logo when SLTX active, preserves r0-r3
    # -------------------------------------------------------------------------
    if cfg.fastboot_logo_call_bin is not None:
        mu_lg, st_lg = _new_emu(forged_slot, use_real_fb_register=is_real_stock)
        assert _run_hook_site(mu_lg) == 0x1337
        logo_site = BASE + cfg.fastboot_logo_call_bin
        logo_target = BASE + cfg.fastboot_logo_target_bin
        assert "g_menu_thread_created" in cfg.data
        gm_v = struct.unpack("<I", bytes(mu_lg.mem_read(cfg.data["g_menu_thread_created"], 4)))[0]
        assert gm_v == 1, gm_v
        mu_lg.mem_write(logo_target, THUMB_BX_LR)
        logo_calls = []
        def _on_logo(uc, addr, _sz, _ud):
            logo_calls.append(addr)
        mu_lg.hook_add(UC_HOOK_CODE, _on_logo, begin=logo_target, end=logo_target + 4)
        mu_lg.reg_write(UC_ARM_REG_SP, STACK_VA)
        mu_lg.reg_write(UC_ARM_REG_LR, logo_site + 4)
        mu_lg.reg_write(UC_ARM_REG_R0, 0x11112222)
        mu_lg.reg_write(UC_ARM_REG_R1, 0x33334444)
        mu_lg.reg_write(UC_ARM_REG_R2, 0x55556666)
        mu_lg.reg_write(UC_ARM_REG_R3, 0x77778888)
        mu_lg.emu_start(logo_site | 1, logo_site + 4, count=10000)
        assert not logo_calls, f"logo skip stub must NOT call stock vivo logo: {logo_calls}"
        assert mu_lg.reg_read(UC_ARM_REG_R0) == 0x11112222
        assert mu_lg.reg_read(UC_ARM_REG_R1) == 0x33334444
        assert mu_lg.reg_read(UC_ARM_REG_R2) == 0x55556666
        assert mu_lg.reg_read(UC_ARM_REG_R3) == 0x77778888
        # Negative: SLTX inactive (guard flag cleared) -> transparent stock logo fallback
        mu_lg.mem_write(cfg.data["g_menu_thread_created"], struct.pack("<I", 0))
        mu_lg.reg_write(UC_ARM_REG_SP, STACK_VA)
        mu_lg.reg_write(UC_ARM_REG_LR, logo_site + 4)
        mu_lg.reg_write(UC_ARM_REG_R0, 0x11112222)
        mu_lg.reg_write(UC_ARM_REG_R1, 0x33334444)
        mu_lg.emu_start(logo_site | 1, logo_site + 4, count=10000)
        assert logo_calls == [logo_target], f"expected stock logo fallback: {logo_calls}"
        assert mu_lg.reg_read(UC_ARM_REG_R0) == 0x11112222
        assert mu_lg.reg_read(UC_ARM_REG_R1) == 0x33334444

    # -------------------------------------------------------------------------
    # T9: Milestone B -- Deep Space Aurora (Ambient UI) via lk2 AMBA v2 + dual-theme fallback
    # -------------------------------------------------------------------------
    if full_c_slot:
        raw_amba = load_amba_v2_payload()
        amba_hdr = struct.pack("<4sIII", b"AMBA", 2, len(raw_amba), zlib.crc32(raw_amba) & 0xFFFFFFFF)
        amba_pkg = amba_hdr + raw_amba

        # 9a. Positive: valid AMBA v2 in lk2@0 -> SLTX-C:AMB_LOGO_OK, Deep Space Aurora pixels,
        #     interactive 5-page navigation, live POLICY toggle, and live theme switch to Classic ABL
        mu_a, st_a = _new_emu(forged_slot, use_real_fb_register=is_real_stock, lk2_bytes=amba_pkg, strict_align=False)
        assert _run_hook_site(mu_a) == 0x1337
        assert st_a["infos"] == ["SLTX-C:EARLY_INIT", "SLTX-C:AMB_LOGO_OK"], st_a["infos"]
        assert st_a["disp_updates"] == [(0, 0, 1080, 2340)], st_a["disp_updates"]
        st_a["infos"].clear()
        assert _call_arm(mu_a, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 7, 4) == 1
        assert st_a["infos"] == ["UI:AMBIENT_OK"], st_a["infos"]
        ext_state = struct.unpack_from("<I", bytes(mu_a.mem_read(cfg.slot_ext_va + 0x18, 4)), 0)[0]
        assert ext_state == 1, f"expected SlotUiExt.asset_state == 1, got {ext_state}"
        # Deep space base pixel at bottom corner (10, 2000) == 0xFF07090D
        px_space = struct.unpack("<I", bytes(mu_a.mem_read(FB_VA + (2000 * 1088 + 10) * 4, 4)))[0]
        assert px_space == 0xFF07090D, f"expected deep space 0xFF07090D, got 0x{px_space:08x}"
        # Top-left aurora glow at (240, 150) has elevated blue channel (> 0x40)
        px_glow = struct.unpack("<I", bytes(mu_a.mem_read(FB_VA + (150 * 1088 + 240) * 4, 4)))[0]
        assert (px_glow & 0xFF) > 0x40, f"expected aurora blue glow at (240,150), got 0x{px_glow:08x}"
        _dump_fb(mu_a, "amb_main")

        def _amb_press(key_code: int) -> int:
            st_a["keys"] = {1: 0, 2: 0, 3: 0, key_code: 1}
            rc_t = _call_arm(mu_a, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            st_a["keys"] = {1: 0, 2: 0, 3: 0}
            _call_arm(mu_a, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            return rc_t

        # Navigate Main (sel 0 -> 4) -> Power -> Page 1 (Tools & Settings)
        for _ in range(4):
            assert _amb_press(2) == 1
        assert _amb_press(3) == 1
        assert struct.unpack_from("<I", bytes(mu_a.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 1
        # Tools (sub_sel 0 -> 1 Boot Config) -> Power -> Page 2 (Boot Config)
        assert _amb_press(2) == 1
        assert _amb_press(3) == 1
        assert struct.unpack_from("<I", bytes(mu_a.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 2
        # Config row 1 = Auto Boot toggle -> Power flips FLAG_AUTO_BOOT in POLICY on `lk`
        assert _amb_press(2) == 1
        st_a["part_writes"].clear()
        assert _amb_press(3) == 1
        assert len(st_a["part_writes"]) == 1 and st_a["part_writes"][0][0] == cfg.work_part
        pol_after = decode_policy(bytes(st_a["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
        assert pol_after["valid"] and (pol_after["flags"] & FLAG_AUTO_BOOT) == (
            (DEFAULT_POLICY_FLAGS ^ FLAG_AUTO_BOOT) & FLAG_AUTO_BOOT
        ), pol_after
        # Return to Tools (Vol-Up -> row 0 -> Power), then sub_sel 1 -> 3 (Theme) -> Power switches to Classic ABL!
        assert _amb_press(1) == 1
        assert _amb_press(3) == 1
        assert struct.unpack_from("<I", bytes(mu_a.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 1
        assert _amb_press(2) == 1
        assert _amb_press(2) == 1
        st_a["infos"].clear()
        assert _amb_press(3) == 1
        assert st_a["infos"] == ["SLTX-C:THEME_CLASSIC", "SLTX-C:LOGO_OK"], st_a["infos"]
        st_a["infos"].clear()
        assert _call_arm(mu_a, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 7, 4) == 1
        assert st_a["infos"] == ["UI:CLASSIC_OK"], st_a["infos"]
        pol_theme = decode_policy(bytes(st_a["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
        assert pol_theme["valid"] and (pol_theme["flags"] & FLAG_UI_CLASSIC) != 0, pol_theme

        # 9b. Negative: 1-bit corrupt AMBA v2 CRC32 in lk2@0 -> fail-closed to Classic ABL
        bad_amba = bytearray(amba_pkg)
        bad_amba[64] ^= 0x01
        mu_ac, st_ac = _new_emu(forged_slot, use_real_fb_register=is_real_stock, lk2_bytes=bytes(bad_amba))
        assert _run_hook_site(mu_ac) == 0x1337
        assert st_ac["infos"] == ["SLTX-C:EARLY_INIT", "SLTX-C:LOGO_OK"], st_ac["infos"]
        # The ambient core records a STAGE CODE on failure (0x22..0x29: hook / bio_open /
        # header read / magic-version-len / memalign / body read / CRC / directory), not the
        # bare 2 this test used to expect. A corrupted body byte must land in that range
        # (CRC stage = 0x28) and the UI must fall back to Classic ABL.
        _st = struct.unpack_from("<I", bytes(mu_ac.mem_read(cfg.slot_ext_va + 0x18, 4)), 0)[0]
        assert 0x22 <= _st <= 0x29, f"asset_state={_st:#x} is not a failure stage code"
        assert st_ac["infos"] == ["SLTX-C:EARLY_INIT", "SLTX-C:LOGO_OK"], st_ac["infos"]

        # 9c. Negative: POLICY_FLAG_UI_CLASSIC forces Classic ABL even with valid AMBA v2 in lk2@0
        classic_slot = bytearray(forged_slot)
        classic_pol = encode_policy(flags=DEFAULT_POLICY_FLAGS | FLAG_UI_CLASSIC, active_slot=0, boot_ticket=0)
        classic_slot[cfg.policy_off : cfg.policy_off + 32] = classic_pol
        mu_cl, st_cl = _new_emu(
            bytes(classic_slot), use_real_fb_register=is_real_stock, lk2_bytes=amba_pkg, strict_align=False
        )
        assert _run_hook_site(mu_cl) == 0x1337
        assert st_cl["infos"] == ["SLTX-C:EARLY_INIT", "SLTX-C:LOGO_OK"], st_cl["infos"]
        assert struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.slot_ext_va + 0x18, 4)), 0)[0] == 0

        # 9d. Classic ABL 5th carousel item 'Boot Config' + POLICY toggle + live Switch to Modern UI
        def _cl_press(uc: Uc, st_ref: dict, kc: int) -> int:
            st_ref["keys"] = {1: 0, 2: 0, 3: 0, kc: 1}
            rc = _call_arm(uc, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            st_ref["keys"] = {1: 0, 2: 0, 3: 0}
            _call_arm(uc, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            return rc

        assert _cl_press(mu_cl, st_cl, 1) == 1  # Vol-Up wraps sel 0 -> 4 (Boot Config, amber)
        assert struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 4)[0] == 4
        assert _cl_press(mu_cl, st_cl, 3) == 1  # Power opens in-place Boot Config (dlg_open == 2)
        assert struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 8)[0] == 2
        _dump_fb(mu_cl, "abl_config")

        # Toggle row 0 (AUTO_BOOT) ON and verify persisted CRC32 POLICY
        assert _cl_press(mu_cl, st_cl, 3) == 1
        pol_cl1 = decode_policy(bytes(st_cl["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
        assert pol_cl1["valid"] and (pol_cl1["flags"] & FLAG_AUTO_BOOT) != 0, pol_cl1

        # Navigate down 8 rows (0 -> 8 'Switch to Modern UI') and press Power -> live Deep Space Aurora!
        for _ in range(8):
            assert _cl_press(mu_cl, st_cl, 2) == 1
        st_cl["infos"].clear()
        assert _cl_press(mu_cl, st_cl, 3) == 1
        pol_cl2 = decode_policy(bytes(st_cl["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
        assert pol_cl2["valid"] and (pol_cl2["flags"] & FLAG_UI_CLASSIC) == 0, pol_cl2
        assert "SLTX-C:THEME_MODERN" in st_cl["infos"] and "SLTX-C:AMB_LOGO_OK" in st_cl["infos"], st_cl["infos"]
        assert (struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 0x1C)[0] & 0xF) == 2

        # Negative: Switch to Modern UI when AMBA v2 is absent -> clears bit10, stays safely in Classic ABL
        mu_nm, st_nm = _new_emu(
            bytes(classic_slot), use_real_fb_register=is_real_stock, lk2_bytes=None, strict_align=False
        )
        assert _run_hook_site(mu_nm) == 0x1337
        assert _cl_press(mu_nm, st_nm, 1) == 1  # sel 0 -> 4 (Boot Config)
        assert _cl_press(mu_nm, st_nm, 3) == 1  # open Boot Config
        for _ in range(8):
            assert _cl_press(mu_nm, st_nm, 2) == 1
        st_nm["infos"].clear()
        assert _cl_press(mu_nm, st_nm, 3) == 1
        assert "SLTX-C:THEME_MODERN" in st_nm["infos"] and "SLTX-C:AMB_LOGO_OK" not in st_nm["infos"]
        assert (struct.unpack_from("<I", bytes(mu_nm.mem_read(cfg.ui_state_va, 64)), 0x1C)[0] & 0x20000000) != 0

        # 9e. AMOLED Burn-In Protection: 60s ultra-dim drifting AOD + 10s disjoint shift + anti-mispress wake
        def _fb_lit_stats(uc: Uc) -> tuple[int, int, int, int, int, int]:
            """Return (lit_count, min_x, min_y, max_x, max_y, max_luma) across 1080x2340 FB (stride 1088)."""
            raw_fb = bytes(uc.mem_read(FB_VA, 1088 * 2340 * 4))
            lit = 0
            min_x, min_y, max_x, max_y, max_ch = 1080, 2340, -1, -1, 0
            # Fast scan via row bytes: pure black row is b"\x00\x00\x00\xff" * 1080
            black_row = b"\x00\x00\x00\xff" * 1080
            row_stride = 1088 * 4
            for y in range(2340):
                base = y * row_stride
                row = raw_fb[base : base + 1080 * 4]
                if row == black_row:
                    continue
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
                for x in range(1080):
                    o = x * 4
                    b, g, r = row[o], row[o + 1], row[o + 2]
                    if b or g or r:
                        lit += 1
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        m = b if b >= g else g
                        if r > m:
                            m = r
                        if m > max_ch:
                            max_ch = m
            return lit, min_x, min_y, max_x, max_y, max_ch

        def _idle_ticks(uc: Uc, st_ref: dict, n: int) -> None:
            st_ref["keys"] = {1: 0, 2: 0, 3: 0}
            for _ in range(n):
                assert _call_arm(uc, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va) == 0

        # 9e-1. Deep Space Aurora 50s Pre-AOD Dim Warning (no compounding) + 60s Drifting AOD + wake
        assert _cl_press(mu_cl, st_cl, 1) == 1  # sel 0 -> 4 (Tools)
        assert _cl_press(mu_cl, st_cl, 3) == 1  # open Tools (ui_screen=1, sub_sel=0)
        assert _cl_press(mu_cl, st_cl, 2) == 1  # sub_sel 0 -> 1
        assert struct.unpack_from("<II", bytes(mu_cl.mem_read(cfg.slot_ext_va + 0x24, 8)), 0) == (1, 1)
        fb_before_predim = bytes(mu_cl.mem_read(FB_VA, 1088 * 2340 * 4))
        top_before = fb_before_predim[0 : 1088 * 400 * 4]
        # Note: _cl_press already executed 1 release tick (idle_ticks=1); run 1665 more -> 1666 (still full brightness)
        st_cl["disp_updates"].clear()
        _idle_ticks(mu_cl, st_cl, 1665)
        assert not st_cl["disp_updates"], st_cl["disp_updates"]
        # Tick 1667 (50.0 s) -> enters pre-dim ONCE (~0.38x) + warm-amber 10s toast
        _idle_ticks(mu_cl, st_cl, 1)
        assert len(st_cl["disp_updates"]) == 1, st_cl["disp_updates"]
        fb_pd10 = bytes(mu_cl.mem_read(FB_VA, 1088 * 2340 * 4))
        top_pd10 = fb_pd10[0 : 1088 * 400 * 4]
        assert top_pd10 != top_before, "50s pre-dim must dim framebuffer"
        _dump_fb(mu_cl, "predim_aurora_10s")
        # Advance 167 ticks (~55.0 s -> 5s countdown): top band MUST stay bit-identical (zero compounding!)
        _idle_ticks(mu_cl, st_cl, 167)
        fb_pd5 = bytes(mu_cl.mem_read(FB_VA, 1088 * 2340 * 4))
        assert fb_pd5[0 : 1088 * 400 * 4] == top_pd10, "pre-dim compounded dimming on countdown tick!"
        assert fb_pd5[1088 * 2100 * 4 :] != fb_pd10[1088 * 2100 * 4 :], "bottom toast countdown did not update!"
        # Advance 165 more ticks -> 1999 (still pre-dim, AOD not yet entered)
        _idle_ticks(mu_cl, st_cl, 165)
        d_pre = struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_pre & 0x10000000) == 0 and (d_pre & 0x08000000) != 0 and ((d_pre >> 4) & 0xFFF) == 1999, hex(d_pre)
        # Tick 2000 (60.0 s) -> enters ultra-dim AOD at grid pos 0
        _idle_ticks(mu_cl, st_cl, 1)
        d_aod0 = struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_aod0 & 0x10000000) != 0 and ((d_aod0 >> 16) & 0xF) == 0, hex(d_aod0)
        # REMOTE_CMD_UI_STATE must still report UI:AMBIENT_OK while AOD is active
        st_cl["infos"].clear()
        assert _call_arm(mu_cl, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 7, 4) == 1
        assert st_cl["infos"] == ["UI:AMBIENT_OK"], st_cl["infos"]
        lit0, x0a, y0a, x0b, y0b, max_ch0 = _fb_lit_stats(mu_cl)
        assert 500 < lit0 < (1080 * 2340) // 100, f"AOD lit pixels out of >99% black budget: {lit0}"
        assert max_ch0 <= 0x70, f"AOD pixels too bright for burn-in saver: max_ch={max_ch0:#x}"
        _dump_fb(mu_cl, "aod_ambient_p0")
        # 333 more ticks (10.0 s) -> drifts to grid pos 1 with ZERO vertical overlap
        _idle_ticks(mu_cl, st_cl, 333)
        d_aod1 = struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_aod1 & 0x10000000) != 0 and ((d_aod1 >> 16) & 0xF) == 1, hex(d_aod1)
        lit1, x1a, y1a, x1b, y1b, _ = _fb_lit_stats(mu_cl)
        assert 500 < lit1 < (1080 * 2340) // 100, lit1
        assert y1a > y0b or y1b < y0a, f"AOD drift overlapped vertically: ({y0a}..{y0b}) vs ({y1a}..{y1b})"
        assert x1a != x0a, f"AOD drift did not shift horizontally: {x0a} vs {x1a}"
        _dump_fb(mu_cl, "aod_ambient_p1")
        # Anti-mispress wake: press Power -> restores 100% exact Tools (sub_sel=1) WITHOUT opening Boot Config!
        assert _cl_press(mu_cl, st_cl, 3) == 1
        d_wake = struct.unpack_from("<I", bytes(mu_cl.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_wake & 0x18000000) == 0, hex(d_wake)
        assert struct.unpack_from("<II", bytes(mu_cl.mem_read(cfg.slot_ext_va + 0x24, 8)), 0) == (1, 1)
        assert bytes(mu_cl.mem_read(FB_VA, 1088 * 2340 * 4)) == fb_before_predim, "wake did not restore 100% exact FB"

        # 9e-2. Classic ABL 50s Pre-AOD Dim + wake + 60s AOD: enter from Boot Config (dlg_open=2, dlg_choice=8)
        fb_cl_orig = bytes(mu_nm.mem_read(FB_VA, 1088 * 2340 * 4))
        _idle_ticks(mu_nm, st_nm, 1666)  # +1 release tick -> 1667 (50.0s Classic pre-dim!)
        d_cpd = struct.unpack_from("<I", bytes(mu_nm.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_cpd & 0x08000000) != 0 and (d_cpd & 0x10000000) == 0, hex(d_cpd)
        fb_cpd10 = bytes(mu_nm.mem_read(FB_VA, 1088 * 2340 * 4))
        _dump_fb(mu_nm, "predim_classic_10s")
        # Anti-mispress wake from Classic pre-dim via Power: restores 100% FB & keeps (dlg_open=2, dlg_choice=8)
        st_nm["infos"].clear()
        assert _cl_press(mu_nm, st_nm, 3) == 1
        assert "SLTX-C:THEME_MODERN" not in st_nm["infos"], st_nm["infos"]
        assert bytes(mu_nm.mem_read(FB_VA, 1088 * 2340 * 4)) == fb_cl_orig, "Classic pre-dim wake did not restore 100% FB"
        # Fast-forward idle_ticks via 1999 real ticks -> Classic 60s AOD + 10s drift + anti-mispress wake
        _idle_ticks(mu_nm, st_nm, 1999)
        d_caod0 = struct.unpack_from("<I", bytes(mu_nm.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_caod0 & 0x10000000) != 0 and ((d_caod0 >> 16) & 0xF) == 0, hex(d_caod0)
        clit0, cx0a, cy0a, cx0b, cy0b, cmax0 = _fb_lit_stats(mu_nm)
        assert 400 < clit0 < (1080 * 2340) // 100 and cmax0 <= 0x60, (clit0, hex(cmax0))
        _dump_fb(mu_nm, "aod_classic_p0")
        _idle_ticks(mu_nm, st_nm, 333)
        d_caod1 = struct.unpack_from("<I", bytes(mu_nm.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_caod1 & 0x10000000) != 0 and ((d_caod1 >> 16) & 0xF) == 1, hex(d_caod1)
        _, cx1a, cy1a, cx1b, cy1b, _ = _fb_lit_stats(mu_nm)
        assert cy1a > cy0b or cy1b < cy0a, f"Classic AOD drift overlapped: ({cy0a}..{cy0b}) vs ({cy1a}..{cy1b})"
        # Anti-mispress wake via Power: clears AOD, preserves Boot Config (dlg_open=2, dlg_choice=8), no action fired
        st_nm["infos"].clear()
        assert _cl_press(mu_nm, st_nm, 3) == 1
        d_cwake = struct.unpack_from("<I", bytes(mu_nm.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
        assert (d_cwake & 0x18000000) == 0, hex(d_cwake)
        assert "SLTX-C:THEME_MODERN" not in st_nm["infos"], st_nm["infos"]
        _, _, dlg_o, dlg_c = struct.unpack_from("<4I", bytes(mu_nm.mem_read(cfg.ui_state_va, 16)), 0)
        assert (dlg_o, dlg_c) == (2, 8), (dlg_o, dlg_c)

        # 9e-4. FLAG_AOD_DISABLE (bit11) Burn-in Saver OFF toggle in Classic Boot Config -> stays always-on past 60s
        assert _cl_press(mu_nm, st_nm, 1) == 1  # row 8 -> row 7 (BURN_IN_SAVER)
        assert _cl_press(mu_nm, st_nm, 3) == 1  # toggle BURN_IN_SAVER OFF (sets bit11=1)
        pol_aod_off = decode_policy(bytes(st_nm["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
        assert pol_aod_off["valid"] and (pol_aod_off["flags"] & FLAG_AOD_DISABLE) != 0, pol_aod_off
        fb_aod_off = bytes(mu_nm.mem_read(FB_VA, 1088 * 2340 * 4))
        st_nm["disp_updates"].clear()
        _idle_ticks(mu_nm, st_nm, 2200)  # >66s idle
        assert not st_nm["disp_updates"], f"AOD fired despite FLAG_AOD_DISABLE=1: {st_nm['disp_updates']}"
        assert bytes(mu_nm.mem_read(FB_VA, 1088 * 2340 * 4)) == fb_aod_off

        # 9f. Non-reset direct boot handoff screens: START (CONTINUE) + fastboot boot (RAM BOOT 1/2 & 2/2)
        # Aurora START -> CONTINUE handoff card + boot_ticket + mtk_halt(reset)
        mu_ho, st_ho = _new_emu(forged_slot, use_real_fb_register=is_real_stock, lk2_bytes=amba_pkg, strict_align=False)
        assert _run_hook_site(mu_ho) == 0x1337
        st_ho["disp_updates"].clear(); st_ho["halts"].clear()
        assert _cl_press(mu_ho, st_ho, 3) == 1  # sel=0 (START) -> opens confirm modal
        assert _cl_press(mu_ho, st_ho, 2) == 1  # sel=1 (Confirm)
        st_ho["disp_updates"].clear(); st_ho["halts"].clear()
        assert _cl_press(mu_ho, st_ho, 3) == 1  # executes START -> draws CONTINUE handoff + mtk_halt(1, 0)
        assert len(st_ho["disp_updates"]) >= 1 and ("reset", 1) in st_ho["halts"], (
            st_ho["disp_updates"], st_ho["halts"]
        )
        _dump_fb(mu_ho, "handoff_aurora_continue")
        # fastboot boot ANDROID! -> draws 2-stage RAM BOOT handoff (1/2 before staging, 2/2 before cmd_continue)
        ho_cmds = _cmd_fns(mu_ho, st_ho)
        ho_boot = bytearray(0x2000)
        ho_boot[0:8] = b"ANDROID!"
        struct.pack_into("<I", ho_boot, 0x24, 0x800)
        mu_ho.mem_write(DL_VA, bytes(ho_boot))
        st_ho["disp_updates"].clear(); st_ho["cmd_continue_calls"].clear(); st_ho["infos"].clear()
        _call_arm(mu_ho, ho_cmds["boot"], 0, DL_VA, len(ho_boot))
        assert st_ho["infos"] == ["C-SLOT:FBBOOT_OK"] and len(st_ho["cmd_continue_calls"]) == 1
        assert len(st_ho["disp_updates"]) == 2, f"expected 2 handoff disp_updates (1/2 & 2/2), got {st_ho['disp_updates']}"
        _dump_fb(mu_ho, "handoff_aurora_ramboot")

        # 9g. TASK-22: Stock video_printf/video_cls suppression + Themed Bottom USB/Flash Status Bar
        #     (Aurora + Classic ABL: 4 states, 2 MiB chunked >=150ms throttle, partial disp_update,
        #      fail-closed write-guard denial telemetry, AOD wake/freeze, and 4s + key auto-clear)
        for theme_tag, use_classic in (("aurora", False), ("classic", True)):
            slot_img = bytes(classic_slot) if use_classic else forged_slot
            mu_u, st_u = _new_emu(
                slot_img,
                use_real_fb_register=is_real_stock,
                lk2_bytes=amba_pkg if not use_classic else None,
                strict_align=False,
            )
            assert _run_hook_site(mu_u) == 0x1337
            u_cmds = _cmd_fns(mu_u, st_u)
            fb_base_u = bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4))
            exp_rect = (24, 2340 - 384, 1080 - 48, 132) if use_classic else (52, 2340 - 332, 1080 - 104, 166)

            # 1) Stock video_printf & video_cls are dynamically muted in RAM -> 0 framebuffer pixels changed
            if cfg.funcs.get("video_printf"):
                mu_u.mem_write(ARGS_VA + 0x500, b"USB Transferring...\n\x00")
                assert _call_arm(mu_u, cfg.funcs["video_printf"], ARGS_VA + 0x500) == 0
            if cfg.funcs.get("video_cls"):
                assert _call_arm(mu_u, cfg.funcs["video_cls"]) == 0
            assert bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4)) == fb_base_u, f"{theme_tag}: video_* smeared FB!"

            # 2) Chunked 2 MiB usb_read via real patched Thumb-2 BLX + >=150 ms UI redraw throttle
            if cfg.download_usb_read_call_bin is not None:
                ur_site = BASE + cfg.download_usb_read_call_bin
                st_u["usb_read_calls"].clear()
                st_u["disp_updates"].clear()
                st_u["now_ms"] = 10000
                st_u["usb_read_ms_per_chunk"] = 50  # 5 chunks @ 50ms -> redraws only at 150ms (chunk 3), NOT 50/100/200!
                mu_u.reg_write(UC_ARM_REG_SP, STACK_VA - 0x40)
                mu_u.reg_write(UC_ARM_REG_LR, SENTINEL)
                mu_u.reg_write(UC_ARM_REG_R0, DL_VA)
                mu_u.reg_write(UC_ARM_REG_R1, 10 * 1024 * 1024)  # 10 MiB = 5 x 2 MiB
                mu_u.emu_start(ur_site | 1, ur_site + 4, count=250_000_000)
                assert mu_u.reg_read(UC_ARM_REG_R0) == 10 * 1024 * 1024
                assert len(st_u["usb_read_calls"]) == 5 and all(sz == 0x200000 for _, sz in st_u["usb_read_calls"]), (
                    st_u["usb_read_calls"]
                )
                # Chunks 1..4: elapsed 50 (<150), 100 (<150), 150 (>=150 -> emit #1!), 200 (50<150); chunk 5 finishes
                assert len(st_u["disp_updates"]) == 1 and st_u["disp_updates"][0] == exp_rect, (
                    theme_tag, st_u["disp_updates"], exp_rect
                )

            # Render a realistic ~64% Downloading snapshot (28 MiB / 44 MiB @ 1.2s -> ~23.3 MB/s)
            mu_u.mem_write(
                ARGS_VA + 0x520,
                struct.pack("<IIIIII24s", 0x53425355, 1, 28 * 1024 * 1024, 44 * 1024 * 1024, 1200, 0, b""),
            )
            st_u["disp_updates"].clear()
            assert _call_arm(mu_u, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 8, ARGS_VA + 0x520) == 1
            assert st_u["disp_updates"] == [exp_rect], (theme_tag, st_u["disp_updates"])
            assert bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4)) != fb_base_u
            _dump_fb(mu_u, f"usb_{theme_tag}_downloading")

            # Verify active USB_OP_DOWNLOADING freezes AOD idle counter at 0 (even if seeded near 2000!)
            d_seed = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            mu_u.mem_write(cfg.ui_state_va + 0x1C, struct.pack("<I", (d_seed & ~0xFFF0) | (1995 << 4)))
            st_u["disp_updates"].clear()
            _idle_ticks(mu_u, st_u, 20)
            d_hold = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            assert (d_hold & 0x1800FFF0) == 0 and not st_u["disp_updates"], (theme_tag, hex(d_hold), st_u["disp_updates"])

            # 3) Flashing + Flash Complete via real fn_guard_flash("boot", 64 MiB)
            mu_u.mem_write(ARGS_VA + 0x560, b"boot\x00userdata\x00lk2\x00preloader\x00")
            st_u["now_ms"] = 20000
            st_u["disp_updates"].clear()
            st_u["cmd_calls"].clear()
            flashing_fb_captured = []

            def _on_flash_mid(uc_cb, cname, carg, _r1, _r2):
                if cname == "cmd_flash" and carg == "boot":
                    flashing_fb_captured.append(bytes(uc_cb.mem_read(FB_VA, 1088 * 2340 * 4)))
                    _dump_fb(uc_cb, f"usb_{theme_tag}_flashing")
                    st_u["now_ms"] += 2400  # 2.4 s flash duration -> ~26.7 MB/s

            st_u["on_cmd_flash"] = _on_flash_mid
            _call_arm(mu_u, u_cmds["flash:"], ARGS_VA + 0x560, DL_VA, 64 * 1024 * 1024)
            st_u["on_cmd_flash"] = None
            assert len(flashing_fb_captured) == 1 and flashing_fb_captured[0] != fb_base_u
            assert st_u["disp_updates"] == [exp_rect, exp_rect], (theme_tag, st_u["disp_updates"])
            fb_flash_ok = bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4))
            assert fb_flash_ok != flashing_fb_captured[0] and fb_flash_ok != fb_base_u
            _dump_fb(mu_u, f"usb_{theme_tag}_flash_ok")

            # Terminal state auto-clears cleanly after ~4 s (133 ticks @ 30 ms) and restores exact base FB
            st_u["disp_updates"].clear()
            _idle_ticks(mu_u, st_u, 132)
            assert not st_u["disp_updates"], f"{theme_tag}: cleared too early at tick 132"
            _idle_ticks(mu_u, st_u, 1)
            assert st_u["disp_updates"] == [exp_rect], (theme_tag, st_u["disp_updates"])
            assert bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4)) == fb_base_u, f"{theme_tag}: auto-clear left residue!"

            # 4) Fail-closed write-guard denial (`lk2` -> FALLBACK_RO) renders red alert + fastboot_fail
            st_u["fails"].clear(); st_u["cmd_calls"].clear(); st_u["disp_updates"].clear()
            _call_arm(mu_u, u_cmds["flash:"], ARGS_VA + 0x560 + 14, DL_VA, 0x10000)  # "lk2"
            assert st_u["fails"] == ["LKF: protected partition"] and not st_u["cmd_calls"]
            assert st_u["disp_updates"] == [exp_rect], (theme_tag, st_u["disp_updates"])
            assert bytes(mu_u.mem_read(FB_VA, 1088 * 2340 * 4)) != fb_base_u
            _dump_fb(mu_u, f"usb_{theme_tag}_denied")

            # Next key press clears terminal status bar cleanly
            assert _cl_press(mu_u, st_u, 2) == 1
            d_clr = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            assert (d_clr & 0x03000000) == 0, (theme_tag, hex(d_clr))

            # 5) AOD wake on USB activity: enter 60s AOD -> EVT_USB_STATUS wakes to 100% brightness + draws bar!
            d_pre_aod = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            mu_u.mem_write(cfg.ui_state_va + 0x1C, struct.pack("<I", (d_pre_aod & ~0xFFF0) | (1998 << 4)))
            _idle_ticks(mu_u, st_u, 2)
            d_in_aod = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            assert (d_in_aod & 0x10000000) != 0, (theme_tag, hex(d_in_aod))
            st_u["disp_updates"].clear()
            assert _call_arm(mu_u, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 8, ARGS_VA + 0x520) == 1
            d_after_wake = struct.unpack_from("<I", bytes(mu_u.mem_read(cfg.ui_state_va, 64)), 0x1C)[0]
            assert (d_after_wake & 0x18000000) == 0 and (d_after_wake & 0x01000000) != 0, (theme_tag, hex(d_after_wake))
            assert (0, 0, 1080, 2340) in st_u["disp_updates"] and exp_rect in st_u["disp_updates"], (
                theme_tag, st_u["disp_updates"]
            )

        # 9h. Deep Space Aurora 60 FPS Micro-Animations & Push/Pop Page Transitions:
        #     (1) Focus pill smooth slide + local dirty rect + clean stop + pixel-exact settle
        #     (2) Mid-flight keypress interruption & smooth redirect without stale pixels
        #     (3) Wrap-around cross-fade (row 4 -> 0)
        #     (4) Modal pop-in scale + Cancel<->Confirm pill slide & blue<->amber morph
        #     (5) Main <-> Tools <-> Boot Config Push/Pop horizontal page transitions (AMB_ANIM_PAGE_X)
        #     (6) Boot Config cross-card focus + iOS switch knob glide + ARMv7 SCTLR.A=1 strict alignment
        #     (7) Real-clock 60 FPS burst-loop multi-frame verification inside a single EVT_FASTBOOT_TICK
        mu_an, st_an = _new_emu(forged_slot, use_real_fb_register=is_real_stock, lk2_bytes=amba_pkg, strict_align=False)
        assert _run_hook_site(mu_an) == 0x1337
        st_an["now_ms"] = 50000

        # Optional offline demo capture: LK_FORGE_Y7S_VIDEO=<dir> dumps every 9h tick as a scaled
        # video frame (real-stock pass only) for assembling walkthrough MP4s of the animations.
        video_dir = os.environ.get("LK_FORGE_Y7S_VIDEO", "").strip()
        video_ctr = [0]

        def _an_video_frame() -> None:
            if not video_dir or fb_dump_tag != "real":
                return
            from PIL import Image
            vd = Path(video_dir)
            vd.mkdir(parents=True, exist_ok=True)
            raw = bytes(mu_an.mem_read(FB_VA, 1088 * 2340 * 4))
            img = Image.frombuffer("RGBA", (1080, 2340), raw, "raw", "BGRA", 1088 * 4, 1).resize((540, 1170))
            img.save(vd / f"frame_{video_ctr[0]:04d}.png")
            video_ctr[0] += 1

        _an_video_frame()  # settled main screen right after the logo hook

        def _an_tick(key_code: int = 0, dt_ms: int = 30) -> int:
            st_an["now_ms"] += dt_ms
            st_an["keys"] = {1: 0, 2: 0, 3: 0}
            if key_code:
                st_an["keys"][key_code] = 1
            rc = _call_arm(mu_an, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            _an_video_frame()
            return rc

        def _an_px(x: int, y: int) -> int:
            return struct.unpack("<I", bytes(mu_an.mem_read(FB_VA + (y * 1088 + x) * 4, 4)))[0]

        def _an_rgb(px: int) -> tuple[int, int, int]:
            return ((px >> 16) & 0xFF, (px >> 8) & 0xFF, px & 0xFF)

        def _an_settle(max_ticks: int = 10, dt_ms: int = 30) -> None:
            for _ in range(max_ticks):
                _an_tick(0, dt_ms)

        # (1) Main focus pill smooth slide: row 0 -> row 1
        #     Before slide: inter-row gap (x=540, y=730) is dark sheet #0F141F
        assert _an_px(540, 730) == 0xFF0F141F, hex(_an_px(540, 730))
        st_an["disp_updates"].clear()
        assert _an_tick(2, 30) == 1  # press Vol-Down -> lead frame (t=18ms)
        assert len(st_an["disp_updates"]) == 1, st_an["disp_updates"]
        ux, uy, uw, uh = st_an["disp_updates"][0]
        assert uw < 1080 and uh <= 460, f"expected local dirty rect for focus slide, got {st_an['disp_updates'][0]}"
        _an_tick(0, 30)  # release + t=36ms mid-flight frame
        r_m, g_m, b_m = _an_rgb(_an_px(540, 730))
        assert b_m > 0x90 and b_m > r_m + 0x50, f"expected sliding blue pill across gap y=730, got RGB=({r_m},{g_m},{b_m})"
        _dump_fb(mu_an, "anim_focus_mid")
        _an_settle(8)  # settle past 180ms
        st_an["disp_updates"].clear()
        _an_tick(0, 30)
        assert not st_an["disp_updates"], f"animation failed to stop cleanly after settle: {st_an['disp_updates']}"
        # Settled: row 0 pill area dark (#0F141F), gap y=730 dark, row 1 pill area electric blue
        assert _an_px(540, 560) == 0xFF0F141F, hex(_an_px(540, 560))
        assert _an_px(540, 730) == 0xFF0F141F, hex(_an_px(540, 730))
        assert _an_rgb(_an_px(540, 800))[2] > 0xA0, hex(_an_px(540, 800))

        # (2) Mid-flight keypress interruption: row 1 -> 2, interrupted at t=48ms -> redirected to row 3
        assert _an_tick(2, 30) == 1  # sel 1 -> 2 (lead)
        _an_tick(0, 30)              # release + mid-flight (t=48ms)
        assert _an_tick(2, 30) == 1  # interrupt mid-flight: sel 2 -> 3
        _an_settle(8)
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.ui_state_va + 4, 4)), 0)[0] == 3
        # Zero stale blue pixels left on row 1 (y=800) or row 2 (y=1012); row 3 (y=1224) is full blue
        assert _an_px(540, 800) == 0xFF0F141F, f"stale pixel on row 1 after redirect: 0x{_an_px(540, 800):08x}"
        assert _an_px(540, 1012) == 0xFF0F141F, f"stale pixel on row 2 after redirect: 0x{_an_px(540, 1012):08x}"
        assert _an_rgb(_an_px(540, 1224))[2] > 0xA0, hex(_an_px(540, 1224))

        # (3) Wrap-around cross-fade: row 3 -> 4 (settle), then row 4 -> 0 wrap
        assert _an_tick(2, 30) == 1
        _an_settle(8)
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.ui_state_va + 4, 4)), 0)[0] == 4
        assert _an_tick(2, 30) == 1  # wrap 4 -> 0 (cross-fade lead)
        _an_tick(0, 30)              # t=36ms: BOTH row 4 (y=1436) and row 0 (y=560) partially lit
        b_r4 = _an_rgb(_an_px(540, 1436))[2]
        b_r0 = _an_rgb(_an_px(540, 560))[2]
        assert b_r4 > 0x28 and b_r0 > 0x38, f"expected wrap cross-fade on both rows, got b_r4={b_r4} b_r0={b_r0}"
        _an_settle(8)
        assert _an_px(540, 1436) == 0xFF0F141F, hex(_an_px(540, 1436))
        assert _an_rgb(_an_px(540, 560))[2] > 0xA0, hex(_an_px(540, 560))

        # (4) Modal pop-in scale + Cancel<->Confirm button pill slide & blue<->amber color morph
        st_an["disp_updates"].clear()
        assert _an_tick(3, 30) == 1  # Power on sel=0 -> opens Modal (AMB_ANIM_MODAL_IN, full flush on frame 0)
        assert (0, 0, 1080, 2340) in st_an["disp_updates"], st_an["disp_updates"]
        st_an["disp_updates"].clear()
        _an_tick(0, 30)              # release + pop-in t=48ms -> local modal rect with width < 752
        assert len(st_an["disp_updates"]) == 1 and st_an["disp_updates"][0][2] < 752, st_an["disp_updates"]
        _dump_fb(mu_an, "anim_modal_in_mid")
        _an_settle(9)
        # Switch Cancel (blue) -> Confirm (amber): AMB_ANIM_MODAL_BTN
        st_an["disp_updates"].clear()
        assert _an_tick(2, 30) == 1  # Vol-Down -> Cancel -> Confirm (lead)
        assert st_an["disp_updates"] == [(212, 1090, 656, 214)], st_an["disp_updates"]
        _an_tick(0, 30)              # t=36ms mid-flight: inter-button gap y=1196 has morphed pill color
        rm, gm, bm = _an_rgb(_an_px(300, 1196))
        assert rm > 0x38 and bm > 0x45, f"expected blue<->amber morphed pill at gap y=1196, got RGB=({rm},{gm},{bm})"
        _dump_fb(mu_an, "anim_modal_btn_mid")
        _an_settle(8)
        # Settled on Confirm (choice=1): lower button warm amber (R > B + 0x60), upper Cancel dark glass
        rc, gc, bc = _an_rgb(_an_px(300, 1254))
        assert rc > 0xB0 and rc > bc + 0x60, f"expected warm amber Confirm button, got RGB=({rc},{gc},{bc})"
        assert _an_rgb(_an_px(300, 1140))[2] < 0x50, hex(_an_px(300, 1140))
        # Return to Cancel & close modal cleanly
        assert _an_tick(1, 30) == 1
        _an_settle(8)
        assert _an_tick(3, 30) == 1  # Cancel closes modal -> Main
        _an_tick(0, 30)
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 0

        # (5) Main -> Tools -> Boot Config Push (AMB_ANIM_PAGE_X) + content-band dirty rect + settle
        assert _an_tick(1, 30) == 1  # Main wrap 0 -> 4 (Tools & Settings)
        _an_settle(8)
        st_an["disp_updates"].clear()
        assert _an_tick(3, 30) == 1  # Enter Tools -> Push (+1) lead frame
        assert len(st_an["disp_updates"]) == 1, st_an["disp_updates"]
        px, py, pw, ph = st_an["disp_updates"][0]
        assert (px, py, pw) == (0, 128, 1080) and ph < 2340, f"expected content-band Push flush, got {st_an['disp_updates'][0]}"
        _an_tick(0, 30)              # mid-flight Push slide (dx > 0)
        _dump_fb(mu_an, "anim_page_push_mid")
        _an_settle(4, 60)            # settle past 220ms (coarse 60 ms ticks: 6+4*60=246ms)
        st_an["disp_updates"].clear()
        _an_tick(0, 30)
        assert not st_an["disp_updates"], f"page Push failed to stop cleanly: {st_an['disp_updates']}"
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 1
        assert _an_tick(2, 30) == 1  # Tools row 0 -> 1 (Boot Config)
        _an_settle(8)
        assert _an_tick(3, 30) == 1  # Enter Boot Config (row 0 = Back, Push +1)
        _an_settle(4, 60)
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 2

        # Attach ARMv7 SCTLR.A=1 strict alignment hook over LK + Heap (covers AmbAnimRt + scratch_fb!)
        def _on_anim_align(uc: Uc, access: int, address: int, size: int, _value: int, _ud: Any) -> None:
            if size in (2, 4, 8) and (address & (size - 1)) != 0:
                pc = uc.reg_read(UC_ARM_REG_PC)
                lr = uc.reg_read(UC_ARM_REG_LR)
                rw = "WRITE" if access == UC_MEM_WRITE else "READ"
                raise AssertionError(
                    f"ARMv7 SCTLR.A=1 alignment fault in micro-animation ({rw}): "
                    f"size={size} addr=0x{address:08x} pc=0x{pc:08x} lr=0x{lr:08x}"
                )

        h_al1 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=BASE, end=BASE + MEM_SIZE)
        h_al2 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=HEAP_BASE, end=HEAP_BASE + HEAP_MEM_SIZE)
        try:
            # Cross-card focus 0 (Back card) -> 1 (Card 1: Auto Boot) under strict alignment
            assert _an_tick(2, 30) == 1
            _an_tick(0, 30)  # mid-flight cross-card under strict alignment
        finally:
            mu_an.hook_del(h_al1)
            mu_an.hook_del(h_al2)
        _an_settle(6)

        # Toggle Auto Boot (row 1, cy = 530 + 73 = 603, switch xr = 990: OFF knob x=928, ON knob x=968)
        st_an["part_writes"].clear()
        st_an["disp_updates"].clear()
        h_al3 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=BASE, end=BASE + MEM_SIZE)
        h_al4 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=HEAP_BASE, end=HEAP_BASE + HEAP_MEM_SIZE)
        try:
            assert _an_tick(3, 30) == 1  # Power toggles Auto Boot -> AMB_ANIM_SWITCH_CFG lead
            assert len(st_an["part_writes"]) == 1 and len(st_an["disp_updates"]) == 1
            assert st_an["disp_updates"][0][3] <= 148, st_an["disp_updates"]
            _an_tick(0, 30)              # t=48ms mid-flight switch knob glide under strict alignment
        finally:
            mu_an.hook_del(h_al3)
            mu_an.hook_del(h_al4)
        # Mid-flight knob: check bright pixels (>0xC0) across track [920..976] at cy=603 have centroid strictly between 932 and 964
        bright_xs = [x for x in range(918, 978) if min(_an_rgb(_an_px(x, 603))) > 0xB8]
        assert bright_xs, "missing switch knob pixels at cy=603 during mid-flight glide"
        knob_cx = sum(bright_xs) / len(bright_xs)
        assert 932.0 < knob_cx < 966.0, f"expected mid-flight switch knob between 932..966, got cx={knob_cx:.1f}"
        _dump_fb(mu_an, "anim_switch_mid")
        _an_settle(8)
        # Settled ON: knob centroid near x=968 and track left x=924 is vibrant emerald green
        bright_on = [x for x in range(918, 982) if min(_an_rgb(_an_px(x, 603))) > 0xD0]
        assert bright_on and sum(bright_on) / len(bright_on) > 962.0, bright_on
        rt_on, gt_on, bt_on = _an_rgb(_an_px(924, 603))
        assert gt_on > 0xB0 and gt_on > rt_on + 0x50, f"expected emerald ON track at x=924, got RGB=({rt_on},{gt_on},{bt_on})"

        # Pop back: Boot Config -> Tools (-1) under SCTLR.A=1 strict alignment
        assert _an_tick(1, 30) == 1  # Config row 1 -> 0 (Back)
        _an_settle(8)
        st_an["disp_updates"].clear()
        h_al5 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=BASE, end=BASE + MEM_SIZE)
        h_al6 = mu_an.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, _on_anim_align, begin=HEAP_BASE, end=HEAP_BASE + HEAP_MEM_SIZE)
        try:
            assert _an_tick(3, 30) == 1  # Power on Back -> Pop (-1) lead frame under strict alignment
            assert len(st_an["disp_updates"]) == 1 and st_an["disp_updates"][0][:3] == (0, 128, 1080), st_an["disp_updates"]
        finally:
            mu_an.hook_del(h_al5)
            mu_an.hook_del(h_al6)
        _an_tick(0, 30)              # mid-flight Pop slide (dx < 0)
        _an_settle(4, 60)
        assert struct.unpack_from("<I", bytes(mu_an.mem_read(cfg.slot_ext_va + 0x24, 4)), 0)[0] == 1

        # (7) Real-clock 60 FPS burst-loop verification: when current_time advances during disp_update,
        #     a single EVT_FASTBOOT_TICK drives the full 60 Hz animation (>= 8 frames) to completion.
        st_an["tick_on_disp_ms"] = 16
        st_an["disp_updates"].clear()
        assert _an_tick(2, 16) == 1  # Tools row 1 -> 2 with live 16 ms clock progression
        st_an["tick_on_disp_ms"] = 0
        assert len(st_an["disp_updates"]) >= 8, (
            f"expected 60 FPS burst loop to render >=8 frames in one tick, got {len(st_an['disp_updates'])}"
        )
        # Next idle tick must emit 0 disp_updates (burst already settled cleanly)
        st_an["disp_updates"].clear()
        _an_tick(0, 30)
        assert not st_an["disp_updates"], f"burst loop did not settle cleanly: {st_an['disp_updates']}"

    # ---- T10: Milestone A2 Early-Boot Smart Fastboot Gate + Ticket + Orange Skip + Splash Overlay ----
    if cfg.boot_linux_call_bin is not None:
        early_site = BASE + cfg.boot_linux_call_bin
        orange_va = cfg.funcs.get("orange_state_warning", 0) & ~1
        g_bm_va = cfg.data.get("g_boot_mode", 0)

        def _run_early_site(uc: Uc) -> None:
            uc.reg_write(UC_ARM_REG_SP, STACK_VA)
            uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
            uc.reg_write(UC_ARM_REG_R4, 0xCAFEBABE)
            uc.emu_start(early_site | 1, early_site + 4, count=80_000_000)
            pc = uc.reg_read(UC_ARM_REG_PC)
            assert pc == early_site + 4, f"early boot hook did not return (pc={pc:#x}, expected={early_site + 4:#x})"
            assert uc.reg_read(UC_ARM_REG_R4) == 0xCAFEBABE, "callee-saved r4 clobbered in early boot hook"

        # 10a. Fail-closed Smart Fastboot Gate:
        #   - corrupt POLICY -> enters fastboot (*g_boot_mode = 0x63, boot_linux NOT called)
        #   - valid POLICY with AUTO_BOOT=0 & ticket=0 -> enters fastboot
        bad_pol_img = bytearray(forged_slot)
        bad_pol_img[cfg.policy_off : cfg.policy_off + 4] = b"BAD!"
        mu_e0, st_e0 = _new_emu(bytes(bad_pol_img), use_real_fb_register=is_real_stock)
        _run_early_site(mu_e0)
        assert not st_e0["boot_linux_calls"], st_e0["boot_linux_calls"]
        if g_bm_va:
            assert struct.unpack("<I", bytes(mu_e0.mem_read(g_bm_va, 4)))[0] == 0x63

        mu_e1, st_e1 = _new_emu(forged_slot, use_real_fb_register=is_real_stock)
        _run_early_site(mu_e1)
        assert not st_e1["boot_linux_calls"], st_e1["boot_linux_calls"]
        if g_bm_va:
            assert struct.unpack("<I", bytes(mu_e1.mem_read(g_bm_va, 4)))[0] == 0x63

        # 10b. Even with FLAG_AUTO_BOOT=1:
        #   - Vol-Down pressed -> physical panic override -> enters fastboot
        #   - boot_reason == 3 (BR_WDT) -> crash catch -> enters fastboot
        #   - boot_reason == 4 (BR_WDT_BY_PASS_PWK, SW reboot) -> ALLOWS boot!
        auto_img = bytearray(forged_slot)
        auto_img[cfg.policy_off : cfg.policy_off + 32] = encode_policy(
            flags=DEFAULT_POLICY_FLAGS | FLAG_AUTO_BOOT, active_slot=0, boot_ticket=0
        )
        mu_vd, st_vd = _new_emu(bytes(auto_img), use_real_fb_register=is_real_stock)
        st_vd["keys"] = {1: 0, 2: 1, 3: 0}
        _run_early_site(mu_vd)
        assert not st_vd["boot_linux_calls"]

        mu_wdt, st_wdt = _new_emu(bytes(auto_img), use_real_fb_register=is_real_stock)
        mu_wdt.mem_write(BOOT_ARG_OBJ + 0x58C8, struct.pack("<I", 3))  # BR_WDT
        _run_early_site(mu_wdt)
        assert not st_wdt["boot_linux_calls"]

        mu_sw, st_sw = _new_emu(bytes(auto_img), use_real_fb_register=is_real_stock)
        mu_sw.mem_write(BOOT_ARG_OBJ + 0x58C8, struct.pack("<I", 4))  # SW reboot (must NOT false-trap!)
        if g_bm_va:
            mu_sw.mem_write(g_bm_va, struct.pack("<I", 2))  # RECOVERY_BOOT
        # Pre-paint a synthetic white vivo-style splash backdrop + center brand square to verify center preservation
        center_px_va = FB_VA + (1170 * 1088 + 540) * 4
        mu_sw.mem_write(center_px_va, struct.pack("<I", 0xFF112233))
        _run_early_site(mu_sw)
        assert st_sw["boot_linux_calls"] == [1], st_sw["boot_linux_calls"]
        if orange_va:
            assert bytes(mu_sw.mem_read(orange_va, 4)) == b"\x00\x20\x70\x47"
        assert struct.unpack("<I", bytes(mu_sw.mem_read(center_px_va, 4)))[0] == 0xFF112233

        # 10c. Channel A one-shot boot_ticket=2 (AUTO_BOOT=0) with real AMBA v2 in lk2@0:
        #   consumes ticket 2 -> 1 (valid IEEE CRC32 persisted), skips Orange State, renders
        #   Lock Badge + ONE-SHOT TICKET pill + LK-FORGE brand lockup over simulated OEM splash,
        #   flushes via mt_disp_update, and tail-calls boot_linux_from_storage!
        if full_c_slot:
            amba_e = amba_pkg
            tkt_img = bytearray(forged_slot)
            tkt_img[cfg.policy_off : cfg.policy_off + 32] = encode_policy(
                flags=DEFAULT_POLICY_FLAGS, active_slot=0, boot_ticket=2
            )
            mu_tk, st_tk = _new_emu(
                bytes(tkt_img), use_real_fb_register=is_real_stock, lk2_bytes=amba_e, strict_align=False
            )
            # Fill simulated OEM boot splash (pure black + center blue vivo badge at y=1080..1260)
            center_row = struct.pack("<I", 0xFF2563EB) * 280
            for yy in range(1110, 1230):
                mu_tk.mem_write(FB_VA + (yy * 1088 + 400) * 4, center_row)
            _run_early_site(mu_tk)
            assert st_tk["boot_linux_calls"] == [1], st_tk["boot_linux_calls"]
            pol_tk = decode_policy(bytes(st_tk["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
            assert pol_tk["valid"] and pol_tk["boot_ticket"] == 1, pol_tk
            if orange_va:
                assert bytes(mu_tk.mem_read(orange_va, 4)) == b"\x00\x20\x70\x47"
            assert st_tk["disp_updates"] == [(0, 0, 1080, 2340)], st_tk["disp_updates"]
            assert "SLTX-C:BANNER_OK" in st_tk["infos"], st_tk["infos"]
            # Verify center stock logo pixel untouched while top lock badge & bottom lockup painted
            assert struct.unpack("<I", bytes(mu_tk.mem_read(FB_VA + (1170 * 1088 + 540) * 4, 4)))[0] == 0xFF2563EB
            assert struct.unpack("<I", bytes(mu_tk.mem_read(FB_VA + (132 * 1088 + 540) * 4, 4)))[0] != 0
            assert struct.unpack("<I", bytes(mu_tk.mem_read(FB_VA + (2190 * 1088 + 540) * 4, 4)))[0] != 0
            _dump_fb(mu_tk, "early_splash_ticket")

            # 10d. UI Boot Android action issues one-shot boot_ticket (0 -> 1) before mtk_halt(1, 0)
            mu_bt, st_bt = _new_emu(forged_slot, use_real_fb_register=is_real_stock, lk2_bytes=amba_e, strict_align=False)
            assert _run_hook_site(mu_bt) == 0x1337
            def _bt_press(kc: int) -> None:
                st_bt["keys"] = {1: 0, 2: 0, 3: 0, kc: 1}
                _call_arm(mu_bt, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
                st_bt["keys"] = {1: 0, 2: 0, 3: 0}
                _call_arm(mu_bt, cfg.mirror_va + MIRROR_ENTRY_DISPATCH, 3, cfg.slot_ext_va)
            _bt_press(3)  # open modal for sel=0 (Boot Android)
            _bt_press(2)  # switch modal choice Cancel(0) -> Confirm(1)
            _bt_press(3)  # confirm -> issues boot_ticket + set_nonrst2(0) + mtk_halt(1, 0)
            pol_bt = decode_policy(bytes(st_bt["parts"][cfg.work_part][cfg.policy_off : cfg.policy_off + 32]))
            assert pol_bt["valid"] and pol_bt["boot_ticket"] == 1, pol_bt
            assert st_bt["nonrst2"] == [0] and st_bt["halts"] == [("reset", 1)], (st_bt["nonrst2"], st_bt["halts"])

        # 10e. Negative control: SLOT_EXEC=0 & AUTO_BOOT=1 -> allows boot WITHOUT patching Orange State
        #      and WITHOUT touching framebuffer!
        noslot_img = bytearray(forged_slot)
        noslot_img[cfg.policy_off : cfg.policy_off + 32] = encode_policy(
            flags=FLAG_AUTO_BOOT, active_slot=0, boot_ticket=0
        )
        mu_ns, st_ns = _new_emu(bytes(noslot_img), use_real_fb_register=is_real_stock)
        orig_orange = bytes(mu_ns.mem_read(orange_va, 4)) if orange_va else b""
        _run_early_site(mu_ns)
        assert st_ns["boot_linux_calls"] == [1], st_ns["boot_linux_calls"]
        if orange_va:
            assert bytes(mu_ns.mem_read(orange_va, 4)) == orig_orange, "SLOT_EXEC=0 must NOT patch orange_state_warning"
        assert not st_ns["disp_updates"], f"SLOT_EXEC=0 must NOT touch display: {st_ns['disp_updates']}"

    print(f"[PASS] {label}: T1..T10 ARM32 Unicorn positive + fail-closed negative controls OK")


def _find_y7s_stock(cli_stock: str | None) -> Path | None:
    if cli_stock:
        p = Path(cli_stock)
        return p if p.is_file() else None
    for k in ("LK_FORGE_Y7S_STOCK_IMG",):
        env_p = os.environ.get(k)
        if env_p and Path(env_p).is_file():
            return Path(env_p)
    env_file = ROOT / ".env.local"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "LK_FORGE_Y7S_STOCK_IMG":
                cand = Path(v.strip().strip('"').strip("'"))
                if cand.is_file():
                    return cand
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unicorn ARM32 verification for vivo Y7s (MT6768 non-A/B lk1)")
    ap.add_argument("--profile", default=str(PROFILE_Y7S))
    ap.add_argument("--stock", default=None, help="Optional real local Y7s stock lk.bin (or env LK_FORGE_Y7S_STOCK_IMG)")
    a = ap.parse_args(argv)

    prof_path = Path(a.profile)
    prof = load_profile(prof_path)
    sp = load_slot_policy(prof_path)
    assert sp["mode"] == "non_ab_lk2" and sp["work"] == "lk" and sp["fallback"] == "lk2" and sp["auto_fallback"] is False
    def _y7s_cap() -> int:
        """SLTX body cap for the emulator only: the profile keeps the format default so the
        product bytes stay identical, while the real window is sltx_off..sltx_max_end."""
        cap = cfg.sltx_max_body
        if cap <= 0x10000 and cfg.sltx_max_end > cfg.sltx_off:
            cap = cfg.sltx_max_end - cfg.sltx_off
        return cap

    cfg = Arm32MirrorConfig.from_profile(prof)

    # Profile fail-closed negative control: missing required symbol must raise Arm32MirrorConfigError
    bad_prof = copy.deepcopy(prof)
    bad_prof["sym"] = [s for s in bad_prof["sym"] if s.get("name") != "partition_read"]
    try:
        Arm32MirrorConfig.from_profile(bad_prof)
        raise AssertionError("expected Arm32MirrorConfigError when partition_read is missing")
    except Arm32MirrorConfigError as exc:
        assert "partition_read" in str(exc)

    # 1. Self-contained synthetic ARM32 Unicorn verification (always runs in CI)
    synth_stock = _make_synthetic_stock(cfg, prof)
    ks_sltx = _build_keystone_arm32_sltx(cfg)
    assert verify_slot_package(ks_sltx, max_body=_y7s_cap())["valid"]

    synth_safe, decl_safe, _ = build_arm32_lk_image(
        synth_stock, prof, sltx_pkg=None, policy_flags=0, verify_sha256=False
    )
    synth_slot_ks, decl_ks, _ = build_arm32_lk_image(
        synth_stock, prof, sltx_pkg=ks_sltx, policy_flags=DEFAULT_POLICY_FLAGS, verify_sha256=False
    )
    _check_diff_gate(synth_stock, synth_safe, decl_safe, "synth-safe")
    _check_diff_gate(synth_stock, synth_slot_ks, decl_ks, "synth-keystone-slot")
    _run_unicorn_suite(
        cfg,
        synth_slot_ks,
        synth_safe,
        ks_sltx,
        is_real_stock=False,
        full_c_slot=False,
        label="EMU_ARM32_Y7S (synthetic + Keystone SLTX)",
    )

    clang_sltx: bytes | None = None
    if _have_llvm():
        clang_sltx = _build_clang_arm32_sltx(cfg)
        synth_slot_c, decl_c, _ = build_arm32_lk_image(
            synth_stock, prof, sltx_pkg=clang_sltx, policy_flags=DEFAULT_POLICY_FLAGS, verify_sha256=False
        )
        _check_diff_gate(synth_stock, synth_slot_c, decl_c, "synth-clang-slot")
        _run_unicorn_suite(
            cfg,
            synth_slot_c,
            synth_safe,
            clang_sltx,
            is_real_stock=False,
            full_c_slot=True,
            label="EMU_ARM32_Y7S (synthetic + clang ARMv7 slot_universal.c)",
        )
    else:
        print("[INFO] LLVM clang/lld not found on PATH; clang slot_universal.c sub-check skipped (Keystone SLTX verified)")

    # 2. Optional real-byte stock Y7s lk.bin verification (when LK_FORGE_Y7S_STOCK_IMG or --stock is provided)
    stock_path = _find_y7s_stock(a.stock)
    if stock_path is None:
        print("[SKIP] Real-byte Y7s stock lk.bin gate (set LK_FORGE_Y7S_STOCK_IMG or pass --stock)")
    else:
        real_stock = stock_path.read_bytes()
        real_sltx = clang_sltx if clang_sltx is not None else ks_sltx
        real_safe, r_decl_safe, _ = build_arm32_lk_image(
            real_stock, prof, sltx_pkg=None, policy_flags=0, verify_sha256=True
        )
        real_slot, r_decl_slot, _ = build_arm32_lk_image(
            real_stock, prof, sltx_pkg=real_sltx, policy_flags=DEFAULT_POLICY_FLAGS, verify_sha256=True
        )
        _check_diff_gate(real_stock, real_safe, r_decl_safe, "real-y7s-safe")
        _check_diff_gate(real_stock, real_slot, r_decl_slot, "real-y7s-slot")
        _run_unicorn_suite(
            cfg,
            real_slot,
            real_safe,
            real_sltx,
            is_real_stock=True,
            full_c_slot=(clang_sltx is not None),
            label="EMU_ARM32_Y7S (REAL stock lk.bin + stock fastboot_register + ARMv7 SLTX)",
        )

    print("EMU_ARM32_Y7S: ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
