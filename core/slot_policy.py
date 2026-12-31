#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-device slot policy for lk-forge host tools and payload builders.

Supports both:
  - A/B devices (`mode = "ab"`, default, 100% backward compatible):
      work slot     = lk_a
      fallback slot = lk_b
      auto_fallback = true
  - Non-A/B MTK devices with static backup (`mode = "non_ab_lk2"`):
      work slot       = lk
      fallback slot   = lk2
      auto_fallback   = false (Preloader does NOT auto-fallback to lk2)
      recovery_method = "brom_vcom"

A profile (and optional local --overlay TOML) may declare/override these under
[slot_policy]. The work slot and fallback slot must be different, and neither
(nor an optional slot_part) may be preloader.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.profile_loader import load_profile

DEFAULT_MODE = "ab"
ALLOWED_MODES = ("ab", "non_ab_lk2")

DEFAULT_WORK_SLOT = "lk_a"
DEFAULT_FALLBACK_SLOT = "lk_b"
ALLOWED_SLOTS = ("lk_a", "lk_b")

ALLOWED_SLOTS_BY_MODE: dict[str, tuple[str, ...]] = {
    "ab": ("lk_a", "lk_b"),
    "non_ab_lk2": ("lk", "lk2"),
}
DEFAULT_PAIR_BY_MODE: dict[str, tuple[str, str]] = {
    "ab": ("lk_a", "lk_b"),
    "non_ab_lk2": ("lk", "lk2"),
}
FORBIDDEN_SLOTS = frozenset({"preloader", "preloader_a", "preloader_b"})


class SlotPolicyError(ValueError):
    """Raised when a profile or override declares an illegal slot pair or mode."""


def merge_profile(base: dict, overlay: dict) -> dict:
    """Merge a public TOML profile with a local overlay (same semantics as build/orchestrate.py).

    Overlay keys win; nested tables are shallow-merged; list-of-table arrays such as
    [[sym]] or [[patch]] merge by matching `name` and append new entries.
    """
    out = dict(base)
    for k, v in overlay.items():
        if k not in out:
            out[k] = v
        elif isinstance(out[k], dict) and isinstance(v, dict):
            merged_d = dict(out[k])
            merged_d.update(v)
            out[k] = merged_d
        elif isinstance(out[k], list) and isinstance(v, list):
            merged_l = list(out[k])
            idx_by_name = {
                item.get("name"): i
                for i, item in enumerate(merged_l)
                if isinstance(item, dict) and "name" in item
            }
            for item in v:
                if isinstance(item, dict) and "name" in item and item["name"] in idx_by_name:
                    merged_l[idx_by_name[item["name"]]] = item
                else:
                    merged_l.append(item)
            out[k] = merged_l
        else:
            out[k] = v
    return out


def load_merged_profile(
    profile_path: Path,
    overlay_path: Path | None = None,
) -> dict:
    """Load a TOML profile (3-tier or flat) and optionally merge a local overlay TOML (fail-closed)."""
    if not profile_path.is_file():
        raise FileNotFoundError(f"profile not found: {profile_path}")
    prof = load_profile(profile_path)
    if overlay_path is not None:
        if not overlay_path.is_file():
            raise FileNotFoundError(f"overlay not found: {overlay_path}")
        ov = load_profile(overlay_path)
        prof = merge_profile(prof, ov)
    return prof


def normalize_mode(mode: str | None) -> str:
    m = DEFAULT_MODE if mode is None else str(mode).strip().lower()
    if m not in ALLOWED_MODES:
        raise SlotPolicyError(
            f"unsupported slot_policy mode {mode!r}; expected one of {', '.join(ALLOWED_MODES)}"
        )
    return m


def normalize_slot(name: str, *, mode: str = DEFAULT_MODE) -> str:
    m = normalize_mode(mode)
    slot = str(name).strip().lower()
    if slot in FORBIDDEN_SLOTS or slot.startswith("preloader"):
        raise SlotPolicyError(f"forbidden partition {name!r}: preloader must never be touched")
    allowed = ALLOWED_SLOTS_BY_MODE[m]
    if slot not in allowed:
        raise SlotPolicyError(
            f"unsupported slot {name!r} for mode {m!r}; expected {' or '.join(allowed)}"
        )
    return slot


def slot_letter(slot: str, *, mode: str = DEFAULT_MODE) -> str:
    m = normalize_mode(mode)
    norm = normalize_slot(slot, mode=m)
    if m == "ab":
        return norm[-1]
    return ""


