#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core/fbui_pro_parts/event_loop.py -- Entry dispatcher, resident/manual key loops, mode execution."""
from __future__ import annotations

from core.fbstride import stride_bytes_asm
from core.keymap import KEY_SCHEME_MT6991, validate_key_scheme
from core.fbui_pro_parts.symbols import (
    API_CUR_TIME,
    API_FBBASE_PTR,
    API_GD_PTR,
    API_INFO,
    API_KEY_PRESSED,
    API_MTK_HALT,
    API_PWR_SEQ_PTR,
    API_SET_NONRST2,
    API_UI_STATE,
)


def emit_entry_and_event_loop(
    *,
    interactive_ms: int,
    hard_cap_ms: int,
    force_demo_dialog: bool,
    stride_align_px: int = 32,
    key_scheme: str = "legacy",
    remote_cmd: bool = False,
) -> str:
    """Emit module prologue, event dispatch, resident tick, manual key loop, and action executor."""
    demo_dlg_code = """
    mov w8, #1
    str w8, [sp, #0x1E4]
    mov w8, #1
    str w8, [sp, #0x1E8]
    bl draw_dialog
    bl flush_screen
    """ if force_demo_dialog else ""

    stride_src = stride_bytes_asm(stride_align_px)
    key_scheme = validate_key_scheme(key_scheme)
    if not isinstance(remote_cmd, bool):
        raise ValueError(f"remote_cmd must be a bool, got {remote_cmd!r}")
    remote_dispatch = (
        "    cmp w3, #7                         // EVT_REMOTE_CMD (host USB remote toolkit)\n"
        "    b.eq evt_remote_cmd\n"
        if remote_cmd
        else ""
    )
    if key_scheme == KEY_SCHEME_MT6991:
        key_poll_src = f"""    ldr x9, [x19, #{API_KEY_PRESSED}]
    cbz x9, res_chk_pwr
    mov w0, #6
    blr x9
    and w26, w0, #1                    // MT6991 Vol-Up = key_pressed(6)
    ldr x9, [x19, #0xD0]               // L1 API: vol_down_key_check (MT6991 GPIO EINT)
    cbz x9, res_vdn_none
    blr x9
    and w27, w0, #1                    // cur_vdn
    b res_vdn_done
res_vdn_none:
    mov w27, wzr
res_vdn_done:
"""
    else:
        key_poll_src = f"""    ldr x9, [x19, #{API_KEY_PRESSED}]
    cbz x9, res_chk_pwr
    mov w0, #1
    blr x9
    and w26, w0, #1                    // cur_vup
    ldr x9, [x19, #{API_KEY_PRESSED}]
    mov w0, #6
    blr x9
    and w27, w0, #1                    // cur_vdn
"""
    inter_lo = interactive_ms & 0xFFFF
    inter_hi = (interactive_ms >> 16) & 0xFFFF
    hard_lo = hard_cap_ms & 0xFFFF
    hard_hi = (hard_cap_ms >> 16) & 0xFFFF

    return f"""
    sub sp, sp, #0x340
    stp x29, x30, [sp]
    mov x29, sp
    stp x19, x20, [sp, #0x10]
    stp x21, x22, [sp, #0x20]
    stp x23, x24, [sp, #0x30]
    stp x25, x26, [sp, #0x40]
    stp x27, x28, [sp, #0x50]

    mov x19, x2                        // x19 = L1 API table
    mov x28, x4                        // x28 = boot_mode / event arg
    cmp w3, #2                         // EVT_FASTBOOT_LOGO (skip stock vivo logo!)
    b.eq evt_fb_logo
    cmp w3, #5                         // EVT_FASTBOOT_BOOT (ABL-style fastboot boot via RAM bdev!)
    b.eq evt_fastboot_boot
    cmp w3, #6                         // EVT_ISSUE_TICKET (reboot-fastboot / reboot-recovery)
    b.eq evt_issue_ticket
{remote_dispatch}

    // Validate display geometry via L1 API (shared by EVT_EARLY_INIT & fastboot UI!)
    ldr x8, [x19, #{API_GD_PTR}]
    cbz x8, err_nogd
    ldr x20, [x8]
    cbz x20, err_nogd
    ldr x8, [x19, #{API_FBBASE_PTR}]
    cbz x8, err_nogd
    ldr x21, [x8]                      // x21 = fb_base
    cbz x21, err_nogd

    ldr w8,  [x20, #0x10]
    cmp w8, #4
    b.ne err_nogd
    ldr w22, [x20, #0x14]              // w22 = W
    ldr w23, [x20, #0x18]              // w23 = H
    cmp w22, #200
    b.lo err_nogd
    movz w8, #4096
    cmp w22, w8
    b.hi err_nogd
    cmp w23, #200
    b.lo err_nogd
    cmp w23, w8
    b.hi err_nogd

    {stride_src}

    cmp w3, #1                         // EVT_EARLY_INIT (t~575ms right after drv_video_init)
    b.eq evt_early_init
    cmp w3, #4                         // EVT_BOOT_BANNER (top-left big colored mode banner before booting)
    b.eq evt_boot_banner
    cmp w3, #8                         // EVT_USB_STATUS (live USB/flash bottom status bar)
    b.eq evt_usb_status

    // Init stack state
    str wzr, [sp, #0x1E0]              // sel = 0 (START)
    str wzr, [sp, #0x1E4]              // in_dialog = 0
    mov w8, #1
    str w8,  [sp, #0x1E8]              // dlg_choice = 1 (NO, CANCEL default -- prevent mis-tap!)
    str wzr, [sp, #0x200]              // policy_valid = 0
    str wzr, [sp, #0x204]              // misc_valid = 0
    str xzr, [sp, #0x280]              // rw_arena = 0
    str wzr, [sp, #0x2B4]              // dual_latched = 0

    ldr x25, [x19, #{API_UI_STATE}]
    cbz x25, manual_mode

    // Compute exclusive 64 KiB RW arena = slot_base + 0x200000
    ldr x8, [x25, #0x20]
    cbz x8, res_no_rw
    movz x9, #0x20, lsl #16
    add x8, x8, x9
    str x8, [sp, #0x280]
res_no_rw:

    // ---- RESIDENT NON-BLOCKING MODE ----
    // UI_STATE +0x1C = drawn (0 on first fastboot tick, 1 afterwards)
    ldr w8, [x25, #0x1C]
    cbnz w8, resident_tick

    // First resident call: zero counters in RW arena, cache flash meta once, full draw!
    mov w8, #1
    str w8,  [x25, #0x1C]              // drawn = 1
    str wzr, [x25, #0x04]              // sel = 0
    str wzr, [x25, #0x08]              // in_dialog = 0
    str w8,  [x25, #0x0C]              // dlg_choice = 1 (NO)
    ldr x9,  [x19, #{API_PWR_SEQ_PTR}]
    mov w10, #0
    cbz x9, res_nopwr
    ldr w10, [x9]
res_nopwr:
    str w10, [x25, #0x10]
    str wzr, [x25, #0x14]
    str wzr, [x25, #0x18]

    ldr x9, [sp, #0x280]
    cbz x9, res_first_meta
    stp xzr, xzr, [x9, #0x140]         // zero cache_valid + U/D/P counters
    stp xzr, xzr, [x9, #0x150]
    stp xzr, xzr, [x9, #0x160]         // zero dual_latched (+0x168)
    stp xzr, xzr, [x9, #0x190]         // zero idle_ticks, aod_state, predim_sec, drift_idx
    str wzr, [x9, #0x1A0]              // zero usb_state (0=none, 1=active, 2=terminal hold)
res_first_meta:
    bl load_flash_meta
    bl cache_save_meta
    bl draw_full_screen
    bl flush_screen
    b finish_clean

resident_tick:
    // Load persistent UI state from BSS + cached flash metadata from RW arena (ZERO UFS I/O!)
    ldr w8, [x25, #0x04]
    str w8, [sp, #0x1E0]
    ldr w8, [x25, #0x08]
    str w8, [sp, #0x1E4]
    ldr w8, [x25, #0x0C]
    str w8, [sp, #0x1E8]
    ldr w8, [x25, #0x10]
    str w8, [sp, #0x1EC]
    ldr w8, [x25, #0x14]
    str w8, [sp, #0x1F0]
    ldr w8, [x25, #0x18]
    str w8, [sp, #0x1F4]
    ldr x9, [sp, #0x280]
    cbz x9, res_no_dl
    ldr w8, [x9, #0x168]
    str w8, [sp, #0x2B4]
res_no_dl:
    bl cache_restore_meta

    // Poll Vol-Up / Vol-Down (scheme-dependent)
    {key_poll_src}
    ldr w8, [sp, #0x1F0]               // prev_vup
    ldr w9, [sp, #0x1F4]               // prev_vdn
    str w26, [sp, #0x1F0]
    str w27, [sp, #0x1F4]
    str w26, [x25, #0x14]
    str w27, [x25, #0x18]

    // Simultaneous VOL+ & VOL- combo
    and w10, w26, w27
    cbnz w10, res_dual_combo
    orr w10, w26, w27
    cbnz w10, res_single_key
    // Both released -> clear dual_latched
    str wzr, [sp, #0x2B4]
    ldr x10, [sp, #0x280]
    cbz x10, res_chk_pwr
    str wzr, [x10, #0x168]
    b res_chk_pwr

res_dual_combo:
    ldr w10, [sp, #0x2B4]
    cbnz w10, finish_clean
    mov w10, #1
    str w10, [sp, #0x2B4]
    ldr x11, [sp, #0x280]
    cbz x11, res_dual_act
    str w10, [x11, #0x168]
res_dual_act:
    bl res_aod_wake_check
    cbnz w0, finish_clean
    ldr w8, [sp, #0x1E4]
    cmp w8, #2
    b.eq res_dual_exit_cfg
    cmp w8, #1
    b.eq res_dual_exit_dlg
    // Carousel top level: hidden toolkit ticket shortcut
    bl issue_boot_ticket
    adr x0, s_combo_hit
    ldr x9, [x19, #{API_INFO}]
    cbz x9, finish_clean
    blr x9
    b finish_clean
res_dual_exit_cfg:
    str wzr, [sp, #0x1E4]
    str wzr, [x25, #0x08]
    mov w8, #1
    str w8, [sp, #0x1E8]
    str w8, [x25, #0x0C]
    bl restore_product_info_panel
    bl flush_screen
    b finish_clean
res_dual_exit_dlg:
    str wzr, [sp, #0x1E4]
    str wzr, [x25, #0x08]
    mov w8, #1
    str w8, [sp, #0x1E8]
    str w8, [x25, #0x0C]
    bl draw_full_screen
    bl flush_screen
    b finish_clean

res_single_key:
    ldr w10, [sp, #0x2B4]
    cbnz w10, finish_clean             // ignore release glitch after dual combo
    // Vol-Up rising edge?
    cbz w26, res_chk_vdn
    cbnz w8, res_chk_vdn
    bl res_aod_wake_check
    cbnz w0, finish_clean
    // Increment U counter
    ldr x9, [sp, #0x280]
    cbz x9, res_vup_nocnt
    ldr w10, [x9, #0x144]
    add w10, w10, #1
    str w10, [x9, #0x144]
res_vup_nocnt:
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq res_dlg_toggle
    cmp w8, #2
    b.eq res_cfg_vup
    ldr w8, [sp, #0x1E0]
    cbnz w8, res_vup_dec
    mov w8, #5
res_vup_dec:
    sub w8, w8, #1
    str w8, [sp, #0x1E0]
    str w8, [x25, #0x04]
    // ULTRA-FAST PARTIAL REDRAW: only mode banner + key counter bar
    bl draw_mode_banner
    bl draw_key_counters
    bl flush_screen
    b finish_clean

res_cfg_vup:
    ldr w26, [sp, #0x1E8]              // old_row (0..8)
    mov w0, w26
    mov w1, #0
    bl classic_cfg_step
    str w0, [sp, #0x1E8]
    str w0, [x25, #0x0C]
    mov w0, w26
    bl draw_boot_config_row
    ldr w0, [sp, #0x1E8]
    bl draw_boot_config_row
    bl draw_key_counters
    bl flush_screen
    b finish_clean

res_chk_vdn:
    cbz w27, res_chk_pwr
    cbnz w9, res_chk_pwr
    bl res_aod_wake_check
    cbnz w0, finish_clean
    // Vol-Down rising edge! Increment D counter
    ldr x9, [sp, #0x280]
    cbz x9, res_vdn_nocnt
    ldr w10, [x9, #0x148]
    add w10, w10, #1
    str w10, [x9, #0x148]
res_vdn_nocnt:
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq res_dlg_toggle
    cmp w8, #2
    b.eq res_cfg_vdn
    ldr w8, [sp, #0x1E0]
    add w8, w8, #1
    cmp w8, #5
    csel w8, wzr, w8, hs
    str w8, [sp, #0x1E0]
    str w8, [x25, #0x04]
    bl draw_mode_banner
    bl draw_key_counters
    bl flush_screen
    b finish_clean

res_cfg_vdn:
    ldr w26, [sp, #0x1E8]              // old_row (0..8)
    mov w0, w26
    mov w1, #1
    bl classic_cfg_step
    str w0, [sp, #0x1E8]
    str w0, [x25, #0x0C]
    mov w0, w26
    bl draw_boot_config_row
    ldr w0, [sp, #0x1E8]
    bl draw_boot_config_row
    bl draw_key_counters
    bl flush_screen
    b finish_clean

res_dlg_toggle:
    ldr w8, [sp, #0x1E8]
    eor w8, w8, #1
    str w8, [sp, #0x1E8]
    str w8, [x25, #0x0C]
    bl draw_key_counters
    bl draw_dialog
    bl flush_screen
    b finish_clean

res_chk_pwr:
    ldr x8, [x19, #{API_PWR_SEQ_PTR}]
    cbz x8, res_idle_tick
    ldr w9, [x8]
    ldr w10, [sp, #0x1EC]
    cmp w9, w10
    b.eq res_idle_tick
    // Power key pressed!
    str w9, [x25, #0x10]
    bl res_aod_wake_check
    cbnz w0, finish_clean
    // Increment P counter
    ldr x9, [sp, #0x280]
    cbz x9, res_pwr_nocnt
    ldr w10, [x9, #0x14C]
    add w10, w10, #1
    str w10, [x9, #0x14C]
res_pwr_nocnt:
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq res_dlg_confirm
    cmp w8, #2
    b.eq res_cfg_pwr
    // Top carousel: sel == 4 enters Boot Config in-place; sel 0..3 opens confirm dialog
    ldr w8, [sp, #0x1E0]
    cmp w8, #4
    b.eq res_enter_cfg
    mov w8, #1
    str w8, [sp, #0x1E4]
    str w8, [x25, #0x08]
    str w8, [sp, #0x1E8]
    str w8, [x25, #0x0C]
    bl draw_key_counters
    bl draw_dialog
    bl flush_screen
    b finish_clean

res_enter_cfg:
    mov w8, #2
    str w8, [sp, #0x1E4]
    str w8, [x25, #0x08]
    str wzr, [sp, #0x1E8]
    str wzr, [x25, #0x0C]
    bl draw_boot_config_panel
    bl flush_screen
    b finish_clean

res_cfg_pwr:
    ldr w26, [sp, #0x1E8]              // cfg_sel (0..9)
    cmp w26, #9
    b.eq res_dual_exit_cfg             // < Back -> restore Product Info
    cmp w26, #8
    b.eq res_cfg_modern_ui
    ldrh w9, [x19, #6]
    tbnz w9, #0, res_cfg_pwr_go
    cmp w26, #2
    b.eq finish_clean
    cmp w26, #3
    b.eq finish_clean
res_cfg_pwr_go:
    // Rows 0..6: flip POLICY bit & persist CRC32, dirty-row redraw only!
    adr x10, classic_cfg_tbl
    add x10, x10, w26, uxtw #2
    ldrb w0, [x10, #0]
    mov w1, #0
    bl classic_mutate_policy
    adr x0, s_cl_ptog
    ldr x9, [x19, #{API_INFO}]
    cbz x9, res_cfg_tog_draw
    blr x9
res_cfg_tog_draw:
    mov w0, w26
    bl draw_boot_config_row
    bl classic_refresh_key_counters
    bl flush_screen
    b finish_clean

res_cfg_modern_ui:
    // Standalone Classic ABL: clear bit10 & persist POLICY, fail-closed stay in Classic ABL
    mov w0, #10
    mov w1, #1
    bl classic_mutate_policy
    adr x0, s_cl_fb_cl
    ldr x9, [x19, #{API_INFO}]
    cbz x9, res_cfg_mod_notice
    blr x9
res_cfg_mod_notice:
    adr x0, s_cfg_no_mod
    bl draw_boot_config_notice
    bl draw_key_counters
    bl flush_screen
    b finish_clean

res_dlg_confirm:
    ldr w8, [sp, #0x1E8]
    cbz w8, do_exec_mode               // 0=YES -> execute!
    // 1=NO -> close dialog and cleanly redraw full screen from cache (0 UFS I/O!)
    str wzr, [sp, #0x1E4]
    str wzr, [x25, #0x08]
    bl draw_full_screen
    bl flush_screen
    b finish_clean

manual_mode:
    // Snapshot initial pwr_seq so prior presses don't falsely open dialog
    ldr x8, [x19, #{API_PWR_SEQ_PTR}]
    cbz x8, no_pwr_init
    ldr w9, [x8]
    str w9, [sp, #0x1EC]
    b pwr_init_ok
no_pwr_init:
    str wzr, [sp, #0x1EC]
pwr_init_ok:
    str wzr, [sp, #0x1F0]
    str wzr, [sp, #0x1F4]
    str wzr, [sp, #0x2B4]

    bl load_flash_meta
    bl draw_full_screen
    {demo_dlg_code}
    bl flush_screen

    movz w25, #{inter_lo}
    movk w25, #{inter_hi}, lsl #16
    cbz w25, finish_drawn

    ldr x9, [x19, #{API_CUR_TIME}]
    cbz x9, finish_drawn
    blr x9
    str w0, [sp, #0x1F8]
    str w0, [sp, #0x1FC]

key_loop:
    ldr x9, [x19, #{API_CUR_TIME}]
    blr x9
    mov w27, w0
    ldr w8, [sp, #0x1FC]
    sub w8, w27, w8
    cmp w8, w25
    b.hs finish_drawn
    ldr w8, [sp, #0x1F8]
    sub w8, w27, w8
    movz w9, #{hard_lo}
    movk w9, #{hard_hi}, lsl #16
    cmp w8, w9
    b.hs finish_drawn

    ldr x9, [x19, #{API_KEY_PRESSED}]
    cbz x9, poll_pwr
    mov w0, #1
    blr x9
    and w26, w0, #1                    // cur_vup
    ldr x9, [x19, #{API_KEY_PRESSED}]
    mov w0, #6
    blr x9
    and w28, w0, #1                    // cur_vdn

    ldr w8, [sp, #0x1F0]               // prev_vup
    ldr w9, [sp, #0x1F4]               // prev_vdn
    str w26, [sp, #0x1F0]
    str w28, [sp, #0x1F4]

    and w10, w26, w28
    cbnz w10, poll_dual
    orr w10, w26, w28
    cbnz w10, poll_single
    str wzr, [sp, #0x2B4]
    b poll_pwr

poll_dual:
    ldr w10, [sp, #0x2B4]
    cbnz w10, poll_delay
    mov w10, #1
    str w10, [sp, #0x2B4]
    str w27, [sp, #0x1FC]
    ldr w8, [sp, #0x1E4]
    cmp w8, #2
    b.eq poll_exit_cfg
    cmp w8, #1
    b.eq poll_exit_dlg
    bl issue_boot_ticket
    b key_loop
poll_exit_cfg:
    str wzr, [sp, #0x1E4]
    mov w8, #1
    str w8, [sp, #0x1E8]
    bl restore_product_info_panel
    bl flush_screen
    b key_loop
poll_exit_dlg:
    str wzr, [sp, #0x1E4]
    mov w8, #1
    str w8, [sp, #0x1E8]
    bl draw_full_screen
    bl flush_screen
    b key_loop

poll_single:
    ldr w10, [sp, #0x2B4]
    cbnz w10, poll_delay
    cbz w26, poll_vdn
    cbnz w8, poll_vdn
    str w27, [sp, #0x1FC]
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq dlg_toggle
    cmp w8, #2
    b.eq poll_cfg_vup
    ldr w8, [sp, #0x1E0]
    cbnz w8, poll_vup_dec
    mov w8, #5
poll_vup_dec:
    sub w8, w8, #1
    str w8, [sp, #0x1E0]
    bl draw_mode_banner
    bl flush_screen
    b key_loop

poll_cfg_vup:
    ldr w26, [sp, #0x1E8]
    mov w0, w26
    mov w1, #0
    bl classic_cfg_step
    str w0, [sp, #0x1E8]
    mov w0, w26
    bl draw_boot_config_row
    ldr w0, [sp, #0x1E8]
    bl draw_boot_config_row
    bl flush_screen
    b key_loop

poll_vdn:
    cbz w28, poll_pwr
    cbnz w9, poll_pwr
    str w27, [sp, #0x1FC]
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq dlg_toggle
    cmp w8, #2
    b.eq poll_cfg_vdn
    ldr w8, [sp, #0x1E0]
    add w8, w8, #1
    cmp w8, #5
    csel w8, wzr, w8, hs
    str w8, [sp, #0x1E0]
    bl draw_mode_banner
    bl flush_screen
    b key_loop

poll_cfg_vdn:
    ldr w26, [sp, #0x1E8]
    mov w0, w26
    mov w1, #1
    bl classic_cfg_step
    str w0, [sp, #0x1E8]
    mov w0, w26
    bl draw_boot_config_row
    ldr w0, [sp, #0x1E8]
    bl draw_boot_config_row
    bl flush_screen
    b key_loop

dlg_toggle:
    ldr w8, [sp, #0x1E8]
    eor w8, w8, #1
    str w8, [sp, #0x1E8]
    bl draw_dialog
    bl flush_screen
    b key_loop

poll_pwr:
    ldr x8, [x19, #{API_PWR_SEQ_PTR}]
    cbz x8, poll_delay
    ldr w9, [x8]
    ldr w10, [sp, #0x1EC]
    cmp w9, w10
    b.eq poll_delay
    str w9, [sp, #0x1EC]
    str w27, [sp, #0x1FC]
    ldr w8, [sp, #0x1E4]
    cmp w8, #1
    b.eq dlg_confirm
    cmp w8, #2
    b.eq poll_cfg_pwr
    ldr w8, [sp, #0x1E0]
    cmp w8, #4
    b.eq poll_enter_cfg
    mov w8, #1
    str w8, [sp, #0x1E4]
    str w8, [sp, #0x1E8]
    bl draw_dialog
    bl flush_screen
    b key_loop

poll_enter_cfg:
    mov w8, #2
    str w8, [sp, #0x1E4]
    str wzr, [sp, #0x1E8]
    bl draw_boot_config_panel
    bl flush_screen
    b key_loop

poll_cfg_pwr:
    ldr w26, [sp, #0x1E8]
    cmp w26, #9
    b.eq poll_exit_cfg
    cmp w26, #8
    b.eq poll_cfg_mod
    ldrh w9, [x19, #6]
    tbnz w9, #0, poll_cfg_pwr_go
    cmp w26, #2
    b.eq key_loop
    cmp w26, #3
    b.eq key_loop
poll_cfg_pwr_go:
    adr x10, classic_cfg_tbl
    add x10, x10, w26, uxtw #2
    ldrb w0, [x10, #0]
    mov w1, #0
    bl classic_mutate_policy
    mov w0, w26
    bl draw_boot_config_row
    bl classic_refresh_key_counters
    bl flush_screen
    b key_loop

poll_cfg_mod:
    mov w0, #10
    mov w1, #1
    bl classic_mutate_policy
    adr x0, s_cfg_no_mod
    bl draw_boot_config_notice
    bl flush_screen
    b key_loop

dlg_confirm:
    ldr w8, [sp, #0x1E8]
    cbz w8, do_exec_mode
    str wzr, [sp, #0x1E4]
    bl draw_full_screen
    bl flush_screen
    b key_loop

// ============================================================================
// Execute confirmed action (0=START, 1=Recovery, 2=FastbootD, 3=Restart BL, 4=Boot UEFI)
// ============================================================================
do_exec_mode:
    // Close dialog state cleanly first
    str wzr, [sp, #0x1E4]
    ldr x8, [x19, #{API_UI_STATE}]
    cbz x8, dem_dispatch
    str wzr, [x8, #0x08]
dem_dispatch:
    ldr w8, [sp, #0x1E0]
    cmp w8, #1
    b.eq exec_recovery
    cmp w8, #2
    b.eq exec_fastbootd
    cmp w8, #3
    b.eq exec_boot_uefi

    // Mode 0: START -> restore clean main screen, then dim + overlay CONTINUE handoff card
    bl draw_full_screen
    mov w0, #2
    mov x1, #0
    mov w2, #2
    bl classic_draw_handoff_screen
    adr x0, s_cfm_start
    ldr x9, [x19, #{API_INFO}]
    blr x9
    bl clear_misc_bcb
    bl issue_boot_ticket
    mov w0, #0                         // normal boot
    b exec_reboot_with_mode

exec_recovery:
    // Mode 1: Recovery mode -> write BCB "boot-recovery" to misc@0x000, issue boot_ticket=1, set_nonrst2(2), reboot!
    adr x0, s_cfm_rec
    ldr x9, [x19, #{API_INFO}]
    blr x9
    adr x0, s_bcb_rec
    bl write_misc_bcb
    bl issue_boot_ticket
    mov w0, #2                         // MTK recovery boot mode (verified @ 0x618C)
    b exec_reboot_with_mode

exec_fastbootd:
    // Mode 2: Enter FastbootD -> write BCB "boot-fastboot" to misc@0x000, issue boot_ticket=1, set_nonrst2(2), reboot!
    adr x0, s_cfm_fbd
    ldr x9, [x19, #{API_INFO}]
    blr x9
    adr x0, s_bcb_fbd
    bl write_misc_bcb
    bl issue_boot_ticket
    mov w0, #2                         // MTK recovery/fastbootd boot mode (verified @ 0x618C)
    b exec_reboot_with_mode

exec_reboot_bl:
    // Mode 3: Restart bootloader -> set_nonrst2(3), reboot! (verified @ 0x6090 "rebooting the device to bootloader")
    adr x0, s_exec_rbbl
    ldr x9, [x19, #{API_INFO}]
    blr x9
    mov w0, #3

exec_reboot_with_mode:
    mov w28, w0
    ldr x9, [x19, #{API_SET_NONRST2}]
    cbz x9, erh_halt
    mov w0, w28
    blr x9
erh_halt:
    ldr x9, [x19, #{API_MTK_HALT}]
    cbz x9, finish_clean
    mov w0, #1
    mov w1, #7
    blr x9
    b finish_clean

exec_boot_uefi:
    // Mode 3: Boot UEFI -> restore clean main screen, then dim + overlay UEFI handoff card.
    adr x0, s_exec_uefi
    ldr x9, [x19, #{API_INFO}]
    blr x9
    bl draw_full_screen
    mov w0, #1
    mov x1, #0
    mov w2, #1
    bl classic_draw_handoff_screen
    bl uefi_launch
    cbz w0, finish_clean
    str x1, [sp, #0x300]
    bl draw_full_screen
    mov w0, #48
    mov w1, #456
    mov w2, #2
    movz w3, #0x5555
    movk w3, #0xFFFF, lsl #16
    ldr x4, [sp, #0x300]
    bl draw_ascii
    bl flush_screen
    b key_loop

// ============================================================================
// Standalone Classic ABL handoff dispatcher & 50s pre-AOD / 60s AOD state machine
// ============================================================================
// EVT_USB_STATUS (w3=8, x28=UsbStatusArgs*): Classic ABL themed bottom status bar
// ============================================================================
evt_usb_status:
    cbz x28, eus_ret0
    ldr w8, [x28, #0x00]               // magic
    movz w9, #0x5355
    movk w9, #0x5342, lsl #16          // 0x53425355 ("USBS")
    cmp w8, w9
    b.ne eus_ret0

    // Resolve RW arena if resident UI_STATE is present
    str wzr, [sp, #0x1E4]
    str wzr, [sp, #0x200]
    str xzr, [sp, #0x280]
    ldr x25, [x19, #{API_UI_STATE}]
    cbz x25, eus_draw
    ldr w8, [x25, #0x04]
    str w8, [sp, #0x1E0]
    ldr w8, [x25, #0x08]
    str w8, [sp, #0x1E4]
    ldr w8, [x25, #0x0C]
    str w8, [sp, #0x1E8]
    ldr x8, [x25, #0x20]
    cbz x8, eus_draw
    movz x9, #0x20, lsl #16
    add x8, x8, x9                     // rw_arena = slot_base + 0x200000
    str x8, [sp, #0x280]

    // AOD wake + idle reset (never dim/sleep during USB/flash)
    ldr w10, [x8, #0x194]              // prev aod_state
    stp xzr, xzr, [x8, #0x190]         // zero idle_ticks, aod_state, predim_sec, drift_idx
    cbz w10, eus_set_st
    // Restore 100% brightness underlying screen before drawing status bar
    bl load_flash_meta
    bl draw_full_screen
    ldr w9, [sp, #0x1E4]
    cmp w9, #1
    b.ne eus_wake_fl
    bl draw_dialog
eus_wake_fl:
    bl flush_screen
    ldr x8, [sp, #0x280]
eus_set_st:
    ldr w10, [x28, #0x04]              // op
    mov w11, #1                        // active
    cmp w10, #2
    b.eq eus_is_term
    cmp w10, #5
    b.eq eus_is_term
    cmp w10, #6
    b.eq eus_is_term
    cmp w10, #7
    b.ne eus_st_wr
eus_is_term:
    mov w11, #2                        // terminal hold
eus_st_wr:
    str w11, [x8, #0x1A0]
eus_draw:
    mov x0, x28
    bl classic_draw_usb_status_bar
    mov w0, #1
    b epilogue
eus_ret0:
    mov w0, #0
    b epilogue

// ============================================================================
draw_handoff_active:
    b classic_draw_handoff_screen

// res_aod_wake_check() -> w0 = 1 if woke from pre-dim/AOD (key consumed & redrawn), 0 if already awake
res_aod_wake_check:
    stp x29, x30, [sp, #-0x10]!
    ldr x8, [x29, #0x280]
    cbz x8, rawc_awake
    ldr w9, [x8, #0x194]               // aod_state (0=awake, 1=predim, 2=AOD)
    stp xzr, xzr, [x8, #0x190]         // reset idle_ticks, aod_state, predim_sec, drift_idx
    cbz w9, rawc_awake
    // Restore 100% brightness prior screen (draw_full_screen restores Boot Config if in_dialog==2)
    bl draw_full_screen
    ldr w8, [x29, #0x1E4]
    cmp w8, #1
    b.ne rawc_flush
    bl draw_dialog
rawc_flush:
    bl flush_screen
    mov w0, #1
    ldp x29, x30, [sp], #0x10
    ret
rawc_awake:
    // If terminal USB status bar is held (usb_state==2), any key auto-clears it immediately
    ldr x8, [x29, #0x280]
    cbz x8, rawc_ret0
    ldr w9, [x8, #0x1A0]
    cmp w9, #2
    b.ne rawc_ret0
    str wzr, [x8, #0x1A0]
    bl classic_clear_usb_status_bar
rawc_ret0:
    mov w0, #0
    ldp x29, x30, [sp], #0x10
    ret

res_idle_tick:
    ldr x8, [sp, #0x280]
    cbz x8, finish_clean
    // Respect POLICY bit11 (FLAG_AOD_DISABLE): 1 = stay always-on
    ldr w9, [sp, #0x200]
    cbz w9, rit_enabled
    ldr w9, [sp, #0x88]
    tbz w9, #11, rit_enabled
    // Disabled: if previously dimmed/AOD, wake cleanly; else do nothing
    ldr w10, [x8, #0x194]
    stp xzr, xzr, [x8, #0x190]
    cbz w10, finish_clean
    bl draw_full_screen
    ldr w9, [sp, #0x1E4]
    cmp w9, #1
    b.ne rit_dis_flush
    bl draw_dialog
rit_dis_flush:
    bl flush_screen
    b finish_clean

rit_enabled:
    // USB status bar AOD freeze & ~4s auto-clear
    ldr w12, [x8, #0x1A0]              // usb_state: 0=none, 1=active, 2=terminal hold
    cmp w12, #1
    b.ne rit_usb_not_act
    str wzr, [x8, #0x190]              // keep idle_ticks=0 during active download/flash
    b finish_clean
rit_usb_not_act:
    ldr w9, [x8, #0x190]               // idle_ticks
    add w9, w9, #1
    str w9, [x8, #0x190]
    cmp w12, #2
    b.ne rit_usb_done
    cmp w9, #133                       // ~4.0 s @ 30 ms/tick
    b.lo rit_usb_done
    str wzr, [x8, #0x1A0]
    bl classic_clear_usb_status_bar
    ldr x8, [sp, #0x280]
    ldr w9, [x8, #0x190]
rit_usb_done:
    ldr w10, [x8, #0x194]              // aod_state
    cmp w10, #2
    b.eq rit_in_aod

    // Check 60s AOD threshold (2000 ticks)
    mov w11, #2000
    cmp w9, w11
    b.lo rit_chk_warn
    str wzr, [x8, #0x190]              // idle = 0
    mov w11, #2
    str w11, [x8, #0x194]              // aod_state = 2
    str wzr, [x8, #0x198]              // predim_sec = 0
    str wzr, [x8, #0x19C]              // drift_idx = 0
    mov w0, #0
    bl classic_draw_aod_screen
    bl flush_screen
    b finish_clean

rit_in_aod:
    // Drift every 10s (333 ticks)
    mov w11, #333
    cmp w9, w11
    b.lo finish_clean
    str wzr, [x8, #0x190]
    ldr w0, [x8, #0x19C]
    add w0, w0, #1
    and w0, w0, #3
    str w0, [x8, #0x19C]
    bl classic_draw_aod_screen
    bl flush_screen
    b finish_clean

rit_chk_warn:
    // Check 50s pre-AOD dim warning threshold (1667 ticks)
    mov w11, #1667
    cmp w9, w11
    b.lo finish_clean
    // Compute sec = ((2000 - idle) * 10 + 332) / 333, clamped to 1..10
    mov w11, #2000
    sub w11, w11, w9
    mov w12, #10
    mul w11, w11, w12
    add w11, w11, #332
    mov w12, #333
    udiv w26, w11, w12
    cmp w26, #1
    mov w12, #1
    csel w26, w12, w26, lo
    cmp w26, #10
    mov w12, #10
    csel w26, w12, w26, hi             // w26 = sec (1..10)

    cbnz w10, rit_warn_upd
    // First entry into pre-dim: dim framebuffer ONCE + draw un-dimmed amber toast
    mov w11, #1
    str w11, [x8, #0x194]
    str w26, [x8, #0x198]
    bl classic_dim_fb_once
    mov w0, w26
    bl classic_draw_predim_toast
    bl flush_screen
    b finish_clean

rit_warn_upd:
    // Already dimmed: only redraw opaque toast when second changes (NEVER compound dim!)
    ldr w11, [x8, #0x198]
    cmp w26, w11
    b.eq finish_clean
    str w26, [x8, #0x198]
    mov w0, w26
    bl classic_draw_predim_toast
    bl flush_screen
    b finish_clean

poll_delay:
    movz w8, #15, lsl #16
dly_lp:
    subs w8, w8, #1
    b.ne dly_lp
    b key_loop
"""
