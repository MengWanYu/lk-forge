# BUILD-20270102-V2 · MT6797 自绘控制台模式 + 第一颗 ARMv7 候选镜像

> 单号：**BUILD-20270102-V2** · 角色：镜像/固件工程师（**离线**，零设备动作，未联网）
> 输入（只读，仓外）：`GeekFlashTool_Readback_20270102112830399/lk.img`
> sha256 `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af`，`1,048,576 B`【离线验证】
> 只读引用：`AGENTS.md`、`docs/HOW-IT-WORKS.md`、`docs/SLOT-C-GUIDE.md`、
> `docs/RE-20270102-mt6797-lk-coords.md`（下称 coords-re）、`docs/RE-20270102-mt6797-display-path.md`（下称 disp-re）、
> `docs/BUILD-20270102-mt6797-first-image.md`（上一轮，下称 build-v1）、`logs/INTAKE-20270102-mt6797.md`（下称 intake）
>
> 标注口径：**【离线验证】**＝本轮命令/镜像字节/反汇编/Unicorn 输出直接支撑；**【源码】**＝上游源码或公开格式定义可查、本件未逐字节证实；
> **【推测】**＝无执行输出，只有推理；**UNKNOWN**＝本轮拿不到证据（见末尾 `## UNKNOWN`）。
> 关于文件名带日期：`AGENTS.md` §4 要求不新建带日期的一次性文档；本文件是派活单**指定路径**的交付物（用户口径优先于仓规）。

---

## 0 一句话结论

**控制台模式已按「换一组必需项」的方式加进去（默认 `cfb` 不变、`selfdraw` 缺一即拒），并用它构建出本机第一颗候选镜像：
`out/mt6797/lk-safe.img` sha256 `4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89`（1,048,576 B）。
差异闸门 `outside=0 stale=0` PASS，负控制真红（`outside=1 stale=1`），`PUBLIC-GUARD: PASS`。**

自绘控制台（`cls`/`putc`/`puts` + 自带 8×16 字模）**已进镜像并在 Unicorn 里逐像素跑通**（T1..T11 全 PASS，写点全程不出
`fb`/`mirror`/`栈` 三个区间）。它目前**没有接到任何开机事件上**——本颗镜像 `policy_flags=0`，开机行为与 stock 一致，
屏幕上不会多出东西。这是有意的：第一颗候选镜像的验收标准是"字节可反解"，不是"UI 能画"。

**闸门绿 ≠ 能上机。** 本报告不含任何"可以刷"的判断，理由见 §9。

---

## 1 判据对照（你会自己复跑的那 5 条）

| # | 判据 | 现状 | 证据位置 |
|---|---|---|---|
| 1 | `sha256sum out/mt6797/lk-safe.img` 与报告一致 | **PASS** `4fc41af5…38ae89`，1,048,576 B | §5.1 |
| 2 | 反解：产物 vs stock，差异集合 == 声明集合 | **PASS** `total=7340 outside=0 stale=0` | §6 [A]、§5.2 |
| 3 | `diff_gate` PASS + 负控制真红（原始输出） | **PASS**（A 绿 / B `outside=1 stale=1` 真红 / C 再绿） | §6 [A][B][C] |
| 4 | `check_public` PASS；`git status` 无未列出改动 | **PASS**；已跟踪文件只动 `core/arm32_mirror.py`（+508/−26） | §6 [D]、§7 |
| 5 | `cfb` 模式不被破坏（y7s profile 空跑配置校验） | **PASS**，且 y7s 镜像字节 **逐字节不变**（A/B 双跑同 sha） | §3.4、§8 [A] |

---

## 2 改动边界

### 2.1 允许改的四处，实际用了两处

| 路径 | 派活单允许 | 实际 | 说明 |
|---|---|---|---|
| `core/arm32_mirror.py` | 改 | **改了 +508 / −26 行** | 唯一改动的既有文件，内容见 §2.3 |
| `build/build_arm32_lk.py` | 仅"确实必须时" | **未改（0 行）** | 见 §2.4 的理由 |
| `profiles/devices/generic/mt6797-wuxga/**` | 改 | 只改 `fw/lk-stock-a4366a80.toml` | 填 `[mirror]` + 5 个符号，见 §2.5 |
| `profiles/soc/mt6797.toml` | 改 | **未改（0 行）** | `wdt_base` 上一轮已填且本单仍用它，无需变更 |
| `verify/**` | **不许改** | **未改（0 行）** | `git status` 里 `verify/`、`build/`、`scripts/`、`slot_c/` 全空 |

### 2.2 新增的交付/证据文件（全在 `out/`，`out/` 被 `.gitignore` 与 `check_public.py` 的 `PRUNE_DIRS` 双重排除）

```
out/mt6797/lk-safe.img              1,048,576 B   产物
out/mt6797/declared.tsv            7 段声明       产物
out/mt6797/emu_console_selfdraw.py  Unicorn 逐像素验证脚本（T1..T11）
out/mt6797/config_failclosed_checks.py  配置层向后兼容 + fail-closed 负控制
out/mt6797/{build,emu_console,config_checks,gate_A,gate_B,gate_C,check_public}.log  原始输出留档
```

### 2.3 `core/arm32_mirror.py` 改了什么（逐项）

