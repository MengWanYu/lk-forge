# BUILD-20270102-V3 · MT6797 效果版（fastboot 入口出字）

> 单号：**BUILD-20270102-V3** · 角色：镜像/固件工程师（**离线**，零设备动作，未联网、未跑 fastboot/adb/mtkclient）
> 输入（只读，仓外）：`GeekFlashTool_Readback_20270102112830399/lk.img`
> sha256 `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af`，`1,048,576 B`【离线验证】
> 上一单（骨架版 V2）产物：`out/mt6797/lk-safe.img` sha256 `4fc41af5…38ae89`——**已由主对话刷入真机并起来**（真机 `getvar` 回报见派活单）。
>
> 标注口径：**【离线验证】**＝本轮命令/镜像字节/反汇编/Unicorn 输出直接支撑；**【真机回报】**＝主对话在真机上跑 `getvar` 得到、由派活单转述（**不是**本轮的设备动作）；
> **【源码】**＝上游源码或公开格式定义可查；**【推测】**＝无执行输出，只有推理；**UNKNOWN**＝本轮拿不到（见末尾）。

---

## 0 一句话结论

**加了一个默认关闭的 `[mirror] banner` 开关：打开后，在 `fastboot_init` 钩子把寄存器交还给原厂函数之前，用我们自己的自绘控制台
`cls` + 5 行 `puts` 把识别信息画到屏上，然后照常进原厂 `fastboot_init`；关掉时产物与 V2 **逐字节相同**（sha `4fc41af5…38ae89`，已复跑对照）。**

| 项 | 值 |
|---|---|
| 效果版镜像 | `out/mt6797/lk-banner.img`，sha256 **`50cca481f3fdc0df63a46e76ad06557b320c1747cb606ceb15f70a779b41d4ec`**，1,048,576 B |
| 声明表 | `out/mt6797/declared-banner.tsv`，7 段，sha256 `11dcc5c858cfdb040a3b9fb827e6a7d5656c3931f90c32e323c3bc1299c8a008` |
| 屏上内容（PNG 已导出） | `LK-FORGE MT6797` / `product X970_T10_FHD_V2_5` / `base a4366a801c6e` / `build 9542822a1383` / `1200x1920 eBGRA8888` |
| 预览 | `out/mt6797/preview-banner.png`（整帧 1200×1920）、`out/mt6797/preview-banner-crop.png`（文字区裁切） |

**闸门绿 ≠ 上机能出字。** 本报告的"能出字"是 **Unicorn 里逐像素 + 逐寄存器** 的证据；真机上还有两件事没有证据（§7 R1/R2）。

---

## 1 判据对照（你会自己复跑的那 4 条）

| # | 判据 | 现状 | 证据 |
|---|---|---|---|
| 1 | 新 img 的 sha 与报告一致；只差声明段 | **PASS** `50cca481…d4ec`；`total=7525 outside=0 stale=0` | §5、§6 [A] |
| 2 | `diff_gate` 正控制 + 自造负控制 | **PASS / 真红**（`outside=1 stale=1`，`0x499EB`） | §6 [A][B][C] |
| 3 | 看 PNG 能真的看到字 | **PASS**：`preview-banner-crop.png` 五行字清晰；整帧 2,905 个亮点 | §7.1 |
| 4 | 关闭 banner 重构建 → sha == `4fc41af5…38ae89` | **PASS**（一行开关 + 重建，原始输出见 §6 [D]） | §6 [D] |

---

## 2 改了什么

| 路径 | 允许 | 实际 | 说明 |
|---|---|---|---|
| `core/arm32_mirror.py` | 改 | **+671 / −27 行**（累计，含 V2 的 +508/−26） | 本单新增 banner 开关 + 渲染 + 钩子内 3 条指令 + 标签摘要 |
| `profiles/devices/generic/mt6797-wuxga/**` | 改 | 只改 `fw/lk-stock-a4366a80.toml` | 加 `banner = true` 与 `banner_product = "X970_T10_FHD_V2_5"` |
| `verify/**`、stock 字节 | 不许动 | **0 行 / 0 字节** | `git status --porcelain verify/` 空；stock 只在 7 个声明段内改 |

