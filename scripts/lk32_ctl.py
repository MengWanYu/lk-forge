#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/lk32_ctl.py -- Host controller for ARMv7/ARM64 LK `oem stg1` subcommands.

Targets mirror builds whose `oem stg1` handler implements:
  oem stg1 slot         <- stage a SLTX package first (CRC32-verified + hot-reloaded on device)
  oem stg1 policy       <- stage a 32 B POLICY page first (CRC32-verified + reloaded on device)
  oem stg1 remote <hex> <- dispatch EVT_REMOTE_CMD (7) with a u32 argument

expdb page bounds are read from the selected profile [layout] expdb_ring_size
(64 B pages), so MT6991's 0x3FF000 ring exposes 65,472 pages.

Usage:
  python scripts/lk32_ctl.py --serial <SN> remote ping
  python scripts/lk32_ctl.py --serial <SN> remote status
  python scripts/lk32_ctl.py --serial <SN> remote 0x100
  python scripts/lk32_ctl.py --serial <SN> expdb --page 0 --count 16 --out expdb.txt
  python scripts/lk32_ctl.py --serial <SN> slot out/slot_c/slot_universal_armv7.sltx
  python scripts/lk32_ctl.py --serial <SN> policy --enable --dbglog on
  python scripts/lk32_ctl.py --serial <SN> policy --flags 0x33F --ticket 1
  python scripts/lk32_ctl.py --self-test

Redlines enforced before any fastboot process is spawned:
  - work slot comes from the profile [slot_policy] (never the fallback slot, never preloader).
  - SLTX packages are fully validated (magic/version/hdr CRC/body CRC/bounds) and must fit the
    profile [layout] sltx window (sltx_off .. min(sltx_max_end, partition_size)).
  - POLICY pages are encoded/re-verified locally with magic/version/IEEE CRC32 before staging.
