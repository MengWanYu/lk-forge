#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify/run_all.py -- lk-forge one-command offline integrity gate (UTF-8 output).

Runs the mandatory self-contained offline checks (zero external disk dependency,
zero device) plus 1 optional end-to-end pure-stock build + Unicorn lifecycle
check (EMU_V24) when a local stock base image is configured via .env.local or
LK_FORGE_STOCK_IMG. MT6991 checks that need a local baseline print `SKIP:` and
exit 0; the gate reports them as SKIP (not PASS) when the baseline is absent.

Selection (all additive; a bare `python verify/run_all.py` still runs everything):
  --list              print all check names (with tags / heavy markers) and exit
  --only a,b,c        run only the named checks (EMU_V24 allowed)
  --fast              skip heavy checks (see HEAVY below)
  --device y7s|z8     core checks + the device's tagged checks
  --jobs N            parallel workers (default: min(CPU, 4); 1 = sequential)

Exit code: 0 iff all non-skipped checks pass; 1 otherwise.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PY = sys.executable

# (name, cmd, tags, heavy)
#   tags: device/arch this check is specific to; empty = core (always runs)
#   heavy: skipped by --fast (Unicorn lifecycle emulators & full stock builds)
CHECKS: list[tuple[str, list[str], frozenset[str], bool]] = [
    ("CHECK_SKELETON", [PY, str(ROOT / "scripts" / "check_skeleton.py")], frozenset(), False),
    ("PUBLIC_GUARD", [PY, str(ROOT / "verify" / "check_public.py")], frozenset(), False),
    ("DIFF_GATE_SELFTEST", [PY, str(ROOT / "verify" / "diff_gate.py"), "--selftest"], frozenset(), False),
    ("SLOT_POLICY_TEST", [PY, str(ROOT / "scripts" / "test_slot_policy.py")], frozenset(), False),
    ("FAILCLOSED_AND_PARITY", [PY, str(ROOT / "verify" / "test_failclosed_and_parity.py")], frozenset(), False),
    ("FETCH_STRICT_0X", [PY, str(ROOT / "verify" / "test_fetch_strict_0x.py")], frozenset(), False),
    ("TOOLCHAIN_PR2_TEST", [PY, str(ROOT / "scripts" / "test_toolchain_pr2.py")], frozenset(), False),
    ("MANIFEST_SELFTEST", [PY, str(ROOT / "scripts" / "gen_manifest.py"), "--selftest"], frozenset(), False),
    ("PORT_WIZARD_TEST", [PY, str(ROOT / "verify" / "test_port_wizard.py")], frozenset(), False),
    ("L0_ABI_PARITY", [PY, str(ROOT / "verify" / "test_l0_abi_parity.py")], frozenset(), False),
    ("SLOT_C_BUILD", [PY, str(ROOT / "slot_c" / "build_slot_c.py"),
                      "--profile", str(ROOT / "profiles" / "z8-v24-public.toml")], frozenset(), False),
    ("SLOT_C_ANIM", [PY, str(ROOT / "slot_c" / "build_slot_c.py"), "--arch", "arm64", "--anim",
                     "--profile", str(ROOT / "profiles" / "z8-v24-public.toml")],
     frozenset({"z8", "arm64"}), True),
    ("EMU_FBBOOT", [PY, str(ROOT / "verify" / "emu_fbboot.py")], frozenset(), True),
    ("EMU_FBBOOT_AVB", [PY, str(ROOT / "verify" / "emu_fbboot_avb.py")], frozenset(), True),
    ("EMU_WRITE_GUARD", [PY, str(ROOT / "verify" / "emu_write_guard.py")], frozenset(), True),
    ("EMU_ARM32_Y7S", [PY, str(ROOT / "verify" / "emu_arm32_y7s.py")], frozenset({"y7s", "armv7"}), True),
    ("LK32_CTL_TEST", [PY, str(ROOT / "scripts" / "lk32_ctl.py"), "--self-test"], frozenset({"y7s", "armv7"}), False),
    ("EMU_FBUI_REMOTE", [PY, str(ROOT / "verify" / "emu_fbui_remote.py")], frozenset({"mt6991", "arm64"}), True),
    ("EMU_MT6991_LOADER", [PY, str(ROOT / "verify" / "emu_mt6991_loader.py")], frozenset({"mt6991", "arm64"}), True),
    ("EMU_MT6991_FETCH", [PY, str(ROOT / "verify" / "emu_mt6991_fetch.py")], frozenset({"mt6991", "arm64"}), True),
    ("EMU_MT6991_SLOT_C", [PY, str(ROOT / "verify" / "emu_mt6991_slot_c.py")], frozenset({"mt6991", "arm64"}), True),
]