本单**没有**改 `build/build_arm32_lk.py`（V2 已确认不需要），也没有新增第三个文件。

### 2.1 `core/arm32_mirror.py` 的增量（逐项）

| # | 位置 | 改动 | 服务的目标 |
|---|---|---|---|
| 1 | `Arm32MirrorConfig` | 新增 `banner: bool = False`、`banner_product: str = ""`、`image_sha256: str = ""` | 开关默认关闭；三个字段都带默认值 ⇒ 旧 profile 行为不变 |
| 2 | `from_profile()` | `[mirror] banner` 接受 bool 或 `true/false/yes/no/on/off/1/0`，其余一律拒；`banner=true` 要求 `console="selfdraw"`、`banner_product` 非空、`[image].sha256` 是完整 64 hex | 缺一即拒（负控制见 §8 [C]） |
| 3 | 新增 `banner_text_lines(cfg)` | 5 行全部由 profile/构建期常量拼出：`[soc].name`、`banner_product`、`[image].sha256[:12]`、banner 标签、`[mirror] width/height/format` | **屏上每个字符都能追到 profile**，没有手打真机事实 |
| 4 | 新增 `_SELFDRAW_BANNER_ASM` + `_selfdraw_banner_asm()` | `fn_console_banner`：`cls` → 逐行 `puts`（每行前重设 `cur_x/cur_y`）+ 5 条 NUL 结尾字符串 + 指针表 + 自带字面量池 | 复用 V2 已验证的 `cls/puts`，**不改**共享 console 的任何字节（这是判据 4 的关键） |
| 5 | `fn_mirror_fastboot_hook` 的 `call_stock_fb_init:` 处 | 仅当 banner 开时插入 3 条指令：`push {r0-r3}` / `bl fn_console_banner` / `pop {r0-r3}` | 画字期间保住原厂 `fastboot_init` 的入参；关时 0 字节 |
| 6 | `build_arm32_mirror()` 末尾 | 组装后把 `build 000000000000` 的 12 个字符就地替换成 `sha256(未替换的 blob)[:12]`，并把 `tag/tag_blob_off/tag_file_off/text/origin` 写进 `meta["banner"]` | 屏上 `build <12hex>` 是**产物自身的可复核摘要**（§7.2 给出复核式） |

### 2.2 profile 增量

```toml
[mirror]
banner         = true                        # 默认 false；false 时产物与 V2 同 sha
banner_product = "X970_T10_FHD_V2_5"         # 来源：主对话真机 `getvar product`【真机回报】
```

`[device] model` 仍留 `UNKNOWN`，理由是**判据 4**：`model` 会进 `SlotUiExt(+0x1C)` 与字符串池，改它会让 `banner=false`
的产物不再与 V2 同 sha。所以 banner 用专用键，二者解耦（这条写进了 profile 注释）。

---

## 3 画在哪、画什么、怎么回到原厂

### 3.1 调用点在引导链里的位置（一条线看清）

```
mt_boot_init (VA 0x4602A668)
  └─ bin@0x2A710  BL  ──►  Stage-0 stub (bin@0x497EC, Thumb-2, V2 起未改)
                              ├─ partition_read 把 mirror 读进 0x46300000
                              ├─ 校验 "LKM0" / crc / cache sync
                              └─ blx mirror_va+0x10   ──►  fn_mirror_fastboot_hook
                                                             ├─ fn_init_l1_api      （L1ApiTable 26 槽）
                                                             ├─ fn_mirror_load_slot （POLICY/SLTX 校验，fail-closed）
                                                             ├─ cmp r7,#1 → 否 → 跳到 call_stock_fb_init
                                                             ├─ mov r0,r5 / mov r1,r6      ← 恢复原厂入参
                                                             ├─ 【banner 开】push {r0-r3} / bl fn_console_banner / pop {r0-r3}
                                                             ├─ blx [fastboot_init]        ← 原厂函数，寄存器见 §4
                                                             ├─ fastboot_register("oem stg1") + 写保护包装
                                                             └─ 返回 stub → 返回 mt_boot_init
```

- banner 画在**两个分支的汇合点之后**（`call_stock_fb_init:` 标签下），所以无论 POLICY/SLTX 是否启用都会画；
- 只在这一条路径上，**不会**在正常开机去 Android 的路上画（除非走 `boot_linux` 钩子那条，本单没动它）。

