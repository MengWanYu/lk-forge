#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""slot_c/build_slot_c.py -- Compile ONE freestanding C source to BOTH ARM64 and ARMv7 SLTX payloads,
verify SLTX package integrity, and execute comprehensive positive + negative Unicorn simulations
on BOTH architectures (ARM64 + ARM32).

Usage:
  python slot_c/build_slot_c.py
  python slot_c/build_slot_c.py --arch arm64
  python slot_c/build_slot_c.py --no-emu --out-dir out/slot_c
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

from unicorn import (
    UC_ARCH_ARM,
    UC_ARCH_ARM64,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_WRITE,
    UC_MEM_WRITE,
    UC_MODE_ARM,
    Uc,
    UcError,
)
from unicorn.arm_const import UC_ARM_REG_PC
from unicorn.arm64_const import (
    UC_ARM64_REG_LR,
    UC_ARM64_REG_SP,
    UC_ARM64_REG_X0,
    UC_ARM64_REG_X1,
    UC_ARM64_REG_X2,
    UC_ARM64_REG_X3,
    UC_ARM64_REG_X4,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.paths import find_llvm_tool  # noqa: E402
from core.policy import (  # noqa: E402
    FLAG_BOOT_BANNER,
    FLAG_SLOT_EXEC,
    POLICY_DEFAULT_OFF,
    decode_policy,
    encode_policy,
)
from core.slotfmt import pack_slot_module, verify_slot_package  # noqa: E402
from core.buildinfo import (  # noqa: E402
    DEFAULT_MAINTAINER,
    version_line_ascii,
    version_line_utf8,
)
from core.fbui_ambient_parts.assets import load_device_info_from_profile  # noqa: E402
from core.fbui_ambient_parts.assets import build_ambient_asset_blob  # noqa: E402
from core.profile_loader import load_profile  # noqa: E402
from core.v24_patches import SLOT_ARENA_RW_OFF, SLOT_ARENA_RW_LEN  # noqa: E402

AMB_ANIM_RT_MAGIC = 0x4D494E41  # "ANIM" (must match ambient_fbui.h AMB_ANIM_MAGIC)
from core.fbui_pro_parts.symbols import (  # noqa: E402
    FbuiProSymbols,
    SymbolConfigError,
    Z8_OS5_SYMBOLS,
)

DEFAULT_OUT_DIR = ROOT / "out"

API_MAGIC_A64 = 0x0000315650414B4C
API_MAGIC_A32 = 0x31414B4C

# Platform symbol names injected as -DLK_SYM_* when a profile provides them all
# (enables the full fb_boot staging + resident UEFI launch in fb_boot.h).
FB_SYM_FIELDS = (
    "mblock_alloc",
    "vmm_alloc_physical",
    "kernel_aspace",
    "avb_ops",
    "efi_mailbox_va",
    "fb_boot_stage_min",
    "fb_boot_stage_max",
    "memalign",
    "free",
    "va2pa",
    "decompress_kernel",
    "smc_stub",
    "smc_boot_fid",
    "boot_jump",
    "uefi_kernel_pa",
    "uefi_kernel_va",
    "uefi_dtb_pa",
    "uefi_dtb_va",
)


def _c_str_literal(s: str) -> str:
    """Escape a Python str into a C string literal body (ASCII-safe, UTF-8 as \\xNN)."""
    out = []
    for b in s.encode("utf-8"):
        ch = chr(b)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif 32 <= b < 127:
            out.append(ch)
        else:
            out.append(f"\\x{b:02x}")
    return "".join(out)


def profile_defines(profile_path: Path, arch: str) -> tuple[list[str], dict[str, int] | None]:
    """Build -D flag list from a device profile: branding (always) + fb_boot symbols (arm64).

    Returns (define_flags, sym_map). sym_map is None when the profile does not
    carry the complete 18-symbol fbui_pro table (module keeps the demo boot path).
    """
    dev = load_device_info_from_profile(profile_path)
    maintainer = str(dev.get("maintainer") or "").strip() or DEFAULT_MAINTAINER
    built_by = f"Built by {maintainer}."
    mid = _c_str_literal("·")
    defines = [
        f'-DABL_VERSION_LINE="{_c_str_literal(version_line_ascii())}"',
        f'-DABL_BUILT_BY="{_c_str_literal(built_by)}"',
        f'-DAMB_SIG_TAIL=" {mid} {_c_str_literal(version_line_utf8())} '
        f'{mid} {_c_str_literal(built_by)}"',
    ]
    if arch != "arm64":
        return defines, None
    # [features] ab_slots: A/B slot tools (switch active slot + reset retries) in the
    # Ambient UI. arm64-only for now -- the ARMv7 slot budget (64 KiB hard cap) cannot
    # hold it, and current ARMv7 targets (Y7s) are non-A/B anyway.
    if profile_path.is_file():
        try:
            feats = load_profile(profile_path).get("features") or {}
            if isinstance(feats, dict) and feats.get("ab_slots"):
                defines.append("-DLK_FORGE_AB_SLOTS")
        except (OSError, ValueError):
            pass
    try:
        syms = FbuiProSymbols.from_profile(profile_path)
    except (SymbolConfigError, ValueError, FileNotFoundError):
        return defines, None
    sym_map = {name: getattr(syms, name) for name in FB_SYM_FIELDS}
    defines.append("-DLK_FORGE_FB_BOOT_SYMS")
    for name, val in sym_map.items():
        defines.append(f"-DLK_SYM_{name.upper()}=0x{val:X}ull")
    return defines, sym_map

# ---------------------------------------------------------------------------
# Compile cache: key = hash(arch, flags, source, headers, linker script,
# params, toolchain versions). Stored under out/cache/slot_c/ (gitignored).
# Disable with LK_FORGE_SLOT_C_CACHE=0.
# ---------------------------------------------------------------------------
CACHE_DIR = REPO / "out" / "cache" / "slot_c"
_CACHE_FLAGS_VERSION = "v2"  # v2: --icf=all + profile defines in cache key


def _cache_enabled() -> bool:
    return os.environ.get("LK_FORGE_SLOT_C_CACHE", "1") != "0"


def _tool_version(tool: str) -> str:
    try:
        r = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=15)
        return (r.stdout or r.stderr or "").splitlines()[0] if (r.stdout or r.stderr) else "?"
    except Exception:
        return "?"