def validate_pair(
    work: str,
    fallback: str,
    *,
    mode: str = DEFAULT_MODE,
    slot_part: str | None = None,
) -> tuple[str, str]:
    m = normalize_mode(mode)
    work_slot = normalize_slot(work, mode=m)
    fallback_slot = normalize_slot(fallback, mode=m)
    if work_slot == fallback_slot:
        raise SlotPolicyError("work slot and fallback slot must be different")
    if slot_part is not None:
        sp = str(slot_part).strip().lower()
        if not sp:
            raise SlotPolicyError("slot_part must not be empty")
        if sp in FORBIDDEN_SLOTS or sp.startswith("preloader"):
            raise SlotPolicyError(f"forbidden slot_part {slot_part!r}: preloader must never be touched")
        if sp == fallback_slot:
            raise SlotPolicyError(
                f"slot_part {sp!r} must not collide with declared fallback slot {fallback_slot!r}"
            )
    return work_slot, fallback_slot


def load_slot_policy(
    profile_path: Path | None = None,
    overlay_path: Path | None = None,
) -> dict[str, Any]:
    mode = DEFAULT_MODE
    work: str | None = None
    fallback: str | None = None
    auto_fallback: bool | None = None
    recovery_method: str | None = None
    slot_part: str | None = None

    prof: dict | None = None
    if profile_path is not None and profile_path.is_file():
        prof = load_merged_profile(profile_path, overlay_path)
    elif overlay_path is not None:
        if not overlay_path.is_file():
            raise FileNotFoundError(f"overlay not found: {overlay_path}")
        prof = load_profile(overlay_path)

    if prof is not None:
        block = prof.get("slot_policy") or {}
        if not isinstance(block, dict):
            raise SlotPolicyError("[slot_policy] must be a table")
        if "mode" in block:
            mode = normalize_mode(block["mode"])
        if "work" in block:
            work = str(block["work"])
        if "fallback" in block:
            fallback = str(block["fallback"])
        if "auto_fallback" in block:
            if not isinstance(block["auto_fallback"], bool):
                raise SlotPolicyError("[slot_policy].auto_fallback must be a boolean")
            auto_fallback = block["auto_fallback"]
        if "recovery_method" in block:
            recovery_method = str(block["recovery_method"]).strip()
        if "slot_part" in block:
            slot_part = str(block["slot_part"]).strip().lower()

    def_work, def_fallback = DEFAULT_PAIR_BY_MODE[mode]
    work_slot, fallback_slot = validate_pair(
        work if work is not None else def_work,
        fallback if fallback is not None else def_fallback,
        mode=mode,
        slot_part=slot_part,
    )
    if auto_fallback is None:
        auto_fallback = mode == "ab"
    if recovery_method is None:
        recovery_method = "ab_fallback" if mode == "ab" else "brom_vcom"

    return {
        "mode": mode,
        "work": work_slot,
        "fallback": fallback_slot,
        "work_letter": slot_letter(work_slot, mode=mode),
        "fallback_letter": slot_letter(fallback_slot, mode=mode),
        "auto_fallback": auto_fallback,
        "recovery_method": recovery_method,
        "slot_part": slot_part if slot_part is not None else work_slot,
    }


def resolve_work_slot(
    profile_path: Path | None = None,
    override: str | None = None,
    overlay_path: Path | None = None,
) -> str:
    policy = load_slot_policy(profile_path, overlay_path=overlay_path)
    mode = policy["mode"]
    if override:
        want = normalize_slot(override, mode=mode)
        if want == policy["fallback"]:
            raise SlotPolicyError(
                f"work slot override {want!r} conflicts with declared fallback slot "
                f"{policy['fallback']!r}; pass --overlay <overlay.toml> with an updated "
                "[slot_policy] table (work/fallback) instead of overriding onto the fallback slot"
            )
        work_slot, _fallback = validate_pair(want, policy["fallback"], mode=mode)
        return work_slot
    return policy["work"]


def refuse_fallback_write(target: str, fallback: str, *, mode: str | None = None) -> None:
    t_raw = str(target).strip().lower()
    f_raw = str(fallback).strip().lower()
    if t_raw in FORBIDDEN_SLOTS or t_raw.startswith("preloader"):
        raise SlotPolicyError(f"refusing to write forbidden partition {target!r}: preloader is protected")
    if f_raw in FORBIDDEN_SLOTS or f_raw.startswith("preloader"):
        raise SlotPolicyError(f"invalid fallback partition {fallback!r}: preloader is protected")
    eff_mode = mode
    if eff_mode is None:
        if t_raw in ALLOWED_SLOTS_BY_MODE["non_ab_lk2"] or f_raw in ALLOWED_SLOTS_BY_MODE["non_ab_lk2"]:
            eff_mode = "non_ab_lk2"
        else:
            eff_mode = DEFAULT_MODE
    if normalize_slot(target, mode=eff_mode) == normalize_slot(fallback, mode=eff_mode):
        raise SlotPolicyError(
            f"refusing to write fallback slot {fallback}; "
            "use --overlay <overlay.toml> if this device declares a swapped [slot_policy]"
        )