### 3.2 屏上五行

```
LK-FORGE MT6797            ← "LK-FORGE " + [soc].name
product X970_T10_FHD_V2_5  ← [mirror].banner_product（真机 getvar 回报）
base a4366a801c6e          ← [image].sha256[:12]（stock 底座指纹）
build 9542822a1383         ← 产物自身摘要（§7.2 的可复核式）
1200x1920 eBGRA8888        ← [mirror] width/height/format（panel 与像素格式）
```

- 起点 `(64, 64)`，每行 +16 px（8×16 字模，1× 缩放），行首一律回到 `x=64`；
- 颜色：bg `0xFF000000`、fg `0xFFFFFFFF`（我们自己的 UI 默认值，不是设备事实）；
- 画之前 `cls` 会把整帧（`1216*1920*4 = 0x8E8000` B）刷成黑——**开机 logo 会被清掉**，这是有意的取舍（要一块干净画布）。

---

## 4 寄存器级证据：交还给原厂 `fastboot_init` 时状态与不开 banner 时一致

方法（`out/mt6797/emu_console_selfdraw.py` T13）：把**效果版镜像**与**V2 镜像**分别灌进同一个 Unicorn 环境
（真 stock payload 映射在 `0x46000000`，mirror 映射在 `0x46300000`，fb 在 `0x7E020000`，所有 stock 符号打桩，
在 `fastboot_init` 第一条指令上装**代码钩子**），从 `fn_mirror_fastboot_hook` 入口跑起，一进原厂函数就停并抓寄存器：

```
on = {'r0': '0x46800000', 'r1': '0x8000000', 'r2': '0xfc000', 'r3': '0x0', 'sp': '0x46fffde8', 'lr': '0x46301640'}
off= {'r0': '0x46800000', 'r1': '0x8000000', 'r2': '0xfc000', 'r3': '0x0', 'sp': '0x46fffde8', 'lr': '0x46301634'}
  [PASS] r0-r3 and sp identical at stock fastboot_init entry
  [PASS] lr is our own return site, moved by exactly the 12 B inserted call sequence  (delta 12)
  [PASS] stock args r0/r1 are the caller's download base/size  0x46800000
```

**怎么读这一组数（重要，别读成"lr 不一致就是错"）**：

- `r0/r1` 是原厂 `fastboot_init(download_base[, size])` 的入参，来自 `mt_boot_init`；banner 前后**完全相同**；
- `r2/r3` 是 AAPCS 的 caller-saved 暂存，banner 用 `push/pop {r0-r3}` 原样还原 ⇒ **也完全相同**；
- `sp` 完全相同 ⇒ banner 的栈使用是配平的（`push {r4,lr}` + 每次调用自己配平）；
- `lr` 必然差 **12 B**：它不是入参，而是"原厂函数返回后回到我们哪条指令"的地址，我们插了 3 条指令（12 B）
  就让返回点后移 12 B。**等价于"调用点变了、返回地址跟着变"，不是寄存器被破坏**。上面这条断言把差值钉死在 12。

另外两条同族证据（同一个测试脚本）：

- **T14**：把 `*fb_va_ptr` 置 0（模拟"显示还没初始化"），banner 变成纯 no-op：fb 一个字节都不写、
  `cache_clean` 不调用，**寄存器仍然与 V2 完全一致**（含 lr 的 12 B 差值）；
- **T15**：让原厂 `fastboot_init` 打桩返回 0 后**跑完整条钩子**：返回值（r0=0）与 `sp` 与 V2 逐位相同，
  `sp` 回到入口值 `0x46fffe00` ⇒ 后面 `fastboot_register`/写保护包装那一段也没被 banner 扰动。

---

## 5 产物与逐段改动表

### 5.1 构建输出（原文）

```
[BUILD-ARM32] profile=lk-stock-a4366a80.toml mode=non_ab_lk2 work=lk fallback=lk2
  stock sha256 : a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
  out   sha256 : 50cca481f3fdc0df63a46e76ad06557b320c1747cb606ceb15f70a779b41d4ec
  stub=184 B, mirror_code=9416 B, sltx=0 B, policy_flags=0x0
  wrote image  : out\mt6797\lk-banner.img
  wrote tsv    : out\mt6797\declared-banner.tsv
```