| # | 位置 | 改动 | 服务的目标 |
|---|---|---|---|
| 1 | 符号表区（原 80-120 行） | `REQUIRED_FUNC_SYMS`/`REQUIRED_DATA_SYMS` 拆成**基座集**（两种模式都要）+ `CONSOLE_FUNC_SYMS`/`CONSOLE_DATA_SYMS`/`LOG_BUF_FUNC_SYMS`；新增 `required_symbol_sets(console, log_buf)`，未知模式直接抛错 | 让"换一组必需项"是**换**不是**减**：任何未知/拼错的模式都不可能被当成"什么都不要求" |
| 2 | 新常量 | `MIRROR_CONSOLE_MODES`、`MIRROR_LOG_BUF_MODES`、`SELFDRAW_FORMATS`、`MIRROR_OFF_CONSOLE_CTX=0x4700`、`CONSOLE_CTX_MAGIC_U32`（`"LFC1"`）、`CONSOLE_CTX_SIZE=36`、`CONSOLE_VTABLE_ENTRIES=5`、`CONSOLE_COLOR_FG/BG` | 声明式常量集中在一处，profile 与代码不会各说各话 |
| 3 | `Arm32MirrorConfig` | 新增 8 个字段（`console_mode`/`log_buf_mode`/`fb_va_ptr`/`fb_stride_px`/`fb_width`/`fb_height`/`fb_format`/`cache_clean`）+ `console_ctx_va` 属性。**全部带默认值且默认值描述历史 cfb 行为** | 旧 profile 不改也能构；新字段不会变成"隐式要求" |
| 4 | `from_profile()` | 解析并校验 `[mirror]`：模式白名单、`selfdraw` 四个标量缺一即拒、格式白名单、几何下限（<8×16 拒）、`stride_px < width` 拒、帧字节上界拒、`[mirror]` 里出现地址键（`fb_va_ptr`/`cache_clean`）拒、`cfb` 下出现 selfdraw 标量拒 | **不许静默放行**：每条拒绝都有独立负控制（§8 [C]） |
| 5 | `from_profile()` 符号解析 | 两个解析循环从固定元组改为 `req_func_syms`/`req_data_syms`；`selfdraw` 额外校验 `fb_va_ptr > 0`、`cache_clean != 0` | 缺项报错信息现在会写出 `console=…/log_buf=…`，便于排错 |
| 6 | 新增 `_SELFDRAW_CONSOLE_ASM`（ARM/A32 模板，`%` 格式化） | `fn_console_probe` / `fn_console_ctx_init` / `fn_console_cls` / `fn_console_putc` / `fn_console_puts` + 自带字面量池 | §4 |
| 7 | 新增 `_selfdraw_console_asm()` / `_selfdraw_font_asm()` / `_selfdraw_vtable_asm()` | 渲染上述代码块、1520 B 字模、5 项自述入口表；`cfb` 时全部返回 `""` | 保证 cfb 输出**逐字节不变** |
| 8 | `build_arm32_mirror()` | ① 计算 console 片段；② `L1ApiTable` 的 6 个槽按模式取值（见 §3.3）；③ `[12] log_buf_ptr` 两种解析片段；④ 控制台代码块（含自带字面量池）、字模、自述表依次**追加在 blob 末尾**（不搬动既有字符串块）；⑤ 组装后**回读自述表并校验**每个入口落在 `[mirror_va, mirror_va+code_size)` 且 ARM 对齐；⑥ 校验 36 B 上下文落在 `mirror_va+0x4700` 且不压 `USB_ARGS`（`+0x46F0`）也不越 `mirror_size` | 入口坐标不是"我以为"，是**从产物字节里回读出来**的 |

**没有动的东西（明确写下来，防止误读）**：`REQUIRED` 之外的 `OPTIONAL_*` 集合、Stage-0 bootstrap stub 的任何指令、
`oem stg1` 命令族、`fn_mirror_load_slot`（POLICY/SLTX 校验）、`fn_mirror_early_boot`（smart_fbgate）、
写保护、CRC32、`mirror_size` 口径、`MIRROR_OFF_UI_STATE` 的代码上限检查。

### 2.4 为什么 `build/build_arm32_lk.py` 一行都不用改

- 它只消费 `Arm32MirrorConfig`、`build_stage0_bootstrap_stub()`、`build_arm32_mirror()` 与 profile 的 `[hooks]`/`[layout]`；
  控制台模式**全部在 mirror 内部消化**，不需要新 CLI 开关（profile 就是唯一开关，符合"声明式"）。
- 声明的 7 段全部由它原本的 `patch_bin()`/`append()` 逻辑产生，`declared.tsv` 格式未变，`diff_gate` 无需知道有新功能。
- 硬约束是"只有确实必须时"，本单**没有必须**的场合 ⇒ 0 行改动（这也是判据 4 最容易核的一条）。

### 2.5 `profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml` 改了什么

新增 `[mirror]` 段：

```toml
[mirror]
console  = "selfdraw"     # 本机没有 cfb_console（disp-re §0/§5.1：cfb/video_*/fontdata 串 0 命中）
log_buf  = "from_log_hdr" # 本机没有 get_pllk_log_buf()，用 log_hdr_ptr=0x4607F018 顶替
stride_px = 1216          # 4*ALIGN32(1200)；disp_sw_init bin@0xD0C 现算 + 日志 pitch=4864
width  = 1200             # 可见区（fb 行方向）
height = 1920             # 可见区（fb 列方向）；自证：0x8E8000 = 4864*1920
format = "eBGRA8888"      # DDP_FORMAT 0x01002002；0xAARRGGBB 小端
```

新增 5 条 `[[sym]]`（值都带取证，逐条注释写在 profile 里）：

| 符号 | 值 | 类别 | 本单怎么复核的 |
|---|---|---|---|
| `set_clr_fastboot_mode` | bin `0x11BE8` | func/thumb | 本轮 capstone 反汇编：`movw r0,#0x402c` + `orreq r1,r1,#0x2000` / `bic r1,r1,#0x2000` + 写回；成对读者 `0x46011C2C` 用 `ubfx r0,r0,#0xd,#1`【离线验证】 |
| `cache_clean` | bin `0x269A8`（ARM） | func/arm | 本轮反汇编 `add r2,r0,r1 / bic #0x3F / mcr p15,0,r0,c7,c10,1 / … / mcr p15,0,r0,c7,c10,4 / bx lr`【离线验证】 |
| `fb_va_ptr` | `0x4607F0D8` | global | coords-re + disp-re：`disp_sw_init` 写入、`0x46000DAC` 读出；本单 Unicorn 里按此读到了 fb【离线验证】 |
| `log_hdr_ptr` | `0x4607F018` | global | coords-re §9.7.2：`log_store_init` 内 `STR.W LR,[0x4607F018]`【离线验证】 |
| `g_boot_arg` | `0x4607BD50` | global | coords-re §9.7.3：`mt_boot_init` 的 `LDR R6,=(dword_4607BD50-PC)`；**名字绑定仍是【推测】**，语义风险见 §3.5 |

删除 1 条：`fbbase_ptr = 0x4607F028`。**理由（不是省事）**：它在本模式里不再是必需项，而 `core/arm32_mirror.py` 会把它
**静默忽略**——留着一个"看着有用、其实不参与构建"的地址，比删掉更容易误导下一个人。§3.3 写明 `selfdraw` 下
`L1ApiTable[6]` 改由 `fb_va_ptr` 派生（同一个 fb 基址字，不再引入第二个来源）。

---

## 3 控制台模式设计（fail-closed 语义）

### 3.1 两组必需项（"换组"，不是"放宽"）

| 项 | `console = "cfb"`（默认） | `console = "selfdraw"` |
|---|---|---|
| 基座 func（两种模式都要，16 条） | `fastboot_info/fail/okay/register/init`、`partition_get_index/read/write`、`mt_disp_update`、`mtk_detect_key`、`mtk_arch_reset`、`mt_power_off`、`set_clr_fastboot_mode`、`current_time`、`memalign`、`arch_sync_cache_range` | 同左（**一条没减**） |
| 控制台 func | `video_putc`、`video_cls` | **`cache_clean`** |
| 基座 data（两种模式都要，4 条） | `varlist_ptr`、`log_hdr_ptr`、`g_boot_arg`、`wdt_base` | 同左（**一条没减**） |
| 控制台 data | `gd_ptr`、`fbbase_ptr`、`video_ctx` | **`fb_va_ptr`** |
| 几何/格式标量 | —（不从 `[mirror]` 读） | `stride_px`、`format`、`width`、`height`（缺一即拒） |
| 日志缓冲 func | 取决于 `log_buf`（见 §3.2） | 同左 |

