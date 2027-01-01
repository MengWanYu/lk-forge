# 交接文档：slot_c 主线迁移（Z8 切 C 路线）

> 交接时间：2027-01-01 22:16 · 分支 `main` · 基线提交 `802924d`（已推送）
> 本文档为临时交接文件，接手后可删除。

## 一、背景与目标

用户决定把 Z8 主线从 Python 直发 ARM64 汇编（`core/fbui_ambient.py` → Keystone）切换到
`slot_c/` 单源 C11 路线，让 Z8 用上已实现的 60FPS 过渡动画（动画只在 C 路线
`slot_c/include/ambient_fbui.h` 里，Python 主线没有），并统一三端（Z8/Y7s/Ace 5 Ultra）。

**版本规则（用户明令）**：一切迭代留在 2.5.x 小版本；大版本跃升需用户批准。当前不发版。

## 二、已完成（本轮，未提交的工作区改动）

### 1. 品牌栏（已提交 `802924d` 并推送，已刷真机验证）
- `core/buildinfo.py`：确定性版本/日期/维护者（env 可覆盖）
- Classic ABL 底栏：Row A = `[logo] LK-Forge字标(青) v2.5.2 - 2027-01-01(青) Designed by MengWanYu.(白)`；
  Row B = `Forge your MediaTek LK. :)(琥珀#FFD54F)  Built by <维护者>.(白)`
- Ambient 签名：🐙左置 + `Designed by MengWanYu · v2.5.2 · 2027-01-01 · Built by X.`
- profiles `[device] maintainer` 字段；`slot_ctl install-fbui` 全链路接线；parity 测试重钉
- Z8 真机（`10AE4Y0MDE000BL`）已刷入验证 OK

### 2. C 迁移（工作区未提交，`git status` 可见全部改动）
- **cm-1 差距分析**：完成。Z8 缺口 = ①完整 EVT_FASTBOOT_BOOT staging（mblock+VMM+AVB
  预载钩子）②常驻 UEFI 启动（menu item 3）③槽位切换 ④崩溃取证详情页 ⑤工具菜单重试重置
- **cm-2 品牌栏移植进 C**：完成。`abl_fbui.h` 新底栏（ABL_VERSION_LINE/ABL_BUILT_BY/
  ABL_TAGLINE 宏，`-D` 注入）；`ambient_fbui.h` 签名🐙左置+尾巴（AMB_SIG_TAIL 宏）。
  双架构构建+模拟器 PASS（arm64 57.8KB/88.1%，armv7 65.3KB/99.7%）
- **cm-3 fb_boot 全链路 C 移植**：代码写完，卡在模拟器最后一关（见下）
  - 新文件 `slot_c/include/fb_boot.h`：`fb_boot_handle()`（Android staging：mblock→VMM→
    miniheap 头镜像→零填充→合成 AVB0/AVBf→boot_a/b/boot RAM bdev 钩子(+0x68/+0x70)→
    AvbOps->get_preloaded_partition 钩子(+0x20)；EFI 路径：隔离 staging→EFI1 mailbox→
    常驻 UEFI 启动）+ `fb_boot_uefi_launch()`（RAWBOOT-UEFI 头校验→DTB→整包读→
    mblock/vmm→decompress_kernel→boot_jump，逐行对照 `core/fbui_pro_parts/uefi_boot.py`）
  - `slot_universal.c`：EVT_FASTBOOT_BOOT 挂 fb_boot_handle（`#if LK_FORGE_FB_BOOT_SYMS`）
  - `ambient_fbui.h`：`amb_execute_action` case 1（UEFI 菜单）接 `fb_boot_uefi_launch`
    （前向声明在 amb_execute_action 之前）
  - `build_slot_c.py`：新增 `--profile`；`profile_defines()` 注入品牌宏 + 18 个
    `LK_SYM_*` 符号（fail-closed：缺任一符号走 demo 路径）；缓存键含 extra_defines；
    模拟器新增 fb_mode（符号桩 7 个、bdev 结构体池、RAWBOOT-UEFI 测试镜像、
    staging/AVBf/RW记录/钩子断言、EFI mailbox+boot_jump 断言）

## 三、当前卡点（接手人从这里开始）

**命令**：`python slot_c\build_slot_c.py --arch arm64 --profile profiles\z8-v24-public.toml`
**现象**：编译 OK（60,876 B），模拟器 Android staging 路径 UC_ERR_READ_UNMAPPED，
fault PC=0x89c（miniheap 镜像循环 `ldrb w11,[x10,x8]`，x10=memalign结果-0x10）

**已排除**：
1. ~~magic 常量错~~ —— 已修：`fb_boot.h` 里 "OID!" 的 LE32 是 **0x2144494F**（我最初写成
   0x21444F49，两处都已改正）。修完后 magic 检查通过，故障点前移到 miniheap 循环
2. 二进制与反汇编一致（out/bin sha256[:16]=a3c9764b764f8e70 与缓存一致）
3. 内存镜像正确（DL 处 `ANDROID!`，ARGS=(0x10088000, 4096)）
4. `fb_read_le32`（被 outline 到 0xc060 OUTLINED_FUNCTION_22）反汇编验证正确
5. begin==end 的 UC_HOOK_CODE 在高地址（0xFFFF...）可用 —— `verify/_hook_probe.py` 验证过