`mirror_code = 9416 B (0x24C8)` = V2 的 `9204 B` + 钩子里插入的 `12 B` + banner 块 `200 B`；代码窗上限 `0x4000`，**余 6968 B**；
stub 仍 184 B / 槽上限 `0xE0`(224 B)。两次连续构建 sha 相同（确定性）。

### 5.2 逐段改动表（`file = bin + 0x200`）

| # | name | coord | bin@ | file@ | 长度 | 原字节（前 16 B） | 新字节（前 16 B） | 变化字节 |
|---|---|---|---|---|---|---|---|---|
| 1 | `hook_fastboot_init_bl` | bin | `0x02A710` | `0x02A910` | 4 | `00f082fd` | `1ff06cf8` | 3 |
| 2 | `hook_boot_linux_bl` | bin | `0x02A6F0` | `0x02A8F0` | 4 | `fff71cfe` | `1ff07ef8` | 4 |
| 3 | `hook_stub_str_term` | bin | `0x0497EA` | `0x0499EA` | 2 | `0a5b` | `0a00` | 1 |
| 4 | `stage0_bootstrap_stub` | bin | `0x0497EC` | `0x0499EC` | 184 | `4932432d…`（`"I2C-LK] SLAVE_AD…"`） | `00f010b8…` | 183 |
| 5 | `hook_heap_end` | bin | `0x0454B0` | `0x0456B0` | 4 | `00004046` | `00003046` | 1 |
| 6 | `mirror_stage0` | file | — | `0x07D000` | 9416 | 全零 | `4c4b4d30…`（`"LKM0"` ver 1, size `0x6000`） | 7324 |
| 7 | `policy_page` | file | — | `0x0FC000` | 32 | 全零 | `504c4359…`（`"PLCY"` ver 1, flags `0`） | 9 |
| | **合计** | | | | | | | **7525** |

第 1–5、7 段与 V2 **完全相同**（banner 不碰它们）；只有第 6 段变大（`9204 → 9416`）。

**效果版 vs 骨架版（V2）逐字节对比**（这是"只多了 banner"最直接的证据）：

```
V2 vs banner: differing bytes 3106  range file@0x7d020..0x7f4c7
inside mirror region 0x7d000..0x7f4c8: True
```

### 5.3 效果版 mirror 片内部构成

| 区间（片内偏移） | 内容 | 备注 |
|---|---|---|
| `+0x0000..+0x000F` | `"LKM0"` 头 | 原有 |
| `+0x0010..+0x0027` | 6 条 ARM 入口向量（`+0x10/+0x14/+0x18/+0x1C/+0x20/+0x24`） | 原有 |
| `+0x0028..+0x1BD0` | V2 已有的全部逻辑 + 字面量池 + 字符串 | 与 V2 **同一份代码**；只因钩子里插了 12 B 的 banner 调用而整体后移 |
| `+0x1BD0..+0x1DFC`（556 B） | 自绘 console 5 函数（`probe`/`ctx_init`/`cls`/`putc`/`puts`）+ 自带字面量池 | V2 已有，未改一字（整体后移 12 B；V2 里是 `+0x1BC4..+0x1DF0`） |
| `+0x1DFC..+0x1EC4`（200 B） | **本单新增**：`fn_console_banner`（逐行 `puts` 循环，`+0x1DFC..+0x1E44` 72 B）+ 5 条 NUL 结尾行字符串（`+0x1E44..+0x1EAC` 104 B）+ 指针表（`+0x1EAC..+0x1EC4` 24 B） | 仅当 `banner=true` 才存在 |
| `+0x1EC4..+0x24B4` | `FONT_8X16` 1520 B | 原有 |
| `+0x24B4..+0x24C8` | 5 项自述入口表 | 原有 |
| `+0x4000` / `+0x4100` / `+0x4700` | `UiState` / `L1ApiTable` / `"LFC1"` 控制台上下文 | 原有 |

