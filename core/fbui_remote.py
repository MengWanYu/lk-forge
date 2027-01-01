#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core/fbui_remote.py -- shared EVT_REMOTE_CMD handler assembly for Python slots."""
from __future__ import annotations

from core.fbui_pro_parts.symbols import (
    API_BIO_CLOSE,
    API_BIO_OPEN,
    API_BIO_READ,
    API_BIO_WRITE,
    API_INFO,
    API_UI_STATE,
)

REMOTE_CMD_PING = 1
REMOTE_CMD_RESET_AB_RETRY = 2
REMOTE_CMD_STATUS = 3
REMOTE_CMD_UI_STATE = 4
REMOTE_CMD_EXPDB_BASE = 0x100
EXPDB_PAGE_SIZE = 64


def emit_remote_command_handler(
    *,
    expdb_ring_off: int = 0x7E00000,
    expdb_ring_size: int = 0x200000,
    ui_ok_msg: str = "UI:CLASSIC_OK",
) -> str:
    """Emit evt_remote_cmd (w3=7) for pro/ambient slot modules.

    The entry dispatcher sets x19 = L1 API table and x28 = command argument.
    Commands: 1 PING, 2 RESET_AB_RETRY (misc@0x800 BCAB), 3 STATUS,
    4 UI_STATE, >=0x100 expdb 64 B paging (profile-configurable ring).
    """
    if expdb_ring_off < 0 or expdb_ring_size <= 0 or expdb_ring_size % EXPDB_PAGE_SIZE:
        raise ValueError("invalid expdb ring geometry")
    max_pages = expdb_ring_size // EXPDB_PAGE_SIZE
    return f"""
evt_remote_cmd:
    sub sp, sp, #0x100
    mov w10, w28
    cmp w10, #{REMOTE_CMD_PING}
    b.eq rc_ping
    cmp w10, #{REMOTE_CMD_RESET_AB_RETRY}
    b.eq rc_reset
    cmp w10, #{REMOTE_CMD_STATUS}
    b.eq rc_status
    cmp w10, #{REMOTE_CMD_UI_STATE}
    b.eq rc_ui
    cmp w10, #{REMOTE_CMD_EXPDB_BASE}
    b.hs rc_expdb
    b rc_fail
rc_ping:
    adr x0, rc_s_pong
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_fail
    blr x9
    b rc_ok
rc_status:
    adr x0, rc_s_status
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_fail
    blr x9
    b rc_ok
rc_ui:
    ldr x8, [x19, #{API_UI_STATE}]
    cbz x8, rc_ui_none
    ldr w8, [x8, #0x1C]
    cbz w8, rc_ui_none
    adr x0, rc_s_ui_ok
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_fail
    blr x9
    b rc_ok
rc_ui_none:
    adr x0, rc_s_ui_none
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_fail
    blr x9
    b rc_ok
rc_reset:
    adr x0, rc_s_misc
    ldr x9, [x19, #{API_BIO_OPEN}]
    cbz x9, rc_fail
    blr x9
    cbz x0, rc_fail
    mov x20, x0
    mov x0, x20
    add x1, sp, #0x40
    mov x2, #0x800
    mov x3, #32
    ldr x9, [x19, #{API_BIO_READ}]
    cbz x9, rc_reset_close_fail
    blr x9
    cmp x0, #32
    b.ne rc_reset_close_fail
    ldr w8, [sp, #0x44]
    movz w9, #0x4342
    movk w9, #0x4241, lsl #16
    cmp w8, w9
    b.eq rc_reset_magic_ok
    movz w9, #0x4200
    movk w9, #0x4143, lsl #16
    cmp w8, w9
    b.eq rc_reset_magic_ok
    movz w9, #0x4300
    movk w9, #0x4241, lsl #16
    cmp w8, w9
    b.ne rc_reset_close_fail
rc_reset_magic_ok:
    add x0, sp, #0x40
    mov w1, #28
    bl crc32_ieee
    ldr w8, [sp, #0x5C]
    cmp w0, w8
    b.ne rc_reset_close_fail
    ldrb w8, [sp, #0x4C]
    bic w8, w8, #0x70
    orr w8, w8, #0x70
    strb w8, [sp, #0x4C]
    ldrb w8, [sp, #0x4E]
    bic w8, w8, #0x70
    orr w8, w8, #0x70
    strb w8, [sp, #0x4E]
    add x0, sp, #0x40
    mov w1, #28
    bl crc32_ieee
    str w0, [sp, #0x5C]
    mov x0, x20
    add x1, sp, #0x40
    mov x2, #0x800
    mov x3, #32
    ldr x9, [x19, #{API_BIO_WRITE}]
    cbz x9, rc_reset_close_fail
    blr x9
    mov x21, x0
    mov x0, x20
    ldr x9, [x19, #{API_BIO_CLOSE}]
    cbz x9, rc_reset_after_close
    blr x9
rc_reset_after_close:
    cmp x21, #32
    b.ne rc_fail
    adr x0, rc_s_retry_ok
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_ok
    blr x9
    b rc_ok
rc_reset_close_fail:
    mov x0, x20
    ldr x9, [x19, #{API_BIO_CLOSE}]
    cbz x9, rc_fail
    blr x9
    b rc_fail
rc_expdb:
    sub w22, w10, #{REMOTE_CMD_EXPDB_BASE}
    movz w8, #{max_pages}
    cmp w22, w8
    b.hs rc_fail
    adr x0, rc_s_expdb
    ldr x9, [x19, #{API_BIO_OPEN}]
    cbz x9, rc_fail
    blr x9
    cbz x0, rc_fail
    mov x20, x0
    mov w8, #{EXPDB_PAGE_SIZE}
    mul w22, w22, w8
    movz x2, #{(expdb_ring_off & 0xFFFF)}
    movk x2, #{(expdb_ring_off >> 16) & 0xFFFF}, lsl #16
    movk x2, #{(expdb_ring_off >> 32) & 0xFFFF}, lsl #32
    add x2, x2, x22
    mov x0, x20
    add x1, sp, #0x40
    mov w3, #{EXPDB_PAGE_SIZE}
    ldr x9, [x19, #{API_BIO_READ}]
    cbz x9, rc_expdb_close_fail
    blr x9
    mov x21, x0
    mov x0, x20
    ldr x9, [x19, #{API_BIO_CLOSE}]
    cbz x9, rc_expdb_after_close
    blr x9
rc_expdb_after_close:
    cmp x21, #0
    b.le rc_fail
    cmp x21, #{EXPDB_PAGE_SIZE}
    b.gt rc_fail
    mov x8, #0
    add x10, sp, #0x40
    add x11, sp, #0x80
rc_exp_loop:
    cmp x8, x21
    b.hs rc_exp_done
    ldrb w9, [x10, x8]
    cmp w9, #32
    b.lo rc_exp_dot
    cmp w9, #127
    b.lo rc_exp_keep
rc_exp_dot:
    mov w9, #0x2E
rc_exp_keep:
    strb w9, [x11, x8]
    add x8, x8, #1
    b rc_exp_loop
rc_exp_done:
    strb wzr, [x11, x21]
    mov x0, x11
    ldr x9, [x19, #{API_INFO}]
    cbz x9, rc_ok
    blr x9
    b rc_ok
rc_expdb_close_fail:
    mov x0, x20
    ldr x9, [x19, #{API_BIO_CLOSE}]
    cbz x9, rc_fail
    blr x9
    b rc_fail
rc_ok:
    mov w0, #1
    b rc_done
rc_fail:
    mov w0, #0
rc_done:
    add sp, sp, #0x100
    b epilogue
    .balign 4
rc_s_pong: .asciz "REMOTE:PONG_A64"
rc_s_status: .asciz "REMOTE:STATUS_A64"
rc_s_ui_ok: .asciz "{ui_ok_msg}"
rc_s_ui_none: .asciz "UI:NONE"
rc_s_misc: .asciz "misc"
rc_s_expdb: .asciz "expdb"
rc_s_retry_ok: .asciz "TOOL:RETRY_RESET_OK"
    .balign 4
"""