合计仍是 **19 func + 7 data = 26 条**（y7s 原样），selfdraw 是 **17 + 5 = 22 条**（因为本机这 4 个符号是空集，而不是"没找到"）。

### 3.2 `log_buf`：显式声明，不许静默跳过

| `log_buf` | 必需符号 | `L1ApiTable[12]` 取值 |
|---|---|---|
| `"symbol"`（默认） | `get_pllk_log_buf` | `*log_hdr_ptr != 0` 时 `bl get_pllk_log_buf()` |
| `"from_log_hdr"` | 不需要该函数 | `*log_hdr_ptr` 本身 |

本机选 `from_log_hdr`：**用 `log_hdr_ptr = 0x4607F018` 顶替 `get_pllk_log_buf()`**。
依据 coords-re §9.7.4：全镜像"取值-返回"型 getter 扫 0 条 ⇒ 这个函数在本机大概率不存在；
而 stock `log_store_init`(bin `0x894`) 自己 `STR.W LR,[0x4607F018]`，即 `[log_hdr_ptr]` 就是 log 头 VA，与 getter 返回值同义。
**没有改动 `log_hdr_ptr` 的必需性**：两种 `log_buf` 下它都必须声明（负控制见 §8 [C] 第 13 条）。

### 3.3 L1ApiTable 各槽在 selfdraw 下的取值（含两处"派生"，这是本单最需要复核的设计决定）

| 槽 | cfb | selfdraw 本机 | 为什么 |
|---|---|---|---|
| `[5] gd_ptr` | `GraphicDevice *` 指针槽 | **0** | 本机没有 cfb 的 GD 对象。`slot_c/include/abl_fbui.h:328` 是 `if (api->gd_ptr) {…}`，**0 会走跳过分支**，是 fail-closed 的正确取值；编不出一个 `struct gd` 就不许假装有 |
| `[6] fbbase_ptr` | fb 基址字地址 | **`fb_va_ptr`（`0x4607F0D8`）** | 自绘路径与 slot 模块必须读同一个 fb 基址字。上一轮给的 `0x4607F028` 是 `videolfb` 族的 `fb_base`，**未证**它就是 OVL layer0 的 fb，拿它喂 `[6]` 会让 slot 模块画到别的缓冲区 ⇒ 本模式不用，改用已证的 fb 基址字 |
| `[11] log_hdr_ptr` | 原值 | `0x4607F018` | 不变口径 |
| `[12] log_buf_ptr` | getter 返回值 | `*log_hdr_ptr` | §3.2 |
| `[21] video_putc` | stock 符号（bit0=1） | **`fn_console_putc`（`0x46301C90`，bit0=0）** | 签名同为 `void(int ch)`，slot 侧直调不需要改 |
| `[22] video_cls` | stock 符号 | **`fn_console_cls`（`0x46301C3C`，bit0=0）** | 签名同为 `void(void)` |
| `[23] video_ctx` | `cfb_console` 状态簇 | **`mirror_va+0x4700`（`"LFC1"`，36 B）** | 我们自己的结构，字段在 §4.1 写明；不假装是 `cfb_console` 的上下文 |

⚠ 前提校验：`[21]/[22]` 给的是 **ARM 函数指针（bit0=0）**，slot 侧的直调是 `blx`，`bit0=0` 走 ARM 态——这一点由
`core/arm32_mirror.py` 里的自述表回读校验（入口必须 4 字节对齐/偶数）兜住。

### 3.4 向后兼容（这是判据 5 的正面证据，且比"配置能过"更强）

```
NEW  y7s mirror: ('7978d8c641e675921008d93da88cccc25bc5f0cd61fc1b4de65f324528c95eb6', 7116, 24576)
HEAD y7s mirror: ('7978d8c641e675921008d93da88cccc25bc5f0cd61fc1b4de65f324528c95eb6', 7116, 24576)
```

同一份 y7s profile，用**改动前的 HEAD 版 `core/arm32_mirror.py`** 与**本单改动后**各构一次 Mirror Stage-0：
**sha256、code_size（7116 B）、片长（24,576 B）三者完全相同** ⇒ `cfb` 路径是**可证字节不变**的（不是"我觉得没影响"）。
做法：`cfb` 模式下三个 console 片段全部渲染成空串，`L1ApiTable` 的 6 个字面量表达式退化成原来的 `0x{:08x}`。

配置层空跑（不构建、不写盘）见 §8 [A]；缺项/拼错负控制见 §8 [C]。

### 3.5 `g_boot_arg` 的口径（必须写清，别被读成"已证"）

`0x4607BD50` 是**地址可证**（coords-re §9.7.3 三条取值链）、**"它就叫 g_boot_arg"是【推测】**。
安全影响：mirror 只做 `ldr r1,[g_boot_arg]`（＝该地址头 4 B），本件那 4 B 实测为 0
⇒ `L1ApiTable[13] boot_reason_ptr = 0`、`fn_mirror_early_boot` 的 WDT/BT 判定直接跳过（fail-closed 方向）。
⇒ **不会**让 mirror 读到一个错的 `boot_reason`；但也**拿不到**真 boot_reason（记入 UNKNOWN U4）。

---

## 4 自绘控制台实现

### 4.1 坐标与常量（全部在 `mirror_va` 空间内）

| 项 | 值 | 备注 |
|---|---|---|
| 上下文块 `"LFC1"` | `mirror_va+0x4700`（VA `0x46304700`），36 B | `+0x00 fb_va` / `+0x04 stride_px` / `+0x08 width` / `+0x0C height` / `+0x10 cur_x` / `+0x14 cur_y` / `+0x18 fg` / `+0x1C bg` / `+0x20 magic` |
| `fn_console_probe` | `+0x1BC4`（VA `0x46301BC4`，块首） | 每次调用**运行时**读 `*fb_va_ptr`，0 即返回 0（fail-closed） |
| `fn_console_ctx_init` | `0x46301BF0`（+0x1BF0） | 只在 `fn_init_l1_api` 里被 `bl` 一次 |
| `fn_console_cls` | `0x46301C3C`（+0x1C3C） | `L1ApiTable[22]` |
| `fn_console_putc` | `0x46301C90`（+0x1C90） | `L1ApiTable[21]` |
| `fn_console_puts` | `0x46301D98`（+0x1D98） | 目前无事件调用者（见 §4.5） |
| 8×16 字模 | `0x46301DF0`（+0x1DF0），1520 B | 取自 `core/font8x16.py:FONT_8X16`；blob 内**唯一出现**（`img.count(FONT_8X16) == 1`） |
| 自述入口表 | `0x463023E0`（+0x23E0），5×4 B | blob **最后 20 B**；构建时回读并校验（§2.3 第 8 项⑤） |
| 颜色 | fg `0xFFFFFFFF`、bg `0xFF000000` | **我们的 UI 默认值**，不是设备事实 |
| 帧字节 | `1216*1920*4 = 0x8E8000` | 与 disp-re 的 `0x8E8000` 一致（自证：`4864*1920`） |