# Device aliases -> tag set (core checks with no tags always run for any device)
DEVICE_TAGS: dict[str, frozenset[str]] = {
    "z8": frozenset({"z8", "arm64"}),
    "y7s": frozenset({"y7s", "armv7"}),
    "mt6991": frozenset({"mt6991", "arm64"}),
}

ALL_NAMES = [c[0] for c in CHECKS] + ["EMU_V24"]


def _harden_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _find_local_stock_img() -> Path | None:
    for k in ("LK_FORGE_STOCK_IMG", "LK_STOCK_IMG", "BASE_IMAGE"):
        env_p = os.environ.get(k)
        if env_p and Path(env_p).is_file():
            return Path(env_p)
    env_file = ROOT / ".env.local"
    if env_file.is_file():
        kv: dict[str, str] = {}
        for raw in env_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip().strip('"').strip("'")
        for k in ("LK_FORGE_STOCK_IMG", "LK_STOCK_IMG", "BASE_IMAGE"):
            v = kv.get(k)
            if v and Path(v).is_file():
                return Path(v)
    return None


def _run_cmd(name: str, cmd: list[str], env: dict[str, str]) -> tuple[int, str, float]:
    t0 = time.monotonic()
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    dt = time.monotonic() - t0
    out = (p.stdout or "")
    if p.stderr:
        out += "".join("ERR: " + line + "\n" for line in p.stderr.splitlines())
    return p.returncode, out, dt


def _is_skipped_output(code: int, out: str) -> bool:
    if code != 0:
        return False
    return any(line.strip().startswith("SKIP:") for line in out.splitlines())


def _print_result(name: str, idx: int, total: int, code: int, out: str, dt: float) -> bool:
    status = "PASS" if code == 0 else "FAIL"
    if _is_skipped_output(code, out):
        status = "SKIP"
    print(f"\n[{idx}/{total}] {name}  ({dt:.1f}s)  => {status}")
    for line in out.splitlines():
        print("  " + line)
    return code == 0


def _run_emu_v24(env: dict[str, str]) -> tuple[int, str, float, str]:
    """Optional stock-backed end-to-end check. Returns (code, out, dt, note)."""
    t0 = time.monotonic()
    stock_img = _find_local_stock_img()
    if stock_img is None:
        return 0, "SKIP (no local stock image configured via LK_FORGE_STOCK_IMG / .env.local)", 0.0, "skip"
    with tempfile.TemporaryDirectory() as td:
        out_img = Path(td) / "v24-stock-built.img"
        pb = _run_cmd("EMU_V24.build", [PY, str(ROOT / "build" / "orchestrate.py"),
                                        "--profile", str(ROOT / "profiles" / "z8-v24-public.toml"),
                                        "--base", str(stock_img), "--out", str(out_img)], env)
        if pb[0] != 0:
            return pb[0], pb[1] + "\n(orchestrate failed)", time.monotonic() - t0, "build"
        pe = _run_cmd("EMU_V24.emu", [PY, str(ROOT / "verify" / "emu_v24.py"), "--img", str(out_img)], env)
        return pe[0], pb[1] + "\n" + pe[1], time.monotonic() - t0, "run"


