"""Minimal probe: does UC_HOOK_CODE with begin==end fire on a blr target?"""
import struct

from keystone import KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN, Ks
from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm64_const import UC_ARM64_REG_X0

ks = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN)
TARGET = 0xFFFF000080001000
# movz x9, #0x1000; movk x9, #0x8000, lsl 16; movk x9, #0xffff, lsl 48;
# mov x0, #0x42; blr x9; mov w0, #1; ret
src = """
movz x9, #0x1000
movk x9, #0x8000, lsl #16
movk x9, #0xffff, lsl #48
mov x0, #0x42
blr x9
mov w0, #1
ret
"""
code, _ = ks.asm(src, 0)
BASE = 0x10000000
SENT = 0x10080000
mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
mu.mem_map(BASE, 0x10000)
mu.mem_map(SENT, 0x1000)
mu.mem_map(TARGET & ~0xFFF, 0x1000)
mu.mem_write(BASE, bytes(code))
mu.mem_write(TARGET, struct.pack("<I", 0xD65F03C0))  # ret

hits = []


def hook(uc, addr, size, ud):
    hits.append(addr)
    uc.reg_write(UC_ARM64_REG_X0, 0x99)


mu.hook_add(UC_HOOK_CODE, hook, begin=TARGET, end=TARGET)
mu.emu_start(BASE, SENT, count=100)
print("hits:", [hex(h) for h in hits])
print("x0:", mu.reg_read(UC_ARM64_REG_X0))