关键地址（效果版，`mirror_va=0x46300000`）：`fn_console_putc=0x46301C9C`、`fn_console_cls=0x46301C48`、
`fn_console_puts=0x46301DA4`、`fn_console_ctx_init=0x46301BFC`、自述表 `0x463024B4`、
banner 5 行字符串起于 `+0x1E44`、`build <tag>` 的 12 个字符在 `file@0x7EE8A`（见 §7.2）。

---

## 6 闸门原始输出

> 只把绝对路径替换为 `<读回件目录>`；数字与判定逐字未改。

### [A] 正控制（效果版）→ PASS

```
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-banner.img (1048576 B)
DECLARED out/mt6797/declared-banner.tsv (7 intervals)
DIFF     total=7525 outside=0 stale=0
  OK    hook_fastboot_init_bl        changed=    3 / span=    4
  OK    hook_boot_linux_bl           changed=    4 / span=    4
  OK    hook_stub_str_term           changed=    1 / span=    2
  OK    stage0_bootstrap_stub        changed=  183 / span=  184
  OK    hook_heap_end                changed=    1 / span=    4
  OK    mirror_stage0                changed= 7324 / span= 9416
  OK    policy_page                  changed=    9 / span=   32
VERDICT: PASS
EXIT=0
```

### [B] 负控制（把第 3 行换成未改动区间 `0x30000..0x30004`）→ 真红

```
--- declared-banner.tsv (只改这一行) ---
name	kind	coord	start	end
hook_fastboot_init_bl	patch	bin	0x2a710	0x2a714
hook_boot_linux_bl	patch	bin	0x2a6f0	0x2a6f4
hook_negctl_untouched	patch	bin	0x30000	0x30004
stage0_bootstrap_stub	patch	bin	0x497ec	0x498a4
hook_heap_end	patch	bin	0x454b0	0x454b4
mirror_stage0	tail	file	0x7d000	0x7f4c8
policy_page	tail	file	0xfc000	0xfc020
--- diff_gate ---
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-banner.img (1048576 B)
DECLARED out/mt6797/declared-banner.tsv (7 intervals)
DIFF     total=7525 outside=1 stale=1
  OK    hook_fastboot_init_bl        changed=    3 / span=    4
  OK    hook_boot_linux_bl           changed=    4 / span=    4
  STALE  hook_negctl_untouched        changed=    0 / span=    4
  OK    stage0_bootstrap_stub        changed=  183 / span=  184
  OK    hook_heap_end                changed=    1 / span=    4
  OK    mirror_stage0                changed= 7324 / span= 9416
  OK    policy_page                  changed=    9 / span=   32
FAIL outside-union diffs (1): 0x499EB
VERDICT: FAIL
EXIT=1
```

### [C] 改回后复跑 → 再 PASS

```
--- sha256 (改回前后) ---
11dcc5c858cfdb040a3b9fb827e6a7d5656c3931f90c32e323c3bc1299c8a008 *out/mt6797/declared-banner.tsv
11dcc5c858cfdb040a3b9fb827e6a7d5656c3931f90c32e323c3bc1299c8a008 *out/mt6797/declared-banner.tsv.bak
--- diff_gate ---
BASE     <读回件目录>/lk.img (1048576 B)
IMG      out/mt6797/lk-banner.img (1048576 B)
DECLARED out/mt6797/declared-banner.tsv (7 intervals)
DIFF     total=7525 outside=0 stale=0
  ... (7 行全 OK，同 [A])
VERDICT: PASS
EXIT=0
```

### [D] 回归判据：`banner = false` 重建 → 与 V2 同 sha

```
### 回归判据：把 [mirror] banner 改成 false 后重建，sha 必须等于 V2
profile #1: [mirror] banner = false
[BUILD-ARM32] profile=lk-stock-a4366a80.toml mode=non_ab_lk2 work=lk fallback=lk2
  stock sha256 : a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
  out   sha256 : 4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89
  stub=184 B, mirror_code=9204 B, sltx=0 B, policy_flags=0x0
  wrote image  : out\mt6797\lk-safe.img
  wrote tsv    : out\mt6797\declared.tsv
4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89 *out/mt6797/lk-safe.img
V2 参考值: 4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89
profile #2: [mirror] banner = true (恢复)
```