def main() -> int:
    _harden_streams()
    ap = argparse.ArgumentParser(description="lk-forge one-command offline integrity gate")
    ap.add_argument("--list", action="store_true", help="list all check names and exit")
    ap.add_argument("--only", help="comma-separated check names to run (exclusive)")
    ap.add_argument("--fast", action="store_true", help="skip heavy checks")
    ap.add_argument("--device", choices=sorted(DEVICE_TAGS), help="core + device-tagged checks")
    ap.add_argument("--jobs", type=int, default=min(os.cpu_count() or 1, 4),
                    help="parallel workers (default: min(CPU, 4); 1 = sequential)")
    args = ap.parse_args()

    if args.list:
        print("core (always run):")
        for name, _cmd, tags, heavy in CHECKS:
            if not tags:
                print(f"  {name}{'  [heavy]' if heavy else ''}")
        print("device-tagged:")
        for name, _cmd, tags, heavy in CHECKS:
            if tags:
                print(f"  {name}  tags={','.join(sorted(tags))}{'  [heavy]' if heavy else ''}")
        print("  EMU_V24  (optional, stock-conditional)  [heavy]")
        return 0

    selected: list[tuple[str, list[str]]] = []
    if args.only:
        names = [n.strip() for n in args.only.split(",") if n.strip()]
        unknown = [n for n in names if n not in ALL_NAMES]
        if unknown:
            print(f"error: unknown check(s): {', '.join(unknown)}\nrun --list to see names", file=sys.stderr)
            return 2
        if "EMU_V24" in names:
            names = [n for n in names if n != "EMU_V24"]  # handled separately
        for name, cmd, _tags, heavy in CHECKS:
            if name in names:
                selected.append((name, cmd))
        run_v24 = "EMU_V24" in names or not names
    else:
        for name, cmd, tags, heavy in CHECKS:
            if args.fast and heavy:
                continue
            if args.device and tags and not (tags & DEVICE_TAGS[args.device]):
                continue
            selected.append((name, cmd))
        run_v24 = not args.fast and not args.device

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"

    total = len(selected) + (1 if run_v24 else 0)
    mode = []
    if args.only:
        mode.append(f"only={args.only}")
    if args.fast:
        mode.append("fast")
    if args.device:
        mode.append(f"device={args.device}")
    mode.append(f"jobs={max(1, args.jobs)}")
    print("=" * 72)
    print(f"lk-forge integrity gate: run_all.py ({len(selected)} checks"
          f"{', +EMU_V24' if run_v24 else ''})  [{', '.join(mode)}]")
    print(f"root: {ROOT}")
    print("=" * 72)

    results: dict[str, tuple[int, str, float]] = {}
    order: dict[str, int] = {name: i for i, (name, _cmd) in enumerate(selected, 1)}

    def worker(item: tuple[int, tuple[str, list[str]]]) -> tuple[str, tuple[int, str, float]]:
        _idx, (name, cmd) = item
        code, out, dt = _run_cmd(name, cmd, env)
        return name, (code, out, dt)

    jobs = max(1, min(args.jobs, len(selected) or 1))
    if jobs > 1 and len(selected) > 1:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for name, res in pool.map(worker, enumerate(selected, 1)):
                results[name] = res
                _print_result(name, order[name], total, *res)
    else:
        for idx, (name, cmd) in enumerate(selected, 1):
            code, out, dt = _run_cmd(name, cmd, env)
            results[name] = (code, out, dt)
            _print_result(name, idx, total, code, out, dt)

    v24_skipped = False
    if run_v24:
        code, out, dt, note = _run_emu_v24(env)
        if note == "skip":
            v24_skipped = True
            print(f"\n[{total}/{total}] EMU_V24 (pure-stock build + Unicorn lifecycle)  => SKIP")
        else:
            _print_result("EMU_V24", total, total, code, out, dt)
            results["EMU_V24"] = (code, out, dt)

    print("\n" + "=" * 72)
    failed = [n for n, (c, _o, _d) in results.items() if c != 0]
    skipped = [n for n, (c, o, _d) in results.items() if _is_skipped_output(c, o)]
    skip_names = skipped + (["EMU_V24"] if v24_skipped else [])
    ran = len(results) + (1 if v24_skipped else 0)
    passed = len(results) - len(failed) - len(skipped)
    skip_note = f", {len(skip_names)} SKIP ({', '.join(skip_names)})" if skip_names else ""
    wall = sum(d for (_c, _o, d) in results.values())
    print(f"RESULT: {passed}/{ran} PASS, {len(failed)} FAIL{skip_note}  (checks sum {wall:.1f}s)")
    if failed:
        print("FAILED: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