def _cache_key(arch: str, src: Path, work_part: str, policy_off: int,
               expdb_ring_off: int, clang: str, lld: str, objcopy: str,
               extra_defines: list[str] | None = None) -> str:
    h = hashlib.sha256()
    h.update(f"{arch}|{_CACHE_FLAGS_VERSION}|{work_part}|{policy_off:#x}|{expdb_ring_off:#x}".encode())
    # Style/profile defines select different bodies (e.g. SLOT_FORCE_CLASSIC).
    for define in sorted(extra_defines or []):
        h.update(define.encode())
        h.update(b"\x00")
    h.update(src.read_bytes())
    for p in sorted((ROOT / "include").rglob("*.h")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    h.update((ROOT / "link.ld").read_bytes())
    for tool in (clang, lld, objcopy):
        h.update(_tool_version(tool).encode())
    for d in (extra_defines or []):
        h.update(d.encode())
    return h.hexdigest()


def _cache_load(key: str) -> tuple[bytes, bytes] | None:
    f = CACHE_DIR / f"{key}.sltxcache"
    if not f.is_file():
        return None
    try:
        raw = f.read_bytes()
        (len_code, len_sltx) = struct.unpack_from("<QQ", raw, 0)
        off = 16
        code = raw[off:off + len_code]
        sltx = raw[off + len_code:off + len_code + len_sltx]
        if len(code) != len_code or len(sltx) != len_sltx:
            return None
        return code, sltx
    except Exception:
        return None


def _cache_store(key: str, code: bytes, sltx: bytes) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_DIR / f"{key}.tmp"
        tmp.write_bytes(struct.pack("<QQ", len(code), len(sltx)) + code + sltx)
        os.replace(tmp, CACHE_DIR / f"{key}.sltxcache")
    except Exception:
        pass  # cache is best-effort; never fail a build over it


def _find_tool(name: str) -> str:
    found, checked = find_llvm_tool(name)
    if found:
        return found
    raise FileNotFoundError(
        f"required toolchain binary {name!r} not found (checked: {', '.join(checked[:6])}...). "
        "Install LLVM/clang + lld (e.g. MSYS2 `pacman -S mingw-w64-clang-x86_64-clang mingw-w64-clang-x86_64-lld` "
        "or apt `clang lld llvm`) and add it to PATH or set LLVM_DIR / MSYS2_ROOT."
    )


@functools.lru_cache(maxsize=None)
def _tool_takes_posix_paths(tool: str) -> bool:
    """True if `tool` is a Cygwin-target MSYS2 build that rejects Windows-style
    absolute paths (C:\\...) as file arguments.

    Discriminator: cygwin-variant LLVM tools live in the MSYS2 `usr/bin` tree,
    next to cygpath.exe; native ucrt64/mingw64/clang64 builds do not and accept
    Windows paths as-is.
    """
    if os.name != "nt":
        return False
    try:
        return (Path(tool).resolve().parent / "cygpath.exe").is_file()
    except OSError:
        return False


def _tool_arg(tool: str, p) -> str:
    """Convert a file argument to the path style `tool` understands.

    Cygwin-target tools need POSIX style (/c/...); native tools keep Windows
    paths. Relative paths pass through unchanged (both styles accept them).
    """
    s = str(p)
    if _tool_takes_posix_paths(tool) and len(s) >= 3 and s[1] == ":" and s[2] in "\\/":
        return "/" + s[0].lower() + s[2:].replace("\\", "/")
    return s


def compile_arch(
    arch: str,
    src: Path,
    out_dir: Path = DEFAULT_OUT_DIR,
    *,
    work_part: str = "lk_a",
    policy_off: int = POLICY_DEFAULT_OFF,
    expdb_ring_off: int = 0x7E00000,
    max_body: int = 0,
    extra_defines: list[str] | None = None,
    branding: dict[str, str] | None = None,
) -> tuple[bytes, bytes]:
    clang = _find_tool("clang")
    lld = _find_tool("lld")
    objcopy = _find_tool("llvm-objcopy")
    if branding:
        # Branding header content must be part of the cache key: fold a CRC of the
        # generated header into the -D set the cache already hashes.
        _probe = "/* generated by build_slot_c.py -- do not edit */\n" + "\n".join(
            f"#define {m} \"{_c_str_literal(t)}\"" for m, t in sorted(branding.items())
        )
        _sha = zlib.crc32(_probe.encode("utf-8")) & 0xFFFFFFFF
        extra_defines = list(extra_defines or []) + [f"-DAMB_BRANDING_SHA=0x{_sha:08X}u"]

    # compile cache (transparent; key covers source, headers, params, tools)
    ckey: str | None = None
    if _cache_enabled():
        ckey = _cache_key(arch, src, work_part, policy_off, expdb_ring_off,
                           clang, lld, objcopy, extra_defines)
        hit = _cache_load(ckey)
        if hit is not None:
            code, sltx = hit
            print(
                f"[BUILD] {arch:5s}: cache hit code={len(code):4d} B, "
                f"sltx={len(sltx):4d} B, sha256={hashlib.sha256(code).hexdigest()[:16]}"
            )
            return code, sltx

    out_dir.mkdir(parents=True, exist_ok=True)
    obj = out_dir / f"{src.stem}_{arch}.o"
    elf = out_dir / f"{src.stem}_{arch}.elf"
    raw = out_dir / f"{src.stem}_{arch}.bin"
    sltx_path = out_dir / f"{src.stem}_{arch}.sltx"

    env = os.environ.copy()
    tool_dir = str(Path(clang).parent)
    env["PATH"] = tool_dir + os.pathsep + env.get("PATH", "")

    if arch == "arm64":
        target_flags = ["--target=aarch64-none-elf", "-mgeneral-regs-only", "-mstrict-align"]
        ld_emul = "aarch64elf"
    elif arch == "armv7":
        # MTK ARMv7 LK runs with SCTLR.A = 1 (strict alignment checking); forbid unaligned ldrh/strh/ldr/str.
        target_flags = ["--target=armv7a-none-eabihf", "-marm", "-mfloat-abi=soft", "-mno-unaligned-access"]
        ld_emul = "armelf"
    else:
        raise ValueError(f"unsupported arch: {arch!r}")

    if not work_part or not all(ch.isalnum() or ch == "_" for ch in work_part):
        raise ValueError(f"invalid work_part identifier: {work_part!r}")

    define_flags = [
        f"-DSLOT_DEFAULT_WORK_PART_IDENT={work_part}",
        f"-DPOLICY_DEFAULT_OFF=0x{policy_off:X}u",
        f"-DSLOT_EXPDB_RING_OFF=0x{expdb_ring_off:X}u",
    ]
    for extra in extra_defines or []:
        if not isinstance(extra, str) or not extra:
            raise ValueError(f"invalid extra define: {extra!r}")
        body = extra[2:] if extra.startswith("-D") else extra
        name = body.split("=", 1)[0]
        if (
            not name
            or not (name[0].isalpha() or name[0] == "_")
            or not all(ch.isalnum() or ch == "_" for ch in name)
        ):
            raise ValueError(f"invalid extra define name: {extra!r}")
        define_flags.append(f"-D{body}")

    # String-valued macros go through a generated header + -include: the MSYS2
    # cygwin clang re-tokenizes argv and mangles quoted -D values (path-like
    # quoted strings get eaten/re-split). Only numerics/identifiers ride -D.
    branding_path = out_dir / f"slot_branding_{arch}.h"
    hdr_lines = ["/* generated by build_slot_c.py -- do not edit */"]
    for macro, text in sorted((branding or {}).items()):
        hdr_lines.append(f"#define {macro} \"{_c_str_literal(text)}\"")
    hdr_bytes = ("\n".join(hdr_lines) + "\n").encode("utf-8")
    if not branding_path.is_file() or branding_path.read_bytes() != hdr_bytes:
        branding_path.write_bytes(hdr_bytes)

    cmd_cc = [
        clang,
        *target_flags,
        *define_flags,
        "-include",
        _tool_arg(clang, branding_path),
        "-std=c11",
        "-ffreestanding",
        "-nostdlib",
        "-fno-builtin",
        "-fno-stack-protector",
        "-fPIC",
        "-Oz",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-I",
        _tool_arg(clang, ROOT / "include"),
        "-c",
        _tool_arg(clang, src),
        "-o",
        _tool_arg(clang, obj),
    ]
    r = subprocess.run(cmd_cc, cwd=str(ROOT), capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"clang ({arch}) failed:\n{r.stdout}\n{r.stderr}")

    cmd_ld = [
        lld,
        "-flavor",
        "gnu",
        "-m",
        ld_emul,
        "-T",
        _tool_arg(lld, ROOT / "link.ld"),
        "--no-dynamic-linker",
        "--icf=all",
        "-Bstatic",
        _tool_arg(lld, obj),
        "-o",
        _tool_arg(lld, elf),
    ]
    r_ld = subprocess.run(cmd_ld, cwd=str(ROOT), capture_output=True, text=True, env=env)
    if r_ld.returncode != 0:
        raise RuntimeError(f"ld.lld ({arch}) failed:\n{r_ld.stdout}\n{r_ld.stderr}")

    r2 = subprocess.run(
        [objcopy, "-O", "binary", _tool_arg(objcopy, elf), _tool_arg(objcopy, raw)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        env=env,
    )
    if r2.returncode != 0:
        raise RuntimeError(f"llvm-objcopy ({arch}) failed:\n{r2.stderr}")

    code = raw.read_bytes()
    _cap = {"max_body": max_body} if max_body else {}
    sltx = pack_slot_module(code, **_cap)
    verified = verify_slot_package(sltx, **_cap)
    assert verified["valid"], f"SLTX package verification failed for {arch}: {verified}"
    sltx_path.write_bytes(sltx)
    print(
        f"[BUILD] {arch:5s}: code={len(code):4d} B, sltx={len(sltx):4d} B, "
        f"sha256={hashlib.sha256(code).hexdigest()[:16]} (SLTX CRC OK)"
    )
    if ckey is not None:
        _cache_store(ckey, code, sltx)
    return code, sltx


def _make_bcab(tries_a: int = 1, tries_b: int = 0, *, corrupt_crc: bool = False) -> bytes:
    bcab = bytearray(32)
    bcab[4:8] = b"BCAB"
    bcab[0x0C] = (tries_a << 4) | 7
    bcab[0x0E] = (tries_b << 4) | 6
    crc = zlib.crc32(bcab[:28]) & 0xFFFFFFFF
    if corrupt_crc:
        crc ^= 0x1
    struct.pack_into("<I", bcab, 28, crc)
    return bytes(bcab)


def _make_pe_efi(size: int = 0x400) -> bytes:
    buf = bytearray(size)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    return bytes(buf)


def _emu_verify_arch(
    arch: str,
    code: bytes,
    *,
    work_part: str = "lk_a",
    policy_off: int = POLICY_DEFAULT_OFF,
    expdb_ring_off: int = 0x7E00000,
    fb_syms: dict[str, int] | None = None,
    ab_slots_ui: bool = False,
    no_ambient: bool = False,
    aod_test: bool = False,
) -> None:
    is_a64 = arch == "arm64"
    BASE = 0x10000000
    API = 0x10080000
    UI_STATE = 0x10082000
    ARGS_ADDR = 0x10084000
    DL_ADDR = 0x10088000
    ALLOC_BASE = 0x100A0000
    STACK = 0x100F0000
    STUB_BASE = 0x10090000
    SENTINEL = 0x10098000
    PWRSEQ = 0x10099000  # pwr_seq counter cell (real ABI: power = counter change)
    RW_ARENA = BASE + SLOT_ARENA_RW_OFF  # fb_mode staging arena = the same L0 RW window
    BDEV_BASE = 0x10100000
    STAGE_VA = 0x500000000
    STAGE_MAP = 0x8001000

    INFO_STUB = STUB_BASE + 0x00
    OPEN_STUB = STUB_BASE + 0x10
    READ_STUB = STUB_BASE + 0x20
    CLOSE_STUB = STUB_BASE + 0x30
    KEY_STUB = STUB_BASE + 0x40
    WRITE_STUB = STUB_BASE + 0x50
    MEMALIGN_STUB = STUB_BASE + 0x60
    FAIL_STUB = STUB_BASE + 0x70

    fb_mode = bool(fb_syms) and is_a64

    mu = Uc(UC_ARCH_ARM64 if is_a64 else UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(BASE, 0x100000)
    mu.mem_write(BASE, code)
    # L0 loader RW scratch window [base+0x200000, base+0x210000): on v64 builds the
    # module keeps its persistent SlotUiExt there (LK_FORGE_RW_EXT; x4 arg is residue).
    if is_a64:
        mu.mem_map(BASE + SLOT_ARENA_RW_OFF, SLOT_ARENA_RW_LEN)

    ret_insn = struct.pack("<I", 0xD65F03C0 if is_a64 else 0xE12FFF1E)
    for stub in (INFO_STUB, OPEN_STUB, READ_STUB, CLOSE_STUB, KEY_STUB, WRITE_STUB, MEMALIGN_STUB, FAIL_STUB):
        mu.mem_write(stub, ret_insn)

    ptr_fmt = "<Q" if is_a64 else "<I"
    pair_fmt = "<QQ" if is_a64 else "<II"
    ptr_sz = 8 if is_a64 else 4

    def write_api(magic: int) -> None:
        tbl = bytearray(26 * ptr_sz)
        entries = {
            0: magic,
            1: INFO_STUB,
            2: OPEN_STUB,
            3: READ_STUB,
            4: CLOSE_STUB,
            9: KEY_STUB,
            10: PWRSEQ,      # pwr_seq_ptr (real ABI: power key = counter change)
            17: WRITE_STUB,
            19: UI_STATE,
            24: MEMALIGN_STUB,
            25: FAIL_STUB,
        }
        for idx, val in entries.items():
            struct.pack_into(ptr_fmt, tbl, idx * ptr_sz, val)
        mu.mem_write(API, bytes(tbl))

    write_api(API_MAGIC_A64 if is_a64 else API_MAGIC_A32)

    # ---- fb_boot full-staging mode: map platform symbol stubs + target regions ----
    sym_stub: dict[str, int] = {}
    if fb_mode:
        assert fb_syms is not None
        try:
            mu.mem_map(RW_ARENA, 0x1000)
        except UcError:
            pass  # already covered: on a64 the L0 RW window is mapped (0x10000)
        mu.mem_map(BDEV_BASE, 0x10000)
        mu.mem_map(STAGE_VA, STAGE_MAP)
        mu.mem_map(fb_syms["uefi_kernel_va"], 0x7C80000)
        mu.mem_map(fb_syms["uefi_dtb_va"], 0x400000)
        for data_sym in ("avb_ops", "efi_mailbox_va"):
            page = fb_syms[data_sym] & ~0xFFF
            try:
                mu.mem_map(page, 0x1000)
            except UcError:
                pass  # already covered by an adjacent mapping
        for fn_sym in ("mblock_alloc", "vmm_alloc_physical", "memalign", "free",
                       "va2pa", "decompress_kernel", "boot_jump"):
            addr = fb_syms[fn_sym]
            page = addr & ~0xFFF
            try:
                mu.mem_map(page, 0x1000)
            except UcError:
                pass
            mu.mem_write(addr, ret_insn)
            sym_stub[fn_sym] = addr
        # Fake RAWBOOT-UEFI resident image served from work_part@0x800000:
        #   [2048 B header][0x800 gz blob][dtb @ align_up(0x800+0x800, 0x800)=0x1000]
        ukp = fb_syms["uefi_kernel_pa"]
        udp = fb_syms["uefi_dtb_pa"]
        hdr = bytearray(2048)
        hdr[0:8] = b"ANDROID!"
        struct.pack_into("<I", hdr, 8, 0x800)          # kernel_size (decompressed)
        struct.pack_into("<I", hdr, 12, ukp)           # kernel_pa
        struct.pack_into("<I", hdr, 32, udp)           # dtb_pa
        struct.pack_into("<I", hdr, 36, 0x800)         # blob_size (gz)
        hdr[48:56] = b"RAWBOOT-"
        # FDT magic 0xd00dfeed is stored BIG-endian in the blob (bytes D0 0D FE ED);
        # the code LE-loads it as 0xEDFE0DD0 (same check as uefi_boot.py).
        dtb = struct.pack(">II", 0xD00DFEED, 0x100) + b"\xD1" * 0xF8
        uefi_img = bytes(hdr) + b"\x99" * 0x800 + dtb
        state_extra: dict[str, object] = {
            "uefi_img": uefi_img,
            "mbump_pa": 0x60000000,
            "boot_jump": None,
            "bdev_ptr": BDEV_BASE,
        }
    else:
        state_extra = {}

    state: dict[str, object] = {
        "infos": [],
        "fails": [],
        "writes": [],
        "handles": {},
        "next_h": 0x100,
        "misc_bcab": _make_bcab(1, 0),
        "policy_raw": encode_policy(flags=FLAG_SLOT_EXEC, active_slot=0, boot_ticket=2),
        "expdb_page0": b"parse g_rgu_status: 0x0\n[AB] ab_suffix: _a\x00\x01tail_bytes_ok!",
        "keys": {1: 0, 6: 0},
        "pwr_seq": 0,
        "alloc_ptr": ALLOC_BASE,
        **state_extra,
    }

    def read_cstr(uc: Uc, ptr: int, maxlen: int = 96) -> str:
        return bytes(uc.mem_read(ptr, maxlen)).split(b"\x00", 1)[0].decode("ascii", "replace")

    def hook(uc: Uc, addr: int, _size: int, _ud: object) -> None:
        if addr == INFO_STUB:
            sptr = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            state["infos"].append(read_cstr(uc, sptr))
        elif addr == FAIL_STUB:
            sptr = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            state["fails"].append(read_cstr(uc, sptr))
        elif addr == KEY_STUB:
            code_k = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            v = int(state["keys"].get(code_k, 0))
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, v)
        elif addr == OPEN_STUB:
            sptr = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            label = read_cstr(uc, sptr, 32)
            if fb_mode:
                # Return a mapped fake bdev_t struct so +0x68/+0x70 hook writes land in RAM.
                h = int(state["bdev_ptr"])
                state["bdev_ptr"] = h + 0x100
                uc.mem_write(h, b"\x00" * 0x100)
            else:
                h = int(state["next_h"])
                state["next_h"] = h + 1
            state["handles"][h] = label
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, h)
        elif addr == READ_STUB:
            if is_a64:
                h = uc.reg_read(UC_ARM64_REG_X0)
                dst = uc.reg_read(UC_ARM64_REG_X1)
                off = uc.reg_read(UC_ARM64_REG_X2)
                n = uc.reg_read(UC_ARM64_REG_X3)
            else:
                h = uc.reg_read(UC_ARM_REG_R0)
                dst = uc.reg_read(UC_ARM_REG_R1)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                n = struct.unpack("<I", bytes(uc.mem_read(sp, 4)))[0]
            label = state["handles"].get(h, "")
            if label == "misc" and off == 0x800:
                blob = bytes(state["misc_bcab"])[:n]
            elif label in (work_part, "lk_a", "lk_b", "lk") and off == policy_off:
                blob = bytes(state["policy_raw"])[:n]
            elif label == "expdb" and off == expdb_ring_off:
                blob = bytes(state["expdb_page0"]).ljust(n, b"\x00")[:n]
            elif fb_mode and label == work_part and 0x800000 <= off < 0x800000 + len(state["uefi_img"]):
                img = bytes(state["uefi_img"])
                blob = img[off - 0x800000: off - 0x800000 + n]
            else:
                blob = b""
            if blob:
                uc.mem_write(dst, blob)
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, len(blob))
        elif addr == WRITE_STUB:
            if is_a64:
                h = uc.reg_read(UC_ARM64_REG_X0)
                src = uc.reg_read(UC_ARM64_REG_X1)
                off = uc.reg_read(UC_ARM64_REG_X2)
                n = uc.reg_read(UC_ARM64_REG_X3)
            else:
                h = uc.reg_read(UC_ARM_REG_R0)
                src = uc.reg_read(UC_ARM_REG_R1)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                n = struct.unpack("<I", bytes(uc.mem_read(sp, 4)))[0]
            label = state["handles"].get(h, "")
            data = bytes(uc.mem_read(src, n))
            state["writes"].append((label, off, data))
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, n)
        elif addr == MEMALIGN_STUB:
            if is_a64:
                align = uc.reg_read(UC_ARM64_REG_X0)
                sz = uc.reg_read(UC_ARM64_REG_X1)
            else:
                align = uc.reg_read(UC_ARM_REG_R0)
                sz = uc.reg_read(UC_ARM_REG_R1)
            cur = int(state["alloc_ptr"])
            if align > 0 and (cur % align) != 0:
                cur = (cur + align - 1) & ~(align - 1)
            state["alloc_ptr"] = cur + sz
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, cur)

    mu.hook_add(UC_HOOK_CODE, hook, begin=STUB_BASE, end=FAIL_STUB + 4)

    def sym_hook(uc: Uc, addr: int, _size: int, _ud: object) -> None:
        """Platform symbol stubs (fb_boot full-staging mode, ARM64 regs)."""
        if os.environ.get("LK_FORGE_EMU_DEBUG"):
            print(f"[SYM] hit 0x{addr:x}")
        if addr == sym_stub.get("mblock_alloc"):
            size = uc.reg_read(UC_ARM64_REG_X0)
            fixed = uc.reg_read(UC_ARM64_REG_X3)
            if fixed:
                uc.reg_write(UC_ARM64_REG_X0, fixed)  # fixed-PA request honored
                return
            pa = int(state["mbump_pa"])
            state["mbump_pa"] = pa + ((size + 0xFFFF) & ~0xFFFF)
            uc.reg_write(UC_ARM64_REG_X0, pa)
        elif addr == sym_stub.get("vmm_alloc_physical"):
            va_out = uc.reg_read(UC_ARM64_REG_X3)
            uc.mem_write(va_out, struct.pack("<Q", STAGE_VA))
            uc.reg_write(UC_ARM64_REG_X0, 0)
        elif addr == sym_stub.get("memalign"):
            align = uc.reg_read(UC_ARM64_REG_X0)
            sz = uc.reg_read(UC_ARM64_REG_X1)
            cur = int(state["alloc_ptr"])
            if align > 0 and (cur % align) != 0:
                cur = (cur + align - 1) & ~(align - 1)
            state["alloc_ptr"] = cur + sz
            uc.reg_write(UC_ARM64_REG_X0, cur)
        elif addr == sym_stub.get("free"):
            return
        elif addr == sym_stub.get("va2pa"):
            uc.reg_write(UC_ARM64_REG_X0, 0)  # unmapped -> forces the vmm_alloc path
        elif addr == sym_stub.get("decompress_kernel"):
            dst = uc.reg_read(UC_ARM64_REG_X1)
            ln = uc.reg_read(UC_ARM64_REG_X2)
            uc.mem_write(dst, struct.pack("<I", 0x01000701) + b"\x00" * max(0, ln - 4))
            uc.reg_write(UC_ARM64_REG_X0, 0)
        elif addr == sym_stub.get("boot_jump"):
            state["boot_jump"] = (uc.reg_read(UC_ARM64_REG_X2), uc.reg_read(UC_ARM64_REG_X3))

    for _sa in sym_stub.values():
        mu.hook_add(UC_HOOK_CODE, sym_hook, begin=_sa, end=_sa)
    # NB: NO per-access alignment hook here on purpose. A UC_HOOK_MEM_READ|WRITE
    # callback costs one Python round-trip per access -- a single full-screen fill
    # is ~2.5M stores, which makes the ARMv7 anim run minutes-slow. SCTLR.A=1
    # compliance is already enforced statically (-mno-unaligned-access) and by
    # the strict-align hook in the headless _emu_verify_arch instance.

    def call(event: int, arg: int = 0, limit: int = 100000) -> int:
        state["infos"].clear()
        state["fails"].clear()
        state["writes"].clear()
        state["alloc_ptr"] = ALLOC_BASE
        mu.mem_write(PWRSEQ, struct.pack("<I", int(state["pwr_seq"]) & 0xFFFFFFFF))
        if fb_mode:
            state["boot_jump"] = None
        if is_a64:
            mu.reg_write(UC_ARM64_REG_SP, STACK)
            mu.reg_write(UC_ARM64_REG_LR, SENTINEL)
            mu.reg_write(UC_ARM64_REG_X0, BASE)
            mu.reg_write(UC_ARM64_REG_X1, len(code))
            mu.reg_write(UC_ARM64_REG_X2, API)
            mu.reg_write(UC_ARM64_REG_X3, event)
            mu.reg_write(UC_ARM64_REG_X4, arg)
            try:
                mu.emu_start(BASE, SENTINEL, count=limit)
            except UcError:
                if os.environ.get("LK_FORGE_EMU_DEBUG"):
                    from unicorn.arm64_const import UC_ARM64_REG_PC
                    print(f"[FAULT] evt={event} pc=0x{mu.reg_read(UC_ARM64_REG_PC) - BASE:x}")
                raise
            return mu.reg_read(UC_ARM64_REG_X0)
        mu.mem_write(STACK, struct.pack("<I", arg & 0xFFFFFFFF))
        mu.reg_write(UC_ARM_REG_SP, STACK)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL)
        mu.reg_write(UC_ARM_REG_R0, BASE)
        mu.reg_write(UC_ARM_REG_R1, len(code))
        mu.reg_write(UC_ARM_REG_R2, API)
        mu.reg_write(UC_ARM_REG_R3, event)
        mu.emu_start(BASE, SENTINEL, count=limit)
        return mu.reg_read(UC_ARM_REG_R0)

    tag = "A64" if is_a64 else "A32"

    # 1. Negative control: invalid API magic fails closed
    write_api(0xDEADBEEF)
    assert call(0, 0) == 0 and not state["infos"]
    # On ARM64, high 16 bits of api->magic carry runtime capability flags (e.g. LK_CAP_WRITE_GUARD = 1<<0)
    write_api((API_MAGIC_A64 | (1 << 48)) if is_a64 else API_MAGIC_A32)

    # 2. EVT_LEGACY_STG1 (0)
    assert call(0, 0) == 1 and state["infos"] == [f"SLTX-C:{tag}_ALIVE"], state["infos"]

    # 3. EVT_EARLY_INIT (1) & EVT_FASTBOOT_LOGO (2)
    ui = bytearray(64)
    struct.pack_into("<I", ui, 0x1C, 99)  # drawn = 99
    struct.pack_into("<I", ui, 0x34, FLAG_SLOT_EXEC | FLAG_BOOT_BANNER)
    mu.mem_write(UI_STATE, bytes(ui))
    assert call(1, 0) == 1 and state["infos"] == ["SLTX-C:EARLY_INIT"]
    assert struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE, 64)), 0x1C)[0] == 0
    assert call(2, 0) == 1 and state["infos"] == ["SLTX-C:LOGO_OK"]
    assert struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE, 64)), 0x1C)[0] == 1
    # Negative logo: POLICY_FLAG_SLOT_EXEC cleared -> returns 0 (fallback to stock)
    struct.pack_into("<I", ui, 0x34, 0)
    mu.mem_write(UI_STATE, bytes(ui))
    assert call(2, 0) == 0

    # 4. EVT_FASTBOOT_TICK (3): Vol-Dn rising edge advances sel; dual-vol combo returns 2
    #    Per-route key ABI (see ambient_fbui.h): v64 Vol-Dn = 6 + pwr_seq power;
    #    armv7 Y7s mirror normalizes to Vol-Dn = 2 + boolean key 3 power.
    _vd_key = 6 if is_a64 else 2
    state["keys"] = {1: 0, _vd_key: 1}
    assert call(3, 0) == 1
    assert struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE, 64)), 0x04)[0] == 1
    # Holding same key does not double-advance
    assert call(3, 0) == 0
    state["keys"] = {1: 1, _vd_key: 1}
    assert call(3, 0) == 2 and state["infos"] == ["SLTX-C:COMBO_VOL"]

    # 5. EVT_BOOT_BANNER (4): off -> 0, on -> 1
    assert call(4, 0) == 0
    struct.pack_into("<I", ui, 0x34, FLAG_SLOT_EXEC | FLAG_BOOT_BANNER)
    mu.mem_write(UI_STATE, bytes(ui))
    if no_ambient:
        # classic-only build: the boot banner is an ambient-theme overlay -> always 0, no tag
        assert call(4, 0) == 0 and state["infos"] == []
    else:
        assert call(4, 0) == 1 and state["infos"] == ["SLTX-C:BANNER_OK"]

    # 6. EVT_FASTBOOT_BOOT (5): ANDROID!, PE/COFF MZ+PE, and negative controls
    if fb_mode:
        # Full staging path: mblock + VMM + miniheap mirror + zero tail + synthetic
        # AVB0/AVBf footer + boot_a/boot_b/boot RAM bdev hooks + AvbOps hook.
        boot_img = bytearray(b"ANDROID!" + b"\xAB" * (0x1000 - 8))
        mu.mem_write(DL_ADDR, bytes(boot_img))
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(boot_img)))
        if os.environ.get("LK_FORGE_EMU_DEBUG"):
            trace: list[int] = []

            def trace_hook(uc: Uc, addr: int, _size: int, _ud: object) -> None:
                trace.append(addr - BASE)

            for ta in (0x1F8, 0x778, 0x7B8, 0x7C8, 0x808, 0x80C):
                mu.hook_add(UC_HOOK_CODE, trace_hook, begin=BASE + ta, end=BASE + ta)

            def step_hook(uc: Uc, addr: int, _size: int, _ud: object) -> None:
                x0 = uc.reg_read(UC_ARM64_REG_X0)
                print(f"[STEP] pc=0x{addr - BASE:x} x0=0x{x0:x}")

            mu.hook_add(UC_HOOK_CODE, step_hook, begin=BASE + 0x778, end=BASE + 0x7B8)

            from unicorn import UC_HOOK_MEM_INVALID

            def mem_invalid(uc: Uc, access: int, address: int, size: int, value: int, _ud: object) -> bool:
                pc = uc.reg_read(UC_ARM64_REG_PC)
                print(f"[MEM-INVALID] access={access} addr=0x{address:x} size={size} pc=0x{pc - BASE:x}")
                return False

            mu.hook_add(UC_HOOK_MEM_INVALID, mem_invalid)
            print("[DBG] DL bytes:", bytes(mu.mem_read(DL_ADDR, 16)))
            print("[DBG] ARGS:", struct.unpack(pair_fmt, bytes(mu.mem_read(ARGS_ADDR, 16))))
        rc5 = call(5, ARGS_ADDR, limit=0)
        if os.environ.get("LK_FORGE_EMU_DEBUG"):
            print(f"[TRACE] rc={rc5} reached: {[hex(t) for t in trace]}")
        assert rc5 == 1 and state["infos"] == ["C-SLOT:FBBOOT_OK"], (rc5, state["infos"], state["fails"])
        stage_va = STAGE_VA + 0x1000
        stage_min = fb_syms["fb_boot_stage_min"]
        assert bytes(mu.mem_read(stage_va, 16)) == bytes(boot_img[:16])
        assert bytes(mu.mem_read(stage_va + stage_min - 0x40, 4)) == b"AVBf"
        assert bytes(mu.mem_read(stage_va + stage_min - 0x2000, 4)) == b"AVB0"
        rec = struct.unpack("<QQQ", bytes(mu.mem_read(RW_ARENA + 0x100, 24)))
        assert rec == (stage_va, len(boot_img), stage_min), rec
        hooked = 0
        for h, label in state["handles"].items():
            if label in ("boot_a", "boot_b", "boot"):
                fns = struct.unpack("<QQ", bytes(mu.mem_read(h + 0x68, 16)))
                assert fns[0] != 0 and fns[1] != 0, (label, fns)
                hooked += 1
        assert hooked == 3, hooked
        avb_slot = struct.unpack("<Q", bytes(mu.mem_read(fb_syms["avb_ops"] + 0x20, 8)))[0]
        assert avb_slot != 0

        # EFI path: isolated staging + EFI1 mailbox + full resident UEFI launch chain.
        efi_img = _make_pe_efi(0x400)
        mu.mem_write(DL_ADDR, efi_img)
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(efi_img)))
        assert call(5, ARGS_ADDR, limit=0) == 0
        assert state["infos"] == ["UEFI:JUMP", "UEFI: JUMP RETURNED"], state["infos"]
        mb = struct.unpack("<IIQQ", bytes(mu.mem_read(fb_syms["efi_mailbox_va"], 24)))
        assert mb[0] == 0x31494645 and mb[1] == 1, mb   # "EFI1", version 1
        assert 0 < mb[2] < 0x100000000 and mb[3] == len(efi_img), mb
        assert state["boot_jump"] == (fb_syms["uefi_kernel_pa"], fb_syms["uefi_dtb_pa"])
        kword = struct.unpack("<I", bytes(mu.mem_read(fb_syms["uefi_kernel_va"], 4)))[0]
        assert kword == 0x01000701, hex(kword)
        dword = struct.unpack("<I", bytes(mu.mem_read(fb_syms["uefi_dtb_va"], 4)))[0]
        assert dword == 0xEDFE0DD0, hex(dword)

        # Negative: 4-byte "ANDR" without "OID!" fails closed (no staging, no hooks)
        bad_img = b"ANDRXXXX" + b"\x00" * (0x1000 - 8)
        mu.mem_write(DL_ADDR, bad_img)
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(bad_img)))
        assert call(5, ARGS_ADDR) == 0 and not state["fails"] and state["infos"] == []
    else:
        boot_img = bytearray(b"ANDROID!" + b"\xAB" * (0x1000 - 8))
        struct.pack_into("<I", boot_img, 0x24, 0x800)  # valid 2 KiB Android page_size
        mu.mem_write(DL_ADDR, bytes(boot_img))
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(boot_img)))
        assert call(5, ARGS_ADDR) == 1 and state["infos"] == ["C-SLOT:FBBOOT_OK"]
        if is_a64:
            assert bytes(mu.mem_read(ALLOC_BASE, 16)) == bytes(boot_img[:16])

        efi_img = _make_pe_efi(0x400)
        mu.mem_write(DL_ADDR, efi_img)
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(efi_img)))
        if is_a64:
            assert call(5, ARGS_ADDR) == 1 and state["infos"] == ["C-SLOT:FBBOOT_EFI_OK"]
        else:
            assert call(5, ARGS_ADDR) == 0 and state["fails"] == ["c-slot:efi-unsupported-a32"]
            # Negative: invalid Android page_size on ARM32 fails closed
            bad_pg = bytearray(boot_img)
            struct.pack_into("<I", bad_pg, 0x24, 0x1234)
            mu.mem_write(DL_ADDR, bytes(bad_pg))
            mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(bad_pg)))
            assert call(5, ARGS_ADDR) == 0 and state["fails"] == ["c-slot:bad-pagesz"]

        # Negative: 4-byte "ANDR" without "OID!" must fail-closed with fastboot_fail
        bad_img = b"ANDRXXXX" + b"\x00" * (0x1000 - 8)
        mu.mem_write(DL_ADDR, bad_img)
        mu.mem_write(ARGS_ADDR, struct.pack(pair_fmt, DL_ADDR, len(bad_img)))
        assert call(5, ARGS_ADDR) == 0 and state["fails"] == ["c-slot:bad-magic"]

    # 7. EVT_ISSUE_TICKET (6): Python parity -- ticket SET to 1 on the work slot;
    #    arg is the reboot-mode int (reboot_ticket_dispatch passes 2), never a name.
    #    The 2 doubles as a canary: dereferencing it as a pointer faults the emu.
    assert call(6, 2) == 1 and len(state["writes"]) == 1
    w_part, w_off, w_data = state["writes"][0]
    assert w_part == work_part and w_off == policy_off
    dec = decode_policy(w_data)
    assert dec["valid"] and dec["boot_ticket"] == 1, dec

    bad_pol = bytearray(encode_policy(flags=FLAG_SLOT_EXEC, boot_ticket=2))
    bad_pol[28] ^= 0xFF
    state["policy_raw"] = bytes(bad_pol)
    assert call(6, 0) == 0 and not state["writes"]

    # 8. EVT_REMOTE_CMD (7): PING, STATUS, RESET_AB_RETRY (+ negative corrupt CRC), EXPDB_PAGE (+ OOB)
    assert call(7, 1) == 1 and state["infos"] == [f"REMOTE:PONG_{tag}"]
    assert call(7, 3) == 1 and state["infos"] == [f"REMOTE:STATUS_{tag}"]

    state["misc_bcab"] = _make_bcab(1, 0)
    assert call(7, 2) == 1 and len(state["writes"]) == 1
    out_bcab = state["writes"][0][2]
    assert (out_bcab[0x0C] >> 4) & 7 == 7 and (out_bcab[0x0E] >> 4) & 7 == 7
    assert struct.unpack_from("<I", out_bcab, 28)[0] == (zlib.crc32(out_bcab[:28]) & 0xFFFFFFFF)

    # Negative: corrupt BCAB CRC must refuse write
    state["misc_bcab"] = _make_bcab(1, 0, corrupt_crc=True)
    assert call(7, 2) == 0 and not state["writes"]

    # EXPDB_PAGE page 0 succeeds and sanitizes non-printable bytes to '.'
    assert call(7, 0x100) == 1 and len(state["infos"]) == 1
    assert state["infos"][0].startswith("parse g_rgu_status: 0x0.[AB] ab_suffix: _a..tail_bytes_ok!")
    # Negative: out-of-bounds expdb page (>= 32768) rejected fail-closed
    assert call(7, 0x100 + 32768) == 0 and not state["infos"]

    # 9. Ambient Tools UI (LK_FORGE_AB_SLOTS builds): slot-switch & reset-retries modals.
    #    Headless drive of the Ambient key state machine (drawing skipped, logic real):
    #    fake SlotUiExt with assets "loaded" -> Tools row 0/4 -> confirm modal -> misc write.
    if ab_slots_ui and is_a64:
        # Real v64 dispatch ABI: SlotUiExt lives in the RW window at base+0x200000
        # and x4 (arg) is register residue -- proven by passing an UNMAPPED canary:
        # any dereference of arg faults the emu immediately.
        EXT_ADDR = BASE + SLOT_ARENA_RW_OFF
        ARG_CANARY = 0xB0B0B0B0
        CACHE_ADDR = 0x10087000  # fake asset cache ptr (state=1 + len>=64 passes ensure_assets)

        def make_ext(screen: int, sub_sel: int) -> None:
            e = bytearray(72)
            struct.pack_into("<I", e, 0x00, 0x3345584C)  # "LXE3"
            struct.pack_into("<I", e, 0x04, 72)          # size >= sizeof(SlotUiExt)
            struct.pack_into("<Q", e, 0x18, CACHE_ADDR)  # asset_cache
            struct.pack_into("<I", e, 0x20, 64)          # asset_cache_len
            struct.pack_into("<I", e, 0x24, 1)           # asset_state = loaded
            struct.pack_into("<I", e, 0x38, screen)      # ui_screen
            struct.pack_into("<I", e, 0x3C, sub_sel)     # ui_sub_sel
            struct.pack_into("<I", e, 0x40, 0)           # ui_flags
            mu.mem_write(EXT_ADDR, bytes(e))

        def rd_ext(off: int) -> int:
            return struct.unpack_from("<I", bytes(mu.mem_read(EXT_ADDR + off, 4)))[0]

        ui2 = bytearray(64)
        struct.pack_into("<I", ui2, 0x00, 1)             # loaded
        struct.pack_into("<I", ui2, 0x1C, 2)             # drawn = Ambient
        struct.pack_into("<I", ui2, 0x34, FLAG_SLOT_EXEC)  # SLOT_EXEC on, UI_CLASSIC off
        mu.mem_write(UI_STATE, bytes(ui2))

        # 9a. Tools row 0 (switch active slot) opens confirm modal with act=5, prev=Tools
        make_ext(1, 0)
        state["keys"] = {1: 0, 6: 0}; state["pwr_seq"] = int(state["pwr_seq"]) + 1               # PWR rising edge
        assert call(3, ARG_CANARY) == 1
        assert rd_ext(0x38) == 4                         # AMB_SCR_MODAL
        fl = rd_ext(0x40)
        assert (fl >> 24) & 0xF == 5 and (fl >> 28) & 1 == 1  # act=5, PREV_TOOLS
        # Confirm (dlg_choice=1) on a second PWR edge -> handle_switch_active_slot
        state["keys"] = {1: 0, 6: 0}
        assert call(3, ARG_CANARY) == 0                    # release: counter unchanged
        struct.pack_into("<I", ui2, 0x0C, 1)             # dlg_choice = Confirm
        mu.mem_write(UI_STATE, bytes(ui2))
        state["misc_bcab"] = _make_bcab(1, 0)            # suffix byte @+1 = 0 -> switch to 'b'
        state["keys"] = {1: 0, 6: 0}
        state["pwr_seq"] = int(state["pwr_seq"]) + 1
        assert call(3, ARG_CANARY) == 1
        assert state["infos"] == ["FBUI:SLOT_SWITCH_B"], state["infos"]
        assert len(state["writes"]) == 1
        lbl, off, out_bcab = state["writes"][0]
        assert lbl == "misc" and off == 0x800, (lbl, off)
        assert out_bcab[1] == ord("b") and out_bcab[0x0C] == 0x7E and out_bcab[0x0E] == 0x7F
        assert struct.unpack_from("<I", out_bcab, 28)[0] == (zlib.crc32(out_bcab[:28]) & 0xFFFFFFFF)
        assert rd_ext(0x38) == 1                          # back on Tools
        assert struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE, 64)), 0x0C)[0] == 0


        # 9b. Tools row 4 (reset retries) -> modal act=6 -> handle_reset_ab_retry
        make_ext(1, 4)
        state["keys"] = {1: 0, 6: 0}
        call(3, ARG_CANARY)                                 # clear edge state
        state["pwr_seq"] = int(state["pwr_seq"]) + 1
        assert call(3, ARG_CANARY) == 1
        assert rd_ext(0x38) == 4 and (rd_ext(0x40) >> 24) & 0xF == 6
        call(3, ARG_CANARY)
        struct.pack_into("<I", ui2, 0x0C, 1)              # Confirm
        mu.mem_write(UI_STATE, bytes(ui2))
        state["misc_bcab"] = _make_bcab(1, 0)             # tries 1/0 -> restored to 7/7
        state["pwr_seq"] = int(state["pwr_seq"]) + 1
        assert call(3, ARG_CANARY) == 1
        assert state["infos"] == ["FBUI:RESET_TRIES"], state["infos"]
        assert len(state["writes"]) == 1
        lbl, off, out_bcab = state["writes"][0]
        assert lbl == "misc" and off == 0x800
        assert (out_bcab[0x0C] >> 4) & 7 == 7 and (out_bcab[0x0E] >> 4) & 7 == 7
        assert out_bcab[0x0C] & 0x0F == 7 and out_bcab[0x0E] & 0x0F == 6  # prio bits preserved
        assert struct.unpack_from("<I", out_bcab, 28)[0] == (zlib.crc32(out_bcab[:28]) & 0xFFFFFFFF)

        # 9c. Negative: corrupted BCAB CRC -> confirm executes but fail-closes (no write)
        make_ext(1, 0)
        state["keys"] = {1: 0, 6: 0}
        call(3, ARG_CANARY)
        state["pwr_seq"] = int(state["pwr_seq"]) + 1
        assert call(3, ARG_CANARY) == 1 and rd_ext(0x38) == 4
        call(3, ARG_CANARY)
        struct.pack_into("<I", ui2, 0x0C, 1)
        mu.mem_write(UI_STATE, bytes(ui2))
        state["misc_bcab"] = _make_bcab(1, 0, corrupt_crc=True)
        state["pwr_seq"] = int(state["pwr_seq"]) + 1
        assert call(3, ARG_CANARY) == 1
        assert not state["writes"] and not state["infos"]  # silent fail-closed
        assert rd_ext(0x38) == 1                          # modal still closes back to Tools

    if aod_test:
        # AMOLED burn-in saver (Classic ABL): 50 s -> PREDIM(bit27), 60 s -> AOD(bit28).
        # 30 ms/tick => ABL_AOD_WARN_TICKS=1667, ABL_AOD_IDLE_TICKS=2000.
        ui2 = bytearray(64)
        struct.pack_into("<I", ui2, 0x00, 1)                  # loaded
        struct.pack_into("<I", ui2, 0x1C, 1)                  # drawn: classic mode 1, idle 0
        struct.pack_into("<I", ui2, 0x34, FLAG_SLOT_EXEC)     # UI_CLASSIC=0, AOD not disabled
        mu.mem_write(UI_STATE, bytes(ui2))
        state["keys"] = {}
        saw_predim = saw_aod = False
        aod_tick = 0
        for n in range(1, 2060):
            call(3, 0)
            d = struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE, 64)), 0x1C)[0]
            if d & 0x08000000:
                saw_predim = True
            if d & 0x10000000:
                saw_aod = True
                aod_tick = n
                break
        assert saw_predim, "AOD: PREDIM bit never appeared within 2059 ticks"
        assert saw_aod, "AOD: AOD bit never appeared within 2059 ticks"
        assert 1660 <= aod_tick <= 2060, f"AOD entered at unexpected tick {aod_tick}"
        print(f"  [AOD] PASS: predim then AOD at tick {aod_tick} (k={arch})")

    print(f"[EMU-{tag}] PASS: all 8 events + negative controls verified (ARM64/ARM32 parity)")