### 4.2 行为（三种原语）

- **`cls()`**：`*fb_va_ptr` 取基址 → 光标归零 → 以 `str r3,[r0],#4` 把 `stride_px*height` 个字填成 bg
  （2,334,720 个字）→ `cache_clean(fb, stride_px*height*4)`。
- **`putc(ch)`**：`'\n'`（0x0A）换行；`0x20..0x7E` 按 `FONT_8X16[(ch-0x20)*16 …]` 逐位贴 8×16 单元
  （bit7 = 最左像素，与 `font8x16.py` 的头注释一致）；其它控制字符**一律不写、不动光标**。
  每画完一个字，`cache_clean(单元首像素, stride_px*64)`（= 16 行 × 每行 `stride_px*4` B）。
  光标 `x+=8`；若 `x+8 > width` 归零；`y+=16`；若 `y >= height` **回卷到 0**（不做滚动，代码量最小且无 memmove 风险）。
- **`puts(s)`**：逐字节 `putc`；`s == NULL` 直接返回。
- **不依赖任何 stock 绘制函数**：`fill_rect_*` 一个都没调（disp-re §4.3 的"0 个 stock 绘制调用"方案原样落地）。
  唯一的 stock 调用是 **profile 声明的 `cache_clean` = `arch_clean_cache_range`(VA `0x460269A8`)**，与派活单要求一致；
  它的入口字节由本单反汇编复核，且 Unicorn 里**真跑了这 0x2C B**（§8 [B] T11）。

### 4.3 与派活单的一处偏离：写在 **A32（ARM）态**，不是 Thumb-2（必须单独说明）

派活单写的是"实现自绘控制台（**Thumb-2**，keystone 现编）"。实际实现是 **keystone 现编的 A32 指令，放进现有
`build_arm32_mirror` 的 asm 里**。理由与代价：

1. **Mirror Stage-0 整块就是 ARM 态**：`build_arm32_mirror()` 末尾是 `_asm_bytes(asm, mva, thumb=False)`，
   里面 20+ 个 `fn_*`/`adapter_*` 全是 A32，`L1ApiTable` 的历史约定是"Thumb 函数 bit0=1、ARM 函数 bit0=0"。
   在同一个 f-string 块里切 `.thumb` 需要额外处理 `BL/BLX` 互通、`CPSR.T`、字面量池对齐与 2 字节对齐的 `IT` 块边界。
2. **本单的验收是"字节可反解 + 离线跑通"**，Thumb-2 与 A32 在这两项上不产生差别；
   而多引入一层"ARM↔Thumb 互通"会在**没有任何真机证据**的前提下增加一个失败面。
3. **没有削弱任何硬约束**：仍是 keystone 现编、仍在 `mirror_size=0x6000` 与代码窗 `0x4000` 内、仍只写声明段。
4. **如果你要的是字面上的 Thumb-2**：这是一次机械移植（同语义、同入口表、同上下文布局），
   我已把它记成 UNKNOWN U1，不作为"已完成"上报。

### 4.4 大小账（"不超过 `mirror_size` 与 stub 槽限制"）

```
mirror_code = 9204 B (0x23F4)   / 代码窗上限 0x4000 (16384 B) ⇒ 余 7180 B
mirror 片长 = 0x6000 (24576 B)  （构建时按 mirror_size 补零；0x23F4 < 0x4000 < 0x6000）
stage0 stub = 184 B             / stub 槽 0xE0 (224 B) ⇒ 余 40 B
```
增量账（三个边界都是回读产物得到的）：控制台代码+池 **556 B**（`+0x1BC4..+0x1DF0`）
+ 字模 **1520 B**（`+0x1DF0..+0x23E0`）+ 自述表 **20 B**（`+0x23E0..+0x23F4`）= **2096 B**（`7108 + 2096 = 9204`，与 `code_size` 对账）。

### 4.5 目前**没有**接上事件（有意）

`policy_flags = 0`（fail-closed 全关）+ 无 SLTX 模块 ⇒ `fn_mirror_early_boot`/`fn_mirror_fastboot_hook` 都不会调
`fn_console_*`；`fn_mirror_patch_video_mute` 里的 `lit_vm_video_cls` 取 `cfg.funcs.get('video_cls', 0)` = **0** ⇒ 该 patch 跳过
（正确：否则它会把我们自己的 `cls` 打成 `movs r0,#0; bx lr`）。

要让屏上真出现字，下一颗镜像需要：开跑 `EVT_FASTBOOT_LOGO`/`EVT_BOOT_BANNER` 里的 banner（并决定是否改 `policy_flags`），
或由 SLTX 模块通过 `api->video_cls/video_putc` 调用。**本单不做**：那会改开机行为，超出"第一颗候选镜像"的范围。

---

## 5 产物与逐段改动表

### 5.1 构建输出（原文，`out/mt6797/build.log`）

```
[BUILD-ARM32] profile=lk-stock-a4366a80.toml mode=non_ab_lk2 work=lk fallback=lk2
  stock sha256 : a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
  out   sha256 : 4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89
  stub=184 B, mirror_code=9204 B, sltx=0 B, policy_flags=0x0
  wrote image  : out\mt6797\lk-safe.img
  wrote tsv    : out\mt6797\declared.tsv
```

| 产物 | sha256 | 大小 |
|---|---|---|
| `out/mt6797/lk-safe.img` | `4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89` | 1,048,576 B |
| `out/mt6797/declared.tsv` | `28d109a9b8c4b30472654441c1f6ecf41cd18a5d6e2ff4f227ab4c610b13febb` | 338 B |
| 底座 stock `lk.img` | `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af` | 1,048,576 B |

同一 profile + 同一 stock **重复构建得到同一 sha**（确定性：本轮对最终源码连跑 2 次，逐字节相同；
中途调过一次控制台块的落位，那次产物的 sha 已作废，不在本报告任何判据里）。

### 5.2 逐段改动表（`file = bin + 0x200`）

