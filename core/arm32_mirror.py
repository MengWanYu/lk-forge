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
import hashlib
import struct
from typing import Any

from keystone import KS_ARCH_ARM, KS_MODE_ARM, KS_MODE_THUMB, Ks

from core.font8x16 import FONT_8X16, FONT_COUNT, FONT_FIRST, FONT_H, FONT_W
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

def sltx_body_cap(cfg) -> int:
    """Validation-only SLTX body cap: the real window wins over the 64 KiB format default.

    Deliberately NOT a config field: `sltx_max_body` is emitted into the mirror
    (`lit_sltx_max_body`), so changing it would change other targets' bytes.
    """
    cap = int(getattr(cfg, "sltx_max_body", 0) or 0)
    window = int(getattr(cfg, "sltx_max_end", 0) or 0) - int(getattr(cfg, "sltx_off", 0) or 0)
    if cap <= 0x10000 and window > cap:
        return window
    return cap

MIRROR_OFF_UI_STATE = 0x4000       # 64 B UiState
MIRROR_OFF_PWR_SEQ = 0x4040        # 4 B power-key counter
MIRROR_OFF_UI_THR_STARTED = 0x4044 # 4 B flag: abl_ui poll thread already spawned
MIRROR_OFF_SLOT_EXT = 0x4080       # 48 B SlotUiExt ("LXE3")
MIRROR_OFF_API_TBL = 0x4100        # 104 B L1ApiTable (26 x 4 B)
MIRROR_OFF_SCRATCH = 0x4200        # 64 B scratch for fn_mirror_load_slot
MIRROR_OFF_GUARD_SCRATCH = 0x4280  # 64 B scratch for write-guard & oem stg1 policy
FF_TRACE_OFF = 0x5000  # fetch trace ring inside the mirror window (fixed VA, no labels)
# Boot-time probe cache. A storage read issued from a fastboot *command handler* wedges
# this unit's UDC every single time (five separate experiments), while LK reads partitions
# fine during boot. So the sectors are read ONCE in the fastboot-init hook (UDC not up yet)
# and everything the host asks for afterwards is answered from RAM only.
FF_PRB_A = 0x4800      # 512 B sector holding 0x2A6E4 (force-fastboot gate / hook site)
FF_PRB_B = 0x4A00      # 512 B sector holding 0x7D000 (mirror window start)
FF_PRB_C = 0x4C00      # 512 B sector holding 0xFC000 (POLICY page)
FF_PRB_HEX = 0x4E00    # 3 x 64 B hex strings for the first 16 B of each probed sector
FF_LKR_OUT = 0x4E00    # (legacy alias: `oem lkr` formats into the same area)
FF_HDR_OFF = 0x4F00    # 16 B DATA<len> header staging for fetch: (NOT the download buffer:
                       # the payload lives there and a header written on top of it corrupts
                       # bytes 0..11 of every response -- v15 bug, 2027-01-02)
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

# ---------------------------------------------------------------------------------------------
# Console abstraction (`[mirror] console = "cfb" | "selfdraw"`, `[mirror] log_buf = ...`)
#
#   "cfb"       stock `cfb_console` symbols (video_putc / video_cls / gd_ptr / video_ctx) exist in
#               the LK image. DEFAULT and the only mode upstream ARMv7 profiles (vivo Y7s) use, so
#               the required-symbol set and the generated mirror bytes stay exactly as before.
#   "selfdraw"  the LK image has NO cfb_console (e.g. MT6797): the mirror carries its own 8x16 fb
#               console. The required set is REPLACED, never relaxed: video_putc / video_cls /
#               gd_ptr / video_ctx / fbbase_ptr stop being required, and fb_va_ptr (fb base word)
#               + cache_clean (ARCH clean-cache-range) become required instead. Missing any one of
#               the mode's symbols is a hard config error (fail closed, no silent pass).
#
# `log_buf` selects how L1ApiTable[12] (log_buf_ptr) is resolved:
#   "symbol"        call get_pllk_log_buf() when *log_hdr_ptr != 0 (requires the function symbol).
#   "from_log_hdr"  get_pllk_log_buf() does not exist in the image: use *log_hdr_ptr verbatim.
#                   Explicit profile declaration; `log_hdr_ptr` stays required in both modes.
# ---------------------------------------------------------------------------------------------
MIRROR_CONSOLE_MODES = ("cfb", "selfdraw")
MIRROR_LOG_BUF_MODES = ("symbol", "from_log_hdr")

# Pixel formats the self-drawn blitter can actually write. Only eBGRA8888 = one little-endian
# 0xAARRGGBB word per pixel (MTK DDP_FORMAT 0x01002002) is implemented: anything else must fail
# closed rather than paint a wrong byte order.
SELFDRAW_FORMATS = ("eBGRA8888",)

MIRROR_OFF_CONSOLE_CTX = 0x4700       # 36 B self-drawn console context ("LFC1") @ mirror_va + 0x4700
CONSOLE_CTX_MAGIC_U32 = 0x3143464C    # "LFC1" little-endian
CONSOLE_CTX_SIZE = 36
CONSOLE_VTABLE_ENTRIES = 5            # self-describing entry table at the very end of the
                                      # selfdraw mirror blob (see _selfdraw_vtable_asm)
CONSOLE_COLOR_BG = 0xFF000000         # opaque black  (our UI default, not a device fact)
CONSOLE_COLOR_FG = 0xFFFFFFFF         # opaque white  (our UI default, not a device fact)

# Function symbols every ARMv7 mirror needs, regardless of the console mode.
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
    "mtk_arch_reset",
    "mt_power_off",
    "set_clr_fastboot_mode",
    "current_time",
    "memalign",
    "arch_sync_cache_range",
)

# Data (global/MMIO) symbols every ARMv7 mirror needs, regardless of the console mode.
REQUIRED_DATA_SYMS = (
    "varlist_ptr",
    "log_hdr_ptr",
    "g_boot_arg",
    "wdt_base",
)

# Console-mode specific required symbols (ADDED to the base sets above).
CONSOLE_FUNC_SYMS = {
    "cfb": ("video_putc", "video_cls"),
    "selfdraw": ("cache_clean",),
}

CONSOLE_DATA_SYMS = {
    "cfb": ("gd_ptr", "fbbase_ptr", "video_ctx"),
    "selfdraw": ("fb_va_ptr",),
}

# log_buf resolution mode -> extra required function symbols.
LOG_BUF_FUNC_SYMS = {
    "symbol": ("get_pllk_log_buf",),
    "from_log_hdr": (),
}