`mirror_code` 也回到 `9204 B`，`declared.tsv` 的 7 段与 V2 完全一致 ⇒ 关掉开关是**真·同一颗镜像**，不是"差不多"。

### [E] 公开闸门

```
$ python verify/check_public.py
[PASS] 1. deny-token hashes in content: clean
[PASS] 2. deny-token hashes in paths: clean
[PASS] 3. non-public addr fingerprints: clean
[PASS] 4. no private/ directory in public repo: clean
[PASS] 5. zero hardcoded old-machine paths in code/config: clean
PUBLIC-GUARD: PASS
```

---

## 7 效果版的自绘执行证据

`out/mt6797/emu_console_selfdraw.py`（本轮扩到 16 项）：Stage 1 是 V2 那 11 项控制台逐像素断言（原样保留，仍然全 PASS——
因为 Stage 1 跑在**关掉 banner 的镜像**上，T1..T11 的地址与 V2 报告 §8.1 完全一致），Stage 2 是本单新增的 banner 路径。
**只把绝对路径前缀替换成 `<repo>`，其余逐字**：

```
T12 banner metadata / build-tag digest
  [PASS] line 1 derives from [soc].name  LK-FORGE MT6797
  [PASS] line 2 derives from banner_product  product X970_T10_FHD_V2_5
  [PASS] line 3 derives from [image].sha256  base a4366a801c6e
  [PASS] line 5 derives from [mirror] geometry  1200x1920 eBGRA8888
  [PASS] line 4 carries the build tag  build 9542822a1383
  [PASS] exactly 5 banner lines
  [PASS] tag == sha256(blob with the 12 tag chars zeroed)[:12]  9542822a1383 / 9542822a1383
T13 fn_mirror_fastboot_hook: banner drawn, registers to stock fastboot_init unchanged
  [PASS] both runs reached stock fastboot_init
  [PASS] r0-r3 and sp identical at stock fastboot_init entry  on={'r0': '0x46800000', 'r1': '0x8000000', 'r2': '0xfc000', 'r3': '0x0', 'sp': '0x46fffde8', 'lr': '0x46301640'} off={'r0': '0x46800000', 'r1': '0x8000000', 'r2': '0xfc000', 'r3': '0x0', 'sp': '0x46fffde8', 'lr': '0x46301634'}
  [PASS] lr is our own return site, moved by exactly the 12 B inserted call sequence  0x46301640 vs 0x46301634 (delta 12)
  [PASS] stock args r0/r1 are the caller's download base/size  0x46800000
  [PASS] framebuffer == independently rendered banner frame  0 differing bytes
  [PASS] banner-less image leaves the framebuffer untouched
  [PASS] framebuffer contains lit (fg) pixels  2905 px
T14 banner with *fb_va_ptr == 0: no framebuffer writes, registers still identical
  [PASS] r0-r3 and sp identical with a null fb base  on={'r0': '0x46800000', 'r1': '0x8000000', 'r2': '0xfc000', 'r3': '0x0', 'sp': '0x46fffde8', 'lr': '0x46301640'}
  [PASS] lr still differs by exactly the inserted 12 B  12
  [PASS] no framebuffer write with a null fb base  0
T15 hook runs to completion (stock fastboot_init stubbed) and returns like before
  [PASS] same return value and restored sp  {'r0': 0, 'sp': 1191181824} vs {'r0': 0, 'sp': 1191181824}
  [PASS] sp restored to the entry value  0x46fffe00 vs 0x46fffe00
T16 PNG preview of the banner frame
  [PASS] full-frame PNG written  <repo>\out\mt6797\preview-banner.png 8085 B
  [PASS] text-area PNG written  <repo>\out\mt6797\preview-banner-crop.png 1462 B
  [PASS] rendered frame is not blank  2905 non-black pixels

RESULT: PASS (self-drawn console T1..T11 + banner T12..T16)
```

### 7.1 PNG 里到底是什么（我逐字核过）

`preview-banner-crop.png`（从 `(0,0)` 裁到 `x<384, y<160`）里是五行白字黑底，逐字：

```
LK-FORGE MT6797
product X970_T10_FHD_V2_5
base a4366a801c6e
build 9542822a1383
1200x1920 eBGRA8888
```