| # | name | coord | bin@ | file@ | 长度 | 原字节（前 16 B） | 新字节（前 16 B） | 变化字节 |
|---|---|---|---|---|---|---|---|---|
| 1 | `hook_fastboot_init_bl` | bin | `0x02A710` | `0x02A910` | 4 | `00f082fd` | `1ff06cf8` | 3 |
| 2 | `hook_boot_linux_bl` | bin | `0x02A6F0` | `0x02A8F0` | 4 | `fff71cfe` | `1ff07ef8` | 4 |
| 3 | `hook_stub_str_term` | bin | `0x0497EA` | `0x0499EA` | 2 | `0a5b` | `0a00` | 1 |
| 4 | `stage0_bootstrap_stub` | bin | `0x0497EC` | `0x0499EC` | 184 | `4932432d4c4b5d20534c4156455f4144`（`"I2C-LK] SLAVE_AD…"`） | `00f010b800f000b810b500f01ef80028` | 183 |
| 5 | `hook_heap_end` | bin | `0x0454B0` | `0x0456B0` | 4 | `00004046`（`0x46400000`） | `00003046`（`0x46300000`） | 1 |
| 6 | `mirror_stage0` | file | — | `0x07D000` | 9204 | 全零 | `4c4b4d30010000000060000000000000`（`"LKM0"` ver 1, size `0x6000`） | 7139 |
| 7 | `policy_page` | file | — | `0x0FC000` | 32 | 全零 | `504c4359010000000000000000000000`（`"PLCY"` ver 1, flags `0`） | 9 |
| | **合计** | | | | | | | **7340** |

第 6 段内部构成（`mirror_va=0x46300000`）：

| 区间（片内偏移） | 内容 | 来源 |
|---|---|---|
| `+0x0000..+0x000F` | `"LKM0"` 头 | 原有 |
| `+0x0010..+0x0027` | 6 条 ARM 入口向量 | 原有 |
| `+0x0028..+0x1BC4` | 原有 mirror 全部**逻辑**（CRC32、bio 适配器、`oem stg1`、POLICY/SLTX 装载校验、UI/early-boot、写保护…）+ 字面量池 + 字符串 | 逻辑未改；**但有 2 处长度变化导致其后整体平移**（见下方说明） |
| `+0x1BC4..+0x1DF0`（556 B） | **新增**：`fn_console_probe` 起 5 个函数 + 自带字面量池 | 本单 |
| `+0x1DF0..+0x23E0`（1520 B） | **新增**：`FONT_8X16` 95×16 B | 本单 |
| `+0x23E0..+0x23F4`（20 B） | **新增**：5 项自述入口表 | 本单 |
| `+0x23F4..+0x6000` | 补零（运行时是 `.bss` 型数据区） | 原有机制 |
| `+0x4000` | `UiState`（64 B） | 原有 |
| `+0x4100` | `L1ApiTable`（26×4 B） | 原有，6 个槽按 §3.3 取值 |
| `+0x4700` | **新增**：`"LFC1"` 控制台上下文 36 B | 本单 |

**`+0x0028..+0x1BC4` 那一段"逻辑未改"要说清（否则会被读成逐字节相同）**：selfdraw 构型对既有代码有**两处长度变化**，
它们会让其后所有指令的 PC 相对偏移与字面量池/字符串整体平移：

1. `fn_init_l1_api` 里新增 1 条 `bl fn_console_ctx_init`（**+4 B**）；
2. `[12] log_buf_ptr` 的解析片段在 `from_log_hdr` 下比 `symbol` 少 2 条指令（**−8 B**）。

⇒ 与"同一 profile 但关掉控制台"的构型相比，`+0x0028..` 之后的字节**不是**逐字节相同（这是**地址平移**，不是逻辑改动）。
两条硬边界我用**回读产物**确认，不靠推断：字模恰好在 `+0x1DF0`（`img.count(FONT_8X16) == 1`，且偏移与 `0x1BC4+0x22C` 自洽）、
自述表恰好在 `+0x23E0`（`meta['selfdraw']['vtable']`，构建时还校验了每一项落在 `[mirror_va, +code_size)` 且 4 字节对齐）。
`cfb` 构型本身是**可证逐字节不变**的（§3.4 的 HEAD/新双跑同 sha），本单没有让既有设备的镜像产生任何差异。

---

## 6 闸门原始输出（4 段；只把绝对路径替换成 `<读回件目录>`，数字/判定逐字未改）

### [A] 正控制：原 `declared.tsv` → PASS

```
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-safe.img (1048576 B)
DECLARED out/mt6797/declared.tsv (7 intervals)
DIFF     total=7340 outside=0 stale=0
  OK    hook_fastboot_init_bl        changed=    3 / span=    4
  OK    hook_boot_linux_bl           changed=    4 / span=    4
  OK    hook_stub_str_term           changed=    1 / span=    2
  OK    stage0_bootstrap_stub        changed=  183 / span=  184
  OK    hook_heap_end                changed=    1 / span=    4
  OK    mirror_stage0                changed= 7139 / span= 9204
  OK    policy_page                  changed=    9 / span=   32
VERDICT: PASS
EXIT=0
```

### [B] 负控制：把一行改成覆盖**未改动**区间 → 真红

`declared.tsv` 第 3 行 `hook_stub_str_term  patch  bin  0x497ea  0x497ec` 改成
`hook_negctl_untouched  patch  bin  0x30000  0x30004`（`0x30000` 这一带本单**一个字节都没动**）：

```
--- declared.tsv (只改这一行) ---
name	kind	coord	start	end
hook_fastboot_init_bl	patch	bin	0x2a710	0x2a714
hook_boot_linux_bl	patch	bin	0x2a6f0	0x2a6f4
hook_negctl_untouched	patch	bin	0x30000	0x30004
stage0_bootstrap_stub	patch	bin	0x497ec	0x498a4
hook_heap_end	patch	bin	0x454b0	0x454b4
mirror_stage0	tail	file	0x7d000	0x7f3f4
policy_page	tail	file	0xfc000	0xfc020
--- diff_gate ---
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-safe.img (1048576 B)
DECLARED out/mt6797/declared.tsv (7 intervals)
DIFF     total=7340 outside=1 stale=1
  OK    hook_fastboot_init_bl        changed=    3 / span=    4
  OK    hook_boot_linux_bl           changed=    4 / span=    4
  STALE  hook_negctl_untouched        changed=    0 / span=    4
  OK    stage0_bootstrap_stub        changed=  183 / span=  184
  OK    hook_heap_end                changed=    1 / span=    4
  OK    mirror_stage0                changed= 7139 / span= 9204
  OK    policy_page                  changed=    9 / span=   32
FAIL outside-union diffs (1): 0x499EB
VERDICT: FAIL
EXIT=1
```

