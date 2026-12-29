#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify/check_public.py -- Cross-platform public-repo hygiene & leak guard (ASCII output).

Checks:
  1. Deny-words & personal device serial fingerprints in text files
  2. Deny-words & personal device serial fingerprints in file/directory paths
  3. Non-public address SHA-1 fingerprints
  4. private/ directory must not exist in the public repository
  5. Zero legacy machine hardcoded paths in code/config
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DENY_WORDS_RE = re.compile(
    r"unlock|\u89e3\u9501|lkauth|LKAU|\u6388\u6743|\u6743\u9650\u95e8|authorize|forbidding|fakeunlock",
    re.IGNORECASE,
)
OLD_PATH_RE = re.compile(
    r"[Gg]:[/\\]work|[Gg]:[/\\]Auth-LK|[Gg]:[/\\]Brands|C:[/\\]Users[/\\]Administrator|D:[/\\]apkwork"
)
HEX_RE = re.compile(r"0x[0-9a-fA-F]{3,8}\b")
SERIAL_TOKEN_RE = re.compile(r"\b[0-9A-Za-z]{12,20}\b")
# SHA-1[:16] fingerprints of non-public hook addresses excluded from this repository.
DENY_ADDR_SHA1 = {"fe9080e969f8aca4", "291a940e5106b0be", "7e9c46733afcc9c3"}
# SHA-1[:16] fingerprints of personal device serial numbers excluded from this repository.
DENY_SERIAL_SHA1 = {"09e0fe062c239d3f"}

PRUNE_DIRS = {".git", "__pycache__", "logs", "tmp-assets", "out"}
EXEMPT_WORD_FILES = {"check_public.py", "LICENSE"}
EXEMPT_FP_FILES = {"check_public.py"}
BIN_EXTS = {".img", ".bin", ".elf", ".pyc", ".i64", ".idb", ".id0", ".id1", ".id2", ".nam", ".til", ".zip", ".gz"}
CODE_EXTS = {".py", ".toml", ".sh", ".ps1", ".json"}


def main() -> int:
    fail = 0
    word_hits: list[str] = []
    path_hits: list[str] = []
    fp_hits: list[str] = []
    oldpath_hits: list[str] = []

    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in PRUNE_DIRS and not d.startswith("out-")]
        for f in fn:
            if f == ".env.local":
                continue
            p = Path(dp) / f
            rel = p.relative_to(ROOT).as_posix()

            if f not in EXEMPT_WORD_FILES:
                if DENY_WORDS_RE.search(rel) or any(
                    hashlib.sha1(tok.lower().encode()).hexdigest()[:16] in DENY_SERIAL_SHA1
                    for tok in SERIAL_TOKEN_RE.findall(rel)
                ):
                    path_hits.append(rel)

            if p.suffix.lower() in BIN_EXTS:
                continue
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            if f not in EXEMPT_WORD_FILES:
                hits_in_file: list[str] = []
                if DENY_WORDS_RE.search(txt):
                    hits_in_file.extend(sorted(set(x.lower() for x in DENY_WORDS_RE.findall(txt)))[:4])
                if any(
                    hashlib.sha1(tok.lower().encode()).hexdigest()[:16] in DENY_SERIAL_SHA1
                    for tok in set(SERIAL_TOKEN_RE.findall(txt))
                ):
                    hits_in_file.append("device-serial-sha1")
                if hits_in_file:
                    word_hits.append(f"{rel} ({', '.join(hits_in_file)})")

            if f not in EXEMPT_FP_FILES:
                for hx in set(HEX_RE.findall(txt)):
                    if hashlib.sha1(hx.lower().encode()).hexdigest()[:16] in DENY_ADDR_SHA1:
                        fp_hits.append(f"{rel}: {hx}")

            if p.suffix.lower() in CODE_EXTS and f != "check_public.py":
                if OLD_PATH_RE.search(txt):
                    oldpath_hits.append(rel)

    priv_hits: list[str] = []
    priv_dir = ROOT / "private"
    if priv_dir.exists():
        priv_hits.append("private/ directory is forbidden in public repo")
        if priv_dir.is_dir():
            for entry in sorted(priv_dir.rglob("*")):
                priv_hits.append(entry.relative_to(ROOT).as_posix())

    def report(title: str, hits: list[str]) -> None:
        nonlocal fail
        if hits:
            fail = 1
            print(f"[FAIL] {title}: {len(hits)} hit(s)")
            for h in hits[:20]:
                print(f"       - {h}")
        else:
            print(f"[PASS] {title}: clean")

    print(f"check_public.py -- root: {ROOT}")
    report("1. deny-words in content", word_hits)
    report("2. deny-words in paths", path_hits)
    report("3. private addr fingerprints", fp_hits)
    report("4. no private/ directory in public repo", priv_hits)
    report("5. zero hardcoded old-machine paths in code/config", oldpath_hits)
    print("PUBLIC-GUARD:", "PASS" if fail == 0 else "FAIL")
    return fail


if __name__ == "__main__":
    sys.exit(main())