**关键证据链**（LK_FORGE_EMU_DEBUG=1 环境变量打开调试输出）：
- vmm 桩（0xFFFF00008006A014）**确认触发**（否则过不了 0x858 的 cbnz）
- miniheap 的 SYM memalign 调用（blr x8 → 0xFFFF00008006B5A4，见 0x864-0x878）疑似
  **未触发**：若未触发，x0 保持 w0=16 → x10=0 → 读 [0x0+i] → 正是观测到的 unmapped
- mblock 桩是否触发未直接确认（未触发时 x0=alloc_size≠0 也能过 null 检查，无法区分）

**最可疑方向（按优先级）**：
1. `build_slot_c.py` 里 sym_hook 注册（搜 `for _sa in sym_stub.values()`）——为什么 vmm
   的桩触发而 memalign 的不触发？检查 `sym_stub` dict 实际内容、hook_add 参数、
   Unicorn 版本对同页多 hook（memalign/free 同页 0xFFFF00008006B000）的行为
2. 在 sym_hook 里加打印（已有 LK_FORGE_EMU_DEBUG 门控）逐个确认 7 个桩的命中情况
3. 检查 `fb_mode` 初始化块里 `mu.mem_write(addr, ret_insn)` 是否对 memalign 地址生效
4. 若桩机制实在不行，备选方案：不用 hook，直接在符号地址写真实的小汇编桩
   （如 memalign 桩 = `mov x0, #固定地址; ret`），行为验证改为读内存断言

**修好后的验收断言已写好**（fb_mode 分支）：staged 字节、AVBf/AVB0 页脚、RW 记录
三元组、3 个 bdev 钩子、AvbOps 钩子、EFI mailbox "EFI1"+版本+pa+size、boot_jump 落点
(kernel_pa, dtb_pa)、kernel magic 0x01000701、DTB magic。

## 四、剩余路线图（按顺序）

1. **修上述桩问题** → arm64 fb_mode 模拟器全绿
2. **cm-3 剩余缺口**（都在 C 侧，参考 Python 实现）：
   - 槽位切换 modal + POLICY active_slot 写回（Python: `menu_ui.py` FBUI:SLOT_SWITCH_*，
     C 参考 `amb_draw_modal_*` 已有弹窗框架）
   - 崩溃取证详情页（Python: crash forensics detail；C 已有 crash summary + REMOTE expdb 读）
   - 工具菜单"重置重试次数"（C 已有 REMOTE_CMD_RESET_AB_RETRY 逻辑，只差接进 UI）
   - Classic DebugLog 面板（若 abl_fbui.h 缺）
3. **cm-4**：Z8 C 模块 Unicorn ARM64 全事件验证（含动画——参考 `emu_arm32_y7s.py` 的
   `_an_tick/_an_settle` 动画测试写 ARM64 版，或扩展 build_slot_c.py 的 emu）
4. **cm-5**：`scripts/slot_ctl.py` `install-fbui --style ambient` 切到 C 产物
   （调 `slot_c/build_slot_c.py --profile`，AMBA 资产包流程不变）
5. **cm-6**：`verify/run_all.py` 加 C 路线 gate
6. **cm-7**：Z8 真机刷入验证（设备通常在 `10AE4Y0MDE000BL`；fastboot 在 PATH，
  `slot_ctl` 用法：`python scripts\slot_ctl.py --serial 10AE4Y0MDE000BL install-fbui --style ambient`）

## 五、注意事项

- **ARMv7 余量仅 0.2%**（65,328/65,536 B）：Z8 专属代码必须继续用
  `#if defined(LK_FORGE_FB_BOOT_SYMS)` 门控（只在 arm64 + profile 齐全时定义）
- 符号注入是**编译期**的（-DLK_SYM_*），镜像 L0/L1 无需改动——这是刻意设计，
  避免动冻结镜像
- `slot_c\out\` 下有构建产物；编译缓存 `out/cache/slot_c/`（gitignored）
- 调试开关：`$env:LK_FORGE_EMU_DEBUG="1"` 打开 [STEP]/[TRACE]/[FAULT]/[SYM] 输出
  （step_hook 会刷屏，定位完可删）
- `verify/_hook_probe.py`、`verify/_footer_previews/` 是调试/预览临时文件，可删
- 网络：git push 需代理 `git -c http.proxy=http://127.0.0.1:17892 push origin main`
- 用户要求：新 UI 文案注意国际化；Figma 资源规范命名；**别乱回别人 PR/Issue**
  （用户怕说错话，回复前先给用户过目）
- Todo 状态：cm-1/cm-2 完成，cm-3 进行中，cm-4~cm-7 待做

## 六、关键文件索引

| 文件 | 作用 |
|---|---|
| `slot_c/include/fb_boot.h` | 本轮新写：fb_boot staging + UEFI launch（C 移植核心） |
| `slot_c/include/ambient_fbui.h` | C 版现代主题（含全部动画）；本轮改了签名+UEFI 菜单挂接 |
| `slot_c/include/abl_fbui.h` | C 版经典主题；本轮改了品牌底栏 |
| `slot_c/src/slot_universal.c` | 单源入口；本轮挂了 fb_boot |
| `slot_c/build_slot_c.py` | 编译+模拟器；本轮加了 --profile/fb_mode/符号桩 |
| `core/fbui_pro_parts/fb_boot.py` | Python 原版 staging（移植对照基准，勿删） |
| `core/fbui_pro_parts/uefi_boot.py` | Python 原版 UEFI launch（对照基准） |
| `core/fbui_pro_parts/symbols.py` | 18 符号表 + Z8_OS5_SYMBOLS 基准值 |
| `verify/emu_fbboot_avb.py` | Python 版 staging 模拟器（fb_mode 断言参考） |