def _emu_anim_verify(arch: str, code: bytes, *, work_part: str = "lk_a",
                     policy_off: int = POLICY_DEFAULT_OFF,
                     ab_slots_ui: bool = False,
                     no_ambient: bool = False,
) -> None:
    """cm-4: full-event Ambient FBUI verification WITH the 60 FPS animation state
    machine on a fake 1080x2340 (stride 1088) framebuffer, real AMBA v2 asset pack
    (loaded through bio_read from a fake partition) and a manual millisecond clock.

    Mirrors verify/emu_arm32_y7s.py's animation suite for the C module: focus glide
    with local dirty rects, mid-flight key interrupt + redirect, wrap-around
    cross-fade, modal pop-in + button morph, and MAIN<->TOOLS page transitions --
    asserting dirty-rect locality, mid-flight pixels, clean settle (no stale
    flushes), and pixel-level end states. Frozen clock: one anim frame per tick."""
    is_a64 = arch == "arm64"
    tag = "A64" if is_a64 else "A32"
    BASE = 0x10000000
    API = 0x10080000
    UI_STATE = 0x10082000
    # v64: ext in the RW window (arg is residue -> UNMAPPED canary proves it is
    # never touched). arm32: the Y7s mirror passes a VALID ext in r4.
    EXT_ADDR = (BASE + SLOT_ARENA_RW_OFF) if is_a64 else 0x10084000
    EXT_ARG = 0xB0B0B0B0 if is_a64 else 0x10084000
    STR_ADDR = 0x10085000
    STUB_BASE = 0x10090000
    SENTINEL = 0x10098000
    STACK = 0x100F0000
    BDEV_BASE = 0x10100000
    FB_VA = 0x20000000
    FB_W, FB_H, FB_STRIDE = 1080, 2340, 1088
    ALLOC = 0x30000000

    INFO_STUB = STUB_BASE + 0x00
    OPEN_STUB = STUB_BASE + 0x10
    READ_STUB = STUB_BASE + 0x20
    CLOSE_STUB = STUB_BASE + 0x30
    KEY_STUB = STUB_BASE + 0x40
    WRITE_STUB = STUB_BASE + 0x50
    MEMALIGN_STUB = STUB_BASE + 0x60
    DISP_STUB = STUB_BASE + 0x70
    TIME_STUB = STUB_BASE + 0x80
    FAIL_STUB = STUB_BASE + 0x90
    FB_CELL = STUB_BASE + 0xA0
    PWRSEQ = STUB_BASE + 0xB0  # pwr_seq counter cell (real ABI: power = counter change)

    # SlotUiExt field offsets differ per arch (A64: 8-byte ptrs; A32: 4-byte)
    if is_a64:
        EXT_CACHE, EXT_STATE, EXT_SCREEN, EXT_SUB = 0x18, 0x24, 0x38, 0x3C
    else:
        EXT_CACHE, EXT_STATE, EXT_SCREEN, EXT_SUB = 0x10, 0x18, 0x24, 0x28

    ASSET_OFF = 0x720000  # AMBA v2 pack offset on the work slot (matches -DAMB_ASSET_OFF)
    amba_blob = build_ambient_asset_blob()
    amba_raw_len = len(amba_blob) - 16
    rt_off = (amba_raw_len + 63) & ~63

    mu = Uc(UC_ARCH_ARM64 if is_a64 else UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(BASE, 0x100000)
    mu.mem_write(BASE, code)
    mu.mem_map(BDEV_BASE, 0x10000)
    mu.mem_map(FB_VA, 0xA00000)
    mu.mem_map(ALLOC, 0x400000)  # AMBA cache (~512 KiB) + 1 MiB anim scratch strip
    if is_a64:
        # v64 RW scratch window: the module's persistent SlotUiExt lives here
        # (LK_FORGE_RW_EXT); x4 arg is residue and never dereferenced.
        mu.mem_map(BASE + SLOT_ARENA_RW_OFF, SLOT_ARENA_RW_LEN)

    ptr_fmt = "<Q" if is_a64 else "<I"
    ptr_sz = 8 if is_a64 else 4

    def cstr_at(addr: int, cap: int = 64) -> str:
        raw = bytes(mu.mem_read(addr, cap))
        return raw.split(b"\x00", 1)[0].decode("utf-8", "replace")

    def put_cstr(addr: int, text: str) -> None:
        mu.mem_write(addr, text.encode("utf-8") + b"\x00")

    # L1 API table: idx 0 magic, 1 info, 2 open, 3 read, 4 close, 6 fbbase_ptr,
    # 7 disp_update, 9 key_pressed, 17 bio_write, 18 current_time, 19 ui_state,
    # 24 memalign, 25 fastboot_fail.
    ret_insn = struct.pack("<I", 0xD65F03C0 if is_a64 else 0xE12FFF1E)
    for st in (INFO_STUB, OPEN_STUB, READ_STUB, CLOSE_STUB, KEY_STUB, WRITE_STUB,
               MEMALIGN_STUB, DISP_STUB, TIME_STUB, FAIL_STUB):
        mu.mem_write(st, ret_insn)
    mu.mem_write(FB_CELL, struct.pack(ptr_fmt, FB_VA))

    api_tbl = bytearray(26 * ptr_sz)
    entries = {
        0: (API_MAGIC_A64 if is_a64 else API_MAGIC_A32),
        1: INFO_STUB, 2: OPEN_STUB, 3: READ_STUB, 4: CLOSE_STUB,
        6: FB_CELL, 7: DISP_STUB,
        9: KEY_STUB, 10: PWRSEQ, 17: WRITE_STUB, 18: TIME_STUB, 19: UI_STATE,
        24: MEMALIGN_STUB, 25: FAIL_STUB,
    }
    for idx, val in entries.items():
        struct.pack_into(ptr_fmt, api_tbl, idx * ptr_sz, val)
    mu.mem_write(API, bytes(api_tbl))

    # UiState: Ambient theme (SLOT_EXEC on, UI_CLASSIC off)
    ui = bytearray(64)
    struct.pack_into("<I", ui, 0x00, 1)                    # loaded
    struct.pack_into("<I", ui, 0x34, FLAG_SLOT_EXEC)       # policy_flags
    mu.mem_write(UI_STATE, bytes(ui))

    # SlotUiExt with the fake asset partition; asset_state=0 -> real loader path
    ext_sz = 72 if is_a64 else 48
    ext = bytearray(ext_sz)
    if not is_a64:
        # arm32 mirror dispatch: r4 must carry a fully valid LXE3 ext (module reads it).
        # On v64 the module initializes the RW-window ext itself from -D defaults.
        struct.pack_into("<I", ext, 0x00, 0x3345584C)      # "LXE3"
        struct.pack_into("<I", ext, 0x04, ext_sz)          # size >= sizeof(SlotUiExt)
    if is_a64:
        struct.pack_into("<Q", ext, 0x08, STR_ADDR)       # asset_part
        struct.pack_into("<Q", ext, 0x18, 0)              # asset_cache (loader allocates)
        struct.pack_into("<I", ext, 0x20, 0)              # asset_cache_len
        struct.pack_into("<I", ext, 0x24, 0)              # asset_state
        struct.pack_into("<Q", ext, 0x28, STR_ADDR + 16)  # device_model
        struct.pack_into("<Q", ext, 0x30, STR_ADDR + 32)  # device_soc
        struct.pack_into("<I", ext, 0x38, 0)              # ui_screen = MAIN
        struct.pack_into("<I", ext, 0x3C, 0)              # ui_sub_sel
        struct.pack_into("<I", ext, 0x40, 0)              # ui_flags
    else:
        struct.pack_into("<I", ext, 0x08, STR_ADDR)       # asset_part
        struct.pack_into("<I", ext, 0x10, 0)              # asset_cache
        struct.pack_into("<I", ext, 0x14, 0)              # asset_cache_len
        struct.pack_into("<I", ext, 0x18, 0)              # asset_state
        struct.pack_into("<I", ext, 0x1C, STR_ADDR + 16)  # device_model
        struct.pack_into("<I", ext, 0x20, STR_ADDR + 32)  # device_soc
        struct.pack_into("<I", ext, 0x24, 0)              # ui_screen
        struct.pack_into("<I", ext, 0x28, 0)              # ui_sub_sel
        struct.pack_into("<I", ext, 0x2C, 0)              # ui_flags
    mu.mem_write(EXT_ADDR, bytes(ext))
    put_cstr(STR_ADDR, "amba")
    put_cstr(STR_ADDR + 16, "iQOO Z8")
    put_cstr(STR_ADDR + 32, "MT6896")

    state: dict[str, object] = {
        "infos": [], "fails": [], "writes": [], "disp": [],
        "keys": {1: 0, 6: 0}, "pwr_seq": 0, "handles": {}, "bdev_ptr": BDEV_BASE,
        "alloc_ptr": ALLOC, "now_ms": 50000,
        "misc_bcab": _make_bcab(7, 7),
        "policy_raw": encode_policy(flags=FLAG_SLOT_EXEC, active_slot=0, boot_ticket=0),
    }

    def hook(uc: Uc, addr: int, _size: int, _ud: object) -> None:
        if addr == INFO_STUB:
            p = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            state["infos"].append(cstr_at(p))
        elif addr == FAIL_STUB:
            p = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            state["fails"].append(cstr_at(p))
        elif addr == OPEN_STUB:
            p = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            label = cstr_at(p, 32)
            h = int(state["bdev_ptr"])
            state["bdev_ptr"] = h + 0x100
            uc.mem_write(h, b"\x00" * 0x100)
            state["handles"][h] = label
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, h)
        elif addr == READ_STUB:
            if is_a64:
                h = uc.reg_read(UC_ARM64_REG_X0)
                dst = uc.reg_read(UC_ARM64_REG_X1)
                off = uc.reg_read(UC_ARM64_REG_X2)
                n = uc.reg_read(UC_ARM64_REG_X3)
            else:
                h = uc.reg_read(UC_ARM_REG_R0)
                dst = uc.reg_read(UC_ARM_REG_R1)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                n = struct.unpack("<I", bytes(uc.mem_read(sp, 4)))[0]
            label = state["handles"].get(h, "")
            if label == "amba" and 0 <= off < len(amba_blob):
                blob = amba_blob[off:off + n]
            elif label == work_part and ASSET_OFF <= off < ASSET_OFF + len(amba_blob):
                blob = amba_blob[off - ASSET_OFF: off - ASSET_OFF + n]  # v64 real layout
            elif label == "misc" and off == 0x800:
                blob = bytes(state["misc_bcab"])[:n]
            elif label == work_part and off == policy_off:
                blob = bytes(state["policy_raw"])[:n]
            else:
                blob = b""
            if blob:
                uc.mem_write(dst, blob)
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, len(blob))
        elif addr == WRITE_STUB:
            if is_a64:
                h = uc.reg_read(UC_ARM64_REG_X0)
                src = uc.reg_read(UC_ARM64_REG_X1)
                off = uc.reg_read(UC_ARM64_REG_X2)
                n = uc.reg_read(UC_ARM64_REG_X3)
            else:
                h = uc.reg_read(UC_ARM_REG_R0)
                src = uc.reg_read(UC_ARM_REG_R1)
                off = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                sp = uc.reg_read(UC_ARM_REG_SP)
                n = struct.unpack("<I", bytes(uc.mem_read(sp, 4)))[0]
            label = state["handles"].get(h, "")
            state["writes"].append((label, off, bytes(uc.mem_read(src, n))))
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, n)
        elif addr == KEY_STUB:
            code_k = uc.reg_read(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0)
            v = int(state["keys"].get(code_k, 0))
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, v)
        elif addr == DISP_STUB:
            if is_a64:
                r = (uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_X1),
                     uc.reg_read(UC_ARM64_REG_X2), uc.reg_read(UC_ARM64_REG_X3))
            else:
                r = (uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                     uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3))
            state["disp"].append(r)
        elif addr == TIME_STUB:
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, int(state["now_ms"]))
        elif addr == MEMALIGN_STUB:
            if is_a64:
                align = uc.reg_read(UC_ARM64_REG_X0)
                sz = uc.reg_read(UC_ARM64_REG_X1)
            else:
                align = uc.reg_read(UC_ARM_REG_R0)
                sz = uc.reg_read(UC_ARM_REG_R1)
            cur = int(state["alloc_ptr"])
            if align > 1 and (cur % align) != 0:
                cur = (cur + align - 1) & ~(align - 1)
            state["alloc_ptr"] = cur + sz
            uc.reg_write(UC_ARM64_REG_X0 if is_a64 else UC_ARM_REG_R0, cur)

    mu.hook_add(UC_HOOK_CODE, hook, begin=STUB_BASE, end=FAIL_STUB + 4)

    # NB: NO per-access alignment hook here on purpose. A UC_HOOK_MEM_READ|WRITE
    # callback costs one Python round-trip per access -- a single full-screen fill
    # is ~2.5M stores, which makes the ARMv7 anim run minutes-slow. SCTLR.A=1
    # compliance is already enforced statically (-mno-unaligned-access) and by
    # the strict-align hook in the headless _emu_verify_arch instance.

    def call(event: int, arg: int = 0, limit: int = 400_000_000) -> int:
        # Full-screen draws + ~511 KiB CRC + per-pixel glows need tens of millions
        # of instructions per event; the anim instance gets a far larger budget.
        mu.mem_write(PWRSEQ, struct.pack("<I", int(state["pwr_seq"]) & 0xFFFFFFFF))
        if is_a64:
            mu.reg_write(UC_ARM64_REG_SP, STACK)
            mu.reg_write(UC_ARM64_REG_LR, SENTINEL)
            mu.reg_write(UC_ARM64_REG_X0, BASE)
            mu.reg_write(UC_ARM64_REG_X1, len(code))
            mu.reg_write(UC_ARM64_REG_X2, API)
            mu.reg_write(UC_ARM64_REG_X3, event)
            mu.reg_write(UC_ARM64_REG_X4, arg)
            mu.emu_start(BASE, SENTINEL, count=limit)
            return mu.reg_read(UC_ARM64_REG_X0)
        mu.reg_write(UC_ARM_REG_SP, STACK)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL)
        mu.reg_write(UC_ARM_REG_R0, BASE)
        mu.reg_write(UC_ARM_REG_R1, len(code))
        mu.reg_write(UC_ARM_REG_R2, API)
        mu.reg_write(UC_ARM_REG_R3, event)
        mu.mem_write(STACK, struct.pack("<I", arg & 0xFFFFFFFF))
        mu.emu_start(BASE, SENTINEL, count=limit)
        return mu.reg_read(UC_ARM_REG_R0)

    def px(x: int, y: int) -> int:
        return struct.unpack("<I", bytes(mu.mem_read(FB_VA + (y * FB_STRIDE + x) * 4, 4)))[0]

    def rgb(p: int) -> tuple[int, int, int]:
        return ((p >> 16) & 0xFF, (p >> 8) & 0xFF, p & 0xFF)

    def ui_rd(off: int) -> int:
        return struct.unpack_from("<I", bytes(mu.mem_read(UI_STATE + off, 4)), 0)[0]

    def ext_rd(off: int) -> int:
        return struct.unpack_from("<I", bytes(mu.mem_read(EXT_ADDR + off, 4)), 0)[0]

    def an_tick(key: int = 0, dt_ms: int = 30) -> int:
        # Per-route key ABI: caller passes 2 = Vol-Dn, 3 = PWR.
        # v64: Vol-Dn device code is 6 and PWR is the pwr_seq counter.
        # armv7: the Y7s mirror normalizes to key 2 / boolean key 3.
        state["now_ms"] = int(state["now_ms"]) + dt_ms
        state["keys"] = {1: 0, 2: 0, 3: 0, 6: 0}
        if key == 3:
            if is_a64:
                state["pwr_seq"] = int(state["pwr_seq"]) + 1
            else:
                state["keys"][3] = 1
        elif key:
            state["keys"][6 if (key == 2 and is_a64) else key] = 1
        return call(3, EXT_ARG)

    def an_settle(n: int = 2, dt_ms: int = 90) -> None:
        for _ in range(n):
            an_tick(0, dt_ms)

    def an_jump() -> None:
        """Fast-forward a running animation to its final frame in ONE tick
        (elapsed >= dur_ms -> p_q8 = 256, anim finishes without per-frame
        full-content redraws; page-X frames redraw both pages, so settling
        frame-by-frame is needlessly expensive in the emulator)."""
        an_tick(0, 300)

    # Row sampling points (AMB_ANIM_FOCUS_MAIN): pill rows at base_y=518 step 212,
    # pill rect = ry0+10 .. +202; ry0+22 is inside the pill but above the icon box
    # (icon top = content cy-64 = ry0+92), so it samples pure gradient/background.
    PILL_Y = [518 + i * 212 + 22 for i in range(5)]
    GAP_Y = 726  # between row 0 pill bottom (720) and row 1 divider line (730)

    # ---- 1. Logo: assets load through bio_read, full-screen flush exactly once ----
    rc_logo = call(2, EXT_ARG)
    assert rc_logo == 1, (rc_logo, state["infos"], state["fails"], ext_rd(EXT_STATE))
    assert state["infos"] == ["SLTX-C:AMB_LOGO_OK"], state["infos"]
    assert state["disp"] == [(0, 0, FB_W, FB_H)], state["disp"]
    assert ext_rd(EXT_STATE) == 1  # asset_state = loaded (real CRC-verified loader path)
    # Aurora takeover (L3): the remote UI_STATE query must report the theme the slot actually
    # selected -- AMBIENT when the ambient UI is compiled in, CLASSIC for the classic-only build.
    state["infos"].clear()
    assert call(7, 4) == 1, (state["infos"], state["fails"])
    want_ui = "UI:CLASSIC_OK" if no_ambient else "UI:AMBIENT_OK"
    assert state["infos"] == [want_ui], (want_ui, state["infos"])
    print(f"  [AURORA] PASS: remote UI_STATE -> {want_ui}")
    cache = struct.unpack_from(ptr_fmt, bytes(mu.mem_read(EXT_ADDR + EXT_CACHE, ptr_sz)))[0]
    assert ALLOC <= cache < ALLOC + 0x100000
    rt_magic = struct.unpack_from("<I", bytes(mu.mem_read(cache + rt_off, 4)))[0]
    assert rt_magic == AMB_ANIM_RT_MAGIC

    def rt_kind() -> int:
        return struct.unpack_from("<I", bytes(mu.mem_read(cache + rt_off + 4, 4)))[0]

    # ---- 2. Focus glide row 0 -> 1: lead frame = one LOCAL dirty rect ----
    assert px(540, GAP_Y) == 0xFF0F141F, hex(px(540, GAP_Y))
    state["disp"].clear()
    assert an_tick(2, 30) == 1  # Vol-Dn edge: sel 0 -> 1
    assert len(state["disp"]) == 1, state["disp"]
    ux, uy, uw, uh = state["disp"][0]
    assert uw < FB_W and uh <= 460, f"expected local dirty rect for focus glide, got {state['disp'][0]}"
    an_tick(0, 30)  # release + mid-flight frame (t=60ms of 180ms)
    r_m, g_m, b_m = rgb(px(540, GAP_Y))
    assert b_m > 0x90 and b_m > r_m + 0x50, f"expected sliding blue pill across gap, got RGB=({r_m},{g_m},{b_m})"
    an_settle()  # settle past 180 ms
    state["disp"].clear()
    an_tick(0, 30)
    assert not state["disp"], f"animation failed to stop cleanly after settle: {state['disp']}"
    assert rt_kind() == 0
    assert ui_rd(4) == 1
    # Settled pixels: row 0 dark, gap dark, row 1 selected (electric blue pill)
    assert px(540, PILL_Y[0]) == 0xFF0F141F, hex(px(540, PILL_Y[0]))
    assert px(540, GAP_Y) == 0xFF0F141F, hex(px(540, GAP_Y))
    assert rgb(px(540, PILL_Y[1]))[2] > 0xA0, hex(px(540, PILL_Y[1]))

    # ---- 3. Mid-flight interrupt: 1 -> 2, interrupted at t=60ms -> redirected to 3 ----
    assert an_tick(2, 30) == 1  # sel 1 -> 2 (lead)
    an_tick(0, 30)              # release + mid-flight
    assert an_tick(2, 30) == 1  # interrupt mid-flight: sel 2 -> 3
    an_settle()
    assert ui_rd(4) == 3
    assert px(540, PILL_Y[1]) == 0xFF0F141F, f"stale pixel on row 1 after redirect: 0x{px(540, PILL_Y[1]):08x}"
    assert px(540, PILL_Y[2]) == 0xFF0F141F, f"stale pixel on row 2 after redirect: 0x{px(540, PILL_Y[2]):08x}"
    assert rgb(px(540, PILL_Y[3]))[2] > 0xA0, hex(px(540, PILL_Y[3]))

    # ---- 4. Wrap-around cross-fade row 4 -> 0 ----
    an_tick(2, 30)
    an_settle()
    assert ui_rd(4) == 4
    assert an_tick(2, 30) == 1  # wrap 4 -> 0 (cross-card fade)
    an_tick(0, 30)              # mid-flight: BOTH rows partially lit
    b_r4 = rgb(px(540, PILL_Y[4]))[2]
    b_r0 = rgb(px(540, PILL_Y[0]))[2]
    assert b_r4 > 0x28 and b_r0 > 0x38, f"expected wrap cross-fade on both rows, got b_r4={b_r4} b_r0={b_r0}"
    an_settle()
    assert px(540, PILL_Y[4]) == 0xFF0F141F, hex(px(540, PILL_Y[4]))
    assert rgb(px(540, PILL_Y[0]))[2] > 0xA0, hex(px(540, PILL_Y[0]))

    # ---- 5. Modal pop-in (full flush frame 0) + Cancel->Confirm button morph ----
    state["disp"].clear()
    assert an_tick(3, 30) == 1  # PWR on sel=0 -> opens Modal (AMB_ANIM_MODAL_IN)
    assert (0, 0, FB_W, FB_H) in state["disp"], state["disp"]
    state["disp"].clear()
    an_tick(0, 30)              # release + pop-in mid-frame -> LOCAL modal rect
    assert len(state["disp"]) == 1 and state["disp"][0][2] < 752, state["disp"]
    an_jump()
    # Cancel (blue) -> Confirm (amber): AMB_ANIM_MODAL_BTN local slide
    state["disp"].clear()
    assert an_tick(2, 30) == 1  # Vol-Dn toggles dlg_choice 0 -> 1
    assert len(state["disp"]) == 1 and state["disp"][0][2] <= FB_W, state["disp"]
    an_jump()
    assert ui_rd(0x0C) == 1     # dlg_choice = Confirm
    # Confirm with act=0 (Boot Android) is a HALT path -- cancel instead:
    # restore Cancel, then PWR closes the modal and redraws the main page.
    an_tick(2, 30)              # toggle back to Cancel
    an_jump()
    assert ui_rd(0x0C) == 0
    state["disp"].clear()
    assert an_tick(3, 30) == 1  # PWR with Cancel -> close modal, redraw main
    assert ext_rd(EXT_SCREEN) == 0    # back on MAIN
    assert (0, 0, FB_W, FB_H) in state["disp"], state["disp"]
    an_jump()

    # ---- 6. MAIN -> TOOLS page transition (AMB_ANIM_PAGE_X), then back ----
    for _i in range(4):
        assert an_tick(2, 30) == 1, _i  # sel +1 (press edge)
        an_tick(0, 30)                  # release beat
    assert ui_rd(4) == 4
    state["disp"].clear()
    assert an_tick(3, 30) == 1  # PWR on Tools row -> page push to TOOLS
    assert ext_rd(EXT_SCREEN) == 1    # AMB_SCR_TOOLS
    an_jump()
    state["disp"].clear()
    an_tick(0, 30)
    assert not state["disp"], f"page transition failed to settle: {state['disp']}"
    assert rt_kind() == 0
    # Tools focus glide row 0 -> 1 (AMB_ANIM_FOCUS_TOOLS, rows at 364 step 204):
    # pill band sample = ry0+22 (above the icon box top at cy-59 = ry0+43)
    ty = [364 + i * 204 + 22 for i in range(6)]
    assert an_tick(2, 30) == 1
    an_settle()
    assert ext_rd(EXT_SUB) == 1   # ui_sub_sel = 1
    assert rgb(px(540, ty[1]))[2] > 0xA0, hex(px(540, ty[1]))
    # Back to MAIN
    for _ in range(4):
        assert an_tick(2, 30) == 1  # sub_sel +1 (press edge)
        an_tick(0, 30)              # release beat
    an_settle()
    assert ext_rd(EXT_SUB) == 5
    state["disp"].clear()
    assert an_tick(3, 30) == 1  # PWR on ESC -> page pop back to MAIN
    assert ext_rd(EXT_SCREEN) == 0
    an_jump()

    # ---- 7. A/B slot tools (LK_FORGE_AB_SLOTS builds): slot-switch modal on fb ----
    if ab_slots_ui:
        assert ui_rd(4) == 4  # still on the Tools entry row after section 6
        assert an_tick(3, 30) == 1  # PWR -> push TOOLS (sub_sel resets to 0)
        an_jump()
        assert ext_rd(EXT_SCREEN) == 1 and ext_rd(EXT_SUB) == 0
        state["writes"].clear()
        state["infos"].clear()
        assert an_tick(3, 30) == 1  # open slot-switch modal
        assert ext_rd(EXT_SCREEN) == 4
        an_jump()
        an_tick(2, 30)          # dlg_choice -> Confirm
        an_jump()
        assert ui_rd(0x0C) == 1
        assert an_tick(3, 30) == 1  # PWR: execute handle_switch_active_slot
        assert state["infos"] == ["FBUI:SLOT_SWITCH_B"], state["infos"]
        assert len(state["writes"]) == 1
        lbl, off, out_bcab = state["writes"][0]
        assert lbl == "misc" and off == 0x800
        assert out_bcab[1] == ord("b") and out_bcab[0x0C] == 0x7E and out_bcab[0x0E] == 0x7F
        assert ext_rd(EXT_SCREEN) == 1  # modal closes back to TOOLS

    print(f"[ANIM-{tag}] PASS: full-event 60FPS animation verification (AMBA v2 real asset path)")


