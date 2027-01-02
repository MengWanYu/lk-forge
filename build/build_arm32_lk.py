#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build/build_arm32_lk.py -- Offline ARMv7 non-A/B `lk` (lk1) self-contained image builder.

Builds a forged ARMv7 `lk` partition image strictly from a stock `lk.bin` + 3-tier profile:
  - Fails closed on stock SHA-256 mismatch (unless --allow-sha-mismatch for synthetic tests),
    partition size mismatch, non-zero tail region collision, or ANY `expect_bytes` mismatch.
  - Patches ONLY 3 tiny declared regions inside stock `lk`:
      1. 4-byte Thumb-2 BL at `hooks.fastboot_init_call_bin` -> Stage-0 Bootstrap Stub
      2. 2-byte null terminator at `hooks.stub_term_bin` (cleanly ends unreferenced I2C log fmt)
      3. Compact Thumb-2 Stage-0 Bootstrap Stub at `hooks.stub_slot_bin`
  - Writes Mirror Stage-0 at `file@mirror_off` (e.g. 0x4C2000), optional SLTX at `file@sltx_off`
    (e.g. 0x4C8000), and fail-closed/enabled 32 B POLICY page at `file@policy_off` (e.g. 0x4FC000).
  - Never touches cert1/cert2, lk_main_dtb, eMMC FFU blobs, lookup tables, or `lk2`/`preloader`.
  - Emits a `declared.tsv` compatible with `verify/diff_gate.py` so every changed byte is gated.

Usage:
  python build/build_arm32_lk.py --profile profiles/devices/vivo/y7s/fw/a11-k68v1.toml --stock <lk.bin> --out <lk-safe.img>
  python build/build_arm32_lk.py --profile profiles/devices/vivo/y7s/fw/a11-k68v1.toml --stock <lk.bin> --out <lk-slot.img> --compile-slot-c --enable-policy