"""
from __future__ import annotations

import argparse
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import resolve_fastboot
from core.policy import (
    DEFAULT_POLICY_FLAGS,
    FLAG_AOD_DISABLE,
    FLAG_AUTO_BOOT,
    FLAG_BOOT_BANNER,
    FLAG_BRAND_LOCKUP,
    FLAG_DEBUG_LOG,
    FLAG_FALLBACK_RO,
    FLAG_FBUI_FOOTER,
    FLAG_LOCK_BADGE,
    FLAG_MODE_BANNER,
    FLAG_OVERLAY_VISUAL,
    FLAG_PRELOADER_RO,
    FLAG_SLOT_EXEC,
    FLAG_UI_CLASSIC,
    POLICY_SIZE,
    decode_policy,
    decode_policy_flags,
    encode_policy,
    sync_legacy_banner_bit,
)
from core.fbui_ambient_parts.assets import (
    AMBIENT_ASSET_MAGIC,
    AMBIENT_ASSET_MAX_LEN,
    AMBIENT_ASSET_VERSION,
    build_ambient_asset_blob,
)
from core.profile_loader import load_profile
from core.slot_policy import load_slot_policy, refuse_fallback_write, resolve_work_slot
from core.slotfmt import (
    EXPDB_DEFAULT_RING_SIZE,
    layout_from_profile,
    validate_sltx_bounds,
    verify_slot_package,
)

DEFAULT_PROFILE = ROOT / "profiles" / "devices" / "vivo" / "y7s" / "fw" / "a11-k68v1.toml"

REMOTE_CMD_PING = 0x1
REMOTE_CMD_RESET_AB_RETRY = 0x2
REMOTE_CMD_STATUS = 0x3
REMOTE_CMD_UI_STATE = 0x4
REMOTE_CMD_EXPDB_BASE = 0x100
EXPDB_PAGE_SIZE = 64
EXPDB_MAX_PAGES = EXPDB_DEFAULT_RING_SIZE // EXPDB_PAGE_SIZE  # Z8 default 2 MiB ring
REMOTE_CMD_MAX = 0xFFFFFFFF

REMOTE_ALIASES = {
    "ping": REMOTE_CMD_PING,
    "status": REMOTE_CMD_STATUS,
    "ui": REMOTE_CMD_UI_STATE,
    "ui-state": REMOTE_CMD_UI_STATE,
    "retry-reset": REMOTE_CMD_RESET_AB_RETRY,
    "reset-ab-retry": REMOTE_CMD_RESET_AB_RETRY,
}

Runner = Callable[[Path, str, list[str], int], tuple[int, str]]


class HostValidationError(ValueError):
    """Fail-closed host-side validation error (raised before touching fastboot)."""


def run_fb_cmd(fb: Path, serial: str, args: list[str], timeout: int = 30) -> tuple[int, str]:
    cmd = [str(fb), "-s", serial, *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except OSError as exc:
        return 2, f"ERROR: failed to execute fastboot ({fb}): {exc}"
    except subprocess.TimeoutExpired:
        return 2, f"ERROR: fastboot timed out after {timeout}s: {' '.join(cmd)}"
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode, out


def _parse_u32(raw: str, *, what: str) -> int:
    s = raw.strip()
    if not s:
        raise HostValidationError(f"{what}: empty value")
    if s.lower().startswith("0x"):
        if len(s) - 2 > 8 or not s[2:]:
            raise HostValidationError(f"{what}: invalid 32-bit hex value {raw!r}")
        try:
            val = int(s, 16)
        except ValueError as exc:
            raise HostValidationError(f"{what}: invalid value {raw!r}") from exc
    elif s.isdigit():
        val = int(s, 10)
    else:
        raise HostValidationError(f"{what}: invalid value {raw!r}")
    if not (0 <= val <= 0xFFFFFFFF):
        raise HostValidationError(f"{what}: {raw!r} out of u32 range")
    return val


def expdb_max_pages(prof: dict[str, Any]) -> int:
    """Return the profile-declared 64 B expdb ring page count (fail-closed)."""
    lay = layout_from_profile(prof)
    size = lay["expdb_ring_size"]
    if size <= 0 or size % EXPDB_PAGE_SIZE:
        raise HostValidationError(
            f"[layout].expdb_ring_size 0x{size:x} is not a positive multiple of {EXPDB_PAGE_SIZE}"
        )
    pages = size // EXPDB_PAGE_SIZE
    if REMOTE_CMD_EXPDB_BASE + pages - 1 > REMOTE_CMD_MAX:
        raise HostValidationError(
            f"[layout].expdb_ring_size 0x{size:x} yields {pages} pages; "
            "EVT_REMOTE_CMD page range overflows u32"
        )
    return pages


def parse_expdb_page(raw: str, *, max_pages: int = EXPDB_MAX_PAGES) -> int:
    page = _parse_u32(raw, what="expdb page")
    if page >= max_pages:
        raise HostValidationError(
            f"expdb page {page} out of bounds (max {max_pages - 1} = profile ring / 64 B - 1)"
        )
    return page


def expdb_remote_cmd(page: int, *, max_pages: int = EXPDB_MAX_PAGES) -> int:
    if not (0 <= page < max_pages):
        raise HostValidationError(f"expdb page {page} out of bounds")
    return REMOTE_CMD_EXPDB_BASE + page


def parse_remote_arg(raw: str, *, max_pages: int = EXPDB_MAX_PAGES) -> int:
    """Map an alias / expdb:<page> / hex / decimal token to an EVT_REMOTE_CMD u32 argument."""
    s = raw.strip()
    if not s:
        raise HostValidationError("remote: empty argument")
    low = s.lower()
    if low in REMOTE_ALIASES:
        return REMOTE_ALIASES[low]
    for prefix in ("expdb:", "expdb-page:", "expdb_page:"):
        if low.startswith(prefix):
            return expdb_remote_cmd(parse_expdb_page(s[len(prefix):], max_pages=max_pages), max_pages=max_pages)
    val = _parse_u32(s, what="remote")
    if val == 0:
        raise HostValidationError("remote: command 0 is not a defined EVT_REMOTE_CMD")
    return val


def _apply_toggle(flags: int, bit: int, choice: str | None) -> int:
    if choice is None:
        return flags
    return (flags | bit) if choice == "on" else (flags & ~bit)


def build_policy_bytes(a: argparse.Namespace) -> tuple[bytes, bool]:
    """Encode the 32 B POLICY page from CLI args. Returns (raw, corrupt_crc_negative_control)."""
    if a.disable:
        flags = 0
    elif a.flags is not None:
        try:
            explicit = int(a.flags, 0)
        except ValueError as exc:
            raise HostValidationError(f"--flags must be an integer: {a.flags!r}") from exc
        if not (0 <= explicit <= 0xFFFFFFFF):
            raise HostValidationError("--flags must fit in u32")
        flags = explicit
    else:
        flags = DEFAULT_POLICY_FLAGS | FLAG_SLOT_EXEC

    if not a.disable and not a.corrupt_crc:
        flags = _apply_toggle(flags, FLAG_AUTO_BOOT, a.autoboot)
        flags = _apply_toggle(flags, FLAG_DEBUG_LOG, a.dbglog)
        if a.banner == "on":
            flags |= FLAG_BOOT_BANNER | FLAG_OVERLAY_VISUAL
        elif a.banner == "off":
            flags &= ~(FLAG_BOOT_BANNER | FLAG_OVERLAY_VISUAL)
        flags = _apply_toggle(flags, FLAG_LOCK_BADGE, a.lock)
        flags = _apply_toggle(flags, FLAG_BRAND_LOCKUP, a.brand)
        flags = _apply_toggle(flags, FLAG_MODE_BANNER, a.mode_banner)
        flags = _apply_toggle(flags, FLAG_FBUI_FOOTER, a.footer)
        flags = _apply_toggle(flags, FLAG_FALLBACK_RO, a.fallback_ro)
        flags = _apply_toggle(flags, FLAG_PRELOADER_RO, a.preloader_ro)
        if a.ui == "classic":
            flags |= FLAG_UI_CLASSIC
        elif a.ui == "ambient":
            flags &= ~FLAG_UI_CLASSIC
        if a.aod == "off":
            flags |= FLAG_AOD_DISABLE
        elif a.aod == "on":
            flags &= ~FLAG_AOD_DISABLE
        flags = sync_legacy_banner_bit(flags)

    raw = encode_policy(flags=flags, active_slot=max(0, a.active_slot), boot_ticket=max(0, a.ticket))
    if a.corrupt_crc:
        bad = bytearray(raw)
        bad[8] ^= 0x02  # flip a flags bit without recomputing CRC32 -> device must fail closed
        raw = bytes(bad)
        if decode_policy(raw)["valid"]:
            raise HostValidationError("internal error: corrupt-crc page unexpectedly valid")
        return raw, True
    dec = decode_policy(raw)
    if not dec["valid"] or len(raw) != POLICY_SIZE:
        raise HostValidationError(f"internal error: encoded POLICY invalid ({dec.get('reason')})")
    return raw, False


def validate_amba_blob(blob: bytes) -> dict[str, int]:
    if len(blob) < 20:
        raise HostValidationError(f"AMBA v2 blob too small: {len(blob)} B")
    magic, ver, raw_len, crc = struct.unpack_from("<IIII", blob, 0)
    if magic != AMBIENT_ASSET_MAGIC or ver != AMBIENT_ASSET_VERSION:
        raise HostValidationError(f"AMBA v2 bad header: magic=0x{magic:08x} ver={ver}")
    if raw_len < 4 or raw_len > AMBIENT_ASSET_MAX_LEN or len(blob) < 16 + raw_len:
        raise HostValidationError(f"AMBA v2 invalid raw_len=0x{raw_len:x} (blob={len(blob)} B)")
    got_crc = zlib.crc32(blob[16 : 16 + raw_len]) & 0xFFFFFFFF
    if got_crc != crc:
        raise HostValidationError(f"AMBA v2 CRC32 mismatch: got 0x{got_crc:08x}, hdr 0x{crc:08x}")
    return {"raw_len": raw_len, "crc32": crc, "total_len": 16 + raw_len}


def validate_sltx_package(pkg: bytes, prof: dict[str, Any]) -> dict[str, Any]:
    v = verify_slot_package(pkg)
    if not v["valid"]:
        raise HostValidationError(f"SLTX package rejected: {v['reason']}")
    lay = layout_from_profile(prof)
    validate_sltx_bounds(
        lay["sltx_off"],
        len(pkg),
        sltx_max_end=lay["sltx_max_end"],
        partition_size=lay["partition_size"],
    )
    return v


def resolve_ctx(
    a: argparse.Namespace,
    *,
    fb_override: Path | None = None,
    prof: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any], str]:
    """Load profile, run slot redlines, resolve fastboot binary."""
    prof_path = Path(a.profile)
    if prof is None:
        if not prof_path.is_file():
            raise HostValidationError(f"profile not found: {prof_path}")
        prof = load_profile(prof_path)
    sp = load_slot_policy(prof_path)
    work_slot = resolve_work_slot(prof_path, a.work_slot)
    refuse_fallback_write(work_slot, sp["fallback"])
    if work_slot.lower().startswith("preloader"):
        raise HostValidationError(f"refusing preloader work slot {work_slot!r}")
    if fb_override is not None:
        return fb_override, prof, work_slot
    fb, fb_err = resolve_fastboot(a.fastboot)
    if fb is None:
        raise HostValidationError(fb_err)
    return Path(fb), prof, work_slot


def _stage_then_subcmd(
    fb: Path,
    serial: str,
    payload: bytes,
    subcmd: str,
    *,
    runner: Runner,
    timeout: int = 30,
) -> tuple[int, str]:
    with tempfile.NamedTemporaryFile(prefix="lk32stg_", suffix=".bin", delete=False) as tf:
        tf.write(payload)
        tmp_path = Path(tf.name)
    try:
        rc1, out1 = runner(fb, serial, ["stage", str(tmp_path)], timeout)
        if rc1 != 0:
            return rc1, f"[stage failed]\n{out1}"
        rc2, out2 = runner(fb, serial, ["oem", "stg1", subcmd], timeout)
        combined = "\n".join(x for x in (out1, out2) if x)
        return rc2, combined
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _extract_info_lines(out: str) -> list[str]:
    lines = []
    for raw in out.splitlines():
        ln = raw.rstrip()
        if ln.startswith("(bootloader) "):
            lines.append(ln[len("(bootloader) "):])
        elif ln.startswith("(bootloader)"):
            lines.append(ln[len("(bootloader)"):].lstrip())
    return lines


def _parse_count(raw: str) -> int:
    try:
        count = int(str(raw), 0)
    except ValueError as exc:
        raise HostValidationError(f"invalid --count {raw!r}") from exc
    if count < 1 or count > 512:
        raise HostValidationError("--count must be in [1, 512]")
    return count


def execute(
    a: argparse.Namespace,
    *,
    runner: Runner = run_fb_cmd,
    fb_override: Path | None = None,
) -> int:
    """Run one CLI command; all validation happens before any runner invocation."""
    payload = b""
    subcmd = ""
    expdb_page = -1
    expdb_count = 0

    prof_path = Path(a.profile)
    if not prof_path.is_file():
        raise HostValidationError(f"profile not found: {prof_path}")
    prof = load_profile(prof_path)
    max_pages = expdb_max_pages(prof)

    if a.cmd == "policy":
        payload, corrupt = build_policy_bytes(a)
        dec = decode_policy(payload)
        view = decode_policy_flags(dec["flags"]) if dec["valid"] else {}
        if corrupt:
            print("[lk32_ctl] policy: negative control (bad CRC32) -> device must reply bad package")
        else:
            print(
                f"[lk32_ctl] policy flags=0x{dec['flags']:X} ticket={dec['boot_ticket']} "
                f"slot={dec['active_slot']} dbglog={int(view['debug_log'])} "
                f"ro_fb={int(view['fallback_ro'])} ro_pl={int(view['preloader_ro'])}"
            )
        subcmd = "policy"
    elif a.cmd == "slot":
        pkg_path = Path(a.sltx_file)
        if not pkg_path.is_file():
            raise HostValidationError(f"SLTX file not found: {pkg_path}")
        payload = pkg_path.read_bytes()
        subcmd = "slot"
    elif a.cmd == "assets":
        if not a.allow_lk2_ext:
            raise HostValidationError(
                "assets writes AMBA v2 to lk2 extension; pass --allow-lk2-ext to explicitly allow"
            )
        if a.builtin:
            payload = build_ambient_asset_blob()
        else:
            if not a.amba_file:
                raise HostValidationError("assets requires <amba_file> or --builtin")
            amba_path = Path(a.amba_file)
            if not amba_path.is_file():
                raise HostValidationError(f"AMBA file not found: {amba_path}")
            payload = amba_path.read_bytes()
        info = validate_amba_blob(payload)
        print(
            f"[lk32_ctl] assets: AMBA v2 {info['total_len']} B (raw {info['raw_len']} B, "
            f"crc32=0x{info['crc32']:08x}) -> lk2@0x0"
        )
        subcmd = "assets"
    elif a.cmd == "remote":
        cmd_val = parse_remote_arg(a.remote_arg, max_pages=max_pages)
        subcmd = f"remote 0x{cmd_val:x}"
    elif a.cmd == "expdb":
        expdb_page = parse_expdb_page(a.page, max_pages=max_pages)
        expdb_count = _parse_count(a.count)
        if expdb_page + expdb_count > max_pages:
            raise HostValidationError(
                f"expdb range [{expdb_page}, {expdb_page + expdb_count}) exceeds {max_pages} pages"
            )
    else:
        raise HostValidationError(f"unknown command {a.cmd!r}")

    fb, prof, work_slot = resolve_ctx(a, fb_override=fb_override, prof=prof)

    if a.cmd == "slot":
        v = validate_sltx_package(payload, prof)
        lay = layout_from_profile(prof)
        limit = min(lay["sltx_max_end"], lay["partition_size"])
        print(
            f"[lk32_ctl] slot: {len(payload)} B SLTX (body {v['body_len']} B) -> "
            f"{work_slot}@0x{lay['sltx_off']:X} (limit 0x{limit:X})"
        )
    elif a.cmd == "remote":
        print(f"[lk32_ctl] remote {a.remote_arg} -> {subcmd} (work={work_slot})")
    elif a.cmd == "expdb":
        chunks: list[str] = []
        for idx in range(expdb_page, expdb_page + expdb_count):
            rc, out = runner(
                fb, a.serial, ["oem", "stg1", f"remote 0x{expdb_remote_cmd(idx, max_pages=max_pages):x}"], a.timeout
            )
            info = _extract_info_lines(out)
            text = "".join(info)
            chunks.append(f"# page 0x{idx:04x} ({idx * EXPDB_PAGE_SIZE:#x})\n{text}\n")
            if rc != 0:
                print(f"[lk32_ctl] expdb page {idx}: fastboot rc={rc}\n{out}")
                return rc
        blob = "".join(chunks)
        if a.out:
            out_path = Path(a.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(blob, encoding="utf-8")
            print(f"[lk32_ctl] wrote {expdb_count} expdb page(s) -> {out_path}")
        else:
            sys.stdout.write(blob)
        return 0

    if a.cmd == "remote":
        rc, out = runner(fb, a.serial, ["oem", "stg1", subcmd], a.timeout)
    else:
        print(f"[lk32_ctl] {a.cmd} -> {work_slot} (serial {a.serial})")
        rc, out = _stage_then_subcmd(fb, a.serial, payload, subcmd, runner=runner, timeout=a.timeout)
    if out:
        print(out)
    return rc


def _add_policy_args(p_pol: argparse.ArgumentParser) -> None:
    g = p_pol.add_mutually_exclusive_group(required=True)
    g.add_argument("--enable", action="store_true", help="Enabled POLICY (slot exec + default flags)")
    g.add_argument("--disable", action="store_true", help="Fail-closed POLICY (flags=0)")
    g.add_argument("--flags", default=None, help="Explicit POLICY flags integer (e.g. 0x33F)")
    g.add_argument("--corrupt-crc", action="store_true", help="Negative control: bad-CRC POLICY page")
    p_pol.add_argument("--autoboot", choices=("on", "off"), default=None)
    p_pol.add_argument("--dbglog", choices=("on", "off"), default=None)
    p_pol.add_argument("--banner", choices=("on", "off"), default=None)
    p_pol.add_argument("--lock", choices=("on", "off"), default=None)
    p_pol.add_argument("--brand", choices=("on", "off"), default=None)
    p_pol.add_argument("--mode-banner", choices=("on", "off"), default=None)
    p_pol.add_argument("--footer", choices=("on", "off"), default=None)
    p_pol.add_argument("--fallback-ro", choices=("on", "off"), default=None)
    p_pol.add_argument("--preloader-ro", choices=("on", "off"), default=None)
    p_pol.add_argument("--ui", choices=("ambient", "classic"), default=None)
    p_pol.add_argument("--aod", choices=("on", "off"), default=None,
                       help="Toggle burn-in saver via FLAG_AOD_DISABLE (bit11: on=0, off=1)")
    p_pol.add_argument("--ticket", type=int, default=0)
    p_pol.add_argument("--active-slot", type=int, default=0)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="ARMv7 non-A/B LK oem stg1 host controller")
    ap.add_argument("--serial", default=None, help="Target fastboot serial (-s)")
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE))
    ap.add_argument("--work-slot", default=None, help="Override profile work slot (never fallback)")
    ap.add_argument("--fastboot", default=None, help="Path to fastboot binary")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--self-test", action="store_true", help="Run offline self-test (no device)")
    sub = ap.add_subparsers(dest="cmd")

    p_slot = sub.add_parser("slot", help="Validate + stage a SLTX package and run oem stg1 slot")
    p_slot.add_argument("sltx_file")

    p_ast = sub.add_parser("assets", help="Validate + stage AMBA v2 pack and run oem stg1 assets (lk2 ext)")
    p_ast.add_argument("amba_file", nargs="?", default=None)
    p_ast.add_argument("--builtin", action="store_true", help="Build AMBA v2 pack from core/fbui_ambient_parts")
    p_ast.add_argument("--allow-lk2-ext", action="store_true", help="Explicitly allow lk2 extension write")

    p_pol = sub.add_parser("policy", help="Encode + stage a 32 B POLICY page and run oem stg1 policy")
    _add_policy_args(p_pol)

    p_rem = sub.add_parser("remote", help="Run oem stg1 remote <hex> (ping/status/expdb:<page>/hex)")
    p_rem.add_argument("remote_arg")

    p_exp = sub.add_parser("expdb", help="Pull N 64 B expdb ring pages via oem stg1 remote 0x1xx")
    p_exp.add_argument("--page", default="0")
    p_exp.add_argument("--count", default="1")
    p_exp.add_argument("--out", default=None)
    return ap


def self_test() -> int:
    import contextlib
    import io

    class FakeRunner:
        def __init__(self) -> None:
            self.calls: list[tuple[list[str], bytes | None]] = []

        def __call__(self, fb: Path, serial: str, args: list[str], timeout: int) -> tuple[int, str]:
            staged = None
            if args[0] == "stage":
                staged = Path(args[1]).read_bytes()
            self.calls.append((list(args), staged))
            if args[0] == "stage":
                return 0, "Sending 'stage' OKAY"
            if "remote" in args:
                return 0, "(bootloader) REMOTE:PONG_A32\nOKAY [  0.001s]"
            return 0, "(bootloader) LKF: policy updated+reloaded\nOKAY [  0.001s]"

    fake_fb = ROOT / "fake-fastboot-selftest"
    parser = build_parser()
    if not DEFAULT_PROFILE.is_file():
        print("[FAIL] default Y7s profile missing")
        return 1
    prof = load_profile(DEFAULT_PROFILE)

    def run(argv: list[str], runner: FakeRunner) -> int:
        a = parser.parse_args(["--serial", "SELFTEST", *argv])
        return execute(a, runner=runner, fb_override=fake_fb)

    def expect_reject(argv: list[str]) -> None:
        fr = FakeRunner()
        try:
            rc = run(argv, fr)
        except (HostValidationError, ValueError):
            rc = 2
        assert rc == 2 and not fr.calls, (argv, rc, [c[0] for c in fr.calls])

    # 1. POLICY --enable + toggles: staged bytes must decode with exact expected bits
    fr = FakeRunner()
    assert run(["policy", "--enable", "--dbglog", "on", "--fallback-ro", "off"], fr) == 0
    assert [c[0][0] for c in fr.calls] == ["stage", "oem"], fr.calls
    assert fr.calls[1][0] == ["oem", "stg1", "policy"]
    staged = fr.calls[0][1] or b""
    assert len(staged) == POLICY_SIZE
    dec = decode_policy(staged)
    assert dec["valid"], dec
    view = decode_policy_flags(dec["flags"])
    assert view["slot_exec"] and view["debug_log"] and not view["fallback_ro"] and view["preloader_ro"], view
    assert not (dec["flags"] & FLAG_AUTO_BOOT)

    # 2. POLICY --disable -> fail-closed flags=0 page
    fr = FakeRunner()
    assert run(["policy", "--disable"], fr) == 0
    dec = decode_policy(fr.calls[0][1] or b"")
    assert dec["valid"] and dec["flags"] == 0

    # 3. POLICY --flags explicit + --ui classic + --aod off/on + ticket
    fr = FakeRunner()
    assert run(["policy", "--flags", "0x1", "--ui", "classic", "--aod", "off", "--ticket", "5"], fr) == 0
    dec = decode_policy(fr.calls[0][1] or b"")
    assert dec["valid"] and dec["flags"] == (0x1 | FLAG_UI_CLASSIC | FLAG_AOD_DISABLE) and dec["boot_ticket"] == 5
    fr = FakeRunner()
    assert run(["policy", "--flags", hex(0x1 | FLAG_AOD_DISABLE), "--aod", "on"], fr) == 0
    dec = decode_policy(fr.calls[0][1] or b"")
    assert dec["valid"] and dec["flags"] == 0x1

    # 4. POLICY --corrupt-crc negative control: staged page must fail CRC locally (device rejects)
    fr = FakeRunner()
    assert run(["policy", "--corrupt-crc"], fr) == 0
    assert not decode_policy(fr.calls[0][1] or b"")["valid"]
    expect_reject(["policy", "--flags", "0x100000000"])
    expect_reject(["policy", "--flags", "nope"])

    # 5. SLTX positive: valid package staged then oem stg1 slot
    from core.slotfmt import pack_slot_module

    body = bytes([0x00, 0x00, 0xA0, 0xE3, 0x1E, 0xFF, 0x2F, 0xE1])  # mov r0,#0; bx lr (ARM)
    pkg = pack_slot_module(body)
    with tempfile.TemporaryDirectory(prefix="lk32stgtest_") as td:
        good = Path(td) / "good.sltx"
        good.write_bytes(pkg)
        fr = FakeRunner()
        assert run(["slot", str(good)], fr) == 0
        assert fr.calls[1][0] == ["oem", "stg1", "slot"], fr.calls
        assert fr.calls[0][1] == pkg

        # 6. SLTX fail-closed negatives: nothing reaches fastboot
        bad_hdr = bytearray(pkg)
        bad_hdr[0] ^= 0xFF
        bad_body = bytearray(pkg)
        bad_body[-1] ^= 0x01
        bad_ver = bytearray(pkg)
        bad_ver[4] = 2
        negatives = [
            ("bad_magic", bytes(bad_hdr)),
            ("bad_body_crc", bytes(bad_body)),
            ("bad_version", bytes(bad_ver)),
            ("truncated", pkg[:-4]),
            ("short", b"SLTX"),
        ]
        for name, blob in negatives:
            p = Path(td) / f"{name}.sltx"
            p.write_bytes(blob)
            expect_reject(["slot", str(p)])

        # oversize package beyond profile sltx window (sltx_off..sltx_max_end) rejected before fastboot
        lay = layout_from_profile(prof)
        over = pack_slot_module(b"\x00" * 4 * 16) + b"\x00" * (lay["sltx_max_end"] - lay["sltx_off"])
        p_over = Path(td) / "over.sltx"
        p_over.write_bytes(over)
        expect_reject(["slot", str(p_over)])
        expect_reject(["slot", str(Path(td) / "missing.sltx")])

    v = validate_sltx_package(pkg, prof)
    assert v["valid"] and v["body_len"] == len(body)

    # 6b. AMBA v2 assets staging: requires --allow-lk2-ext + CRC32 validation
    amba_body = b"TEST_AMBA_V2_PAYLOAD_" + bytes(range(32))
    amba_blob = struct.pack("<IIII", AMBIENT_ASSET_MAGIC, AMBIENT_ASSET_VERSION, len(amba_body), zlib.crc32(amba_body) & 0xFFFFFFFF) + amba_body
    with tempfile.TemporaryDirectory(prefix="lk32ambatest_") as td:
        good_a = Path(td) / "good.amba"
        good_a.write_bytes(amba_blob)
        expect_reject(["assets", str(good_a)])  # missing --allow-lk2-ext
        fr = FakeRunner()
        assert run(["assets", str(good_a), "--allow-lk2-ext"], fr) == 0
        assert fr.calls[1][0] == ["oem", "stg1", "assets"] and fr.calls[0][1] == amba_blob
        bad_a = bytearray(amba_blob); bad_a[-1] ^= 0xFF
        p_bad_a = Path(td) / "bad.amba"
        p_bad_a.write_bytes(bytes(bad_a))
        expect_reject(["assets", str(p_bad_a), "--allow-lk2-ext"])
        # --builtin builds real AMBA v2 pack and passes validation
        fr = FakeRunner()
        assert run(["assets", "--builtin", "--allow-lk2-ext"], fr) == 0
        assert fr.calls[1][0] == ["oem", "stg1", "assets"]
        assert validate_amba_blob(fr.calls[0][1] or b"")["raw_len"] > 100000
    # 7. remote alias/hex mapping + bounds fail-closed
    assert parse_remote_arg("ping") == 0x1
    assert parse_remote_arg("status") == 0x3
    assert parse_remote_arg("ui") == 0x4
    assert parse_remote_arg("0x100") == 0x100
    assert parse_remote_arg("0X1") == 0x1
    assert parse_remote_arg("256") == 0x100
    assert parse_remote_arg("expdb:3") == 0x103
    assert parse_remote_arg("expdb:0x7fff") == REMOTE_CMD_EXPDB_BASE + 0x7FFF
    for bad in ("", "zzz", "0x123456789", "0x", "expdb:", "expdb:0x8000", "0"):
        try:
            parse_remote_arg(bad)
            raise AssertionError(f"expected reject: {bad!r}")
        except HostValidationError:
            pass
    fr = FakeRunner()
    assert run(["remote", "ping"], fr) == 0
    assert fr.calls[0][0] == ["oem", "stg1", "remote 0x1"] and fr.calls[0][1] is None
    expect_reject(["remote", "expdb:0x8000"])
    expect_reject(["remote", "bogus"])

    # 8. expdb page loop: bounded range + one remote invocation per page
    fr = FakeRunner()
    assert run(["expdb", "--page", "3", "--count", "2"], fr) == 0
    assert [c[0] for c in fr.calls] == [
        ["oem", "stg1", "remote 0x103"],
        ["oem", "stg1", "remote 0x104"],
    ], fr.calls
    expect_reject(["expdb", "--page", str(EXPDB_MAX_PAGES - 1), "--count", "2"])
    expect_reject(["expdb", "--page", "0", "--count", "999"])

    # 8b. Profile-driven expdb ring size: MT6991 declares a 0x3FF000 ring
    # (65,472 pages; highest valid page 0xFFBF / remote command 0x100BF).
    assert expdb_max_pages(prof) == EXPDB_MAX_PAGES
    mt_prof_path = ROOT / "profiles/devices/oneplus/ace-5-ultra/fw/plc110-16.0.8.300.toml"
    if mt_prof_path.is_file():
        mt_prof = load_profile(mt_prof_path)
        mt_max = expdb_max_pages(mt_prof)
        assert mt_max == 0x3FF000 // EXPDB_PAGE_SIZE == 0xFFC0
        assert parse_remote_arg("expdb:0xffbf", max_pages=mt_max) == 0x100BF
        try:
            parse_remote_arg("expdb:0xffc0", max_pages=mt_max)
            raise AssertionError("expected MT6991 expdb overflow reject")
        except HostValidationError:
            pass
        fr = FakeRunner()
        a_mt = parser.parse_args([
            "--serial", "SELFTEST", "--profile", str(mt_prof_path),
            "expdb", "--page", "0xffbf", "--count", "1",
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            rc = execute(a_mt, runner=fr, fb_override=fake_fb)
        assert rc == 0 and [c[0] for c in fr.calls] == [["oem", "stg1", "remote 0x100bf"]], fr.calls
        fr = FakeRunner()
        a_bad = parser.parse_args([
            "--serial", "SELFTEST", "--profile", str(mt_prof_path),
            "remote", "expdb:0xffc0",
        ])
        try:
            execute(a_bad, runner=fr, fb_override=fake_fb)
            raise AssertionError("expected MT6991 remote expdb overflow reject")
        except HostValidationError:
            pass
        assert not fr.calls

    # 9. Slot-policy redlines: fallback/preloader/mismatched work slot refused before fastboot
    try:
        refuse_fallback_write("lk2", "lk2")
        raise AssertionError("expected refuse_fallback_write to reject lk2")
    except ValueError:
        pass
    for bad_work in ("lk2", "preloader", "preloader1"):
        fr = FakeRunner()
        a = parser.parse_args(["--serial", "SELFTEST", "--work-slot", bad_work, "remote", "ping"])
        try:
            rc = execute(a, runner=fr, fb_override=fake_fb)
        except (HostValidationError, ValueError):
            rc = 2
        assert rc == 2 and not fr.calls, (bad_work, rc, fr.calls)

    # 10. Missing fastboot binary / bad args -> fail-closed exit 2 (no traceback, no runner calls)
    import contextlib
    import io

    missing = ROOT / "no-such-fastboot-binary.exe"
    quiet_cases = [
        ["--serial", "SELFTEST", "--fastboot", str(missing), "remote", "ping"],
        ["--serial", "SELFTEST", "--fastboot", str(missing), "policy", "--enable"],
        ["--serial", "SELFTEST", "policy", "--flags", "0x100000000"],
        ["--serial", "SELFTEST"],
        ["--serial", "SELFTEST", "remote", "bogus"],
    ]
    for argv in quiet_cases:
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = main(argv)
        assert rc == 2, (argv, rc)
        assert "ERROR:" in buf_err.getvalue(), (argv, buf_err.getvalue())

    print("[SELF-TEST] lk32_ctl.py: PASS (policy encode, SLTX validate, remote map, expdb bounds, redlines)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.cmd:
        print("ERROR: a subcommand is required (slot|policy|remote|expdb) or --self-test", file=sys.stderr)
        return 2
    if not a.serial:
        print("ERROR: --serial is required", file=sys.stderr)
        return 2
    try:
        return execute(a)
    except (HostValidationError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