PNG 是**用产物跑出来的帧缓冲原样导出**（不是另画一张图）：Unicorn 里跑完 `fn_mirror_fastboot_hook` 后把
`0x7E020000` 起的 `1200×1920` 逐像素按 `B,G,R,A → RGB` 转出。写 PNG 用 `zlib` 手写（无 Pillow 依赖）。

### 7.2 `build 9542822a1383` 怎么复核（可复跑）

它是**产物自身**的摘要，取法刻意做成不循环：

```
tag = sha256( mirror 片的前 code_size(0x24C8) 字节，但把 file@0x7EE8A 起的 12 个 ASCII 字符替换成 "000000000000" )[:12]
```

本机现算 `9542822a1383`（T12 的断言就是这一条）。**它不是整颗 img 的 sha256**——把产物 sha 写进产物自身在数学上不可能
（12 位十六进制的定点），所以屏上给的是"这颗镜像的可复核指纹 + stock 底座指纹"，产物 sha 以本报告与放行单为准。

### 7.3 配置层负控制（banner 新开关）

```
C) fail-closed negative controls (banner switches)
  [PASS] banner typo rejected  'invalid [mirror].banner' in invalid [mirror].banner 'maybe' (want a boolean)
  [PASS] banner without console='selfdraw' rejected  "requires console = 'selfdraw'"
  [PASS] banner without banner_product rejected  'requires a non-empty'
  [PASS] banner with a non-hex [image].sha256 rejected  'full 64-hex stock digest'
  [PASS] banner=false still validates with banner_product present  banner=False
  [PASS] banner=true validates on the shipped profile  banner=True product=X970_T10_FHD_V2_5
```

外加 V2 那 15 条（console/log_buf/geometry/符号）仍全 PASS；`cfb` 的 y7s 也仍逐字节不变
（`7978d8c6…`，7116 B）。

---

## 8 还没验证的东西（正面清单）

### 8.1 真机侧（本单**零设备动作**，以下全部没有证据）

| # | 没验证 | 为什么重要 | 怎么验证 |
|---|---|---|---|
| R1 | 字**真的**出现在真机屏上 | Unicorn 只证明"我们写进了正确的 fb 地址、正确的像素、做了 cache clean"；真机还取决于 DDP 是否在扫这块内存（disp-re 的静态结论说是 Video Mode 持续扫） | 刷完进 fastboot 目视；这一颗就是为了这个 |
| R2 | 我们画完之后，fastboot 循环会不会再刷一次屏 | 本机没有 `cfb`/`video_*` 绘制族（disp-re §5.1），但 `mt_disp_update`/logo 路径是否在 fastboot 里再跑，没有真机证据 | 同上：如果字闪一下又没了，就是这条 |
| R3 | banner 的耗时 | `cls` 是 2.34 M 次写 + 9.3 MB clean；`puts` 是 ~100 个字模单元。量级【推测】10–40 ms，在 USB 起来之前，用户感知不到，但**没有实测** | 真机 `current_time()` 打点（下一颗） |
| R4 | 掉电/异常路径 | 若 banner 里出现未预料的故障（例如 fb 地址为空以外的异常），它发生在 `fastboot_init` **之前** ⇒ 可能连 fastboot 都不枚举 | 只能靠代码有界性（见 §9）+ 真机 |
| R5 | 颜色通道是否真的对 | `eBGRA8888` 的**内存字节序**仍是【源码】级定义（V2 的 UNKNOWN U2 继续有效） | 真机看字是不是白色（若 R/B 交换，白字仍是白字——所以这条需要一次彩色测试） |

### 8.2 结构性的（沿用 V2，未变）

- 本机**没有**专用 Unicorn 仿真器（只覆盖了 console + banner + L1 表填装；stub→mirror 装载、POLICY/SLTX、`oem stg1` 没覆盖）；
- `run_all.py --fast` 的 `SLOT_C_BUILD` 既有红（`body_len 65596 > 65536`）与本单无关，未动；
- `lk2` 能否兜底仍 UNKNOWN；`g_boot_arg` 名字仍是【推测】；`get_pllk_log_buf` 是否真的不存在仍 UNKNOWN。

---