两个方向同时咬住：**G1** 抓出 `0x499EB` 落在声明之外（就是第 3 段原本要改的那 1 B），**G2** 判新声明 `stale`（0 改动）。

### [C] 改回后复跑 → 再 PASS

```
--- sha256 (改回前后) ---
28d109a9b8c4b30472654441c1f6ecf41cd18a5d6e2ff4f227ab4c610b13febb *out/mt6797/declared.tsv
28d109a9b8c4b30472654441c1f6ecf41cd18a5d6e2ff4f227ab4c610b13febb *out/mt6797/declared.tsv.bak
--- diff_gate ---
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-safe.img (1048576 B)
DECLARED out/mt6797/declared.tsv (7 intervals)
DIFF     total=7340 outside=0 stale=0
  OK    hook_fastboot_init_bl        changed=    3 / span=    4
  OK    hook_boot_linux_bl           changed=    4 / span=    4
  OK    hook_stub_str_term           changed=    1 / span=    2
  OK    stage0_bootstrap_stub        changed=  183 / span=  184
  OK    hook_heap_end                changed=    1 / span=    4
  OK    mirror_stage0                changed= 7139 / span= 9204
  OK    policy_page                  changed=    9 / span=   32
VERDICT: PASS
EXIT=0
```

### [D] 公开闸门

```
$ python verify/check_public.py
check_public.py -- root: <repo>
[PASS] 1. deny-token hashes in content: clean
[PASS] 2. deny-token hashes in paths: clean
[PASS] 3. non-public addr fingerprints: clean
[PASS] 4. no private/ directory in public repo: clean
[PASS] 5. zero hardcoded old-machine paths in code/config: clean
PUBLIC-GUARD: PASS
```

---

## 7 仓状态（判据 4）

```
$ git status --porcelain
 M core/arm32_mirror.py
?? docs/BUILD-20270102-mt6797-first-image-v2.md       <- 本报告
?? docs/BUILD-20270102-mt6797-first-image.md          <- 上一轮（他人/上一单）产出，非本单
?? docs/DESIGN-20270102-mt6797-profile-checklist.md  <- 上一轮产出，非本单
?? docs/RE-20270102-mt6797-display-path.md           <- 上一轮产出，非本单
?? docs/RE-20270102-mt6797-lk-coords.md              <- 上一轮产出，非本单
?? logs/                                             <- 派活单提供的本地取证件
?? profiles/devices/generic/                         <- 上一轮建立，本单改其中 1 个 fw 文件
?? profiles/soc/mt6797.toml                          <- 上一轮建立，本单未动

$ git diff --numstat          # 已跟踪文件
508     26      core/arm32_mirror.py
$ git status --porcelain verify/ build/ scripts/ slot_c/    # 空
```

**改动归属**：本单写 `core/arm32_mirror.py`（已跟踪，+508/−26）与
`profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml`（未跟踪目录内的既有文件），加本报告。
`out/mt6797/**` 三个脚本与七个 log 全部在 gitignored 的 `out/` 下；`verify/`、`build/`、`scripts/`、`slot_c/`、
`profiles/soc/`、任何既有 profile **零改动**。

---

## 8 自绘控制台的离线**执行**证据（不是"看着像对"）

`out/mt6797/emu_console_selfdraw.py`：把**产物里的 mirror 片**映射到 `0x46300000`、把**真 stock payload** 映射到 `0x46000000`
（这样 `cache_clean` 跑的是真实的 `arch_clean_cache_range` 0x2C B，不是桩），再把 `0x7E020000` 当帧缓冲、开写钩子逐笔记录。

### 8.1 全部通过（原文）

```
profile  <repo>/profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml
image    out/mt6797/lk-safe.img (1048576 B)
mirror   va=0x46300000 file@0x7d000 size=0x6000 code=0x23f4
  console_putc      0x46301c90
  console_cls       0x46301c3c
  console_puts      0x46301d98
  console_ctx_init  0x46301bf0
  init_l1_api       0x46300244
  vtable            0x463023e0
  console_ctx       0x46304700
fb       0x7E020000 stride=1216px 1200x1920 bytes=0x8e8000
T1 L1ApiTable / console context wiring
  [PASS] api[0] magic LKA1  0x31414b4c
  [PASS] api[5] gd_ptr == 0 (no cfb GraphicDevice on this image)  0x00000000
  [PASS] api[6] fbbase_ptr == fb_va_ptr  0x4607f0d8
  [PASS] api[11] log_hdr_ptr  0x4607f018
  [PASS] api[12] log_buf_ptr == *log_hdr_ptr (from_log_hdr)  0x7e900000
  [PASS] api[21] video_putc -> fn_console_putc  0x46301c90
  [PASS] api[22] video_cls -> fn_console_cls  0x46301c3c
  [PASS] api[23] video_ctx -> LFC1 context  0x46304700
  [PASS] ctx magic LFC1  0x3143464c
  [PASS] ctx stride/width/height  1216/1200/1920
  [PASS] ctx fg/bg  0xffffffff/0xff000000
T2 fn_console_cls fills stride*height with the bg colour
  [PASS] every pixel of the declared frame == bg  2334720/2334720
  [PASS] nothing written past fb_va + stride*height*4
  [PASS] cursor reset to 0,0
  [PASS] cache_clean(fb, stride*height*4) called through the declared symbol  [('0x7e020000', '0x8e8000')]
T3 fn_console_putc('L') pixel-exact at 0,0
  [PASS] 8x16 cell matches FONT_8X16 bit order (MSB = leftmost)  0 mismatches
  [PASS] no byte outside the 8x16 cell changed  outside=0
  [PASS] cursor advanced to 8 px  x=8
  [PASS] cache_clean(cell, 16*stride*4) for the glyph cell  [('0x7e020000', '0x13000')]
T4 newline then putc('A') -> cell starts at row 16 with fb_stride_px rows
  [PASS] cursor -> 0,16  x=0 y=16
  [PASS] glyph at y=16 matches (proves stride_px row pitch)  0 mismatches
T5 control characters write nothing
  [PASS] no pixel changed for 0x00/0x07/0x09/0x0D/0x7F/0xFF
  [PASS] cursor unchanged
T6 fn_console_puts('HI') draws both glyphs
  [PASS] both glyphs drawn left to right at x=16,24
  [PASS] cursor advanced by 16 px  x=32
T7 last column wraps to column 0
  [PASS] cursor_x wrapped to 0  x=0
T8 bottom line wraps to the top
  [PASS] cursor_y wrapped to 0  y=0
T9 *fb_va_ptr == 0 -> console is a no-op
  [PASS] no framebuffer writes with a null fb base
  [PASS] no memory write outside the return-address stack  []
  [PASS] cache_clean not called with a null fb base
T10 every write stayed inside fb / mirror / stack
  [PASS] no write escaped the declared regions  0 escaped
  [PASS] putc phase produced fb writes
T11 cache path is the real stock function, not a stub
  [PASS] 0x2C B at cache_clean equal stock bytes
  [PASS] prologue bytes add r2,r0,r1  012080e0

RESULT: PASS (self-drawn console: T1..T11)
```

