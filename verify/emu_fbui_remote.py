#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify/emu_fbui_remote.py -- Unicorn check of EVT_REMOTE_CMD in pro/ambient slots."""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.layout import layout_from_profile
from core.profile_loader import feature_enabled, load_profile
from core.fbui_pro import build_fbui_pro_module
from core.fbui_ambient import build_fbui_ambient_module
from core.fbui_pro_parts.symbols import FbuiProSymbols

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm64_const import (
    UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
    UC_ARM64_REG_X4, UC_ARM64_REG_X19, UC_ARM64_REG_X28, UC_ARM64_REG_X30,
    UC_ARM64_REG_SP, UC_ARM64_REG_PC,
)

PROFILE = ROOT / "profiles/devices/oneplus/ace-5-ultra/fw/plc110-16.0.8.300.toml"
CODE_VA = 0xFFFF0000C0000000
CODE_SIZE = 0x20000
STACK_VA = 0xFFFF0000C1000000
STACK_SIZE = 0x100000
SENTINEL = 0xFFFF0000C2000000
API_VA = 0xFFFF0000C3000000
UI_VA = 0xFFFF0000C4000000
STUB_BASE = 0xFFFF0000C5000000
STUB_INFO = STUB_BASE
STUB_OPEN = STUB_BASE + 0x100
STUB_READ = STUB_BASE + 0x200
STUB_CLOSE = STUB_BASE + 0x300
STUB_WRITE = STUB_BASE + 0x400


def _read_cstr(uc, addr: int, max_len: int = 256) -> str:
    raw = bytes(uc.mem_read(addr, max_len))
    end = raw.find(b"\x00")
    if end >= 0:
        raw = raw[:end]
    return raw.decode("latin1", "replace")


def make_misc() -> bytes:
    h = bytearray(32)
    h[0:4] = b"_a\x00\x00"
    struct.pack_into("<I", h, 4, 0x42414342)  # BCAB
    h[0x0C], h[0x0E] = 0x66, 0x47
    struct.pack_into("<I", h, 0x1C, zlib.crc32(bytes(h[:28])) & 0xFFFFFFFF)
    return bytes(h)


def run_remote(body: bytes, cmd: int, *, misc: bytes | None = None, page_data: bytes | None = None, ui_drawn: int = 1):
    uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    uc.mem_map(CODE_VA, CODE_SIZE)
    uc.mem_write(CODE_VA, body)
    uc.mem_map(STACK_VA, STACK_SIZE)
    uc.mem_map(SENTINEL, 0x1000)
    uc.mem_write(SENTINEL, bytes.fromhex("c0035fd6"))
    uc.mem_map(API_VA, 0x1000)
    uc.mem_map(UI_VA, 0x1000)
    uc.mem_write(UI_VA + 0x1C, struct.pack("<I", ui_drawn))
    uc.mem_map(STUB_BASE, 0x1000)
    for off in (0, 0x100, 0x200, 0x300, 0x400):
        uc.mem_write(STUB_BASE + off, bytes.fromhex("c0035fd6"))
    api = bytearray(0x100)
    struct.pack_into("<Q", api, 0x08, STUB_INFO)
    struct.pack_into("<Q", api, 0x10, STUB_OPEN)
    struct.pack_into("<Q", api, 0x18, STUB_READ)
    struct.pack_into("<Q", api, 0x20, STUB_CLOSE)
    struct.pack_into("<Q", api, 0x88, STUB_WRITE)
    struct.pack_into("<Q", api, 0x98, UI_VA)
    uc.mem_write(API_VA, bytes(api))
    if misc is None:
        misc = make_misc()
    if page_data is None:
        page_data = b"HELLO\x00\x01" + bytes(range(57))
    st = {"infos": [], "opens": [], "reads": [], "writes": [], "returned": False}

    def ret(uc, value: int):
        uc.reg_write(UC_ARM64_REG_X0, value & 0xFFFFFFFFFFFFFFFF)
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    def hook(uc, address, size, _ud):
        if address == SENTINEL:
            st["returned"] = True
            uc.emu_stop()
            return
        if address == STUB_INFO:
            st["infos"].append(_read_cstr(uc, uc.reg_read(UC_ARM64_REG_X0)))
            ret(uc, 0)
            return
        if address == STUB_OPEN:
            name = _read_cstr(uc, uc.reg_read(UC_ARM64_REG_X0))
            st["opens"].append(name)
            ret(uc, 0x1001 if name == "misc" else (0x1002 if name == "expdb" else 0))
            return
        if address == STUB_READ:
            h = uc.reg_read(UC_ARM64_REG_X0)
            buf = uc.reg_read(UC_ARM64_REG_X1)
            off = uc.reg_read(UC_ARM64_REG_X2)
            ln = uc.reg_read(UC_ARM64_REG_X3)
            st["reads"].append((h, off, ln))
            if h == 0x1001 and off == 0x800 and ln == 32:
                uc.mem_write(buf, misc)
                ret(uc, 32)
            elif h == 0x1002:
                uc.mem_write(buf, page_data[:ln].ljust(ln, b"\x00"))
                ret(uc, ln)
            else:
                ret(uc, 0)
            return
        if address == STUB_CLOSE:
            ret(uc, 0)
            return
        if address == STUB_WRITE:
            h = uc.reg_read(UC_ARM64_REG_X0)
            buf = uc.reg_read(UC_ARM64_REG_X1)
            off = uc.reg_read(UC_ARM64_REG_X2)
            ln = uc.reg_read(UC_ARM64_REG_X3)
            st["writes"].append((h, off, ln, bytes(uc.mem_read(buf, ln))))
            ret(uc, ln)
            return

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.reg_write(UC_ARM64_REG_SP, STACK_VA + STACK_SIZE - 0x1000)
    uc.reg_write(UC_ARM64_REG_X30, SENTINEL)
    uc.reg_write(UC_ARM64_REG_X2, API_VA)
    uc.reg_write(UC_ARM64_REG_X3, 7)
    uc.reg_write(UC_ARM64_REG_X4, cmd)
    try:
        uc.emu_start(CODE_VA, 0, timeout=0, count=2000000)
    except Exception as exc:
        raise RuntimeError(f"remote unicorn error at PC=0x{uc.reg_read(UC_ARM64_REG_PC):X}: {exc}")
    st["w0"] = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
    return st


