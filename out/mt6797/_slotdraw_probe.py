import sys, pathlib, struct
sys.path.insert(0, "."); sys.path.insert(0, "out/mt6797")
import unicorn.arm_const as ac
from unicorn import UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED, UC_HOOK_MEM_FETCH_UNMAPPED
import emu_slotmenu_png as em
from emu_menu3 import write_png
from core.profile_loader import load_profile
from core.arm32_mirror import Arm32MirrorConfig

cfg = Arm32MirrorConfig.from_profile(load_profile(pathlib.Path("profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml")))
stock = pathlib.Path("C:/Users/Administrator/Desktop/杂牌mt6797/GeekFlashTool_Readback_20270102112830399/lk.img").read_bytes()
image = pathlib.Path("out/mt6797/lk-banner-v2.img").read_bytes()
sltx = pathlib.Path("out/mt6797/slot/slot_universal_armv7.sltx").read_bytes()
r = em.SlotRun(cfg, stock, image, sltx, b"\x00" * 32)
uc = r.uc

# --- hand-built L1ApiTable (A32, uintptr_t = 4 B, 26 entries) ---
STUB0 = cfg.funcs["mtk_detect_key"] & ~1        # movs r0,#0 ; bx lr  (thumb)
STUB1 = 0x47001000                              # patched per tick: movs r0,#1 ; bx lr
STUB_BX = cfg.funcs["fastboot_init"] & ~1       # any 'bx lr'-ish stub address (placed earlier)
uc.mem_map(0x47001000, 0x1000)
uc.mem_write(0x47001000, bytes.fromhex("01207047"))  # movs r0,#1 ; bx lr (thumb)

tbl = cfg.api_tbl_va
words = [0] * 26
words[0] = 0x31414B4C            # magic "LKA1"
words[1] = STUB0 | 1             # info
words[5] = 0                     # gd_ptr = 0 -> SLOT_FB_W/H geometry injection path
words[6] = cfg.fb_va_ptr         # fbbase_ptr
words[7] = STUB0 | 1             # disp_update
words[9] = STUB0 | 1             # key_pressed (patched per phase)
words[19] = cfg.ui_state_va      # ui_state
words[20] = cfg.data.get("wdt_base", 0)  # wdt_base (data addr from soc profile)
uc.mem_write(tbl, struct.pack("<26I", *words))

ui = bytearray(64); struct.pack_into("<I", ui, 0x1C, 0); struct.pack_into("<I", ui, 0x34, 0x01)
uc.mem_write(cfg.ui_state_va, bytes(ui))
uc.mem_write(cfg.sltx_va, sltx[32:])
entry_off = struct.unpack_from("<I", sltx, 0x10)[0]
entry = cfg.sltx_va + entry_off
print(f"entry={entry:#x}")

def call(event, arg=0):
    uc.reg_write(ac.UC_ARM_REG_R0, 0)
    uc.reg_write(ac.UC_ARM_REG_R1, 0)
    uc.reg_write(ac.UC_ARM_REG_R2, tbl)
    uc.reg_write(ac.UC_ARM_REG_R3, event)
    uc.reg_write(ac.UC_ARM_REG_R12, arg)   # arg = r4 in AAPCS? slot_entry(base,len,api,event,arg): arg in r4? -- 5th arg = stack
    sp = 0x47000000 - 0x300
    uc.mem_write(sp, struct.pack("<I", arg))
    uc.reg_write(ac.UC_ARM_REG_SP, sp)
    uc.reg_write(ac.UC_ARM_REG_LR, 0x46E00000)
    uc.emu_start(entry, 0x46E00000, count=80_000_000)

def fault(uc, a, addr, s, v, ud):
    print(f"FAULT type={a} addr={addr:#010x} pc={uc.reg_read(ac.UC_ARM_REG_PC):#010x}")
    return False
uc.hook_add(UC_HOOK_MEM_READ_UNMAPPED, fault); uc.hook_add(UC_HOOK_MEM_WRITE_UNMAPPED, fault); uc.hook_add(UC_HOOK_MEM_FETCH_UNMAPPED, fault)

call(2)   # EVT_FASTBOOT_LOGO
fb = bytes(uc.mem_read(em.FB_BASE, cfg.fb_stride_px * cfg.fb_height * 4))
lit = sum(1 for i in range(0, len(fb), 4) if fb[i] or fb[i+1] or fb[i+2])
print("after LOGO: lit px =", lit, "/", cfg.fb_stride_px * cfg.fb_height)
open("out/mt6797/_fb_logo.bin", "wb").write(fb)

# key tick: press VolUp (key_pressed(1)=1), then release
uc.mem_write(tbl + 0x24, struct.pack("<I", STUB1 | 1))
call(3)   # EVT_FASTBOOT_TICK (press)
uc.mem_write(tbl + 0x24, struct.pack("<I", STUB0 | 1))
call(3)   # release
call(3)   # stable
fb2 = bytes(uc.mem_read(em.FB_BASE, cfg.fb_stride_px * cfg.fb_height * 4))
print("after TICK: sel =", struct.unpack_from("<I", bytes(uc.mem_read(cfg.ui_state_va, 64)), 4)[0],
      " frame changed:", fb2 != fb)
open("out/mt6797/_fb_tick.bin", "wb").write(fb2)