**这套输出能证明什么、不能证明什么**：

- 能证明：字模位序（bit7=最左）、`stride_px` 行距、颜色字、光标推进/换行/双向回卷、非可打印字符 no-op、
  `fb` 为空时 fail-closed、**写点不越界**、`cache_clean` 的 `(addr,len)` 正确、`L1ApiTable` 6 个槽真的按 §3.3 填好。
- 不能证明：真机 DDP 什么时候把这块 DRAM 扫上屏（Video Mode + cache 语义是 disp-re 的静态结论，本单零设备动作）。
- 关键局限：Unicorn 里 `*fb_va_ptr` 是我灌的 `0x7E020000`；真机这个值是 `mblock_reserve` 给的运行时值——所以**代码里没有硬编码它**。

### 8.2 配置层：向后兼容 + fail-closed 负控制（原文）

```
A) backwards compatibility (console='cfb', config validation only)
  [PASS] y7s profile validates unchanged  console=cfb log_buf=symbol
  [PASS] y7s keeps its symbol set  funcs=35 data=9
  [PASS] y7s profile has no [mirror] table (defaults apply)
B) selfdraw mode: the shipped MT6797 profile
  [PASS] mt6797 validates as selfdraw
  [PASS] selfdraw geometry comes from [mirror]  1216px 1200x1920 eBGRA8888
  [PASS] selfdraw symbols resolved  fb_va_ptr=0x4607f0d8 cache_clean=0x460269a8
  [PASS] cfb-only symbols are not required in selfdraw
  [PASS] log_buf=from_log_hdr drops get_pllk_log_buf
C) fail-closed negative controls
  [PASS] console typo 'se1fdraw' rejected  'invalid [mirror].console' in invalid [mirror].console 'se1fdraw' (want one of cfb, selfdraw)
  [PASS] log_buf typo rejected  'invalid [mirror].log_buf' in invalid [mirror].log_buf 'from_hdr' (want one of symbol, from_log_hdr)
  [PASS] selfdraw without stride_px rejected  'missing required key' in [mirror] console='selfdraw' missing required key(s): stride_px
  [PASS] selfdraw without width rejected  'missing required key' in [mirror] console='selfdraw' missing required key(s): width
  [PASS] selfdraw without format rejected  'missing required key' in [mirror] console='selfdraw' missing required key(s): format
  [PASS] unsupported format rejected  'is not implemented' in [mirror].format 'RGB565' is not implemented (supported: eBGRA8888)
  [PASS] stride_px < width rejected  'rows would overlap' in [mirror].stride_px 1024 < width 1200 (rows would overlap)
  [PASS] geometry smaller than a glyph rejected  'smaller than one 8x16' in [mirror] geometry 4x8 is smaller than one 8x16 glyph cell
  [PASS] address inside [mirror] rejected  'must be declared as a [[sym]]' in [mirror].fb_va_ptr must be declared as a [[sym]] address, not inside [mirror]
  [PASS] cfb + selfdraw scalar rejected  "only apply to console='selfdraw'" in [mirror] stride_px/format/width/height only apply to console='selfdraw'; console='cfb' would silently ignore t
  [PASS] selfdraw without fb_va_ptr symbol rejected  'fb_va_ptr' in ARMv7 profile missing 1 required symbol(s) for console='selfdraw'/log_buf='from_log_hdr': fb_va_ptr
  [PASS] selfdraw without cache_clean symbol rejected  'cache_clean' in ARMv7 profile missing 1 required symbol(s) for console='selfdraw'/log_buf='from_log_hdr': cache_clean
  [PASS] from_log_hdr still requires log_hdr_ptr  'log_hdr_ptr' in ARMv7 profile missing 1 required symbol(s) for console='selfdraw'/log_buf='from_log_hdr': log_hdr_ptr
  [PASS] base symbol set still required (set_clr_fastboot_mode)  'set_clr_fastboot_mode' in ARMv7 profile missing 1 required symbol(s) for console='selfdraw'/log_buf='from_log_hdr': set_clr_fastboot_mod
  [PASS] cfb mode still requires video_putc (unchanged fail-closed)  'video_putc' in ARMv7 profile missing 6 required symbol(s) for console='cfb'/log_buf='symbol': video_putc, video_cls, get_pllk

RESULT: PASS (config compatibility + fail-closed controls)
```

---

## 9 还没验证的东西（正面清单，不掩盖）

### 9.1 本单**不是**上机放行

按 `AGENTS.md` §3，上机前必须全过：`verify/run_all.py` 全项 PASS → 真实字节 Unicorn 仿真（本机这颗还没有专用仿真器）→
独立审计未闭合项 0 → 只刷工作槽 → 回读 SHA-256 → `reboot-bootloader` 冷启动。**本单只做到"离线构建 + 闸门 + 自控台仿真"。**

### 9.2 仓内既有闸门的现状（**与本单无关的既有红**，别算到我头上，也别当成通过）

```
$ python verify/run_all.py --fast
RESULT: 11/12 PASS, 1 FAIL
FAILED: SLOT_C_BUILD          # ValueError: body_len 65596 out of range [4, 65536]

$ python verify/emu_arm32_y7s.py
[PASS] EMU_ARM32_Y7S (synthetic + Keystone SLTX): T1..T10 ARM32 Unicorn positive + fail-closed negative controls OK
ValueError: body_len 65616 out of range [4, 65536]     # 随后在 clang 编 SLTX 那一步挂
```

这两条红是**在我动手之前就存在**的，我用"把 `core/arm32_mirror.py` 换回 HEAD 版"的对照跑证明：

```
$ git show HEAD:core/arm32_mirror.py > core/arm32_mirror.py        # 换成改动前
$ python slot_c/build_slot_c.py --profile profiles/z8-v24-public.toml
ValueError: body_len 65596 out of range [4, 65536]                 # 同样红
```

判断：`slot_c/src/slot_universal.c` 在本机 clang 版本下编出的 body 超过 `SLTX_MAX_BODY`(65536) 几十字节，
与本单改动无关（`slot_c/build_slot_c.py` 不 import `core.arm32_mirror`）。**我没有去改它**（不在允许范围）。

### 9.3 自绘路径的行为风险