def _profile_sltx_max_body(profile: Path | None) -> int:
    """SLTX body cap declared by the device profile (0 = unknown, keep the 64 KiB default).

    The slot body grows with features (PING/STATUS/EXPDB/UI_STATE...), and the window is
    per-device: z8 65,564 B and Y7s 65,584 B are already over the old default. Deriving the
    cap from [layout] keeps every target building without hand-passing --max-body.
    """
    if profile is None:
        return 0
    try:
        from core.profile_loader import load_profile
        lay = (load_profile(profile) or {}).get("layout") or {}
    except Exception:
        return 0
    mb = int(str(lay.get("sltx_max_body") or 0), 0)
    if not mb and lay.get("sltx_max_end") and lay.get("sltx_off"):
        mb = int(str(lay["sltx_max_end"]), 0) - int(str(lay["sltx_off"]), 0)
    return mb


def build_c_route(profile: Path | None, *, work_part: str = "lk_a") -> tuple[bytes, bytes]:
    """Build the arm64 C-route module exactly as install-fbui flashes it.

    SINGLE SOURCE for scripts/slot_ctl.py (cm-5), build_slot_c.main() and
    verify/emu_v24.py's E10 real-L0 lifecycle: the v64 module always gets
    LK_FORGE_RW_EXT (x4 arg is never a pointer) plus the baked asset defaults.
    """
    defines, _fb_syms = profile_defines(profile, "arm64") if profile is not None else ([], None)
    dev = load_device_info_from_profile(profile)
    extra = list(defines)
    extra.append("-DLK_FORGE_RW_EXT")
    extra.append(f"-DAMB_ASSET_OFF=0x{int(dev['ambient_asset_off']):X}u")
    branding = {
        "AMB_ASSET_MODEL": str(dev["model"]),
        "AMB_ASSET_SOC": str(dev["soc"]),
    }
    return compile_arch(
        "arm64",
        ROOT / "src" / "slot_universal.c",
        out_dir=DEFAULT_OUT_DIR,
        work_part=work_part,
        max_body=_profile_sltx_max_body(profile),
        extra_defines=extra,
        branding=branding,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compile & Unicorn-verify cross-arch freestanding C SLTX slot")
    ap.add_argument("--arch", choices=("all", "arm64", "armv7"), default="all")
    ap.add_argument("--src", default=str(ROOT / "src" / "slot_universal.c"))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument("--work-part", default="lk_a", help="Default work partition name for EVT_ISSUE_TICKET")
    ap.add_argument("--policy-off", default=f"0x{POLICY_DEFAULT_OFF:X}", help="POLICY page byte offset")
    ap.add_argument("--expdb-ring-off", default="0x7E00000", help="2 MiB expdb tail ring byte offset")
    ap.add_argument("--amb-asset-part", default="",
                    help="Override AMB_ASSET_PART (partition holding the AMBA v2 pack, e.g. lk2)")
    ap.add_argument("--amb-asset-off", default=None,
                    help="Override AMB_ASSET_OFF (byte offset of the AMBA v2 pack, e.g. 0)")
    ap.add_argument("--max-body", default=0,
                    help="Override the SLTX body cap in bytes (0 = format default 64 KiB); "
                         "must match the mirror [layout].sltx_max_body")
    ap.add_argument("--no-emu", action="store_true", help="Compile & pack SLTX only (skip Unicorn checks)")
    ap.add_argument("--aod-test", action="store_true",
                    help="also drive the Classic ABL idle->predim->AOD sequence (2059 ticks)")
    ap.add_argument("--anim", action="store_true",
                    help="Opt-in full-event 60FPS animation verification (fake fb + real AMBA v2 "
                         "pack). ARM64 only by default -- ARMv7 has its own Y7s animation suite "
                         "(verify/emu_arm32_y7s.py) and the C A32 ABI/alignment is covered by the "
                         "default headless emu; set LK_FORGE_SLOT_C_ANIM_ALL=1 to force both arches")
    ap.add_argument("--profile", default=None,
                    help="Device profile TOML: injects versioned branding + (arm64) the full "
                    "fb_boot staging/UEFI symbol table when the profile carries all 18 fbui_pro symbols")
    ap.add_argument("--define", action="append", default=[],
                    help="Extra -D define for the C slot build (repeatable). E.g. "
                    "--define SLOT_NO_AMBIENT for the classic-only build on size-constrained "
                    "ARMv7 targets (SLTX body capped at 64 KiB).")
    a = ap.parse_args(argv)

    src = Path(a.src)
    out_dir = Path(a.out_dir)
    policy_off = int(a.policy_off, 0)
    expdb_ring_off = int(a.expdb_ring_off, 0)
    arches = ("arm64", "armv7") if a.arch == "all" else (a.arch,)
    profile = Path(a.profile) if a.profile else None

    for arch in arches:
        extra_defines: list[str] | None = None
        fb_syms: dict[str, int] | None = None
        if profile is not None:
            extra_defines, fb_syms = profile_defines(profile, arch)
            if arch == "arm64":
                mode = "full fb_boot + UEFI" if fb_syms else "demo boot (profile lacks fbui_pro symbols)"
                print(f"[PROFILE] {profile.name} [{arch}]: {mode}")
        if a.define:
            _norm = [d if d.startswith("-D") else f"-D{d}" for d in a.define]
            extra_defines = list(extra_defines or []) + _norm
        branding = None
        if arch != "arm64":
            if a.amb_asset_part:
                branding = dict(branding or {})
                branding["AMB_ASSET_PART"] = a.amb_asset_part
            if a.amb_asset_off is not None:
                extra_defines = list(extra_defines or []) + [
                    f"-DAMB_ASSET_OFF=0x{int(a.amb_asset_off, 0):08x}u"
                ]
        if arch == "arm64":
            # v64 route: x4 is never a pointer; ext lives in the loader's RW
            # scratch window. build_c_route is the SINGLE SOURCE shared with
            # slot_ctl install-fbui and emu_v24's E10 real-L0 lifecycle.
            code, _sltx = build_c_route(profile, work_part=a.work_part)
        else:
            code, _sltx = compile_arch(
                arch,
                src,
                out_dir=out_dir,
                work_part=a.work_part,
                policy_off=policy_off,
                expdb_ring_off=expdb_ring_off,
                max_body=(int(a.max_body) if isinstance(a.max_body, int) and int(a.max_body)
                          else int(str(a.max_body), 0) if not isinstance(a.max_body, int)
                          else _profile_sltx_max_body(profile)),
                extra_defines=extra_defines,
                branding=branding,
            )
        if not a.no_emu:
            _emu_verify_arch(
                arch,
                code,
                work_part=a.work_part,
                policy_off=policy_off,
                expdb_ring_off=expdb_ring_off,
                fb_syms=fb_syms,
                ab_slots_ui=("-DLK_FORGE_AB_SLOTS" in (extra_defines or [])),
                no_ambient=("-DSLOT_NO_AMBIENT" in (extra_defines or [])),
                aod_test=bool(a.aod_test),
            )
            if a.anim and (arch == "arm64" or os.environ.get("LK_FORGE_SLOT_C_ANIM_ALL") == "1"):
                _emu_anim_verify(
                    arch,
                    code,
                    work_part=a.work_part,
                    policy_off=policy_off,
                    ab_slots_ui=("-DLK_FORGE_AB_SLOTS" in (extra_defines or [])),
                    no_ambient=("-DSLOT_NO_AMBIENT" in (extra_defines or [])),
                )

    print(f"CROSS-ARCH FREESTANDING C SLTX: ALL PASS ({' + '.join(arches)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