"""
from __future__ import annotations

import argparse
import hashlib
import os
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.arm32_mirror import (  # noqa: E402
    Arm32MirrorConfig,
    build_arm32_mirror,
    build_logo_skip_stub,
    build_stage0_bootstrap_stub,
    encode_thumb2_bl,
    sltx_body_cap,
)
from core.policy import (  # noqa: E402
    DEFAULT_POLICY_FLAGS,
    POLICY_SIZE,
    decode_policy,
    encode_policy,
)
from core.profile_loader import default_artifact_dir, load_profile  # noqa: E402
from core.slot_policy import load_slot_policy, refuse_fallback_write  # noqa: E402
from core.slotfmt import validate_sltx_bounds, verify_slot_package  # noqa: E402

PAYLOAD_FILE_OFF = 0x200


def build_arm32_lk_image(
    stock_bytes: bytes,
    prof: dict[str, Any],
    *,
    sltx_pkg: bytes | None = None,
    policy_flags: int = 0,
    write_policy: bool = True,
    verify_sha256: bool = True,
) -> tuple[bytes, list[dict[str, Any]], dict[str, Any]]:
    """Forge an ARMv7 non-A/B `lk` image in memory.

    Returns `(forged_bytes, declared_rows, build_meta)`.
    """
    cfg = Arm32MirrorConfig.from_profile(prof)
    refuse_fallback_write(cfg.work_part, cfg.fallback_part)

    # 1. Fail-closed stock SHA-256 & size checks
    img_sec = prof.get("image") or {}
    expected_sha = str(img_sec.get("sha256", "")).strip().lower()
    actual_sha = hashlib.sha256(stock_bytes).hexdigest()
    if verify_sha256 and expected_sha and expected_sha != "unknown" and actual_sha != expected_sha:
        raise ValueError(
            f"stock image SHA-256 mismatch: got {actual_sha}, expected {expected_sha}"
        )
    if len(stock_bytes) != cfg.partition_size:
        raise ValueError(
            f"stock image size 0x{len(stock_bytes):x} != profile partition_size 0x{cfg.partition_size:x}"
        )

    # 2. Verify tail region [mirror_off, partition_size) is 100% zero in stock image (zero collateral overwrite)
    if any(b != 0 for b in stock_bytes[cfg.mirror_off : cfg.partition_size]):
        raise ValueError(
            f"stock image tail [0x{cfg.mirror_off:x}, 0x{cfg.partition_size:x}) is not all-zero; refusing to overwrite"
        )

    # 3. Assemble Stage-0 Bootstrap Stub, BL hook, and Mirror Stage-0
    stub_bytes = build_stage0_bootstrap_stub(cfg)
    fb_call_va = cfg.alias_base + cfg.fastboot_init_call_bin
    stub_va = cfg.alias_base + cfg.stub_slot_bin
    bl_bytes = encode_thumb2_bl(fb_call_va, stub_va)
    mirror_bytes, mirror_meta = build_arm32_mirror(cfg)

    buf = bytearray(stock_bytes)
    declared: list[dict[str, Any]] = []

    def patch_bin(name: str, bin_off: int, expect: bytes, write: bytes, *, prefix_only: bool = False) -> None:
        f_off = PAYLOAD_FILE_OFF + bin_off
        if prefix_only:
            got = bytes(buf[f_off : f_off + len(expect)])
        else:
            if len(expect) != len(write):
                raise ValueError(f"patch {name}: expect len {len(expect)} != write len {len(write)}")
            got = bytes(buf[f_off : f_off + len(write)])
        if got != expect:
            raise ValueError(
                f"patch {name} @ bin@0x{bin_off:x} expect_bytes mismatch: "
                f"got {got.hex()}, expected {expect.hex()}"
            )
        buf[f_off : f_off + len(write)] = write
        declared.append({
            "name": name,
            "kind": "patch",
            "coord": "bin",
            "start": bin_off,
            "end": bin_off + len(write),
        })

    # 4. Apply exact expect_bytes-checked minimal hooks inside `lk`
    patch_bin(
        "hook_fastboot_init_bl",
        cfg.fastboot_init_call_bin,
        cfg.fastboot_init_call_expect,
        bl_bytes,
    )
    if cfg.boot_linux_call_bin is not None:
        early_bl = encode_thumb2_bl(cfg.alias_base + cfg.boot_linux_call_bin, stub_va + 4)
        patch_bin(
            "hook_boot_linux_bl",
            cfg.boot_linux_call_bin,
            cfg.boot_linux_call_expect,
            early_bl,
        )
    patch_bin(
        "hook_stub_str_term",
        cfg.stub_term_bin,
        cfg.stub_term_expect,
        b"\x0a\x00",
    )
    patch_bin(
        "stage0_bootstrap_stub",
        cfg.stub_slot_bin,
        cfg.stub_slot_expect_prefix,
        stub_bytes,
        prefix_only=True,
    )
    logo_stub_size = 0
    if cfg.fastboot_logo_call_bin is not None:
        # Place the fail-closed logo-skip guard right after the bootstrap stub inside
        # the same dead-string stub slot, then retarget the stock logo draw BL to it.
        logo_stub_bin = cfg.stub_slot_bin + ((len(stub_bytes) + 3) & ~3)
        logo_stub_va = cfg.alias_base + logo_stub_bin
        logo_stub_bytes = build_logo_skip_stub(cfg, logo_stub_va)
        if logo_stub_bin + len(logo_stub_bytes) > cfg.stub_slot_bin + cfg.stub_slot_max:
            raise ValueError(
                f"logo skip stub bin@0x{logo_stub_bin:x}+0x{len(logo_stub_bytes):x} "
                f"overflows stub slot bin@0x{cfg.stub_slot_bin:x}+0x{cfg.stub_slot_max:x}"
            )
        logo_bl = encode_thumb2_bl(cfg.alias_base + cfg.fastboot_logo_call_bin, logo_stub_va)
        patch_bin(
            "hook_fastboot_logo_bl",
            cfg.fastboot_logo_call_bin,
            cfg.fastboot_logo_call_expect,
            logo_bl,
        )
        patch_bin(
            "stage0_logo_skip_stub",
            logo_stub_bin,
            b"",
            logo_stub_bytes,
            prefix_only=True,
        )
        logo_stub_size = len(logo_stub_bytes)
    if cfg.heap_end_bin is not None and cfg.heap_end_value is not None:
        patch_bin(
            "hook_heap_end",
            cfg.heap_end_bin,
            cfg.heap_end_expect,
            struct.pack("<I", cfg.heap_end_value),
        )

    # 5. Write Mirror Stage-0 at file@mirror_off
    buf[cfg.mirror_off : cfg.mirror_off + len(mirror_bytes)] = mirror_bytes
    declared.append({
        "name": "mirror_stage0",
        "kind": "tail",
        "coord": "file",
        "start": cfg.mirror_off,
        "end": cfg.mirror_off + mirror_meta["code_size"],
    })

    # 6. Optional SLTX package at file@sltx_off
    sltx_len = 0
    if sltx_pkg is not None:
        # Cap must match the loader's lit_sltx_max_body ([layout].sltx_max_body);
        # using the format default here made mt6797 (0x12000) reject its own slot pkg.
        v = verify_slot_package(sltx_pkg, max_body=sltx_body_cap(cfg))
        if not v["valid"]:
            raise ValueError(
                f"invalid SLTX package: {v} (max_body=0x{sltx_body_cap(cfg):x} from [layout] window)"
            )
        validate_sltx_bounds(
            cfg.sltx_off,
            len(sltx_pkg),
            sltx_max_end=cfg.sltx_max_end,
            partition_size=cfg.partition_size,
        )
        buf[cfg.sltx_off : cfg.sltx_off + len(sltx_pkg)] = sltx_pkg
        sltx_len = len(sltx_pkg)
        declared.append({
            "name": "sltx_module",
            "kind": "tail",
            "coord": "file",
            "start": cfg.sltx_off,
            "end": cfg.sltx_off + len(sltx_pkg),
        })

    # 7. Write 32 B POLICY page at file@policy_off (fail-closed flags=0 by default!)
    if write_policy:
        pol_bytes = encode_policy(flags=policy_flags, active_slot=0, boot_ticket=0)
        assert len(pol_bytes) == POLICY_SIZE and decode_policy(pol_bytes)["valid"]
        buf[cfg.policy_off : cfg.policy_off + POLICY_SIZE] = pol_bytes
        declared.append({
            "name": "policy_page",
            "kind": "tail",
            "coord": "file",
            "start": cfg.policy_off,
            "end": cfg.policy_off + POLICY_SIZE,
        })

    out_bytes = bytes(buf)
    meta = {
        "stock_sha256": actual_sha,
        "out_sha256": hashlib.sha256(out_bytes).hexdigest(),
        "stub_size": len(stub_bytes),
        "logo_stub_size": logo_stub_size,
        "mirror_code_size": mirror_meta["code_size"],
        "sltx_size": sltx_len,
        "policy_flags": policy_flags if write_policy else None,
        "mirror": mirror_meta,
    }
    return out_bytes, declared, meta


def write_declared_tsv(path: Path, rows: list[dict[str, Any]]) -> None:
    lines = ["name\tkind\tcoord\tstart\tend"]
    for r in rows:
        lines.append(
            f"{r['name']}\t{r['kind']}\t{r['coord']}\t0x{r['start']:x}\t0x{r['end']:x}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _find_y7s_stock(cli_stock: str | None) -> Path | None:
    if cli_stock:
        return Path(cli_stock)
    env_p = os.environ.get("LK_FORGE_Y7S_STOCK_IMG")
    if env_p and Path(env_p).is_file():
        return Path(env_p)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build ARMv7 non-A/B self-contained lk (lk1) image")
    ap.add_argument(
        "--profile",
        default=str(ROOT / "profiles" / "devices" / "vivo" / "y7s" / "fw" / "a11-k68v1.toml"),
        help="Path to ARMv7 firmware TOML profile",
    )
    ap.add_argument("--stock", default=None, help="Path to local stock lk.bin (or env LK_FORGE_Y7S_STOCK_IMG)")
    ap.add_argument("--out", default=None, help="Output forged lk image path")
    ap.add_argument("--declared-out", default=None, help="Optional output path for diff_gate declared.tsv")
    ap.add_argument("--sltx", default=None, help="Optional prebuilt .sltx package to embed at sltx_off")
    ap.add_argument(
        "--compile-slot-c",
        action="store_true",
        help="Compile slot_c/src/slot_universal.c for ARMv7 with profile work/policy/expdb offsets and embed",
    )
    ap.add_argument(
        "--enable-policy",
        action="store_true",
        help="Write enabled POLICY (FLAG_SLOT_EXEC + defaults); default is fail-closed flags=0",
    )
    ap.add_argument("--policy-flags", default=None, help="Explicit POLICY flags integer (overrides --enable-policy)")
    ap.add_argument("--allow-sha-mismatch", action="store_true", help="Skip stock SHA-256 check (for synthetic tests)")
    a = ap.parse_args(argv)

    prof_path = Path(a.profile)
    prof = load_profile(prof_path)
    sp = load_slot_policy(prof_path)
    cfg = Arm32MirrorConfig.from_profile(prof)

    stock_path = _find_y7s_stock(a.stock)
    if stock_path is None or not stock_path.is_file():
        print(
            "ERROR: stock lk.bin not provided; pass --stock <path> or set LK_FORGE_Y7S_STOCK_IMG",
            file=sys.stderr,
        )
        return 2

    sltx_pkg: bytes | None = None
    if a.sltx:
        sltx_pkg = Path(a.sltx).read_bytes()
    elif a.compile_slot_c:
        from slot_c.build_slot_c import compile_arch

        with tempfile.TemporaryDirectory(prefix="y7s_slot_c_") as td:
            _code, sltx_pkg = compile_arch(
                "armv7",
                ROOT / "slot_c" / "src" / "slot_universal.c",
                out_dir=Path(td),
                work_part=cfg.slot_part,
                policy_off=cfg.policy_off,
                expdb_ring_off=cfg.expdb_ring_off,
            )

    if a.policy_flags is not None:
        pflags = int(a.policy_flags, 0)
    elif a.enable_policy:
        pflags = DEFAULT_POLICY_FLAGS
    else:
        pflags = 0

    out_dir = default_artifact_dir(prof_path, prof)
    default_name = "lk-forged-with-slot.img" if (sltx_pkg is not None and (pflags & 1)) else "lk-forged-safe.img"
    out_path = Path(a.out) if a.out else (out_dir / default_name)
    decl_path = Path(a.declared_out) if a.declared_out else out_path.with_suffix(".declared.tsv")

    out_bytes, declared, meta = build_arm32_lk_image(
        stock_path.read_bytes(),
        prof,
        sltx_pkg=sltx_pkg,
        policy_flags=pflags,
        write_policy=True,
        verify_sha256=not a.allow_sha_mismatch,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out_bytes)
    write_declared_tsv(decl_path, declared)

    print(f"[BUILD-ARM32] profile={prof_path.name} mode={sp['mode']} work={sp['work']} fallback={sp['fallback']}")
    print(f"  stock sha256 : {meta['stock_sha256']}")
    print(f"  out   sha256 : {meta['out_sha256']}")
    print(
        f"  stub={meta['stub_size']} B, mirror_code={meta['mirror_code_size']} B, "
        f"sltx={meta['sltx_size']} B, policy_flags=0x{pflags:X}"
    )
    print(f"  wrote image  : {out_path}")
    print(f"  wrote tsv    : {decl_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