def main() -> int:
    prof = load_profile(PROFILE)
    lay = layout_from_profile(prof)
    syms = FbuiProSymbols.from_profile(PROFILE)
    ok = True

    def check(name: str, cond: bool, detail: str = ""):
        nonlocal ok
        ok = ok and cond
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}: {detail}")

    bodies = {
        "pro": build_fbui_pro_module(symbols=syms, policy_off=lay.policy_off, expdb_ring_off=lay.expdb_ring_off, expdb_ring_size=lay.expdb_ring_size, remote_cmd=feature_enabled(prof, "remote_cmd")),
        "ambient": build_fbui_ambient_module(symbols=syms, policy_off=lay.policy_off, expdb_ring_off=lay.expdb_ring_off, expdb_ring_size=lay.expdb_ring_size, remote_cmd=feature_enabled(prof, "remote_cmd")),
    }
    for label, body in bodies.items():
        r = run_remote(body, 1)
        check(f"{label} ping", r["returned"] and r["infos"] == ["REMOTE:PONG_A64"] and r["w0"] == 1, f"info={r['infos']} w0={r['w0']}")
        r = run_remote(body, 3)
        check(f"{label} status", r["returned"] and r["infos"] == ["REMOTE:STATUS_A64"] and r["w0"] == 1, f"info={r['infos']}")
        want_ui = "UI:AMBIENT_OK" if label == "ambient" else "UI:CLASSIC_OK"
        r = run_remote(body, 4)
        check(f"{label} ui_state", r["returned"] and r["infos"] == [want_ui] and r["w0"] == 1, f"info={r['infos']}")
        r = run_remote(body, 4, ui_drawn=0)
        check(f"{label} ui_none", r["returned"] and r["infos"] == ["UI:NONE"] and r["w0"] == 1, f"info={r['infos']}")
        r = run_remote(body, 2)
        wr = r["writes"][0] if r["writes"] else None
        misc_ok = False
        if wr:
            h, off, ln, data = wr
            misc_ok = (
                off == 0x800 and ln == 32 and data[0x0C] & 0x70 == 0x70
                and data[0x0E] & 0x70 == 0x70
                and struct.unpack_from("<I", data, 0x1C)[0] == zlib.crc32(data[:28]) & 0xFFFFFFFF
            )
        check(f"{label} reset_ab_retry", r["returned"] and r["w0"] == 1 and r["infos"] == ["TOOL:RETRY_RESET_OK"] and misc_ok, f"info={r['infos']} writes={len(r['writes'])}")
        r = run_remote(body, 0x103)
        pr = r["reads"][0] if r["reads"] else None
        expdb_ok = bool(pr and pr[0] == 0x1002 and pr[1] == lay.expdb_ring_off + 3 * 64)
        page_data = b"HELLO\x00\x01" + bytes(range(57))
        want_info = "".join(chr(c) if 32 <= c < 127 else "." for c in page_data)
        check(f"{label} expdb paging", r["returned"] and r["w0"] == 1 and expdb_ok and r["infos"] == [want_info], f"reads={r['reads']} info={r['infos'][:1]}")
        r = run_remote(body, 0x99)
        check(f"{label} unknown cmd fail", r["returned"] and r["w0"] == 0 and r["infos"] == [], f"w0={r['w0']} info={r['infos']}")

    print("FBUI REMOTE EMU:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