| # | 风险 | 性质 | 怎么才算了结 |
|---|---|---|---|
| R1 | 写 fb 的同时 DDP 在扫 → 撕裂 | 【推测】 | 真机目视；或改成"只在 disp_update 前整帧写" |
| R2 | `cls` 的 2.34 M 次 `str` + 9.3 MB clean 的耗时 | 【推测】量级 10 ms 级 | 真机计时（stock 整帧 clean 实测 4 ms，可作上界参考） |
| R3 | 不做滚动，最后一行回卷覆盖首行 | 设计选择 | 需要滚动时再加 memmove（会加代码与耗时） |
| R4 | 控制台**没有**接到任何事件 | 设计选择 | 下一颗镜像的 banner/SLTX 改造 |
| R5 | `[23] video_ctx` 是我们的 `"LFC1"`，不是 `cfb_console` 的上下文 | 设计选择 | slot 模块若按 `cfb` 语义读它，会读到我们的字段——已在 §4.1 写明布局 |

### 9.4 坐标口径提醒

`[mirror] width/height = 1200/1920`（**fb 行几何**）与 `device.toml [screen] width/height = 1920/1200`（**logo 源位图/i,j 计数方向**）
是**两个口径，同时为真**（disp-re §1.4 已纠正过）。本单没有改 `[screen]`，因为 DDP 的可见区结论没变、改了反而会误导。
朝向（0° vs 180°）仍是 disp-re 的 UNKNOWN U5，**本单没有新的目视证据**。

### 9.5 本单**明确没有**做的事

未跑 fastboot / adb / mtkclient，未读写任何设备，未联网；未改 `verify/**`；未改 `build/build_arm32_lk.py`；
未改 `scripts/`、`slot_c/`、既有非 mt6797 profile；未填任何"没证据的地址"（唯一带【推测】成分的是 `g_boot_arg` 的**名字**，
且其安全影响已在 §3.5 分析为 fail-closed 方向）。

---

## 10 复跑命令（最小集）

```bash
# 0) 基座（现算）
sha256sum <读回件目录>/lk.img        # a4366a80…f3af, 1048576 B

# 1) 构建（产物 + 声明表）
python build/build_arm32_lk.py \
  --profile profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml \
  --stock <读回件目录>/lk.img \
  --out out/mt6797/lk-safe.img --declared-out out/mt6797/declared.tsv
sha256sum out/mt6797/lk-safe.img     # 4fc41af5…38ae89

# 2) 差异闸门（PASS）
python verify/diff_gate.py --base <读回件目录>/lk.img \
  --img out/mt6797/lk-safe.img --declared out/mt6797/declared.tsv --selfcheck

# 3) 负控制：改一行 -> 真红 -> cp 回来 -> 再绿
#    （把第 3 行换成 hook_negctl_untouched  patch  bin  0x30000  0x30004）

# 4) 公开闸门
python verify/check_public.py        # PUBLIC-GUARD: PASS

# 5) 自绘控制台的执行证据 + 配置层向后兼容/负控制
python out/mt6797/emu_console_selfdraw.py --stock <读回件目录>/lk.img --img out/mt6797/lk-safe.img
python out/mt6797/config_failclosed_checks.py

# 6) cfb 字节不变（判据 5 的加强版）
python -c "import sys,hashlib,pathlib;sys.path.insert(0,'.');\
from core.profile_loader import load_profile;from core.arm32_mirror import Arm32MirrorConfig,build_arm32_mirror;\
c=Arm32MirrorConfig.from_profile(load_profile(pathlib.Path('profiles/devices/vivo/y7s/fw/a11-k68v1.toml')));\
i,m=build_arm32_mirror(c);print(hashlib.sha256(i).hexdigest(),m['code_size'])"
# 期望 7978d8c641e675921008d93da88cccc25bc5f0cd61fc1b4de65f324528c95eb6 7116
```

---

## UNKNOWN

| # | 缺什么 | 已有线索 | 需要什么证据才能填 |
|---|---|---|---|
| U1 | **自绘控制台是 A32 而不是派活单字面要求的 Thumb-2**（§4.3） | 同语义、同入口表、同上下文、Unicorn T1..T11 全 PASS；仍是 keystone 现编、仍在尺寸窗内 | 一次机械移植（`.thumb` 段 + `BLX` 互通 + `IT`/对齐处理）并重跑 T1..T11；纯离线可做 |
| U2 | `eBGRA8888` 在**内存里的字节序**没有目视验证 | layer fmt `0x01002002` + 日志 `bits = 32` + `fmt=eBGRA8888`（【离线验证】）；"按 32 位小端写 = `0xAARRGGBB`" 属【源码】级格式定义 | 一次真机取色：写 `0xFF112233` 看点亮的通道；或反编译 DDP 写寄存器处对齐 R/B 交换位 |
| U3 | `get_pllk_log_buf` 是否**真的不存在** | 全镜像"取值-返回"型 getter 扫 0 条（coords-re §9.7.4）；本单改用 `*log_hdr_ptr` 顶替 | 把 `.bss` 建成 IDB 段重跑 xref；或真机栈回溯里抓到该 getter 的调用者 |
| U4 | `g_boot_arg = 0x4607BD50` 的**名字**（地址已证） | 三条取值链 + 头 12 B 为 0（本单 Unicorn 里按 0 处理，`boot_reason_ptr` 因此为 0，fail-closed） | 反编译 `sub_460247EC` / `0x46006244` 把 `boot_reason` 偏移钉死 |
| U5 | 真机 UI 该按 0° 还是 180° 画 | expdb 里 `ro.sf.hwrotation 180`，但 LK 的 logo 是按 0° 存的（disp-re §3.3 / U5） | 一次真机目视（本单零设备动作） |
| U6 | 自绘路径在真机上的可见时机与耗时（R1/R2） | Video Mode + `arch_clean_cache_range` 的静态结论（disp-re §3.2） | 真机目视 + `current_time()` 计时 |
| U7 | 本机这颗镜像**还没有专用 Unicorn 仿真器**（y7s 那套是按 MT6768 内存布局写死的） | 本单只覆盖了自绘控制台 + L1ApiTable 填装，未覆盖 stub→mirror 装载、POLICY/SLTX、`oem stg1`、early-boot 门 | 按本机 `alias_base/mirror_va/heap_end` 写 `verify/emu_arm32_mt6797.py`（属 `verify/`，本单不许改，需另派） |
| U8 | `lk2` 能否真兜底 | intake：日志只有 `lk active = 0, lk2 active = 0` | preloader 侧取证 / 真机一次切槽实验（**不是本单的事**） |
| U9 | `run_all.py` 的 `SLOT_C_BUILD` 既有红（§9.2） | 换回 HEAD 版同样红；`body_len 65596/65616 > 65536` | 由维护者决定：裁 `slot_universal.c` 体积或抬 `SLTX_MAX_BODY`（都要走 PR，不在本单范围） |