## 9 代码的有界性（为什么我敢把它放在 USB 起来之前）

| 断言 | 实现上的保证 |
|---|---|
| 不会死循环 | `cls` 的循环计数来自 profile 的 `stride_px*height`（构建期常量，`from_profile` 已校验 `>0` 且上界 `0x20000000`）；`puts` 表以 NULL 结尾（构建期生成，行数固定 5） |
| 不会写越界 | 写点只在 `[fb_va, fb_va + stride_px*height*4)` 内（T2 有"不越过帧尾"的断言；T10 有全域写点守卫） |
| fb 未就绪时不写 | 每次进入都先 `probe` 读 `*fb_va_ptr`，为 0 直接返回（T14） |
| 不改共享 console | banner 只在 `banner=true` 时生成，`cls/puts/putc` 一个字都没改（判据 4 的 sha 就是这条的直接证据） |
| 调用原厂函数前寄存器一致 | §4（r0-r3/sp 逐位相同，lr 差值被钉死在 12） |

---

## 10 复跑命令

```bash
# 0) 基座
sha256sum <读回件目录>/lk.img            # a4366a80…f3af, 1048576 B

# 1) 效果版构建
python build/build_arm32_lk.py \
  --profile profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml \
  --stock <读回件目录>/lk.img \
  --out out/mt6797/lk-banner.img --declared-out out/mt6797/declared-banner.tsv
sha256sum out/mt6797/lk-banner.img       # 50cca481…d4ec

# 2) 闸门（PASS）+ 负控制（改第 3 行为 hook_negctl_untouched 0x30000..0x30004 → 真红 → 改回）
python verify/diff_gate.py --base <读回件目录>/lk.img \
  --img out/mt6797/lk-banner.img --declared out/mt6797/declared-banner.tsv

# 3) 回归判据：把 [mirror] banner 改成 false 再构建 → 必须 4fc41af5…ae89
#    （改完记得改回 true）

# 4) Unicorn 全量（T1..T16，含 PNG 导出）
python out/mt6797/emu_console_selfdraw.py --stock <读回件目录>/lk.img \
  --img out/mt6797/lk-safe.img --banner-img out/mt6797/lk-banner.img \
  --png out/mt6797/preview-banner.png \
  --expect-off-sha 4fc41af5a0922ca840c74263f38d3fba17590c92ac0ff9a6fab623665f38ae89

# 5) 配置层向后兼容 + fail-closed
python out/mt6797/config_failclosed_checks.py

# 6) 公开闸门
python verify/check_public.py             # PUBLIC-GUARD: PASS
```

---

## UNKNOWN

| # | 缺什么 | 已有线索 | 需要什么证据 |
|---|---|---|---|
| V3-U1 | 真机屏上是否真的出字（R1） | Unicorn 逐像素 0 差异 + 真实 stock `arch_clean_cache_range` 被真跑 | 刷本颗镜像，进 fastboot 目视 + 拍照 |
| V3-U2 | fastboot 循环是否会重画/清屏（R2） | 本机无 `cfb`/`video_*` 绘制族（disp-re §5.1） | 同上；若字消失，需在 banner 之后再补一次重画（下一颗） |
| V3-U3 | banner 的实际耗时（R3） | 静态量级【推测】10–40 ms | 真机 `current_time()` 前后打点 |
| V3-U4 | `eBGRA8888` 的内存字节序（沿用 V2-U2） | 白字在白字里看不出通道错位 | 一次彩色测试（写纯红/纯蓝块目视） |
| V3-U5 | `build <tag>` 若你也想让它等于产物 sha | 数学上不可能（12 hex 定点） | 若坚持要"屏上出现产物 sha"，只能改成 4 位/加校验位等弱化形式，或由放行单承载 |
| V3-U6 | 90° 朝向（沿用 disp-re U5） | 竖装 1200×1920，文字从 `(64,64)` 起画 | 一次目视：若字在"物理右侧/倒着"，需要在 profile 加 `rotation` 并在 banner 里换原点 |
| V3-U7 | `lk2` 兜底 / 本机专用 Unicorn 仿真器 / `run_all` 的 SLOT_C 既有红 | 同 V2 §9.2、U7、U8 | 另派 |