def required_symbol_sets(console: str, log_buf: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return `(required_func_syms, required_data_syms)` for one console/log_buf mode pair.

    Both sets are the base set plus the mode's own set, so a mode swap REPLACES the console
    symbols instead of dropping requirements: callers must never treat an unknown mode as
    "nothing required".
    """
    if console not in CONSOLE_FUNC_SYMS:
        raise Arm32MirrorConfigError(f"unsupported [mirror].console {console!r}")
    if log_buf not in LOG_BUF_FUNC_SYMS:
        raise Arm32MirrorConfigError(f"unsupported [mirror].log_buf {log_buf!r}")
    funcs = tuple(REQUIRED_FUNC_SYMS) + tuple(CONSOLE_FUNC_SYMS[console]) + tuple(LOG_BUF_FUNC_SYMS[log_buf])
    data = tuple(REQUIRED_DATA_SYMS) + tuple(CONSOLE_DATA_SYMS[console])
    return funcs, data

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
    "fastboot_publish",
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
    sltx_max_body: int   # loader cap: format default 0x10000; per-device [layout].sltx_max_body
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
    # Console mode ("cfb" | "selfdraw") and, for "selfdraw" only, its declared geometry.
    # All defaults describe the historical cfb build, so every existing profile keeps the exact
    # same required-symbol set and the exact same generated bytes.
    console_mode: str = "cfb"
    log_buf_mode: str = "symbol"
    fb_va_ptr: int = 0          # selfdraw: VA of the fb-base global (runtime value = fb address)
    fb_stride_px: int = 0       # selfdraw: row stride in pixels
    fb_width: int = 0           # selfdraw: visible width in pixels
    fb_height: int = 0          # selfdraw: visible height in pixels
    fb_format: str = ""         # selfdraw: pixel format name (must be in SELFDRAW_FORMATS)
    cache_clean: int = 0        # selfdraw: ARCH cache-clean-range func (bit0 as declared by isa)
    # Banner (`[mirror] banner = true`, selfdraw only): draw an identification banner at the
    # fastboot entry, then hand the stock fastboot_init the exact same registers as without it.
    # Default false, and when false nothing at all is emitted -> byte-identical image.
    banner: bool = False
    banner_product: str = ""    # on-screen product name (from `getvar product`, profile-declared)
    image_sha256: str = ""      # stock base sha256 from [image].sha256 (first 12 hex shown)
    # Menu (`[mirror] menu = true`, needs banner = true): three-item text menu with a bounded
    # timeout. Default false, and when false nothing at all is emitted -> byte-identical image.
    menu: bool = False
    menu_timeout_s: int = 0     # auto-select Start after this many ticks-seconds
    # PROBE-20270102-GPIO: draw the raw GPIO word once (no loop, no key logic, no stock call).
    probe_gpio: bool = False
    # MENU3: record (gpio<<16 | choice) into our POLICY page so a mtkclient readback shows it.
    menu_record: bool = False
    build_tag: str = ""           # [mirror] build_tag: published as lkf-ver (RAM-only identity)
    fastboot_status_addr: int = 0  # [mirror] fastboot_status_addr: stock fastboot status latch VA
    fetch: bool = False          # [mirror].fetch: fastboot `fetch:` partition readback
    menu_reset_arg: int = -1    # Start -> mtk_arch_reset(arg); -1 = not declared (refuses to build)
    menu_cmd_continue_bin: int = -1   # Start's primary entry (bin offset), menu-only
    menu_set_recovery_bin: int = -1   # fallback: clear the recovery flag (bin offset), menu-only
    remote_max_cmd: int = 0           # [mirror] remote_max_cmd: highest EVT_REMOTE_CMD value we forward
    test_anchors: bool = False        # [mirror] test_anchors: emit debug anchor words (off = byte-identical)
    # Raw board key codes for the normalized slot key ABI (1=Vol+/2=Vol-/3=Power).
    # Defaults are the identity (1/2/3) -> zero bytes added, Y7s builds stay byte-identical.
    key_code_vol_up: int = 1
    key_code_vol_dn: int = 2
    key_code_power: int = 3

    @property
    def console_ctx_va(self) -> int:
        return self.mirror_va + MIRROR_OFF_CONSOLE_CTX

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
        image_sha256 = str(img.get("sha256", "")).strip().lower()

        partition_size_guard = int((prof.get("layout") or {}).get("partition_size", 0x100000))
        # ---- [mirror] console / log_buf declaration (fail closed: no silent defaults on typo) --
        mir_raw = prof.get("mirror")
        if mir_raw is None:
            mir: dict[str, Any] = {}
        elif isinstance(mir_raw, dict):
            mir = mir_raw
        else:
            raise Arm32MirrorConfigError(f"[mirror] must be a table, got {type(mir_raw).__name__}")
        console_mode = str(mir.get("console", "cfb")).strip().lower()
        log_buf_mode = str(mir.get("log_buf", "symbol")).strip().lower()
        if console_mode not in MIRROR_CONSOLE_MODES:
            raise Arm32MirrorConfigError(
                f"invalid [mirror].console {console_mode!r} (want one of {', '.join(MIRROR_CONSOLE_MODES)})"
            )
        if log_buf_mode not in MIRROR_LOG_BUF_MODES:
            raise Arm32MirrorConfigError(
                f"invalid [mirror].log_buf {log_buf_mode!r} (want one of {', '.join(MIRROR_LOG_BUF_MODES)})"
            )
        for bad_key in ("fb_va_ptr", "cache_clean"):
            if bad_key in mir:
                raise Arm32MirrorConfigError(
                    f"[mirror].{bad_key} must be declared as a [[sym]] address, not inside [mirror]"
                )
        probe_raw = mir.get("probe_gpio", False)
        if isinstance(probe_raw, bool):
            probe_gpio = probe_raw
        elif isinstance(probe_raw, str) and probe_raw.strip().lower() in (
            "true", "false", "1", "0", "yes", "no", "on", "off",
        ):
            probe_gpio = probe_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].probe_gpio {probe_raw!r} (want a boolean)")
        selfdraw_scalar_keys = ("stride_px", "format", "width", "height")
        fb_va_ptr = 0
        fb_stride_px = 0
        fb_width = 0
        fb_height = 0
        fb_format = ""
        cache_clean_va = 0
        if console_mode == "selfdraw":
            missing_mirror = [k for k in selfdraw_scalar_keys if k not in mir]
            if missing_mirror:
                raise Arm32MirrorConfigError(
                    f"[mirror] console='selfdraw' missing required key(s): {', '.join(missing_mirror)}"
                )
            fmt = str(mir["format"]).strip()
            if fmt not in SELFDRAW_FORMATS:
                raise Arm32MirrorConfigError(
                    f"[mirror].format {fmt!r} is not implemented (supported: {', '.join(SELFDRAW_FORMATS)})"
                )
            fb_format = fmt
            try:
                fb_stride_px = int(mir["stride_px"])
                fb_width = int(mir["width"])
                fb_height = int(mir["height"])
            except (TypeError, ValueError) as exc:
                raise Arm32MirrorConfigError(f"invalid [mirror] geometry value: {exc}") from exc
            if fb_width < 8 or fb_height < 16:
                raise Arm32MirrorConfigError(
                    f"[mirror] geometry {fb_width}x{fb_height} is smaller than one 8x16 glyph cell"
                )
            if fb_stride_px < fb_width:
                raise Arm32MirrorConfigError(
                    f"[mirror].stride_px {fb_stride_px} < width {fb_width} (rows would overlap)"
                )
            fb_bytes = fb_stride_px * fb_height * 4
            if fb_bytes <= 0 or fb_bytes > 0x20000000:
                raise Arm32MirrorConfigError(
                    f"[mirror] stride_px*height*4 = 0x{fb_bytes:x} is out of the sane frame range"
                )
        elif any(k in mir for k in selfdraw_scalar_keys):
            raise Arm32MirrorConfigError(
                "[mirror] stride_px/format/width/height only apply to console='selfdraw'; "
                f"console={console_mode!r} would silently ignore them"
            )

        # ---- [mirror] banner (default off; off emits nothing at all) -------------------------
        banner_raw = mir.get("banner", False)
        if isinstance(banner_raw, bool):
            banner = banner_raw
        elif isinstance(banner_raw, str) and banner_raw.strip().lower() in (
            "true", "false", "1", "0", "yes", "no", "on", "off",
        ):
            banner = banner_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].banner {banner_raw!r} (want a boolean)")
        banner_product = str(mir.get("banner_product", "")).strip()
        if banner:
            if console_mode != "selfdraw":
                raise Arm32MirrorConfigError(
                    "[mirror].banner = true requires console = 'selfdraw' "
                    f"(console={console_mode!r} has no self-drawn console to print with)"
                )
            if not banner_product:
                raise Arm32MirrorConfigError(
                    "[mirror].banner = true requires a non-empty [mirror].banner_product"
                )
            if len(image_sha256) != 64 or any(c not in "0123456789abcdef" for c in image_sha256):
                raise Arm32MirrorConfigError(
                    "[mirror].banner = true requires [image].sha256 to be a full 64-hex stock digest"
                )
        # NOTE: banner_product is deliberately allowed while banner = false so that flipping the
        # single `banner` key is enough to reproduce the previous (banner-less) image byte for byte.
        # It is inert data (a display string), never a coordinate or a size.

        if probe_gpio:
            if not banner:
                raise Arm32MirrorConfigError(
                    "[mirror].probe_gpio = true requires [mirror].banner = true "
                    "(the line is drawn under the banner)"
                )
            if console_mode != "selfdraw":
                raise Arm32MirrorConfigError(
                    "[mirror].probe_gpio = true requires console = 'selfdraw'"
                )

        # ---- [mirror] menu (default off; off emits nothing at all) ----------------------------
        menu_raw = mir.get("menu", False)
        if isinstance(menu_raw, bool):
            menu = menu_raw
        elif isinstance(menu_raw, str) and menu_raw.strip().lower() in (
            "true", "false", "1", "0", "yes", "no", "on", "off",
        ):
            menu = menu_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].menu {menu_raw!r} (want a boolean)")
        menu_timeout_s = 0
        if "menu_timeout_s" in mir:
            try:
                menu_timeout_s = int(mir["menu_timeout_s"])
            except (TypeError, ValueError) as exc:
                raise Arm32MirrorConfigError(f"invalid [mirror].menu_timeout_s: {exc}") from exc
        fe_raw = mir.get("fetch", False)
        if isinstance(fe_raw, bool):
            fetch_enabled_cfg = fe_raw
        elif isinstance(fe_raw, str) and fe_raw.strip().lower() in (
            "true", "false", "1", "0", "yes", "no", "on", "off",
        ):
            fetch_enabled_cfg = fe_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].fetch {fe_raw!r} (want a boolean)")
        ta_raw = mir.get("test_anchors", False)
        if isinstance(ta_raw, bool):
            test_anchors = ta_raw
        elif isinstance(ta_raw, str):
            test_anchors = ta_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].test_anchors {ta_raw!r}")

        rmx_raw = mir.get("remote_max_cmd", 0)
        try:
            remote_max_cmd = int(rmx_raw) if str(rmx_raw).strip() else 0
        except ValueError as exc:
            raise Arm32MirrorConfigError(f"invalid [mirror].remote_max_cmd: {exc}") from exc
        if not (0 <= remote_max_cmd <= 0xFFFF):
            raise Arm32MirrorConfigError("invalid [mirror].remote_max_cmd range")

        st_raw = mir.get("fastboot_status_addr", "")
        fastboot_status_addr = 0
        if str(st_raw).strip():
            try:
                fastboot_status_addr = int(str(st_raw).strip(), 0)
            except ValueError as exc:
                raise Arm32MirrorConfigError(f"invalid [mirror].fastboot_status_addr: {exc}") from exc
            if not (0 < fastboot_status_addr < 0x100000000):
                raise Arm32MirrorConfigError("invalid [mirror].fastboot_status_addr range")

        tag_raw = mir.get("build_tag", "")
        build_tag = str(tag_raw).strip()
        if len(build_tag) > 24:
            raise Arm32MirrorConfigError("invalid [mirror].build_tag (max 24 chars)")
        if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in build_tag):
            raise Arm32MirrorConfigError("invalid [mirror].build_tag (alnum . _ - only)")

        rec_raw = mir.get("menu_record", False)
        if isinstance(rec_raw, bool):
            menu_record = rec_raw
        elif isinstance(rec_raw, str) and rec_raw.strip().lower() in (
            "true", "false", "1", "0", "yes", "no", "on", "off",
        ):
            menu_record = rec_raw.strip().lower() in ("true", "1", "yes", "on")
        else:
            raise Arm32MirrorConfigError(f"invalid [mirror].menu_record {rec_raw!r} (want a boolean)")
        menu_reset_arg = -1
        menu_cmd_continue_bin = -1
        menu_set_recovery_bin = -1
        for key in ("menu_cmd_continue_bin", "menu_set_recovery_bin"):
            if key in mir:
                try:
                    val = int(mir[key])
                except (TypeError, ValueError) as exc:
                    raise Arm32MirrorConfigError(f"invalid [mirror].{key}: {exc}") from exc
                if key == "menu_cmd_continue_bin":
                    menu_cmd_continue_bin = val
                else:
                    menu_set_recovery_bin = val
        if "menu_reset_arg" in mir:
            try:
                menu_reset_arg = int(mir["menu_reset_arg"])
            except (TypeError, ValueError) as exc:
                raise Arm32MirrorConfigError(f"invalid [mirror].menu_reset_arg: {exc}") from exc
        # ---- board key codes for the normalized slot key ABI (1=Vol+/2=Vol-/3=Power) ----
        key_codes: dict[str, int] = {"key_code_vol_up": 1, "key_code_vol_dn": 2, "key_code_power": 3}
        for key in key_codes:
            if key in mir:
                try:
                    val = int(mir[key])
                except (TypeError, ValueError) as exc:
                    raise Arm32MirrorConfigError(f"invalid [mirror].{key}: {exc}") from exc
                if not (0 <= val <= 0x47):
                    raise Arm32MirrorConfigError(
                        f"[mirror].{key} = 0x{val:x} is outside mtk_detect_key's range [0, 0x47]"
                    )
                key_codes[key] = val
        if menu:
            if not banner:
                raise Arm32MirrorConfigError(
                    "[mirror].menu = true requires [mirror].banner = true "
                    "(the menu is drawn under the banner header and needs its console output)"
                )
            if probe_gpio:
                raise Arm32MirrorConfigError(
                    "[mirror].menu and [mirror].probe_gpio both use the first row under the banner; "
                    "enable one at a time"
                )
            if not (1 <= menu_timeout_s <= 300):
                raise Arm32MirrorConfigError(
                    f"[mirror].menu = true requires menu_timeout_s in [1, 300], got {menu_timeout_s}"
                )
            # Start = clear the "boot to fastboot" flag, then reset the SoC. The reset argument
            # selects the WDT_MODE bits (mtk_arch_reset: r0==0 -> |4, r0!=0 -> |0x14). Stock passes 1
            # on every reboot path (0x4602BC96 fastboot reboot / 0x4602BCB4 reboot-bootloader /
            # 0x4602B9AC oem reboot-recovery) and 0 only on power-off (0x460001C0). It stays a
            # DECLARED value: without it the build is refused instead of guessing.
            if menu_record and not menu:
                raise Arm32MirrorConfigError(
                    "[mirror].menu_record = true requires [mirror].menu = true"
                )
            if menu_cmd_continue_bin <= 0:
                raise Arm32MirrorConfigError(
                    "[mirror].menu = true requires [mirror].menu_cmd_continue_bin "
                    "(Start's primary entry = stock cmd_continue, lk-re sec 11)"
                )
            if menu_set_recovery_bin <= 0:
                raise Arm32MirrorConfigError(
                    "[mirror].menu = true requires [mirror].menu_set_recovery_bin "
                    "(the fallback clears the recovery flag before resetting)"
                )
            for key in ("menu_cmd_continue_bin", "menu_set_recovery_bin"):
                val = menu_cmd_continue_bin if key == "menu_cmd_continue_bin" else menu_set_recovery_bin
                if val >= partition_size_guard:
                    raise Arm32MirrorConfigError(
                        f"[mirror].{key} 0x{val:x} is outside the stock payload"
                    )
            if menu_reset_arg not in (0, 1):
                raise Arm32MirrorConfigError(
                    "[mirror].menu = true requires an explicit [mirror].menu_reset_arg (0 or 1); "
                    "stock passes 1 on every reboot path, see the FIX report"
                )

        req_func_syms, req_data_syms = required_symbol_sets(console_mode, log_buf_mode)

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
        sltx_max_body = int(raw_lay.get("sltx_max_body", SLTX_MAX_BODY))
        if not (0x1000 <= sltx_max_body <= 0x40000) or (sltx_max_body & 3) != 0:
            raise Arm32MirrorConfigError(
                f"[layout].sltx_max_body 0x{sltx_max_body:x} out of range [0x1000, 0x40000] / 4-aligned"
            )
        if lay["sltx_off"] + SLTX_HDR_SIZE + sltx_max_body > lay["sltx_max_end"]:
            raise Arm32MirrorConfigError(
                f"[layout].sltx_max_body 0x{sltx_max_body:x} does not fit the slot window "
                f"(sltx_off 0x{lay['sltx_off']:x} + 32 + body > sltx_max_end 0x{lay['sltx_max_end']:x})"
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
        for name in req_func_syms:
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
        for name in req_data_syms:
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
                f"ARMv7 profile missing {len(missing)} required symbol(s) "
                f"for console={console_mode!r}/log_buf={log_buf_mode!r}: {', '.join(missing)}"
            )

        if console_mode == "selfdraw":
            fb_va_ptr = data_syms["fb_va_ptr"]
            if fb_va_ptr <= 0:
                raise Arm32MirrorConfigError(f"symbol 'fb_va_ptr' has invalid VA {fb_va_ptr!r}")
            cache_clean_va = funcs["cache_clean"]
            if cache_clean_va == 0:
                raise Arm32MirrorConfigError("symbol 'cache_clean' resolved to 0 (fail closed)")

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
            sltx_max_body=sltx_max_body,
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
            console_mode=console_mode,
            log_buf_mode=log_buf_mode,
            fb_va_ptr=fb_va_ptr,
            fb_stride_px=fb_stride_px,
            fb_width=fb_width,
            fb_height=fb_height,
            fb_format=fb_format,
            cache_clean=cache_clean_va,
            banner=banner,
            banner_product=banner_product,
            image_sha256=image_sha256,
            menu=menu,
            menu_timeout_s=menu_timeout_s,
            probe_gpio=probe_gpio,
            menu_record=menu_record,
            build_tag=build_tag,
            fastboot_status_addr=fastboot_status_addr,
            remote_max_cmd=remote_max_cmd,
            test_anchors=test_anchors,
            fetch=fetch_enabled_cfg,
            menu_reset_arg=menu_reset_arg,
            key_code_vol_up=key_codes["key_code_vol_up"],
            key_code_vol_dn=key_codes["key_code_vol_dn"],
            key_code_power=key_codes["key_code_power"],
            menu_cmd_continue_bin=menu_cmd_continue_bin,
            menu_set_recovery_bin=menu_set_recovery_bin,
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


def scan_arm_indirect_calls(code: bytes, base_va: int) -> list[tuple[int, int]]:
    """Return [(site_va, target_va)] for every `ldr ip,[pc,#imm]` + `blx ip` pair.

    All stock calls in the mirror go through a literal + `blx ip`, so this is the exact set of
    addresses the mirror can branch to. It is checked against a forbidden list (boot_linux /
    0x2A31C / 0x28C70 - the call sites that hang, see FIX-20270102-MENU-HANG) and, optionally,
    against the profile-declared symbol VAs.
    """
    out: list[tuple[int, int]] = []
    for off in range(0, len(code) - 7, 4):
        (w1,) = struct.unpack_from("<I", code, off)
        (w2,) = struct.unpack_from("<I", code, off + 4)
        if (w1 & 0xFFFFF000) != 0xE59FC000 or w2 != 0xE12FFF3C:     # ldr ip,[pc,#imm] ; blx ip
            continue
        imm = w1 & 0xFFF
        if not (w1 >> 23) & 1:
            imm = -imm
        lit_va = base_va + off + 8 + imm
        lit_off = lit_va - base_va
        if 0 <= lit_off <= len(code) - 4:
            (target,) = struct.unpack_from("<I", code, lit_off)
            out.append((base_va + off, target))
    return out


def scan_arm_branch_targets(code: bytes, base_va: int) -> dict[int, int]:
    """Return {target_va: instruction_va} for every A32 `BL` / `BLX(imm)` in `code`.

    Used as a structural guard: the mirror must not branch into stock `boot_linux_from_storage`
    from the fastboot hook (that call site has no boot args / DTB - see FIX-20270102-MENU-HANG).
    """
    out: dict[int, int] = {}
    for off in range(0, len(code) - 3, 4):
        (word,) = struct.unpack_from("<I", code, off)
        pc = base_va + off
        if (word & 0xFF000000) == 0xEB000000:          # BL<c> with cond=1110
            imm = word & 0xFFFFFF
            if imm & 0x800000:
                imm -= 1 << 24
            out[pc + 8 + (imm << 2)] = pc
        elif (word & 0xFE000000) == 0xFA000000:        # BLX(imm) with cond=1111
            imm = word & 0xFFFFFF
            if imm & 0x800000:
                imm -= 1 << 24
            h = (word >> 24) & 1
            out[pc + 8 + (imm << 2) + (h << 1)] = pc
    return out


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


# ---------------------------------------------------------------------------------------------
# Self-drawn framebuffer console (console = "selfdraw")
#
# ARM/A32 assembly template assembled by keystone into the SAME Mirror Stage-0 blob as the rest of
# the mirror. `%`-formatted (not an f-string) so the register lists keep their literal braces.
# Emitted only when console = "selfdraw": the cfb build stays byte-for-byte identical.
#
# Context block @ mirror_va + MIRROR_OFF_CONSOLE_CTX (36 B, magic "LFC1"):
#   +0x00 fb_va    +0x04 stride_px  +0x08 width   +0x0C height
#   +0x10 cur_x    +0x14 cur_y      +0x18 fg      +0x1C bg       +0x20 magic
#
# Entry points (ARM, so the L1ApiTable entries carry bit0 = 0):
#   fn_console_cls()         -> L1ApiTable[22] video_cls
#   fn_console_putc(int ch)  -> L1ApiTable[21] video_putc
#   fn_console_puts(const char *s)
#   fn_console_ctx_init()    -> called once from fn_init_l1_api (never from a fastboot/early path)
# Every entry re-reads *fb_va_ptr at run time (the framebuffer address is a run-time value, never
# hardcoded), writes only inside [fb_va, fb_va + stride_px*height*4), and flushes the touched range
# through the profile-declared cache_clean(addr, len) = stock arch_clean_cache_range
# (`mcr p15,0,rX,c7,c10,1` per 64 B + `c7,c10,4` DSB). No stock drawing helper is called.
# ---------------------------------------------------------------------------------------------
_SELFDRAW_CONSOLE_ASM = r"""
    @ =========================================================================
    @ Self-drawn 8x16 framebuffer console (console = "selfdraw")
    @ =========================================================================
fn_console_probe:                      @ -> r0 = fb base (0 = not ready), r4 = ctx VA
    ldr     r4, lit_console_ctx_va
    ldr     r0, lit_console_fb_va_ptr
    cmp     r0, #0
    beq     cprobe_none
    ldr     r0, [r0]                   @ *fb_va_ptr = framebuffer base (run time, never hardcoded)
    cmp     r0, #0
    beq     cprobe_none
    str     r0, [r4, #0x00]
    bx      lr
cprobe_none:
    mov     r0, #0
    bx      lr

fn_console_ctx_init:                   @ fill the "LFC1" context, called from fn_init_l1_api
    push    {r4, lr}
    ldr     r4, lit_console_ctx_va
    ldr     r0, lit_console_ctx_magic
    str     r0, [r4, #0x20]
    mov     r0, #0
    str     r0, [r4, #0x00]            @ fb_va: resolved at run time
    str     r0, [r4, #0x10]            @ cur_x
    str     r0, [r4, #0x14]            @ cur_y
    ldr     r0, lit_console_stride
    str     r0, [r4, #0x04]
    ldr     r0, lit_console_w
    str     r0, [r4, #0x08]
    ldr     r0, lit_console_h
    str     r0, [r4, #0x0c]
    ldr     r0, lit_console_fg
    str     r0, [r4, #0x18]
    ldr     r0, lit_console_bg
    str     r0, [r4, #0x1c]
    pop     {r4, pc}

fn_console_cls:                        @ void fn_console_cls(void)  -> L1ApiTable[22]
    push    {r4, r5, lr}
    bl      fn_console_probe
    cmp     r0, #0
    beq     ccls_done
    mov     r5, r0
    mov     r1, #0
    str     r1, [r4, #0x10]
    str     r1, [r4, #0x14]
    ldr     r1, [r4, #0x04]            @ stride_px
    ldr     r2, [r4, #0x0c]            @ height
    mul     r2, r1, r2                 @ words per frame
    ldr     r3, [r4, #0x1c]            @ bg
    mov     r0, r5
ccls_fill:
    str     r3, [r0], #4
    subs    r2, r2, #1
    bne     ccls_fill
    mov     r0, r5
    ldr     r1, lit_console_fb_bytes
    ldr     ip, lit_console_cache_clean
    blx     ip
ccls_done:
    pop     {r4, r5, pc}

fn_console_putc:                       @ void fn_console_putc(int ch) -> L1ApiTable[21]
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    mov     r7, r0
    bl      fn_console_probe           @ r0 = fb base, r4 = ctx
    cmp     r0, #0
    beq     cpc_done
    mov     r5, r0
    cmp     r7, #0x0a                  @ newline
    beq     cpc_newline
    cmp     r7, #0x20                  @ printable 0x20..0x7e only; anything else is a no-op
    blt     cpc_done
    cmp     r7, #0x7e
    bgt     cpc_done
    ldr     r6, [r4, #0x04]            @ stride_px
    sub     r0, r7, #0x20              @ glyph index (FONT_FIRST = 0x20)
    mov     r0, r0, lsl #4             @ * 16 B per glyph
    ldr     r1, lit_console_font
    add     r7, r1, r0                 @ glyph pointer
    ldr     r9, [r4, #0x18]            @ fg
    ldr     r10, [r4, #0x1c]           @ bg
    ldr     r11, lit_console_rowskip   @ (stride_px - 8) * 4 B
    ldr     r0, [r4, #0x14]            @ cur_y
    mul     r0, r0, r6
    ldr     r1, [r4, #0x10]            @ cur_x
    add     r0, r0, r1
    mov     r0, r0, lsl #2
    add     r8, r5, r0                 @ first pixel of the cell
    mov     r3, #16                    @ 16 glyph rows, bit7 = leftmost pixel
cpc_row:
    ldrb    r12, [r7], #1
    mov     r2, #0x80
cpc_col:
    tst     r12, r2
    moveq   r0, r10
    movne   r0, r9
    str     r0, [r8], #4
    mov     r2, r2, lsr #1
    cmp     r2, #0
    bne     cpc_col
    add     r8, r8, r11
    subs    r3, r3, #1
    bne     cpc_row
    @ flush the 8x16 cell (16 rows * stride_px * 4 B) before the cursor moves
    ldr     r0, [r4, #0x14]
    mul     r0, r0, r6
    ldr     r1, [r4, #0x10]
    add     r0, r0, r1
    mov     r0, r0, lsl #2
    add     r0, r5, r0
    mov     r1, r6, lsl #6             @ stride_px * 64 = 16 * stride_px * 4 B
    ldr     ip, lit_console_cache_clean
    blx     ip
    ldr     r0, [r4, #0x10]            @ cur_x += 8
    add     r0, r0, #8
    str     r0, [r4, #0x10]
    add     r1, r0, #8
    ldr     r2, [r4, #0x08]            @ width
    cmp     r1, r2
    ble     cpc_done
    mov     r0, #0
    str     r0, [r4, #0x10]            @ next glyph would not fit -> wrap to column 0
cpc_newline:
    mov     r0, #0
    str     r0, [r4, #0x10]
    ldr     r1, [r4, #0x14]
    add     r1, r1, #16
    ldr     r2, [r4, #0x0c]            @ height
    cmp     r1, r2
    movge   r1, #0                     @ bottom reached -> wrap to the top (no scrolling)
    str     r1, [r4, #0x14]
cpc_done:
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

fn_console_puts:                       @ void fn_console_puts(const char *s)
    push    {r4, lr}
    cmp     r0, #0
    beq     cputs_done
    mov     r4, r0
cputs_loop:
    ldrb    r0, [r4], #1
    cmp     r0, #0
    beq     cputs_done
    bl      fn_console_putc
    b       cputs_loop
cputs_done:
    pop     {r4, pc}

    .balign 4
lit_console_ctx_va:      .word 0x%(ctx_va)08x
lit_console_ctx_magic:   .word 0x%(ctx_magic)08x
lit_console_fb_va_ptr:   .word 0x%(fb_va_ptr)08x
lit_console_cache_clean: .word 0x%(cache_clean)08x
lit_console_font:        .word font8x16_8x16
lit_console_rowskip:     .word 0x%(rowskip)08x
lit_console_fb_bytes:    .word 0x%(fb_bytes)08x
lit_console_stride:      .word 0x%(stride)08x
lit_console_w:           .word 0x%(width)08x
lit_console_h:           .word 0x%(height)08x
lit_console_fg:          .word 0x%(fg)08x
lit_console_bg:          .word 0x%(bg)08x
"""


def _selfdraw_console_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the self-drawn console block for `console = "selfdraw"` profiles (fail closed)."""
    if cfg.console_mode != "selfdraw":
        return ""
    if (FONT_W, FONT_H, FONT_COUNT, FONT_FIRST) != (8, 16, 95, 0x20):
        raise RuntimeError(
            f"FONT_8X16 is {FONT_W}x{FONT_H} count={FONT_COUNT} first=0x{FONT_FIRST:x}; "
            "the self-drawn blitter only implements 8x16 ASCII 0x20..0x7E"
        )
    return _SELFDRAW_CONSOLE_ASM % {
        "ctx_va": cfg.console_ctx_va,
        "ctx_magic": CONSOLE_CTX_MAGIC_U32,
        "fb_va_ptr": cfg.fb_va_ptr,
        "cache_clean": cfg.cache_clean,
        "rowskip": ((cfg.fb_stride_px - 8) * 4) & 0xFFFFFFFF,
        "fb_bytes": (cfg.fb_stride_px * cfg.fb_height * 4) & 0xFFFFFFFF,
        "stride": cfg.fb_stride_px,
        "width": cfg.fb_width,
        "height": cfg.fb_height,
        "fg": CONSOLE_COLOR_FG,
        "bg": CONSOLE_COLOR_BG,
    }


def _selfdraw_font_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the embedded 8x16 glyph table (95 x 16 B = 1520 B) for `console = "selfdraw"`."""
    if cfg.console_mode != "selfdraw":
        return ""
    lines = ["", "    .balign 4", "font8x16_8x16:"]
    for idx in range(FONT_COUNT):
        row = FONT_8X16[idx * FONT_H : (idx + 1) * FONT_H]
        lines.append(
            "    .byte " + ", ".join(f"0x{b:02x}" for b in row) + f"   @ '{chr(FONT_FIRST + idx)}'"
        )
    return "\n".join(lines) + "\n"


def _selfdraw_vtable_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the self-describing entry table that closes the selfdraw mirror blob.

    It is the LAST `CONSOLE_VTABLE_ENTRIES * 4` bytes of the assembled code, which makes the
    selfdraw entry points mechanically discoverable offline (build_arm32_mirror re-reads and
    sanity-checks them, and verify tooling can pick them up without a symbol table).
    """
    if cfg.console_mode != "selfdraw":
        return ""
    return (
        "\n    .balign 4\n"
        "mirror_selfdraw_vtable:\n"
        "    .word fn_console_putc\n"
        "    .word fn_console_cls\n"
        "    .word fn_console_puts\n"
        "    .word fn_console_ctx_init\n"
        "    .word fn_init_l1_api\n"
    )



def _selfdraw_probe_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the one-shot GPIO probe line for `[mirror] probe_gpio = true`."""
    if not cfg.probe_gpio:
        return ""
    if not cfg.banner or cfg.console_mode != "selfdraw":
        raise RuntimeError("probe_gpio requires banner + selfdraw (config validation must have caught this)")
    raw = PROBE_GPIO_PREFIX.encode("ascii") + b"\x00"
    raw += b"\x00" * ((-len(raw)) & 3)
    rows = [
        "    .byte " + ", ".join(f"0x{b:02x}" for b in raw[n : n + 16])
        for n in range(0, len(raw), 16)
    ]
    return _SELFDRAW_PROBE_ASM % {
        "gpio": MENU_GPIO_VA,
        "origin_x": PROBE_ORIGIN_X,
        "origin_y": PROBE_ORIGIN_Y,
        "prefix_bytes": "\n".join(rows),
    }


BANNER_TAG_PLACEHOLDER = "0" * 12   # replaced in place by the blob digest after assembly
BANNER_ORIGIN_X = 64                  # text origin on the panel (panel 1200x1920, 8x16 glyphs)
BANNER_ORIGIN_Y = 64

# --- three-item text menu (`[mirror] menu = true`, requires banner = true) ---------------------
MENU_ITEM_COUNT = 3
MENU_ORIGIN_X = BANNER_ORIGIN_X
MENU_ORIGIN_Y = BANNER_ORIGIN_Y + 5 * FONT_H + FONT_H   # one blank line below the banner block

# PROBE-20270102-GPIO: draw "gpio 10010004 = 0xXXXX" once, under the banner.
# One LDRH, no loop around it, no key decision, no new stock call (puts/putc are our own code,
# whose only stock call is the already-proven arch_clean_cache_range cache flush).
PROBE_GPIO_PREFIX = "gpio 10010004 = 0x"
PROBE_ORIGIN_X = BANNER_ORIGIN_X
PROBE_ORIGIN_Y = BANNER_ORIGIN_Y + 5 * FONT_H + FONT_H      # same row the menu would use

_SELFDRAW_PROBE_ASM = r"""
    @ =========================================================================
    @ GPIO probe line (PROBE-20270102-GPIO): one read, then format as 0xXXXX
    @ =========================================================================
fn_console_probe_line:
    push    {r4, r5, lr}
    ldr     r4, lit_console_ctx_va
    ldr     r0, lit_probe_org_x
    str     r0, [r4, #0x10]            @ cur_x = origin
    ldr     r0, lit_probe_org_y
    str     r0, [r4, #0x14]            @ cur_y = one blank line below the banner
    ldr     r0, lit_probe_gpio
    ldrh    r5, [r0]                   @ the one and only GPIO read; value kept in a saved register
    ldr     r0, lit_probe_prefix
    bl      fn_console_puts
    mov     r4, #12                    @ nibble shift: 12, 8, 4, 0 (most significant first)
probe_digit:
    mov     r0, r5, lsr r4
    and     r0, r0, #0x0f
    cmp     r0, #9
    addgt   r0, r0, #0x37              @ 'A' - 10
    addle   r0, r0, #0x30              @ '0'
    bl      fn_console_putc
    subs    r4, r4, #4
    bpl     probe_digit
    pop     {r4, r5, pc}

    .balign 4
lit_probe_gpio:      .word 0x%(gpio)08x
lit_probe_org_x:     .word %(origin_x)d
lit_probe_org_y:     .word %(origin_y)d
lit_probe_prefix:    .word str_probe_prefix

    .balign 4
str_probe_prefix:
%(prefix_bytes)s
"""


# --- THREE-ITEM MENU, v2 (FIX-20270102-MENU-HANG) ----------------------------------------------
# v1 called stock from inside the poll loop (current_time / thread_sleep / mtk_detect_key->dprintf)
# and hung on the real device (watchdog reset loop). v2 keeps the loop 100% self-contained:
#   * keys are read straight from the GPIO input word (no stock call, no dprintf),
#   * the timeout is a pure instruction count (no clock at all),
#   * nothing sleeps, nothing prints, nothing is called until the final action.
MENU_GPIO_VA = 0x10010004      # mtk_detect_key's GPIO input word; bit0 = VolUp, bit9 = VolDn
MENU_KEY_VOL_UP_BIT = 0        # coords-re sec 10.2 (active low: bit == 0 means pressed)
MENU_KEY_VOL_DN_BIT = 9
# One round = one GPIO sample + one dog kick + one fixed busy wait. The wait is a pure instruction
# count (no clock, no sleep): MENU_ROUND_DELAY_LOOPS iterations of `subs/bne`.
#   ~1 ms per round at ~1.5 GHz with ~3 cycles per iteration => ~500k iterations.
# The hard cap is therefore `menu_timeout_s` x 1000 rounds (20 s -> 20000 rounds). A wrong clock
# estimate only scales the wall-clock timeout; it can never make the loop unbounded.
MENU_ROUND_DELAY_LOOPS = 500_000
MENU_ROUNDS_PER_SEC = 1000
MENU_ACT_START = 0
MENU_ACT_FASTBOOT = 1
MENU_ACT_POWEROFF = 2
# Boot entries the menu must NEVER call from this hook (lk-re sec 11): boot_linux_fdt / the bare
# dispatcher / boot_linux_from_storage all need the boot args + cmdline + FDT that only
# `cmd_continue` prepares (calling them directly ends in "decompress kernel image fail!!!" -> B .).
MENU_FORBIDDEN_BINS = (0x28C70, 0x2A31C, 0x2A32C)
MENU_WDT_RESTART_OFF = 0x08     # TOPRGU: write 0x1971 to restart the watchdog
MENU_WDT_RESTART_KEY = 0x1971
# Where the last GPIO sample + the final choice are recorded inside our POLICY page: the 8-byte
# reserved field at +0x14 = {u32 gpio (zero-extended raw word), u32 choice (0/1/2)}; the page
# CRC32 (over the first 28 B) is recomputed, so the next boot's loader still accepts the page.
MENU_RECORD_OFFSET = 20


def banner_text_lines(cfg: Arm32MirrorConfig) -> list[str]:
    """On-screen banner lines. Every field is a profile value or a build-time digest.

    No string here is a hand-typed device fact: `LK-FORGE` + [soc].name, `product` +
    [mirror].banner_product, `base` + [image].sha256[:12], `build` + the blob digest tag that
    build_arm32_mirror() patches in, and the last line straight from [mirror] width/height/format.
    """
    base = cfg.image_sha256[:12] if cfg.image_sha256 else "UNKNOWN"
    return [
        f"LK-FORGE {cfg.device_soc}",
        f"product {cfg.banner_product}",
        f"base {base}",
        f"build {BANNER_TAG_PLACEHOLDER}",
        f"{cfg.fb_width}x{cfg.fb_height} {cfg.fb_format}",
    ]


_SELFDRAW_BANNER_ASM = r"""
    @ =========================================================================
    @ Identification banner (`[mirror] banner = true`)
    @ Drawn from fn_mirror_fastboot_hook, before stock fastboot_init is called.
    @ Each line is its own NUL-terminated string: the loop re-seats cur_x/cur_y before every
    @ puts(), so the shared fn_console_putc stays byte-identical to the banner-less build.
    @ =========================================================================
fn_console_banner:                     @ void fn_console_banner(void)
    push    {r4, r5, r6, lr}
    ldr     r4, lit_console_ctx_va
    bl      fn_console_cls             @ clears the frame and the cursor
    ldr     r5, lit_banner_tbl         @ -> table of line pointers, NULL terminated
    ldr     r6, lit_banner_org_y
bn_line:
    ldr     r0, [r5], #4
    cmp     r0, #0
    beq     bn_done
    ldr     r1, lit_banner_org_x
    str     r1, [r4, #0x10]            @ cur_x = origin
    str     r6, [r4, #0x14]            @ cur_y = line row
    bl      fn_console_puts
    add     r6, r6, #%(line_h)d
    b       bn_line
bn_done:
%(probe_line_call)s    pop     {r4, r5, r6, pc}

    .balign 4
lit_banner_tbl:      .word banner_tbl
lit_banner_org_x:    .word %(origin_x)d
lit_banner_org_y:    .word %(origin_y)d

    .balign 4
%(banner_strings)s
    .balign 4
banner_tbl:
%(banner_table)s
"""


def _selfdraw_banner_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the banner function + its line strings for `[mirror] banner = true` (fail closed)."""
    if not cfg.banner:
        return ""
    if cfg.console_mode != "selfdraw":
        raise RuntimeError("banner requires console = 'selfdraw' (config validation must have caught this)")
    strings: list[str] = []
    table: list[str] = []
    for idx, line in enumerate(banner_text_lines(cfg)):
        raw = line.encode("ascii") + b"\x00"
        raw += b"\x00" * ((-len(raw)) & 3)
        rows = [
            "    .byte " + ", ".join(f"0x{b:02x}" for b in raw[n : n + 16])
            for n in range(0, len(raw), 16)
        ]
        strings.append(f"banner_line_{idx}:\n" + "\n".join(rows))
        table.append(f"    .word banner_line_{idx}")
    table.append("    .word 0")
    return _SELFDRAW_BANNER_ASM % {
        "origin_x": BANNER_ORIGIN_X,
        "origin_y": BANNER_ORIGIN_Y,
        "line_h": FONT_H,
        "banner_strings": "\n".join(strings),
        "banner_table": "\n".join(table),
        # PROBE-20270102-GPIO: one extra call at the end of the banner, nothing else
        "probe_line_call": "    bl      fn_console_probe_line\n" if cfg.probe_gpio else "",
    }


_SELFDRAW_BANNER_HOOK_CALL = (
    "    push    {r0, r1, r2, r3}          @ keep the stock fastboot_init args intact\n"
    "    bl      fn_console_banner\n"
    "    pop     {r0, r1, r2, r3}\n"
)




_FETCH_ASM_TMPL = r"""
    @ =========================================================================
    @ fetch: partition readback ([[mirror] fetch = true])
    @   protocol: fetch:<part>:0x<off>:0x<len>   (lowercase 0x, fail-closed)
    @   reply   : DATA<8 hex digits> + raw 0x8000 chunks, then OKAY; bad -> FAIL.
    @   All data/function addresses are movw/movt immediates: the PC-relative
    @   "ldr rN, lit_*" form used before resolved to the WRONG pool slot on the real
    @   device (it loaded 0x46302378, a string, not a pointer) so the first strb wrote
    @   to 0x686b6c26 and reset the SoC. This template keeps no distant literals.
    @   primitives (IDA 5042bc06, imagebase 0x46000000):
    @     fastboot_tx : 0x4602AE58 (Thumb) = fill [0x46088F00] descriptor, udc queue,
    @                   wait event 0x46088F28, return bytes sent or -1 (status=3)
    @     gadget gate : [0x460807C4] must be non-zero, else udc_send returns 0 without
    @                   queueing and the wait would never complete -> preflight + FAIL
    @     download buf: [0x4609E048] (stock fastboot download_base; DMA-proven buffer)
    @ =========================================================================
    .balign 4
ff_anchor:
    .word 0x48435446              @ "FTCH" anchor for the offline fetch emu
fn_cmd_fetch:                          @ r0=arg cursor, r1=dl_base
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    mov     r4, r0                     @ cursor
    mov     r5, r1                     @ dl_base (header staging + body buffer)
%(m_scratch)s
    mov     r6, r12                    @ part name scratch (64 B guard window)
    mov     r7, #0
%(m_trace)s
    mov     r3, #0x41                  @ 'A' entered
    strb    r3, [r12, #0]
%(m_dl)s
    ldr     r0, [r12]
    cmp     r0, #0
    moveq   r3, #0x30                  @ '0' dl_base == 0
    movne   r3, #0x44                  @ 'D' dl_base != 0
%(m_trace)s
    strb    r3, [r12, #6]
ff_part:
    ldrb    r0, [r4], #1
    cmp     r0, #0x3a                  @ ':'
    beq     ff_part_end
    cmp     r0, #0
    beq     ff_bad
    cmp     r7, #15
    bhi     ff_bad
    strb    r0, [r6, r7]
    add     r7, r7, #1
    b       ff_part
ff_part_end:
    mov     r0, #0
    strb    r0, [r6, r7]
    mov     r0, r4
    bl      ff_parse_0x
    cmp     r2, #0
    beq     ff_bad
    mov     r8, r0                     @ off
    mov     r4, r1
    ldrb    r0, [r4], #1
    cmp     r0, #0x3a
    bne     ff_bad
    mov     r0, r4
    bl      ff_parse_0x
    cmp     r2, #0
    beq     ff_bad
    mov     r9, r0                     @ len
    cmp     r9, #0
    beq     ff_bad
%(m_trace)s
    mov     r3, #0x50                  @ 'P' args parsed
    strb    r3, [r12, #1]
    mov     r0, r6
    bl      adapter_bio_open
    cmp     r0, #0
    beq     ff_fail_io
    mov     r10, r0                    @ handle
%(m_trace)s
    mov     r3, #0x4f                  @ 'O' bio_open ok
    strb    r3, [r12, #2]
    @ --- read the WHOLE requested range first, ACCUMULATING ----------------------
    @   A short bio_read must fail BEFORE the DATA header goes out: once the host
    @   has the DATA + 8 hex digits status it reads that many payload bytes, so a FAIL
    @   afterwards is consumed as payload ("Failed to read all 32768 bytes").
    @   Real device (v14, 2027-01-02): single 0x8000 reads came back SHORT at random
    @   offsets (0x8000 / 0x48000 / 0x30000 on three consecutive runs), so one shot
    @   per chunk is not enough -- ask for the REMAINDER until the segment is full and
    @   only give up after 8 consecutive stalls.
    @   r4 = got, r6 = stall counter, r7 = want (r6 was the part-name scratch, dead here)
    mov     r4, #0
    mov     r6, #0
ff_rd_loop:
    cmp     r4, r9
    bhs     ff_rd_done
    sub     r7, r9, r4                 @ remaining
    cmp     r7, #0x2000                @ 4 KiB sub-chunks: the eMMC slow path costs
    movhi   r7, #0x2000                @ ~4.2 s per stalled call, so smaller units
                                       @ keep a single stall from burning the budget
    @ DMA read: clean+invalidate the destination first, so dirty CPU lines cannot be
    @ written back over the transferred data, then sync again before the CPU reads it.
    add     r0, r5, r4
    mov     r1, r7
    bl      ff_dcache_inval            @ drop stale D-cache lines around the DMA read
    sub     sp, sp, #8
    str     r7, [sp, #0]
    mov     r0, r10
    add     r1, r5, r4
    add     r2, r8, r4
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    mov     r6, r0
    add     r0, r5, r4
    mov     r1, r7
    bl      ff_dcache_inval            @ drop stale D-cache lines around the DMA read
    mov     r0, r6
    cmp     r0, #0
    ble     ff_rd_stall
    add     r4, r4, r0                 @ accept the partial, next round takes the rest
    mov     r6, #0
    b       ff_rd_loop
ff_rd_stall:
    add     r6, r6, #1
    cmp     r6, #16                    @ tolerate a slow region (16 x ~4.2 s)
    bhi     ff_rd_dead
    b       ff_rd_loop
ff_rd_dead:
%(m_trace)s
    mov     r3, #0x72                  @ 'r' read stalled out (disk side)
    strb    r3, [r12, #7]
    @ Protocol-correct failure: answer with a DATA header of size 0 instead of a FAIL
    @ string. A FAIL after the host started waiting for a DATA frame is consumed as
    @ payload and desyncs the session ("device reports 0 bytes available"), and the
    @ abandoned transfer leaves a queued IN request nobody drains -> no link.
    b       ff_panic_reset
ff_rd_done:
    @ --- DATA<total-len> header, staged in the MIRROR WINDOW --------------------
    @   NOT in the download buffer: the payload lives there, and writing the header
    @   over it destroyed the first 12 bytes of every response (v15 bug, caught by the
    @   offline payload-integrity assertion before it ever reached the device).
ff_hdr:
%(m_magic)s
%(m_hdr)s
    str     r0, [r12, #0]
    mov     r4, #4
    mov     r2, #28
    mov     r7, r9                     @ total length
ff_hexloop:
    mov     r3, r7, lsr r2
    and     r3, r3, #0xF
    cmp     r3, #9
    addhi   r3, r3, #0x57
    addls   r3, r3, #0x30
    strb    r3, [r12, r4]
    add     r4, r4, #1
    subs    r2, r2, #4
    bpl     ff_hexloop
%(m_gate)s
    ldr     r0, [r12]
    cmp     r0, #0
    beq     ff_tx_fail                 @ not connected -> FAIL, never wait on the event
%(m_hdr)s
    mov     r0, r12
    mov     r1, #12
%(m_tx)s
    blx     r12
    cmp     r0, #0
    blt     ff_hdr_tx_bad
%(m_trace)s
    mov     r3, #0x48                  @ 'H' header tx ok
    strb    r3, [r12, #3]
    b       ff_hdr_tx_ok
ff_hdr_tx_bad:
%(m_trace)s
    mov     r3, #0x68                  @ 'h' header tx failed
    strb    r3, [r12, #3]
    b       ff_tx_fail
ff_hdr_tx_ok:
    cmp     r9, #0                     @ 0-byte report -> nothing to stream, no OKAY
    beq     ff_done
    mov     r11, #0                    @ sent
ff_loop:
    cmp     r11, r9
    bhs     ff_ok
    sub     r0, r9, r11
    cmp     r0, #0x8000
    movhi   r0, #0x8000
    mov     r7, r0                     @ chunk
    add     r0, r5, r11                @ already read: chunk i lives at dl_base + i
    mov     r1, r7
%(m_tx)s
    blx     r12
    cmp     r0, #0
    blt     ff_tx_fail
%(m_trace)s
    ldrb    r3, [r12, #4]
    add     r3, r3, #1
    cmp     r3, #0x39
    movhi   r3, #0x39
    strb    r3, [r12, #4]
    add     r11, r11, r7
    b       ff_loop
ff_ok:
%(m_trace)s
    mov     r3, #0x4b                  @ 'K' OKAY
    strb    r3, [r12, #5]
%(m_okay)s
    mov     r0, #0
    blx     r12
    b       ff_done
ff_tx_fail:
%(m_trace)s
    mov     r3, #0x74                  @ 't' tx/transport failed (USB side)
    strb    r3, [r12, #7]
    @ The transmit path is what just failed and stock fastboot_tx latches status=3, so a
    @ FAIL frame would never reach the host. Reboot into fastboot instead of dying.
    b       ff_panic_reset
ff_fail_io:
%(m_fail)s
    mov     r0, #0
    blx     r12
    b       ff_done
ff_bad:
%(m_fail)s
    mov     r0, #0
    blx     r12
ff_done:
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

@ =========================================================================
@ oem lkr <0xoff> <0xlen>  -- bounded read-only probe (len 1..64) of the work slot.
@   Returns the bytes as lowercase hex through fastboot_info so the host can compare
@   them against the built image WITHOUT pulling a whole partition (this unit's eMMC
@   can take ~33 s per 32 KiB read, so a 1 MiB fetch is minutes of nothing).
@   Fail-closed: uppercase 0X, bare hex, missing args, len 0 or >64 -> FAIL, no read.
@ =========================================================================
    .balign 4
lkr_anchor:
    .word 0x214c4b52              @ "RKL!" anchor for the offline lkr emu
fn_cmd_lkr:                        @ r0=arg cursor, r1=dl_base
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    mov     r4, r0
    mov     r5, r1
lkr_sp1:
    ldrb    r0, [r4]
    cmp     r0, #0x20
    bne     lkr_off
    add     r4, r4, #1
    b       lkr_sp1
lkr_off:
    mov     r0, r4
    bl      ff_parse_0x
    cmp     r2, #0
    beq     lkr_bad
    mov     r6, r0                     @ offset
    mov     r4, r1
lkr_sp2:
    ldrb    r0, [r4]
    cmp     r0, #0x20
    bne     lkr_len
    add     r4, r4, #1
    b       lkr_sp2
lkr_len:
    mov     r0, r4
    bl      ff_parse_0x
    cmp     r2, #0
    beq     lkr_bad
    mov     r7, r0                     @ length
    cmp     r7, #1
    blt     lkr_bad
    cmp     r7, #64
    bgt     lkr_bad
    @ DISABLED on purpose: a storage read from a fastboot command handler wedges this
    @ unit's UDC every time (five experiments, including after the cache fixes).
    b       lkr_disabled
    cmp     r0, #0
    beq     lkr_ioerr
    mov     r11, r0                    @ keep the handle: the cache sync clobbers r0
%(m_trace)s
    mov     r3, #0x31                  @ '1' bio_open ok
    strb    r3, [r12, #7]
    movw    r8, #0x1ff                 @ 0x1ff is NOT an ARM rotated-8-bit immediate
    and     r8, r6, r8                 @ slice offset inside the sector
    bic     r6, r6, r8                 @ sector-aligned read offset (clear those bits)
    sub     sp, sp, #8
    mov     r3, #0x200                 @ always read one whole sector
    str     r3, [sp, #0]
%(m_lkrbuf)s
    mov     r5, r12                    @ read into our own mirror buffer
    mov     r0, r5                     @ invalidate the destination before the DMA read
    mov     r1, #0x200
    bl      ff_dcache_inval
    mov     r0, r11                    @ handle (r0 was clobbered by the sync call)
    mov     r1, r5
    mov     r2, r6
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, #0x200
    blt     lkr_ioerr
    add     r5, r5, r8                 @ start of the requested bytes
%(m_trace)s
    mov     r3, #0x32                  @ '2' bio_read ok
    strb    r3, [r12, #7]
%(m_lkrout)s
    mov     r9, r12                    @ hex out in the mirror window (max 128 + NUL)
    mov     r10, #0
lkr_hex:
    cmp     r10, r7
    bhs     lkr_hex_done
    ldrb    r0, [r5, r10]
    lsr     r3, r0, #4
    and     r3, r3, #0xF
    cmp     r3, #9
    addhi   r3, r3, #0x57
    addls   r3, r3, #0x30
    strb    r3, [r9], #1
    and     r3, r0, #0xF
    cmp     r3, #9
    addhi   r3, r3, #0x57
    addls   r3, r3, #0x30
    strb    r3, [r9], #1
    add     r10, r10, #1
    b       lkr_hex
lkr_hex_done:
    mov     r3, #0
    strb    r3, [r9]
%(m_lkrout)s                           @ r9 advanced by 2*len: reload the base
    mov     r0, r12
%(m_info)s                             @ must come LAST: it sets ip to fastboot_info
    blx     r12
%(m_trace)s
    mov     r3, #0x33                  @ '3' info sent
    strb    r3, [r12, #7]
%(m_okay)s
    mov     r0, #0
    blx     r12
%(m_trace)s
    mov     r3, #0x34                  @ '4' okay sent
    strb    r3, [r12, #7]
    b       lkr_done
lkr_disabled:
%(m_fail)s
    adr     r0, str_lkr_off
    blx     r12
    b       lkr_done
lkr_bad:
%(m_trace)s
    mov     r3, #0x46                  @ 'F' bad args
    strb    r3, [r12, #7]
%(m_fail)s
    adr     r0, str_lkr_badmsg
    blx     r12
    b       lkr_done
lkr_ioerr:
    b       ff_panic_reset            @ storage error: reboot into fastboot, do not strand
%(m_trace)s
    mov     r3, #0x45                  @ 'E' io error
    strb    r3, [r12, #7]
%(m_fail)s
    adr     r0, str_lkr_ioerr
    blx     r12
lkr_done:
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}
str_lkr_part:
    .asciz "lk"
str_lkr_badmsg:
    .asciz "lkr: want <0xoff> <0xlen> (len 1..64, lowercase 0x)"
str_lkr_ioerr:
    .asciz "lkr: read failed"
str_lkr_off:
    .asciz "lkr disabled: use getvar lkf-p0"
str_bp_err:
    .asciz "READERR"
str_bp_name:
    .asciz "lkf-p0"
    .balign 4

@ ---------------------------------------------------------------------------
@ fn_boot_probe: read ONE 512 B sector (the force-fastboot gate area) in the fastboot
@   init hook -- i.e. BEFORE the UDC exists -- and format its first 16 B as hex into the
@   mirror window. Rationale (device evidence, five experiments): a storage read issued
@   from a fastboot COMMAND HANDLER wedges this unit's UDC every single time, while LK
@   reads partitions fine at boot. So the host gets `getvar lkf-p0` from RAM only.
@ ---------------------------------------------------------------------------
    .balign 4
bpb_anchor:
    .word 0x42504221              @ "!BPB" anchor for the boot-probe emu
fn_boot_probe:
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    adr     r1, str_bp_err
%(m_prb_hex)s
    mov     r9, r12
    mov     r2, #0
bp_pf:
    cmp     r2, #8
    bhs     bp_pf_done
    ldrb    r3, [r1, r2]
    strb    r3, [r9, r2]
    add     r2, r2, #1
    b       bp_pf
bp_pf_done:
    adr     r0, str_lkr_part
    bl      adapter_bio_open
    cmp     r0, #0
    beq     bp_out
    mov     r10, r0
%(m_prb_buf)s
    mov     r5, r12
    mov     r0, r5
    mov     r1, #0x200
    bl      ff_dcache_inval
    sub     sp, sp, #8
    mov     r3, #0x200
    str     r3, [sp, #0]
%(m_prb_al)s
    mov     r2, r12
    mov     r0, r10
    mov     r1, r5
    mov     r3, #0
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, #0x200
    blt     bp_out                     @ keep "READERR"
    mov     r0, r5
    mov     r1, #0x200
    bl      ff_dcache_inval
%(m_prb_sl)s
    add     r8, r5, r12
%(m_prb_hex)s
    mov     r9, r12
    mov     r11, #0
bp_hex:
    cmp     r11, #16
    bhs     bp_hex_done
    ldrb    r0, [r8, r11]
    lsr     r3, r0, #4
    and     r3, r3, #0xF
    cmp     r3, #9
    addhi   r3, r3, #0x57
    addls   r3, r3, #0x30
    strb    r3, [r9], #1
    and     r3, r0, #0xF
    cmp     r3, #9
    addhi   r3, r3, #0x57
    addls   r3, r3, #0x30
    strb    r3, [r9], #1
    add     r11, r11, #1
    b       bp_hex
bp_hex_done:
    mov     r3, #0
    strb    r3, [r9]
bp_out:
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

@ ---------------------------------------------------------------------------
@ ff_dcache_inval(r0=addr, r1=len): invalidate the D-cache lines covering the range
@   (DCIMVAC). This LK's arch_sync_cache_range(0x46026A00) only cleans by MVA and flushes
@   the I-cache -- it NEVER invalidates D-cache, so after a DMA read into a buffer the CPU
@   can still hit stale lines (seen on device: "read reports success, bytes are garbage").
@   The read buffers are pure scratch, so dropping their lines is always safe.
@ ---------------------------------------------------------------------------
ff_dcache_inval:
    add     r1, r0, r1
    bic     r0, r0, #63
ff_di_loop:
    cmp     r0, r1
    bhs     ff_di_done
    mcr     p15, 0, r0, c7, c6, 1      @ DCIMVAC: invalidate line by MVA
    add     r0, r0, #64
    b       ff_di_loop
ff_di_done:
    mov     r0, #0
    mcr     p15, 0, r0, c7, c10, 4     @ DSB
    bx      lr

    .balign 4
pnc_anchor:
    .word 0x434e4150              @ "PANC" anchor for the offline self-reset emu
ff_panic_reset:                        @ single implementation lives in the main asm
    b       fn_panic_reset

ff_parse_0x:                           @ r0=cursor -> r0=value, r1=cursor, r2=1/0
    push    {r3, r4, lr}
    mov     r4, r0
    ldrb    r0, [r4]
    cmp     r0, #0x30                  @ '0'
    bne     ffp_bad
    ldrb    r0, [r4, #1]
    cmp     r0, #0x78                  @ lowercase 'x' only
    bne     ffp_bad
    add     r4, r4, #2
    mov     r3, #0
    mov     r1, #0
ffp_loop:
    ldrb    r0, [r4]
    cmp     r0, #0
    beq     ffp_end
    cmp     r0, #0x3a
    beq     ffp_end
    cmp     r0, #0x30
    blo     ffp_end
    cmp     r0, #0x39
    bls     ffp_digit
    cmp     r0, #0x61
    blo     ffp_bad
    cmp     r0, #0x66
    bhi     ffp_bad
    sub     r0, r0, #0x57
    b       ffp_add
ffp_digit:
    sub     r0, r0, #0x30
ffp_add:
    orr     r3, r0, r3, lsl #4
    add     r1, r1, #1
    add     r4, r4, #1
    b       ffp_loop
ffp_end:
    cmp     r1, #0
    beq     ffp_bad
    mov     r0, r3
    mov     r1, r4
    mov     r2, #1
    pop     {r3, r4, pc}
ffp_bad:
    mov     r2, #0
    mov     r1, r4
    pop     {r3, r4, pc}

    @ --- ambient diagnostics: fastboot oem lkamb --------------------------------
    @   writes SlotUiExt.asset_state (+0x18) and ui_flags (+0x2C) as 2 hex digits
    @   each into the trace ring (trace[0..1] = asset_state, trace[2..3] = ui_flags),
    @   then replies OKAY. Read back with: fastboot getvar lkf-tr
    .balign 4
fn_cmd_lkamb:
    push    {r4, r5, lr}
%(m_ext)s
    mov     r4, r12
    mov     r5, #0
    ldrb    r0, [r4, #0x18]
    bl      lkamb_hex2
    ldrb    r0, [r4, #0x2c]
    bl      lkamb_hex2
%(m_okay_amb)s
    mov     r0, #0
    blx     r12
    pop     {r4, r5, pc}

@ r0 = byte, r5 = trace index -> writes two ASCII hex digits at trace[r5..]
lkamb_hex2:
    push    {r1, r2, r3, lr}
    mov     r1, r0, lsr #4
    and     r1, r1, #0xf
    cmp     r1, #9
    addhi   r1, r1, #0x57
    addls   r1, r1, #0x30
    and     r2, r0, #0xf
    cmp     r2, #9
    addhi   r2, r2, #0x57
    addls   r2, r2, #0x30
%(m_trace)s
    strb    r1, [r12, r5]
    add     r3, r5, #1
    strb    r2, [r12, r3]
    add     r5, r5, #2
    pop     {r1, r2, r3, pc}

    @ --- heap probe: fastboot oem lkmem 0x<size> --------------------------------
    @   calls stock memalign(4096, size) and writes 'Y' (ok) / 'N' (NULL) into
    @   trace[0]. Read back with: fastboot getvar lkf-tr
    .balign 4
fn_cmd_lkmem:
    push    {r4, r5, lr}               @ r0 = arg cursor (dispatcher passes buf+prefix)
    bl      ff_parse_0x
    cmp     r2, #0
    beq     lkmem_done
    mov     r1, r0                     @ size
    mov     r0, #4096
%(m_memalign)s
    blx     r12
    cmp     r0, #0
    moveq   r3, #0x4e                  @ 'N'
    movne   r3, #0x59                  @ 'Y'
    mov     r5, r3
%(m_trace_mem)s
    strb    r5, [r12, #0]
lkmem_done:
%(m_okay_mem)s
    mov     r0, #0
    blx     r12
    pop     {r4, r5, pc}

    @ --- dispatch probes: fastboot oem lkf / lkg / lkh ----------------------------
    .balign 4
fn_probe_ret:
    bx      lr
    .balign 4
fn_probe_store:
    mov     r3, #0x59                  @ 'Y'
%(m_probe_trace)s
    strb    r3, [r12, #7]
    bx      lr
    .balign 4
fn_probe_store_ok:
    push    {r4, lr}
    mov     r3, #0x5a                  @ 'Z'
%(m_probe_trace)s
    strb    r3, [r12, #7]
%(m_okay_probe)s
    mov     r0, #0
    blx     r12
    pop     {r4, pc}

    @ --- data referenced from the registration block (pool) ----------------------
    .balign 4
lit_ff_data_magic:   .word 0x41544144
str_ff_cmd:
    .asciz "fetch:"
str_ff_tr_name:
    .asciz "lkf-tr"
str_lkf_cmd:
    .asciz "oem lkf"
str_lkg_cmd:
    .asciz "oem lkg"
str_lkh_cmd:
    .asciz "oem lkh"
str_lkamb_cmd:
    .asciz "oem lkamb"
str_lkmem_cmd:
    .asciz "oem lkmem"
str_ff_mfs_name:
    .asciz "max-fetch-size"
str_ff_mfs_value:
    .asciz "0x8000"
str_ff_ver_name:
    .asciz "lkf-ver"
str_ff_ver_value:
    .asciz "%(ver_tag)s"
str_lkr_cmd:
    .asciz "oem lkr"
"""

# ---------------------------------------------------------------------------------------------
# Three-item text menu (`[mirror] menu = true`), v3
#
# Drawn under the banner, before stock fastboot_init is called. Returns in r0:
#   0 = Start    -> hook calls stock cmd_continue (treated as noreturn: it stops USB, then the
#                   real boot dispatcher which loads boot.img + builds cmdline + maps FDT).
#                   If it ever returns, the fallback clears both boot flags and resets:
#                   set_clr_fastboot_mode(0) -> set_recovery_mode(0) -> mtk_arch_reset(arg)
#   1 = Fastboot -> hook falls through to stock fastboot_init (today's behaviour)
#   2 = Poweroff -> hook calls stock mt_power_off (never returns in practice)
#
# Keys (coords-re sec 10.2, active low): GPIO 0x10010004 bit0 = Volume Up (move up),
# bit9 = Volume Down (confirm). The PMIC power key is NOT used. The poll loop is fully
# self-contained: one LDRH per round + edge detection against the previous round's bitmap
# (the FIRST sample is the baseline: a key already down at menu start, or a stuck-low bit,
# can never phantom-trigger) + one watchdog kick + one fixed busy wait. No stock call at all.
#
# Termination is a hard round cap: menu_timeout_s x MENU_ROUNDS_PER_SEC rounds (20 s -> 20000),
# so a wrong clock estimate only scales the wall-clock timeout; the loop is never unbounded.
# Fail-closed path straight to Start: framebuffer not ready (stack stays balanced there).
# On exit the last GPIO word + the choice are recorded into the POLICY page's 8-B reserved
# field (`[mirror] menu_record`), so a dead screen never hides what the keys really read.
# ---------------------------------------------------------------------------------------------
_SELFDRAW_MENU_ASM = r"""
    @ =========================================================================
    @ Three-item text menu v2 (`[mirror] menu = true`) -- FIX-20270102-MENU-HANG
    @ Everything in the poll loop is our own code:
    @   keys   : one LDRH from the GPIO input word (no stock call, no dprintf)
    @   timeout: a pure instruction count (no clock, no sleep)
    @   dog    : one STR to TOPRGU WDT_RESTART per tick (the loop is bounded, so this
    @            cannot mask a hang -- the counter is the hard exit)
    @ Returns r0 = 0 Start / 1 Fastboot / 2 Poweroff.
    @ Keys follow the stock boot menu (coords-re sec 10.2/sec 10.4): Vol Up moves the cursor,
    @ Vol Down confirms. Both are plain GPIO bits -- the PMIC power key is NOT used.
    @ =========================================================================
fn_console_menu:                       @ -> r0 = 0 Start / 1 Fastboot / 2 Poweroff
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    sub     sp, sp, #8                 @ [sp+0] = raw GPIO word of the last round; pushed on
    mov     r0, #0xffff                @ EVERY exit path (cm_return pops it unconditionally)
    str     r0, [sp, #0]
    mvn     r10, #0                    @ previous-pressed sentinel: the FIRST sample is the
    @                                  @ baseline, so a key held at menu start (or a stuck-low
    @                                  @ GPIO bit) produces NO phantom edge and can never
    @                                  @ phantom-confirm; a held key acts at most once per press.
    ldr     r4, lit_console_ctx_va
    bl      fn_console_probe           @ r0 = fb base (0 = not ready), r4 = ctx
    cmp     r0, #0
    beq     cm_start                   @ no framebuffer -> no menu -> Start (stack stays balanced)
    mov     r9, #0                     @ selected index
    mov     r0, r9                     @ draw(selected) -- r0 was the fb base before
    bl      fn_console_menu_draw
    mov     r8, #0                     @ round counter
cm_poll:
    add     r8, r8, #1
    ldr     r0, lit_menu_max_rounds
    cmp     r8, r0
    bhi     cm_start                   @ hard exit: bounded even if a key is stuck
    ldr     r0, lit_menu_wdt_base      @ restart the watchdog for this tick
    cmp     r0, #0
    beq     cm_keys
    movw    r1, #0x1971
    str     r1, [r0, #8]               @ TOPRGU WDT_RESTART
cm_keys:
    ldr     r5, lit_menu_gpio          @ 0x10010004: bit0 VolUp, bit9 VolDown, active low
    ldrh    r6, [r5]
    str     r6, [sp, #0]               @ remember this round's raw word (recorded at the end)
    mvn     r7, r6                     @ 1 = pressed
    and     r6, r7, #1                 @ bit0 -> VolUp pressed
    mov     r0, r7, lsr #9             @ bit9 -> bit0
    and     r0, r0, #1
    orr     r7, r6, r0, lsl #1         @ r7 = {bit0: VolUp, bit1: VolDown}
    mvn     r0, r10
    and     r0, r0, r7                 @ r0 = pressed & ~previous  (rising edges only)
    mov     r10, r7                    @ previous = this sample
    tst     r0, #2                     @ VolDown edge -> confirm (stock habit)
    bne     cm_confirm
    tst     r0, #1                     @ VolUp edge -> move up one item
    beq     cm_delay
    subs    r9, r9, #1
    bpl     cm_redraw
    mov     r9, #2                     @ wrap 0 -> last item
cm_redraw:
    mov     r0, r9                     @ draw(selected) -- r0 holds the edge bitmap here
    bl      fn_console_menu_draw
cm_delay:
    ldr     r1, lit_menu_delay_loops   @ fixed-length busy wait: no call, no clock
cm_delay_loop:
    subs    r1, r1, #1
    bne     cm_delay_loop
    b       cm_poll
cm_confirm:
    mov     r0, r9
    b       cm_return
cm_start:
    mov     r0, #0
cm_return:
    mov     r5, r0                     @ choice
    ldr     r6, [sp, #0]               @ last sampled GPIO word
    add     sp, sp, #8
%(menu_record_code)s    mov     r0, r5                     @ r0 = choice AGAIN: the record block
    @                                  @ clobbers r0 (partition_read/write results) and the
    @                                  @ hook dispatches on r0 -- without this every exit
    @                                  @ would misroute to the plain fastboot continue path.
    ldr     r1, lit_menu_fg            @ restore the console colours
    str     r1, [r4, #0x18]
    ldr     r1, lit_menu_bg
    str     r1, [r4, #0x1c]
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

fn_console_menu_draw:                  @ r0 = selected index
    push    {r4, r5, r6, r7, r8, lr}
    ldr     r4, lit_console_ctx_va
    mov     r5, r0
    mov     r6, #0
    ldr     r7, lit_menu_org_y
    ldr     r8, lit_menu_tbl
cm_draw_loop:
    cmp     r6, #3
    bge     cm_draw_done
    ldr     r0, lit_menu_fg            @ the cursor glyph always uses the plain colours,
    str     r0, [r4, #0x18]            @ otherwise a leftover reverse-video pair would paint
    ldr     r0, lit_menu_bg            @ an 8x16 white block for the ' ' glyph
    str     r0, [r4, #0x1c]
    ldr     r0, lit_menu_org_x
    sub     r0, r0, #16                @ cursor column, one glyph left of the text
    str     r0, [r4, #0x10]
    str     r7, [r4, #0x14]
    mov     r0, #0x20                  @ ' '
    cmp     r6, r5
    moveq   r0, #0x3e                  @ '>'
    bl      fn_console_putc
    cmp     r6, r5
    bne     cm_draw_plain
    ldr     r0, lit_menu_bg            @ selected: reverse video (bg as fg)
    str     r0, [r4, #0x18]
    ldr     r0, lit_menu_fg
    str     r0, [r4, #0x1c]
    b       cm_draw_text
cm_draw_plain:
    ldr     r0, lit_menu_fg
    str     r0, [r4, #0x18]
    ldr     r0, lit_menu_bg
    str     r0, [r4, #0x1c]
cm_draw_text:
    ldr     r0, lit_menu_org_x
    str     r0, [r4, #0x10]
    str     r7, [r4, #0x14]
    ldr     r0, [r8], #4
    bl      fn_console_puts
    add     r7, r7, #16
    add     r6, r6, #1
    b       cm_draw_loop
cm_draw_done:
    ldr     r0, lit_menu_fg            @ restore the console colours
    str     r0, [r4, #0x18]
    ldr     r0, lit_menu_bg
    str     r0, [r4, #0x1c]
    pop     {r4, r5, r6, r7, r8, pc}

    .balign 4
lit_menu_gpio:        .word 0x%(gpio)08x
lit_menu_wdt_base:    .word 0x%(wdt_base)08x
lit_menu_max_rounds:  .word %(max_rounds)d
lit_menu_delay_loops: .word 0x%(delay_loops)08x
lit_menu_rec_part:    .word str_slot_part
lit_menu_rec_scratch: .word 0x%(scratch_va)08x
lit_menu_rec_policy:  .word 0x%(policy_off)08x
lit_menu_org_x:       .word %(origin_x)d
lit_menu_org_y:       .word %(origin_y)d
lit_menu_tbl:         .word menu_tbl
lit_menu_fg:          .word 0x%(fg)08x
lit_menu_bg:          .word 0x%(bg)08x

    .balign 4
%(menu_strings)s
    .balign 4
menu_tbl:
%(menu_table)s
"""


def menu_item_labels() -> list[str]:
    """The three menu items, in index order == the action code fn_console_menu returns."""
    return ["Start", "Fastboot", "Poweroff"]


def menu_max_rounds(timeout_s: int) -> int:
    """Hard round cap: `menu_timeout_s` x 1000, clamped so it is never unbounded.

    The cap is what actually terminates the loop; the per-round busy wait only scales how long
    that takes on the wall clock (see MENU_ROUND_DELAY_LOOPS).
    """
    return max(1, min(300_000, int(timeout_s) * MENU_ROUNDS_PER_SEC))


_MENU_RECORD_CODE = """    @ --- record {u32 gpio, u32 choice} into our POLICY page (8-B reserved field @ +%(off)d) -------
    @ read-modify-write, CRC32 recomputed; every failure is ignored and never blocks the boot
    ldr     r0, lit_menu_rec_part
    ldr     r1, lit_menu_rec_scratch
    ldr     r2, lit_menu_rec_policy
    mov     r3, #0
    sub     sp, sp, #8
    mov     r7, #32
    str     r7, [sp, #0]
    bl      adapter_bio_read
    add     sp, sp, #8
    cmp     r0, #32
    blt     cm_rec_done                @ page unreadable -> do not touch it
    ldr     r7, lit_menu_rec_scratch
    str     r6, [r7, #%(off)d]         @ reserved[0] = raw GPIO word of the last round (u32)
    str     r5, [r7, #%(off4)d]        @ reserved[1] = final choice (0 Start / 1 FB / 2 Poweroff)
    mov     r0, r7
    mov     r1, #28
    bl      fn_crc32                   @ our own CRC32 (same one the POLICY loader uses)
    str     r0, [r7, #28]
    ldr     r0, lit_menu_rec_part
    mov     r1, r7
    ldr     r2, lit_menu_rec_policy
    mov     r3, #0
    sub     sp, sp, #8
    mov     r7, #32
    str     r7, [sp, #0]
    bl      adapter_bio_write          @ red-line guarded; result intentionally ignored
    add     sp, sp, #8
cm_rec_done:
"""


def _menu_record_block(cfg: Arm32MirrorConfig) -> str:
    """Render the POLICY-record block (empty unless `[mirror] menu_record = true`)."""
    if not (cfg.menu and cfg.menu_record):
        return ""
    return _MENU_RECORD_CODE % {"off": MENU_RECORD_OFFSET, "off4": MENU_RECORD_OFFSET + 4}


def _selfdraw_menu_asm(cfg: Arm32MirrorConfig) -> str:
    """Render the menu function + its item strings for `[mirror] menu = true` (fail closed)."""
    if not cfg.menu:
        return ""
    if not cfg.banner or cfg.console_mode != "selfdraw":
        raise RuntimeError("menu requires banner + selfdraw (config validation must have caught this)")
    if cfg.boot_linux_target_bin is None:
        raise RuntimeError("menu requires hooks.boot_linux_target_bin")
    strings: list[str] = []
    table: list[str] = []
    for idx, label in enumerate(menu_item_labels()):
        raw = label.encode("ascii") + b"\x00"
        raw += b"\x00" * ((-len(raw)) & 3)
        rows = [
            "    .byte " + ", ".join(f"0x{b:02x}" for b in raw[n : n + 16])
            for n in range(0, len(raw), 16)
        ]
        strings.append(f"menu_item_{idx}:\n" + "\n".join(rows))
        table.append(f"    .word menu_item_{idx}")
    table.append("    .word 0")
    return _SELFDRAW_MENU_ASM % {
        "gpio": MENU_GPIO_VA,
        "wdt_base": cfg.data.get("wdt_base", 0),
        "max_rounds": menu_max_rounds(cfg.menu_timeout_s),
        "delay_loops": MENU_ROUND_DELAY_LOOPS,
        "scratch_va": cfg.scratch_va,
        "policy_off": cfg.policy_off,
        "menu_record_code": _menu_record_block(cfg),
        "origin_x": MENU_ORIGIN_X,
        "origin_y": MENU_ORIGIN_Y,
        "fg": CONSOLE_COLOR_FG,
        "bg": CONSOLE_COLOR_BG,
        "menu_strings": "\n".join(strings),
        "menu_table": "\n".join(table),
    }


_SELFDRAW_MENU_HOOK_CALL = (
    "    push    {r0, r1, r2, r3, r12, lr}  @ save the stock fastboot_init args/ip/lr\n"
    "    bl      fn_console_menu\n"
    "    mov     r4, r0                      @ 0 Start / 1 Fastboot / 2 Poweroff\n"
    "    pop     {r0, r1, r2, r3, r12, lr}\n"
    "    cmp     r4, #0\n"
    "    beq     menu_do_start\n"
    "    cmp     r4, #2\n"
    "    beq     menu_do_poweroff\n"
    "    b       menu_do_continue\n"
    "menu_do_start:\n"
    "    mov     r0, #0\n"
    "    mov     r1, #0\n"
    "    mov     r2, #0\n"
    "    mov     r3, #0\n"
    "    ldr     ip, lit_menu_cmd_continue   @ stock cmd_continue: stops USB, waits, then the real\n"
    "    blx     ip                          @ boot dispatcher (boot args + cmdline + FDT + jump)\n"
    "    @ only reached when cmd_continue returns (it should not): clear both flags and reset\n"
    "    mov     r0, #0\n"
    "    ldr     ip, lit_menu_set_clr_fb\n"
    "    blx     ip\n"
    "    mov     r0, #0\n"
    "    ldr     ip, lit_menu_set_recovery\n"
    "    blx     ip\n"
    "    ldr     r0, lit_menu_reset_arg\n"
    "    ldr     ip, lit_menu_arch_reset\n"
    "    blx     ip\n"
    "    b       menu_do_continue            @ unreachable in practice; keeps the path well formed\n"
    "menu_do_poweroff:\n"
    "    ldr     ip, lit_menu_power_off\n"
    "    blx     ip                          @ stock mt_power_off (does not return in practice)\n"
    "menu_do_continue:\n"
)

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
    str_remote_trim_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: remote trimmed (no runtime storage read on this target)"))
    trim_str = ("str_remote_trim:" + chr(10) + str_remote_trim_words + chr(10)
                ) if cfg.remote_max_cmd else ""
    str_slot_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: sltx flashed+reloaded"))
    str_policy_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: policy updated+reloaded"))
    str_policy_off_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: policy saved, sltx off"))
    str_assets_ok_words = _bytes_to_asm_words(_cstr_bytes_aligned("LKF: assets flashed"))
    dev_model_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.device_model))
    dev_soc_words = _bytes_to_asm_words(_cstr_bytes_aligned(cfg.device_soc))
    part_read_resume_va = ((cfg.funcs["partition_read"] & ~1) + 8) | 1

    # ---- console mode fragments (`[mirror] console = "cfb" | "selfdraw"`) -----------------------
    # Each fragment is "" for console = "cfb", so the cfb instruction stream and literal pool stay
    # byte-for-byte identical to the pre-selfdraw builder (verified against the Y7s profile).
    selfdraw = cfg.console_mode == "selfdraw"
    if selfdraw and not (
        MIRROR_OFF_USB_ARGS + 48 <= MIRROR_OFF_CONSOLE_CTX
        and MIRROR_OFF_CONSOLE_CTX + CONSOLE_CTX_SIZE <= cfg.mirror_size
    ):
        raise RuntimeError(
            f"console context [0x{MIRROR_OFF_CONSOLE_CTX:x}, "
            f"0x{MIRROR_OFF_CONSOLE_CTX + CONSOLE_CTX_SIZE:x}) does not fit mirror_size "
            f"0x{cfg.mirror_size:x} after the USB args block"
        )
    console_asm = _selfdraw_console_asm(cfg)
    console_font = _selfdraw_font_asm(cfg)
    console_vtable = _selfdraw_vtable_asm(cfg)
    banner_enabled = bool(cfg.banner)
    banner_asm = _selfdraw_banner_asm(cfg)
    probe_asm = _selfdraw_probe_asm(cfg)
    banner_hook_call = _SELFDRAW_BANNER_HOOK_CALL if banner_enabled else ""
    menu_enabled = bool(cfg.menu)
    menu_asm = _selfdraw_menu_asm(cfg)
    menu_hook_call = _SELFDRAW_MENU_HOOK_CALL if menu_enabled else ""
    # The hook sits far from the menu block's own literal pool, so the two targets it needs live in
    # the main pool (emitted only when the menu is on -> banner-only builds stay byte-identical).
    # ---- normalized-slot-key mapping (1/2/3 -> board raw mtk_detect_key codes) -----------
    # Identity defaults add ZERO bytes, so every existing build (incl. the banner anchor
    # 50cca481) stays byte-identical; a board like mt6797 declares key_code_* = 0/9/8.
    key_identity = (
        cfg.key_code_vol_up == 1 and cfg.key_code_vol_dn == 2 and cfg.key_code_power == 3
    )
    if key_identity:
        key_map_fallback = (
            "    ldr     ip, lit_key_pressed\n"
            "    blx     ip\n"
            "    pop     {r4, pc}\n"
        )
        key_code_lits = ""
    else:
        key_map_fallback = (
            "    @ fallback: map the normalized slot key (1=Vol+/2=Vol-/3=Power) to\n"
            "    @ this board's raw mtk_detect_key codes (mt6797: 0 / 9 / 8)\n"
            "    cmp     r0, #1\n"
            "    ldreq   r0, lit_kc_up\n"
            "    beq     kp_mapped\n"
            "    cmp     r0, #2\n"
            "    ldreq   r0, lit_kc_dn\n"
            "    beq     kp_mapped\n"
            "    cmp     r0, #3\n"
            "    ldreq   r0, lit_kc_pw\n"
            "kp_mapped:\n"
            "    ldr     ip, lit_key_pressed\n"
            "    blx     ip\n"
            "    pop     {r4, pc}\n"
        )
        key_code_lits = (
            "lit_kc_up:           .word %d\n" % cfg.key_code_vol_up
            + "lit_kc_dn:           .word %d\n" % cfg.key_code_vol_dn
            + "lit_kc_pw:           .word %d\n" % cfg.key_code_power
        )

    # ---- fetch: partition readback ([[mirror] fetch]) ------------------------------------
    fetch_enabled = bool(cfg.fetch)
    if fetch_enabled:
        trace_va = mva + FF_TRACE_OFF

        def _ld32(reg: str, val: int) -> str:
            """movw/movt pair -- absolute load, no PC-relative literal pool."""
            return (
                f"    movw    {reg}, #0x{val & 0xFFFF:04x}\n"
                f"    movt    {reg}, #0x{(val >> 16) & 0xFFFF:04x}\n"
            )

        hdr_va = mva + FF_HDR_OFF
        if FF_HDR_OFF + 16 > FF_TRACE_OFF:
            raise Arm32MirrorConfigError("FF_HDR_OFF overlaps the fetch trace ring")
        if (FF_PRB_C + 0x200 > FF_PRB_HEX
                or FF_PRB_HEX + 3 * 64 > FF_HDR_OFF
                or FF_HDR_OFF + 16 > FF_TRACE_OFF):
            raise Arm32MirrorConfigError("fetch/lkr buffers overlap the trace ring")

        fetch_asm = _FETCH_ASM_TMPL % {
            "m_scratch": _ld32("r12", cfg.guard_scratch_va),
            "m_hdr": _ld32("r12", hdr_va),
            "m_prb_buf": _ld32("r12", mva + 0x4800),
            "m_prb_al": _ld32("r12", 0x2A6E4 & ~0x1FF),
            "m_prb_sl": _ld32("r12", 0x2A6E4 & 0x1FF),
            "m_prb_hex": _ld32("r12", mva + 0x4E00),
            "m_sync": _ld32("r12", cfg.funcs["arch_sync_cache_range"]),
            "m_reset": _ld32("r12", cfg.funcs["mtk_arch_reset"]),
            "m_clrfb": _ld32("r12", cfg.funcs["set_clr_fastboot_mode"]),
            "m_rec": _ld32("r12", (cfg.alias_base + cfg.menu_set_recovery_bin) | 1),
            "ver_tag": (cfg.build_tag or "unset"),
            "m_lkrbuf": _ld32("r12", mva + FF_PRB_B),
            "m_lkrout": _ld32("r12", mva + FF_PRB_HEX),
            "m_info": _ld32("r12", cfg.funcs["fastboot_info"]),
            "m_magic": _ld32("r0", 0x41544144),          # "DATA" little-endian
            "m_trace": _ld32("r12", trace_va),
            "m_dl": _ld32("r12", 0x4609E048),
            "m_gate": _ld32("r12", 0x460807C4),
            "m_tx": _ld32("r12", 0x4602AE59),   # stock fastboot_tx, Thumb bit set
            "m_okay": _ld32("r12", cfg.funcs["fastboot_okay"]),
            "m_fail": _ld32("r12", cfg.funcs["fastboot_fail"]),
            "m_probe_trace": _ld32("r12", trace_va),
            "m_okay_probe": _ld32("r12", cfg.funcs["fastboot_okay"]),
            "m_ext": _ld32("r12", mva + MIRROR_OFF_SLOT_EXT),
            "m_okay_amb": _ld32("r12", cfg.funcs["fastboot_okay"]),
            "m_memalign": _ld32("r12", cfg.funcs["memalign"]),
            "m_trace_mem": _ld32("r12", trace_va),
            "m_okay_mem": _ld32("r12", cfg.funcs["fastboot_okay"]),
        }
        fetch_reg = f"""    @ fastboot_register("fetch:", fn_cmd_fetch, 1, 0) -- MENU-FETCH
    ldr     r0, lit_ff_cmd_name
    ldr     r1, lit_ff_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    @ fastboot_publish("max-fetch-size", "0x8000") -- enables the stock fastboot fetch CLI
    ldr     r0, lit_ff_var_name
    ldr     r1, lit_ff_var_value
    ldr     ip, lit_ff_pub
    blx     ip
    @ seed the fetch trace with dots, then publish it as lkf-tr (read it with getvar)
    movw    r12, #0x{FF_TRACE_OFF & 0xFFFF:04x}
    movt    r12, #0x{(mva >> 16) & 0xFFFF:04x}
    ldr     r1, lit_ff_dots
    str     r1, [r12, #0]
    str     r1, [r12, #4]
    ldr     r0, lit_ff_tr_name
    ldr     r1, lit_ff_tr_buf
    ldr     ip, lit_ff_pub
    blx     ip
    @ dispatch probes: fastboot oem lkf / oem lkg / oem lkh
    ldr     r0, lit_lkf_cmd_name
    ldr     r1, lit_lkf_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    ldr     r0, lit_lkg_cmd_name
    ldr     r1, lit_lkg_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    ldr     r0, lit_lkh_cmd_name
    ldr     r1, lit_lkh_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    @ fastboot_publish("lkf-ver", "<build_tag>") -- RAM-only identity, zero storage I/O.
    @   This unit's LK-side storage path wedges the fastboot thread on failure and then
    @   needs a power cycle, so "which image is running" must be answerable without any
    @   partition read.
    ldr     r0, lit_ver_name
    ldr     r1, lit_ver_value
    ldr     ip, lit_ff_pub
    blx     ip
    @ boot-time probe (READ happens before the UDC exists) + publish as lkf-p0
    bl      fn_boot_probe
    ldr     r0, lit_bp_name
    ldr     r1, lit_bp_value
    ldr     ip, lit_ff_pub
    blx     ip
    @ fastboot_register("oem lkr", fn_cmd_lkr, 1, 0) -- disabled, see lkr_disabled
    ldr     r0, lit_lkr_cmd_name
    ldr     r1, lit_lkr_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    @ fastboot_register("oem lkamb", fn_cmd_lkamb, 1, 0) -- ambient reason channel
    ldr     r0, lit_lkamb_cmd_name
    ldr     r1, lit_lkamb_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
    ldr     r0, lit_lkmem_cmd_name
    ldr     r1, lit_lkmem_handler
    mov     r2, #1
    mov     r3, #0
    ldr     ip, lit_fb_register
    blx     ip
"""
        fetch_pool_extra = (
            "lit_ff_cmd_name:     .word str_ff_cmd\n"
            "lit_ff_handler:      .word fn_cmd_fetch\n"
            "lit_ff_var_name:     .word str_ff_mfs_name\n"
            "lit_ff_var_value:    .word str_ff_mfs_value\n"
            f"lit_ff_pub:          .word 0x{cfg.funcs['fastboot_publish']:08x}\n"
            "lit_ff_tr_name:      .word str_ff_tr_name\n"
            f"lit_ff_tr_buf:       .word 0x{trace_va:08x}\n"
            "lit_ff_dots:         .word 0x2e2e2e2e\n"
            "lit_lkf_cmd_name:    .word str_lkf_cmd\n"
            "lit_lkf_handler:     .word fn_probe_ret\n"
            "lit_lkg_cmd_name:    .word str_lkg_cmd\n"
            "lit_lkg_handler:     .word fn_probe_store\n"
            "lit_lkh_cmd_name:    .word str_lkh_cmd\n"
            "lit_lkh_handler:     .word fn_probe_store_ok\n"
            "lit_bp_name:         .word str_bp_name\n"
            f"lit_bp_value:        .word 0x{mva + 0x4E00:08x}\n"
            "lit_ver_name:        .word str_ff_ver_name\n"
            "lit_ver_value:       .word str_ff_ver_value\n"
            "lit_lkr_cmd_name:    .word str_lkr_cmd\n"
            "lit_lkr_handler:     .word fn_cmd_lkr\n"
            "lit_lkamb_cmd_name:  .word str_lkamb_cmd\n"
            "lit_lkamb_handler:   .word fn_cmd_lkamb\n"
            "lit_lkmem_cmd_name:  .word str_lkmem_cmd\n"
            "lit_lkmem_handler:   .word fn_cmd_lkmem\n"
        )
    else:
        fetch_asm = ""
        fetch_reg = ""
        fetch_pool_extra = ""

    # Stock latches its fastboot status word to 3 after a failed write, after which every
    # command only answers "flash write failure" (power-cycle / BROM needed). When the
    # profile tells us where that word lives we self-reset instead. The address is
    # target-specific (MT6797 0x46088F04, Y7s different base) -> never hardcode it.
    # CAPABILITIES trim: values at/above REMOTE_CMD_EXPDB_BASE make the SLOT read expdb,
    # and a runtime storage read from a command handler wedges this unit's UDC (measured
    # five times). Refusing them here keeps the guarantee at the dispatch point.
    remote_cap_check = ""
    if cfg.remote_max_cmd:
        _rm = cfg.remote_max_cmd
        remote_cap_check = (f"    movw    r0, #0x{_rm & 0xFFFF:04x}" + chr(10)
                            + f"    movt    r0, #0x{(_rm >> 16) & 0xFFFF:04x}" + chr(10)
                            + "    cmp     r5, r0" + chr(10)
                            + "    bhi     stg1_remote_trimmed" + chr(10))
        s_extra = ""

    # The latch literal is MT6797-specific; emitting it unconditionally changed every
    # other target's bytes (measured on Y7s). Default-off = byte-identical.
    tx_status_lit = ""
    if cfg.fastboot_status_addr:
        tx_status_lit = (f"lit_tx_status:       .word 0x{cfg.fastboot_status_addr:08x}"
                         "     @ stock fastboot status latch (3 = dead)")

    flash_latch_check = ""
    if cfg.fastboot_status_addr:
        _sa = cfg.fastboot_status_addr
        flash_latch_check = (f"    movw    ip, #0x{_sa & 0xFFFF:04x}" + chr(10)
                            + f"    movt    ip, #0x{(_sa >> 16) & 0xFFFF:04x}" + chr(10)
                            + "    ldr     r1, [ip]" + chr(10)
                            + "    cmp     r1, #3" + chr(10)
                            + "    bne     guard_flash_ok" + chr(10)
                            + "    bl      fn_panic_reset" + chr(10))

    reset_rec_call = ""
    if getattr(cfg, "menu_set_recovery_bin", -1) >= 0:
        _rv = cfg.alias_base + cfg.menu_set_recovery_bin
        _nl = chr(10)
        reset_rec_call = (f"    movw    ip, #0x{_rv & 0xFFFF:04x}" + _nl
                          + f"    movt    ip, #0x{(_rv >> 16) & 0xFFFF:04x}" + _nl
                          + "    mov     r0, #0" + _nl
                          + "    blx     ip" + _nl)

    menu_pool_extra = (
        "lit_menu_cmd_continue:   .word 0x%08x\n"
        "lit_menu_set_clr_fb:     .word 0x%08x\n"
        "lit_menu_set_recovery:   .word 0x%08x\n"
        "lit_menu_arch_reset:     .word 0x%08x\n"
        "lit_menu_reset_arg:      .word %d\n"
        "lit_menu_power_off:      .word 0x%08x\n"
        % (
            (cfg.alias_base + cfg.menu_cmd_continue_bin) | 1,
            cfg.funcs["set_clr_fastboot_mode"],
            (cfg.alias_base + cfg.menu_set_recovery_bin) | 1,
            cfg.funcs["mtk_arch_reset"],
            cfg.menu_reset_arg,
            cfg.funcs["mt_power_off"],
        )
        if menu_enabled
        else ""
    )
    console_ctx_init_call = "    bl      fn_console_ctx_init\n" if selfdraw else ""
    if selfdraw:
        lit_gd_expr = "0x00000000"                       # no cfb GraphDevice on a selfdraw image
        lit_fbbase_expr = f"0x{cfg.fb_va_ptr:08x}"       # L1[6] reads the same fb-base word
        lit_video_putc_expr = "fn_console_putc"          # ARM -> Thumb bit0 = 0
        lit_video_cls_expr = "fn_console_cls"
        lit_video_ctx_expr = f"0x{cfg.console_ctx_va:08x}"
    else:
        lit_gd_expr = f"0x{cfg.data['gd_ptr']:08x}"
        lit_fbbase_expr = f"0x{cfg.data['fbbase_ptr']:08x}"
        lit_video_putc_expr = f"0x{cfg.funcs['video_putc']:08x}"
        lit_video_cls_expr = f"0x{cfg.funcs['video_cls']:08x}"
        lit_video_ctx_expr = f"0x{cfg.data['video_ctx']:08x}"
    lit_get_log_buf_expr = (
        f"0x{cfg.funcs['get_pllk_log_buf']:08x}" if "get_pllk_log_buf" in cfg.funcs else "0x00000000"
    )
    if cfg.log_buf_mode == "from_log_hdr":
        # get_pllk_log_buf() does not exist in this image (explicitly declared): the header pointer
        # global already holds the buffer/header VA written by stock log_store_init().
        log_buf_resolve_block = (
            "    @ [12] log_buf_ptr: log_buf='from_log_hdr' -> *log_hdr_ptr is the log header VA\n"
            "    mov     r5, #0\n"
            "    ldr     r1, [r0]\n"
            "    cmp     r1, #0\n"
            "    beq     store_log_buf\n"
            "    mov     r5, r1\n"
            "store_log_buf:\n"
            "    str     r5, [r4, #0x30]           @ [12] log_buf_ptr"
        )
    else:
        log_buf_resolve_block = (
            "    @ [12] log_buf_ptr: resolve via get_pllk_log_buf() only if *log_hdr_ptr != 0\n"
            "    mov     r5, #0\n"
            "    ldr     r1, [r0]\n"
            "    cmp     r1, #0\n"
            "    beq     store_log_buf\n"
            "    ldr     ip, lit_get_log_buf\n"
            "    blx     ip\n"
            "    mov     r5, r0\n"
            "store_log_buf:\n"
            "    str     r5, [r4, #0x30]           @ [12] log_buf_ptr"
        )

    # Note: Keystone ARM mode supports `.word` and label references cleanly.
    # Header is 16 bytes (+0x00..+0x0F), followed by 4 fixed branch vectors (+0x10..+0x1C).
    # Debug anchors (WGD!/DSP!/KMP!/BOT!/EUS!) and the panic-reset helper are emitted ONLY
    # when the profile opts in. Default-off keeps every existing target byte-identical --
    # measured: the Y7s mirror code sha must equal the pre-MT6797 baseline.
    test_anchors = bool(getattr(cfg, "test_anchors", False))
    _nl = chr(10)
    anc = {}
    for _nm, _val in (("WGD", 0x21444757), ("DSP", 0x21505344), ("KMP", 0x21504d4b),
                      ("BOT", 0x21544f42), ("EUS", 0x21535545)):
        anc[_nm] = ("    .balign 4" + _nl + _nm.lower() + "_anchor:" + _nl
                    + f"    .word 0x{_val:08x}   @ debug anchor" + _nl) if test_anchors else ""
    # The reset helper is referenced by the flash-latch check and by the fetch/lkr error
    # paths; when none of those exist we must not emit a single byte (byte-identity).
    # The trim message/label only exist when a ceiling is configured; otherwise the build
    # must stay byte-identical to the pre-MT6797 baseline.
    trim_block = trim_pool = ""      # trim_str is built next to its words above
    if cfg.remote_max_cmd:
        _nl3 = chr(10)
        trim_block = ("stg1_remote_trimmed:" + _nl3
                      + "    ldr     r0, lit_ptr_str_remote_trim" + _nl3
                      + "    ldr     ip, lit_fb_fail" + _nl3
                      + "    blx     ip" + _nl3
                      + "    pop     {r4, r5, r6, r7, r8, pc}" + _nl3 + _nl3)
        trim_pool = "lit_ptr_str_remote_trim:  .word str_remote_trim"

    panic_block = ""
    if cfg.fastboot_status_addr or cfg.fetch:
        _nl2 = chr(10)
        panic_block = ("fn_panic_reset:" + " " * 24 + "@ clear modes, then reset" + _nl2)
        for _fn, _va, _arg in (("clr_fastboot_mode", cfg.funcs["set_clr_fastboot_mode"], 0),):
            panic_block += (f"    movw    ip, #0x{_va & 0xFFFF:04x}" + _nl2
                            + f"    movt    ip, #0x{(_va >> 16) & 0xFFFF:04x}" + _nl2
                            + f"    mov     r0, #{_arg}" + _nl2 + "    blx     ip" + _nl2)
        if getattr(cfg, "menu_set_recovery_bin", -1) >= 0:
            _rv = cfg.alias_base + cfg.menu_set_recovery_bin
            panic_block += (f"    movw    ip, #0x{_rv & 0xFFFF:04x}" + _nl2
                            + f"    movt    ip, #0x{(_rv >> 16) & 0xFFFF:04x}" + _nl2
                            + "    mov     r0, #0" + _nl2 + "    blx     ip" + _nl2)
        _rv2 = cfg.funcs["mtk_arch_reset"]
        panic_block += (f"    movw    ip, #0x{_rv2 & 0xFFFF:04x}" + _nl2
                        + f"    movt    ip, #0x{(_rv2 >> 16) & 0xFFFF:04x}" + _nl2
                        + "    mov     r0, #1" + _nl2 + "    blx     ip" + _nl2
                        + "fn_panic_spin:" + _nl2 + "    b       fn_panic_spin" + _nl2)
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

{anc['KMP']}adapter_key_pressed:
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
{key_map_fallback}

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

{console_ctx_init_call}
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

{log_buf_resolve_block}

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
{anc['DSP']}fn_mirror_dispatch:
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
{anc['WGD']}fn_write_guard:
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
{anc['EUS']}fn_emit_usb_status:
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
{panic_block}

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
{flash_latch_check}guard_flash_ok:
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
{menu_pool_extra}{fetch_pool_extra}lit_crc_poly:        .word 0xEDB88320
lit_api_magic:       .word 0x{API_MAGIC_A32:08x}
lit_policy_magic:    .word 0x{POLICY_MAGIC_U32:08x}
lit_sltx_magic:      .word 0x{SLTX_MAGIC_U32:08x}
lit_sltx_max_body:   .word 0x{cfg.sltx_max_body:08x}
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
lit_get_log_buf:     .word {lit_get_log_buf_expr}
lit_arch_reset:      .word 0x{cfg.funcs['mtk_arch_reset']:08x}
lit_power_off:       .word 0x{cfg.funcs['mt_power_off']:08x}
lit_set_clr_fb:      .word 0x{cfg.funcs['set_clr_fastboot_mode']:08x}
lit_current_time:    .word 0x{cfg.funcs['current_time']:08x}
lit_video_putc:      .word {lit_video_putc_expr}
lit_video_cls:       .word {lit_video_cls_expr}
lit_memalign:        .word 0x{cfg.funcs['memalign']:08x}
lit_sync_cache:      .word 0x{cfg.funcs['arch_sync_cache_range']:08x}

lit_gd_ptr:          .word {lit_gd_expr}
lit_fbbase_ptr:      .word {lit_fbbase_expr}
lit_varlist_ptr:     .word 0x{cfg.data['varlist_ptr']:08x}
lit_log_hdr_ptr:     .word 0x{cfg.data['log_hdr_ptr']:08x}
lit_g_boot_arg:      .word 0x{cfg.data['g_boot_arg']:08x}
lit_video_ctx:       .word {lit_video_ctx_expr}
lit_wdt_base:        .word 0x{cfg.data['wdt_base']:08x}

lit_key_vol_up:      .word 0x{cfg.funcs.get('key_vol_up', 0):08x}
lit_key_vol_dn:      .word 0x{cfg.funcs.get('key_vol_dn', 0):08x}
lit_key_power:       .word 0x{cfg.funcs.get('key_power', 0):08x}
{key_code_lits}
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
{trim_pool}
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
{tx_status_lit}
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
{remote_cap_check}    mov     r0, #7                    @ EVT_REMOTE_CMD
    mov     r1, r5
    bl      fn_mirror_dispatch
    b       stg1_okay

{trim_block}stg1_fail_bad:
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
{anc['BOT']}fn_cmd_boot:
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
{banner_hook_call}{menu_hook_call}    ldr     ip, lit_fastboot_init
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

{fetch_reg}    @ Register fail-closed write-guard wrappers over stock destructive commands.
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
{trim_str}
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
{console_asm}{banner_asm}{probe_asm}{menu_asm}{fetch_asm}{console_font}{console_vtable}"""
    code = _asm_bytes(asm, mva, thumb=False)
    branch_targets = scan_arm_branch_targets(code, mva)
    indirect_calls = scan_arm_indirect_calls(code, mva)
    forbidden: dict[int, str] = {
        cfg.alias_base + MENU_FORBIDDEN_BINS[0]: "boot_linux_fdt (no boot args/cmdline/FDT at this point)",
        cfg.alias_base + MENU_FORBIDDEN_BINS[1]: "boot dispatch next-stage (needs the boot_linux_from_fdt wrapper)",
        cfg.alias_base + MENU_FORBIDDEN_BINS[2]: "boot_linux_from_storage (hangs: decompress fail -> B .)",
    }
    if cfg.boot_linux_target_bin is not None:
        forbidden[cfg.alias_base + cfg.boot_linux_target_bin] = "hooks.boot_linux_target_bin"
    for target, why in forbidden.items():
        if target in branch_targets or target | 1 in branch_targets:
            raise RuntimeError(f"mirror branches into {why} (0x{target:08x}); FIX-MENU-HANG forbids it")
        for site, called in indirect_calls:
            if (called & ~1) == (target & ~1):
                raise RuntimeError(
                    f"mirror calls {why} (0x{target:08x}) from 0x{site:08x}; FIX-MENU-HANG forbids it"
                )
    banner_meta: dict[str, Any] = {"enabled": banner_enabled}
    if banner_enabled:
        # `build <tag>`: tag = sha256(blob with the 12 tag chars left as '0')[:12].
        # Assembled once with the placeholder, then the 12 ASCII digits are patched in place, so
        # the displayed value is a verifiable digest of this very blob (zero the 12 chars, hash it).
        marker = ("build " + BANNER_TAG_PLACEHOLDER).encode("ascii")
        off = code.find(marker)
        if off < 0 or code.find(marker, off + 1) >= 0:
            raise RuntimeError("banner tag placeholder is missing or not unique in the mirror blob")
        tag = hashlib.sha256(code).hexdigest()[:12]
        code = code[: off + len("build ")] + tag.encode("ascii") + code[off + len(marker) :]
        banner_meta.update(
            {
                "tag": tag,
                "tag_blob_off": off + len("build "),
                "tag_file_off": cfg.mirror_off + off + len("build "),
                "text": "\n".join(banner_text_lines(cfg)).replace(
                    BANNER_TAG_PLACEHOLDER, tag
                ),
                "origin": (BANNER_ORIGIN_X, BANNER_ORIGIN_Y),
                "string_off": code.find(b"LK-FORGE "),
            }
        )
    if len(code) > MIRROR_OFF_UI_STATE:
        raise RuntimeError(
            f"ARM32 Mirror code size {len(code)} B overflows MIRROR_OFF_UI_STATE (0x{MIRROR_OFF_UI_STATE:x})"
        )
    selfdraw_entries: dict[str, int] = {}
    if cfg.console_mode == "selfdraw":
        # The blob closes with the self-describing entry table; re-read it and fail closed if the
        # assembler moved anything (guards the "the selfdraw entry points are where we say" claim).
        vt_off = len(code) - CONSOLE_VTABLE_ENTRIES * 4
        if vt_off < 0:
            raise RuntimeError("selfdraw mirror too small to hold its entry table")
        vt = struct.unpack("<" + "I" * CONSOLE_VTABLE_ENTRIES, code[vt_off:])
        for name, va in zip(
            ("console_putc", "console_cls", "console_puts", "console_ctx_init", "init_l1_api"), vt
        ):
            if not (mva <= va < mva + len(code)) or (va & 1):
                raise RuntimeError(
                    f"selfdraw entry table entry {name} = 0x{va:x} is outside [0x{mva:x}, "
                    f"0x{mva + len(code):x}) or not ARM-aligned"
                )
            selfdraw_entries[name] = va
        selfdraw_entries["vtable"] = mva + vt_off
        selfdraw_entries["console_ctx"] = cfg.console_ctx_va
    padded = code + b"\x00" * (cfg.mirror_size - len(code))
    fetch_meta: dict[str, Any] = {"enabled": bool(cfg.fetch)}
    # anchors are searched unconditionally: the guard / panic paths exist even when
    # `fetch` is disabled, and the offline emus need their addresses.
    for _name, _pat, _key in (("WGD!", b"WGD!", "write_guard_va"),
                              ("DSP!", b"DSP!", "dispatch_va"),
                              ("KMP!", b"KMP!", "key_pressed_va"),
                              ("BOT!", b"BOT!", "cmd_boot_va"),
                              ("EUS!", b"EUS!", "emit_usb_va")):
        _off = code.find(_pat)
        fetch_meta[_key] = mva + _off + 4 if _off >= 0 else 0
    if cfg.fetch:
        anchor_off = code.find(b"FTCH")
        fetch_meta["anchor_offset"] = anchor_off
        fetch_meta["handler_va"] = mva + anchor_off + 4 if anchor_off >= 0 else 0
        lkr_off = code.find(b"RKL!")           # oem lkr probe anchor ("RKL!")
        fetch_meta["lkr_anchor_offset"] = lkr_off
        fetch_meta["lkr_handler_va"] = mva + lkr_off + 4 if lkr_off >= 0 else 0
        wgd_off = code.find(b"WGD!")           # write-guard anchor
        fetch_meta["write_guard_va"] = mva + wgd_off + 4 if wgd_off >= 0 else 0
        bpb_off = code.find(b"!BPB")           # boot-probe anchor
        fetch_meta["bootprobe_anchor_offset"] = bpb_off
        fetch_meta["bootprobe_va"] = mva + bpb_off + 4 if bpb_off >= 0 else 0
        fetch_meta["probe_hex_va"] = mva + FF_PRB_HEX
        pnc_off = code.find(b"PANC")           # self-reset path anchor
        fetch_meta["panic_anchor_offset"] = pnc_off
        fetch_meta["panic_reset_va"] = mva + pnc_off + 4 if pnc_off >= 0 else 0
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
        "console_mode": cfg.console_mode,
        "selfdraw": selfdraw_entries,
        "banner": banner_meta,
        "probe_gpio": {
            "enabled": bool(cfg.probe_gpio),
            "gpio_va": MENU_GPIO_VA,
            "prefix": PROBE_GPIO_PREFIX,
            "origin": (PROBE_ORIGIN_X, PROBE_ORIGIN_Y),
        },
        "branch_targets": {f"0x{k:08x}": f"0x{v:08x}" for k, v in sorted(branch_targets.items())},
        "indirect_calls": [f"0x{s:08x}->0x{t:08x}" for s, t in indirect_calls],
        "fetch": fetch_meta,
        "menu": {
            "enabled": menu_enabled,
            "labels": menu_item_labels(),
            "timeout_s": cfg.menu_timeout_s,
            "max_rounds": menu_max_rounds(cfg.menu_timeout_s) if menu_enabled else 0,
            "round_delay_loops": MENU_ROUND_DELAY_LOOPS if menu_enabled else 0,
            "record": bool(menu_enabled and cfg.menu_record),
            "record_offset": MENU_RECORD_OFFSET,
            "record_size": 8 if (menu_enabled and cfg.menu_record) else 0,
            "gpio_va": MENU_GPIO_VA,
            "wdt_base": cfg.data.get("wdt_base", 0),
            "origin": (MENU_ORIGIN_X, MENU_ORIGIN_Y),
            "boot_linux_va": (cfg.alias_base + cfg.boot_linux_target_bin) | 1
            if cfg.boot_linux_target_bin is not None
            else 0,
            "power_off_va": cfg.funcs.get("mt_power_off", 0),
            "detect_key_va": cfg.funcs.get("mtk_detect_key", 0),
        },
    }
    return padded, meta
