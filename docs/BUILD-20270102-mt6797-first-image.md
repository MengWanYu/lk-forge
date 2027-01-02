# BUILD-20270102 · MT6797 第一颗 ARMv7 镜像（离线构建 + 差异闸门）

> 单号：BUILD-20270102 · 角色：构建工程师（**离线**，零设备动作，未联网）
> 输入（只读，仓外）：`…\GeekFlashTool_Readback_20270102112830399\lk.img`
> sha256 `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af`，1,048,576 B【离线验证】
> 仓内只读引用：`AGENTS.md`、`docs/HOW-IT-WORKS.md`、`docs/SLOT-C-GUIDE.md`、`logs/INTAKE-20270102-mt6797.md`、
> `docs/RE-20270102-mt6797-lk-coords.md`、`docs/DESIGN-20270102-mt6797-profile-checklist.md`、
> `build/build_arm32_lk.py`、`core/arm32_mirror.py`、`profiles/devices/vivo/y7s/**`
>
> 标注口径（全文统一）：**【离线验证】**＝本轮命令/镜像字节/IDA 输出直接支撑；**【源码】**＝上游源码或注释可查；
> **【推测】**＝无执行输出，只有推理。
> 关于文件名带日期：`AGENTS.md` §4 要求不新建带日期的一次性文档；本文件是派活单**指定路径**的交付物
> （用户口径优先于仓规）。结论稳定后应并入 `docs/PORTING*.md` 并删除本文件。

---

## 0 一句话结论

**落点定了、profile 填了、构建器在配置阶段 fail-closed 拒绝构建，因此本单没有产出镜像。**

构建器拒绝的原因不是坐标错，而是 `core/arm32_mirror.py:80-132` 要求的 26 个 LK 符号里
**仍有 8 个没有证据**：
`get_pllk_log_buf`、`set_clr_fastboot_mode`、`video_putc`、`video_cls`、
`gd_ptr`、`log_hdr_ptr`、`g_boot_arg`、`video_ctx`。其中 4 个（`video_*` / `gd_ptr` 这一族）
经本轮扫描判断**在本镜像里大概率根本不存在**——本机 LK 没有 `cfb_console` 层。

按派活单「构建器任何 fail-closed 检查红了就停，不许绕过」与仓规「不许编」，
**我停在红的那一刻，没有用任何占位地址把它糊过去**。解除阻塞的路径见 §8。

其余三件事（落点 + 证据、profile 填写、差异闸门机制自证）都已完成并可复跑。

---

## 1 判据对照（我会自己复跑的那 4 条）

| # | 判据 | 现状 | 说明 |
|---|---|---|---|
| 1 | `sha256sum out/mt6797/lk-safe.img` 与报告一致 | **不适用** | 镜像未生成（`out/` 目录都不存在）。构建在第 3 步的配置解析阶段就红了，见 §4.2 原文 |
| 2 | 反解：镜像 = stock 逐字节，除声明段 | **不适用** | 同上。计划改动表在 §4.3，但**没有产物**可反解 |
| 3 | `verify/diff_gate.py` PASS + 负控制真红 | **机制已自证，产品闸门未跑** | 无 `declared.tsv`、无产物 ⇒ 产品闸门跑不了。用真字节做了 A/B/C 三段机制自证（PASS→红→PASS）+ 仓内 `--selftest`，见 §5 |
| 4 | `git status --porcelain` 里没有未列出的改动 | **PASS** | 见 §6。只改了我们新建的那两份 profile + `profiles/soc/mt6797.toml`，加本报告；`git diff`（已跟踪文件）为空 |

---

## 2 第 1 件事：mirror / sltx 落点（结论 + 证据）

### 2.1 flash 侧（file 偏移；`file = bin + 0x200`）

| 键 | 值 | 区间 | 依据 |
|---|---|---|---|
| `partition_size` | `0x100000` | `0x000000..0x100000` | `lk` 分区 0x0B100000-0x0B1FFFFF、2048 blocks×512 B【离线验证】 |
| `mirror_off` | `0x7D000` | `0x07D000..0x083000` | 容器尾 `0x7C440`（`0x200 + 0x7C234`）之后；4 KiB 对齐；留 `0xBC0` B 余量 |
| `mirror_size` | `0x6000`（24 KiB） | 同上 | 镜像固定数据段到 `+0x46C0`（`core/arm32_mirror.py:43-70`），24 KiB 为上游 y7s 同口径 |
| `sltx_off` | `0x84000` | `0x084000..…` | 镜像段之后、4 KiB 对齐 |
| `sltx_max_end` | `0x98000` | `0x084000..0x098000`（`0x14000` = 80 KiB） | SLTX 最大包 = 32 B 头 + `0x10000` body（`core/slotfmt.py`）= `0x10020`，窗口留 25% 余量 |
| `policy_off` | `0xFC000` | `0x0FC000..0x0FC020` | 分区最后一个 4 KiB 页首；`policy_off + 0x1000 == partition_size` |
| `expdb_ring_off` | `0x800000` | — | LK 日志区实测起于 `expdb@0x800000`【离线验证】 |
| `expdb_ring_size` | `0x200000` | `0x800000..0xA00000` | expdb 分区 = 0x5000 blocks×512 = 10 MiB，读回件 `expdb.img` 亦为 10,485,760 B ⇒ 环 = 尾 2 MiB |

**互不重叠**（现算）：`0x7D000+0x6000 = 0x83000 ≤ 0x84000`（mirror < sltx）；
`0x98000 ≤ 0xFC000`（sltx 窗口 < policy）；`0xFC000+0x1000 = 0x100000`（policy 页正好顶到分区尾）。
构建器的两条硬校验（`core/arm32_mirror.py:257-266`）都过。

**为什么尾部能当存储区**（三条独立事实）：
1. 容器头 `file@0x004 = 0x0007C234`，expdb 日志 `LK addr: 0x46000000, size: 0x7C240` ⇒ loader 只搬
   `file@0x200..0x7C43F`；
2. `file@0x7C440..0x100000` = 539,584 B，**实测全零**、全文件最后一个非零字节在 `0x7C433`；
3. 构建器 `build/build_arm32_lk.py:80-90` 自己也要求 `[mirror_off, partition_size)` 在 stock 里 100% 全零，
   否则拒建——本件满足。
⇒ 尾部**只由我们自己的 Stage-0 用 `partition_read` 读进来用**，不会"装载后就在内存里"。
【离线验证】字节与长度；"不装载即不执行"是【推测】（要 preloader 侧取证）。

### 2.2 RAM 侧（VA）

| 键 | 值 | 依据 |
|---|---|---|
| `mirror_va` | `0x46300000` | 见下 2.3 证据链；`0x46300000..0x46306000`（24 KiB） |
| `sltx_va` | `0x46310000` | 同上；`0x46310000..0x46320000`（64 KiB 上限） |
| `heap_end_value` | `0x46300000` | 由 `0x46400000` 收窄，腾出 `[0x46300000, 0x46400000)` 这 1 MiB |

### 2.3 "这块是 mapped RW" 的指令级证据（派活单点名要的那一条）

派活单给了两条路（MMU 映射表 / `heap_init` 常量）。**我走的是 `heap_init` 常量这条路**，
因为在本件里它比映射表更硬：目标窗口本来就是 dlmalloc 堆的一部分，而 dlmalloc 会写它。

**证据链（全部【离线验证】：IDA 反编译 + 原始字节现读）**

1. `heap_init` 的地址：`sub_46031964`（VA `0x46031964`，bin `0x31964`，Thumb）。
2. `heap_init` 的取用链（capstone 反汇编 `0x46031964..0x4603198A`）：
   ```
   0x46031964: ldr  r1, [pc, #0x38]     ; lit -> 0x4607BED0
   0x4603196a: add  r1, pc
   0x4603196c: ldr  r1, [r1]            ; r1 = [0x4607BED0]      = 0x460454B0
   0x46031970: ldr  r1, [r1]            ; r1 = [0x460454B0]      = 0x46400000   <- _heap_end
   0x46031972: add  r2, pc
   0x46031974: ldr  r2, [r2]            ; r2 = [0x4607C154]      = 0x460A2FDC   <- __bss_end
   0x46031980: subs r2, r1, r2          ; size = 0x35D024 (3,526,692 B = 3.36 MiB)
   0x4603198a: bl   sub_460317EC         ; dlmalloc_init(start, size)
   ```
   字节侧交叉验证（`get_bytes` / `xxd`）：
   - `[0x4607BED0] = b0 54 04 46` = `0x460454B0` ✔
   - `[0x460454B0] = 00 00 40 46` = `0x46400000` ✔（= `.rodata` 里的 `_heap_end` 常量，bin `0x454B0`）
   - `[0x4607C154] = dc 2f 0a 46` = `0x460A2FDC` ✔（= `.data` 里的堆起点常量）
3. IDA 反编译 `sub_46031964` 给出同一组数（已折叠成常量，可读）：
   `MEMORY[0x4608B7E8] = 1175072732 (0x460A2FDC)`、`MEMORY[0x4608B7EC] = 3526692 (0x35D024)`、
   然后 `sub_460317EC(0x460A2FDC, 0x35D024)`。
4. crt0 的 BSS 清零区间与它首尾相接：`LDR R0,=0x4607C234 / LDR R1,=0x460A2FDC`（RE 单 §1-G，本轮未改）。

**⇒ 结论**：`[0x460A2FDC, 0x46400000)` 是 dlmalloc 的堆，dlmalloc 会往里面写 ⇒ 这一段**必须是 RW 映射**，
否则 LK 一开机 `malloc` 就死在页错误上。我们只把**上界**从 `0x46400000` 收到 `0x46300000`，
取的 `[0x46300000, 0x46400000)` 是**原本就属于堆的那一段的子集** ⇒ "mapped RW" 这一条由堆本身证成，
不需要再假设任何新的映射。

**⚠ 我没做到的那一半（必须写清）**：派活单的第一条路（"读 MMU 映射表"）我**没能走通**。
我扫了 `.data`（`0x4605EF98..0x4607C234`）找 `{phys, virt, size, flags}` 形态的
`mmu_initial_mappings[]`：**0 命中**（判据：`phys==virt` 且 `size` 是 4 KiB 倍数且成 2 条以上连续）。
所以本报告的"mapped RW"是**由堆的写行为反证**，不是直接读页表得到。
要把这条补成一手证据，需要：在 `arch_mmu_init` / `sub_46026724`（唯一一条 `mcr p15,0,r3,c2,c0,0`，
= 写 TTBR0 / 开 MMU 的函数）上追出页表基址再逐条 dump。**这是 U-C 项未闭合。**

### 2.4 冲突排查（"不属于堆 / 下载缓冲"这一条）

| 竞争者 | 地址 | 与本窗口关系 | 依据 |
|---|---|---|---|
| dlmalloc 堆 | `[0x460A2FDC, 0x46400000)` | 已把上界收到 `0x46300000` | §2.3 |
| fastboot 下载缓冲 | `0x46800000` 起（上限 `0x8000000`） | **不重叠**（`0x46800000 > 0x46400000`） | `sub_4600759C` 反编译 = `return 1183842304` = `0x46800000`；`fastboot_init` 写 `[0x4609E048]=r0`【离线验证】 |
| 帧缓冲 / logo | `out=0x7f1f0000`、`logo db 0x4e900000` | 不重叠 | expdb 日志【离线验证】 |
| `.bss` 本体 | `[0x4607C234, 0x460A2FDC)` | 不重叠（在我们下面） | crt0 清零区间 |
| 栈 | SVC/FIQ/ABT/UND/SYS 顶 `0x4607F000`、IRQ 顶 `0x46087CD8` | 不重叠（都在 `.bss` 内） | crt0 `MOV SP` / `LDR SP` |

---

## 3 第 2 件事：profile 填了什么

改了两个文件（都是我们新建的档案件，不是上游文件）：

- `profiles/devices/generic/mt6797-wuxga/device.toml`（第 2 层）
- `profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml`（第 3 层）
- `profiles/soc/mt6797.toml`（第 1 层，只补了 `wdt_base` 一条）

loader 复跑（判据：能被仓自己的 loader 正确合并）：

```
chain     ['profiles\soc\mt6797.toml', 'profiles\devices\generic\mt6797-wuxga\device.toml',
           'profiles\devices\generic\mt6797-wuxga\fw\lk-stock-a4366a80.toml']
identity  {'layout': 'tiered', 'vendor': 'generic', 'device': 'mt6797-wuxga', 'fw': 'lk-stock-a4366a80'}
artifact  G:\work\lk-forge-public\out\generic\mt6797-wuxga\lk-stock-a4366a80
alias    0x46000000  soc_arch armv7  soc_name MT6797
layout    {'partition_size': '0x100000', 'mirror_off': '0x7d000', 'mirror_size': '0x6000',
           'sltx_off': '0x84000', 'sltx_max_end': '0x98000', 'policy_off': '0xfc000',
           'expdb_ring_off': '0x800000', 'expdb_ring_size': '0x200000',
           'mirror_va': '0x46300000', 'sltx_va': '0x46310000'}
hooks     {'fastboot_init_call_bin': '0x2a710', 'fastboot_init_call_expect': '00f082fd',
           'stub_slot_bin': '0x497ec', 'stub_slot_max': '0xe0',
           'stub_slot_expect_prefix': '4932432d4c4b5d20534c4156455f4144',
           'stub_term_bin': '0x497ea', 'stub_term_expect': '0a5b',
           'heap_end_bin': '0x454b0', 'heap_end_expect': '00004046', 'heap_end_value': '0x46300000',
           'boot_linux_call_bin': '0x2a6f0', 'boot_linux_call_expect': 'fff71cfe',
           'boot_linux_target_bin': '0x2a32c'}
n_syms 37  with_addr 37
```

### 3.1 `[hooks]` 六项 —— 逐字节复核（本轮自己 `xxd` 过，不是转抄）

| 键 | bin@ | file@ | 该处原字节（现读） | 复核 |
|---|---|---|---|---|
| `fastboot_init_call_bin` | `0x2A710` | `0x2A910` | `00 f0 82 fd` | ✔ Thumb-2 `BL` → `0x4602B218` |
| `boot_linux_call_bin` | `0x2A6F0` | `0x2A8F0` | `ff f7 1c fe` | ✔ Thumb-2 `BL` → `0x4602A32C` |
| `stub_term_bin` | `0x497EA` | `0x499EA` | `0a 5b`（`…register:\n[I2C-LK]…`） | ✔ 改 `0a 00` 后串仍合法 |
| `stub_slot_bin` | `0x497EC` | `0x499EC` | `49 32 43 2d 4c 4b 5d 20 53 4c 41 56 45 5f 41 44` = `"I2C-LK] SLAVE_AD"` | ✔ 前缀逐字节对；窗口 `0x497EC..0x498CE` = `0xE3` B |
| `heap_end_bin` | `0x454B0` | `0x456B0` | `00 00 40 46` = `0x46400000` | ✔ 见 §2.3 取用链 |
| `heap_end_expect` / `_value` | — | — | `0x46400000` → `0x46300000` | ✔ `mirror_va == heap_end_value`，校验通过 |

**额外自证（这条比复核更强）**：用仓里自己的编码器把**原厂**两条 `BL` 重新编码一遍，得到的就是原厂字节：

```
fastboot_init @bin0x2A710 -> 0x4602B218 : 00f082fd   stock=00f082fd
boot_linux    @bin0x2A6F0 -> 0x4602A32C : fff71cfe   stock=fff71cfe
```

⇒ 「站点 + 目标」这一对坐标被**双向**证实（读出来的字节 → 解出的目标；写回的目标 → 编出的字节）。
【离线验证】

**故意不给的两项**：
- `fastboot_logo_call_bin`：本机 `fastboot_init`(0x4602B218) 的每条 `BL` 都已辨认，**没有任何显示/画图调用**
  ⇒ 该钩点不存在（RE 单同结论）。给了它还会额外要求 `g_menu_thread_created`。
- `download_usb_read_call_bin`：`cmd_download`(0x4602DA58) 内 `bl usb_read` 站点**未取证** ⇒ 不填。

### 3.2 28 个 function 符号 —— 全部用 IDA `lookup_funcs` 复核为「函数起点」

复核法：把 `alias_base + bin` 送进 IDA，要求 `fn.addr == 请求地址`（不是"落在函数体内"）。
**28/28 EXACT-START**：

```
fastboot_info            0x4602AF18  size=0x40    fastboot_fail        0x4602AF60  size=0xa
fastboot_okay            0x4602B12C  size=0xa     fastboot_register    0x4602AD10  size=0x38
fastboot_publish         0x4602AD4C  size=0x20    fastboot_init        0x4602B218  size=0x37a
usb_read                 0x4602AD98  size=0xa4    cmd_flash            0x4602E2C8  size=0x21a
cmd_erase                0x4602E534  size=0xf8    cmd_continue         0x4602B8A8  size=0x56
cmd_download             0x4602DA58  size=0x172   partition_get_index  0x46007F10  size=0x36
partition_read           0x46025C3C  size=0xc4    partition_write      0x46025D24  size=0xba
mt_disp_update           0x46000E24  size=0x48    mtk_detect_key       0x4600835C  size=0x70
pmic_detect_homekey      0x46010F48  size=0x28    pmic_detect_powerkey 0x46010F20  size=0x28
thread_create            0x460279F0  size=0xaa    thread_resume        0x46027B84  size=0x6c
thread_sleep             0x46008350  size=0x4     current_time         0x4600833C  size=0x14
malloc                   0x46032194  size=0x6     memalign             0x460317F0  size=0x128
heap_init                0x46031964  size=0x3a    mt_power_off         0x46000188  size=0x42
mtk_arch_reset           0x4601169C  size=0x48    arch_sync_cache_range 0x46026A00  size=0x14
```

其中 26 条与 RE 单一致；**`mtk_arch_reset` / `arch_sync_cache_range` 是本轮新定位的**（见 §3.4）。

### 3.3 data 符号（8 条，全部自己复核过）

| 名 | VA | 取证 |
|---|---|---|
| `fbbase_ptr` | `0x4607F028` | `sub_46007428` 反编译 `dprintf("videolfb - fb_base = 0x%llx", MEMORY[0x4607F028])`；该地址本件全零 ⇒ `.bss` |
| `varlist_ptr` | `0x4609E040` | `fastboot_publish`(0x4602AD4C) 反编译 `MEMORY[0x4609E040] = result`（12 B 节点头插） |
| `fastboot_cmd_list` | `0x4609E04C` | `fastboot_register`(0x4602AD10) 反编译 `MEMORY[0x4609E04C] = v9`（24 B 节点头插） |
| `fastboot_download_base` | `0x4609E048` | `fastboot_init`(0x4602B218) 反编译 `MEMORY[0x4609E048] = a1` |
| `g_boot_mode` | `0x4607F120` | `bin@0x7C07C` 处的字 = `0x4607F120`（现算，全镜像唯一绝对指针命中） |
| `g_boot_mode_ptr_slot` | `0x4607C07C` | 同上（`.data` 指针槽，= `g_boot_arg+0x32C` 字段） |
| `heap_end_const` | `0x460454B0` | 字节 `00 00 40 46`（§2.3） |
| `heap_start_word` | `0x4607C154` | 字节 `dc 2f 0a 46` = `0x460A2FDC`（§2.3） |

### 3.4 本轮把 RE 单的 5 个 UNKNOWN 变成了【离线验证】

RE-20270102 的 U11/U12/U14 把下面 5 个列为未知。本轮的定位与证据：

| 符号 | 结论 | 证据 |
|---|---|---|
| `wdt_base` | **`0x10007000`** | `mtk_arch_reset` 内三组 `movw/movt`：`0x4601169E movw r2,#0x7000` + `0x460116AE movt r2,#0x1000` → `0x10007000`；`0x460116A2/A6AA` → `0x10007008`；`0x460116CC/D4` → `0x10007014`。同址还有 `0x10007004/10/30/34`（WDT 初始化体）。写序：`str #0x1971→[+8]`、改写 `[+0]`、延时 `0x64`、`str #0x1209→[+0x14]`、`b .` |
| `mtk_arch_reset` | **bin `0x1169C`**（Thumb） | 8 个调用点：`fastboot reboot`(0x4602BC8C)、`reboot-bootloader`(0x4602BCA4)、`oem reboot-recovery`(0x4602B994)、`oem usb2jtag`(0x4602BB44)、`mt_power_off`(0x46000188@0x460001C6)、命令循环(0x46028C70)、fastboot continue(0x4602B8A8)、0x460285B4 —— 与"复位"语义完全吻合 |
| `arch_sync_cache_range` | **bin `0x26A00`**（**ARM 态**） | `0x46026A00: str lr,[sp,#-4]! / bl sub_460269A8 / mov r0,#0 / mcr p15,0,r0,c7,c5,0 / pop {pc}`；被调的 `sub_460269A8` 体 = `add r2,r0,r1 / bic r0,r0,#0x3F / mcr p15,0,r0,c7,c10,1 / add r0,#0x40 / cmp / blo` ⇒ 按 64 B 行 clean D-cache by MVA + DSB，再全清 I-cache |
| `fbbase_ptr` | **`0x4607F028`** | §3.3 |
| `varlist_ptr` | **`0x4609E040`** | §3.3 |

> 顺带纠偏 RE 单一处：RE 单 §4 把 `fastboot_download_size` 记成 `0x4609E020`。本轮反编译 `fastboot_init`
> 只看到 `MEMORY[0x4609E044] = 0x8000000`（= `max-download-size`），**`0x4609E020` 未得到证实**。
> 因为这两个名字 `core/arm32_mirror.py` 都不消费，我没把它们写进 `[[sym]]`。

### 3.5 仍然没有证据的 8 个（这就是构建红的原因）

| 符号 | 类别 | 本轮查到什么 | 缺什么证据 |
|---|---|---|---|
| `get_pllk_log_buf` | func 必填 | 镜像里有 `"LK_LOG_STORE] the mirror buf addr is 0x%x, log len is 0x%x"`(VA `0x46053E15`) 与 `"log_store_init start."`(VA `0x46048992`)。对全镜像做了 PIC 字面量解析（16 位 `LDR` + 32 位 `LDR.W` 两种取字面量形态 + `ADD Rd,PC`），**这两个串 0 个静态引用者** | 定位 `log_store_init` 本体（串无 xref ⇒ 要从 `LK_LOG_STORE` 系的其它串/结构反推），再沿调用链取返回值 |
| `set_clr_fastboot_mode` | func 必填 | y7s 走 PMIC RTC `0x5B4` bit13。本镜像：`0x5B4` 作为 `movw` 立即数 **0 命中**、作为 32 位字面量 **0 命中** ⇒ 本机机制不同 | 反编译 RTC / ekey 写路径（`0x1000D0xx` GPIO+EINT 那一段附近），先认清"开机标志存在哪" |
| `video_putc` | func 必填 | **大概率不存在**：全镜像 `cfb` / `video_putc` / `video_cls` / `video_print` 串 **0 命中**；`video*` 串只有 `videolfb` 调试族的 10 条；控制台是 `console=ttyMT3,921600n1` 的 UART 链 | 若确不存在：需上游允许该槽为 0（见 §8 方案 B） |
| `video_cls` | func 必填 | 同上 | 同上 |
| `gd_ptr` | data 必填 | 同上（`GraphicDevice *pGD` 属 cfb_console） | 同上 |
| `video_ctx` | data 必填 | 同上 | 同上 |
| `log_hdr_ptr` | data 必填 | RE 单 U12 未定位；本轮同样没定位到"指向 log 头的 `.bss` 全局" | 同 `get_pllk_log_buf` |
| `g_boot_arg` | data 必填 | 只知 `.data` 基 `0x4607BD50` +`0x32C` → `0x4607C07C` → `0x4607F120`（RE 单 U13）。"整结构是不是 MTK `boot_tag`、`boot_reason` 在哪个偏移"未证 | 反编译 `sub_460247EC` / `0x46006244` 一带，认出 `boot_reason` 的读点 |

**关于 `video_*` 那一族的一条决定性（但负面的）扫描**：
LK 的 `cfb_console` 一定带 `fontdata_8x16`。我用它的 `'!'` 字形特征串
`00 00 18 3C 3C 3C 18 18 18 00 18 18 00 00 00 00` 扫全 payload：**只 1 命中**
（`0x46079AD0`，⇒ 表基推测 `0x46079AC0`）。按该基址解 `'.'`(0x2E) / `'0'`(0x30) / `'A'`(0x41) 三个字形，
**全部与 `fontdata_8x16` 不符** ⇒ 那 1 处命中是巧合，**本镜像没有 `fontdata_8x16`**。
且没有任何 `LDR/LDR.W + ADD PC` 引用指向该区域。【离线验证】

---

## 4 第 3 件事：构建（fail-closed，原文）

### 4.1 我独立复核过的构建器前置条件（这些还没轮到执行，但我先算过）

```
stock sha256      a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af   ✔ 与 profile 一致
stock size        1,048,576 B  == partition_size 0x100000                            ✔
tail 0x7C440..0x100000  539,584 B, all_zero = True, 最后非零字节 0x7C433              ✔
```
（`build/build_arm32_lk.py` 第 1/2 步就是这三条；它们在 `Arm32MirrorConfig.from_profile()` **之后**才跑，
所以本轮没被执行到。）

### 4.2 实际命令与完整输出（**这就是"红了就停"的那一下**）

```
$ python build/build_arm32_lk.py \
    --profile profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml \
    --stock <…>/lk.img \
    --out out/mt6797/lk-safe.img
Traceback (most recent call last):
  File "G:\work\lk-forge-public\build\build_arm32_lk.py", line 355, in <module>
    raise SystemExit(main())
                     ~~~~^^
  File "G:\work\lk-forge-public\build\build_arm32_lk.py", line 291, in main
    cfg = Arm32MirrorConfig.from_profile(prof)
  File "G:\work\lk-forge-public\core\arm32_mirror.py", line 395, in from_profile
    raise Arm32MirrorConfigError(
        f"ARMv7 profile missing {len(missing)} required symbol(s): {', '.join(missing)}"
    )
core.arm32_mirror.Arm32MirrorConfigError: ARMv7 profile missing 8 required symbol(s):
get_pllk_log_buf, set_clr_fastboot_mode, video_putc, video_cls, gd_ptr, log_hdr_ptr, g_boot_arg, video_ctx
EXIT=1
```

**这条红的说清了什么、没说清什么**（避免误读）：

- 它**在 `from_profile()` 的最后一步**才抛（符号表在 `:333-395`，而 `alias_base`/`slot_policy`/`[layout]`/
  `[hooks]` 的校验在 `:238-330`）。⇒ **落点、槽策略、钩点三件套、`mirror_va >= heap_end_value`、
  `mirror_off+mirror_size <= sltx_off`、`sltx_max_end <= policy_off` 这些全过了**，唯一没过的是符号。
- 它**不是**"坐标写错了" "SHA 不匹配" "尾部非零"。这三条我另外单独验过（§4.1）。

### 4.3 计划改动表（**没有写过盘**；"新字节"是拿仓内编码器算的，可复跑）

| # | name | 坐标 | file@ | 长度 | 原字节（现读） | 计划新字节 | 状态 |
|---|---|---|---|---|---|---|---|
| 1 | `hook_fastboot_init_bl` | bin `0x2A710` | `0x2A910` | 4 | `00f082fd` | `1ff06cf8` | 未写入 |
| 2 | `hook_boot_linux_bl` | bin `0x2A6F0` | `0x2A8F0` | 4 | `fff71cfe` | `1ff07ef8` | 未写入 |
| 3 | `hook_stub_str_term` | bin `0x497EA` | `0x499EA` | 2 | `0a5b` | `0a00` | 未写入 |
| 4 | `stage0_bootstrap_stub` | bin `0x497EC` | `0x499EC` | ≤ `0xE0` | `"I2C-LK] SLAVE_AD…"` | **未生成**（镜像器先抛错） | 未写入 |
| 5 | `hook_heap_end` | bin `0x454B0` | `0x456B0` | 4 | `00004046` | `00003046` | 未写入 |
| 6 | `mirror_stage0` | file `0x7D000` | `0x7D000` | `code_size` | 全零 | **未生成** | 未写入 |
| 7 | `sltx_module` | file `0x84000` | `0x84000` | — | 全零 | 不带（见下） | 不适用 |
| 8 | `policy_page` | file `0xFC000` | `0xFC000` | 32 | 全零 | `PLCY` 页，flags = `0` | 未写入 |

新字节的来源（可复跑）：

```
hook_fastboot_init_bl = encode_thumb2_bl(0x4602A710, 0x460497EC) = 1ff06cf8
hook_boot_linux_bl    = encode_thumb2_bl(0x4602A6F0, 0x460497F0) = 1ff07ef8
hook_heap_end         = struct.pack("<I", 0x46300000)            = 00003046
```

**为什么这两档都没选 `--compile-slot-c` / `--enable-policy`**（派活单要求写理由）：
本单是"第一颗镜像"，判据是"只改声明的那几段字节 + 能被反解"。这两档都会让改动面变大，而且都要先过
它们各自的闸门：

- `--compile-slot-c`：要把 `slot_c/src/slot_universal.c` 用 clang 编成 ARMv7 SLTX 再放进 `0x84000`。
  它**多依赖三个工具链产物**（clang / lld / llvm-objcopy 三件套必须在 PATH 里）和一次跨架构仿真，
  而第一颗镜像的验收标准是"字节可反解"，不是"UI 能画"。而且 `slot_universal.c` 的 UI 参数是按
  y7s 的 1080×2340 写的，本机 1920×1200（横屏）**还没有出过参数**（DESIGN §1.3 已点明）。
  ⇒ 本单**不带**，留作第 2 颗（那时才谈 UI）。
- `--enable-policy`：会把 POLICY 页写成 `FLAG_SLOT_EXEC|FLAG_BOOT_BANNER|FLAG_OVERLAY_ALL|FLAG_PROTECT_ALL`
  = 打开"执行槽模块 + 开机横幅 + 写保护"。但**没有 SLTX 模块**时 `FLAG_SLOT_EXEC` 没有对象；
  而 `FLAG_BOOT_BANNER` 会让 Stage-0 在开屏叠加横幅（本机显示路径**还没验过**）。
  ⇒ 本单走默认 `policy_flags = 0`（**全关 = fail-closed**），让第一颗镜像"除了 6 段什么都不动"。
  ⚠ 注意 `build_arm32_lk.py` 无论如何都会写 32 B POLICY 页（`write_policy=True` 是硬编码），
  所以第 8 行那 32 B **一定**进声明表——这是上游行为，不是我们加的。

---

## 5 第 4 件事：差异闸门

### 5.1 产品闸门：跑不了（如实说）

`verify/diff_gate.py` 需要三样：`--base`、`--img`、`--declared`。
本单**没有产物**（§4.2），因此**没有 `img`、没有 `declared.tsv`**。
⇒ 「证明改动字节集合 == 声明集合」这件事，本单**没有对产品做过**。这是本单最大的缺口，不掩盖。

### 5.2 机制自证 A/B/C（用**真字节**，不是合成数据；但**不是产品镜像**）

> 口径说明：这一段证明的是**闸门本身不空转**——它会在"声明与改动不相等"时真红、改回后真绿。
> 它**不能**替代 §5.1 的产品闸门，产物仍然不存在。

做法：取一份 stock 副本当 `base.img`，把 `hooks.fastboot_init_call_bin` 那 4 B 清零当 `img.img`
（这不是我们的产物，只是给闸门喂一段**真改动**），`declared.tsv` 只声明那一段。

```
base sha a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
img  sha 6f15198b58ac87161b91d1994d30869007639fe00fb2a2bec4c8b0d9f5c87663
changed bytes: 3
```

**[A] 正控制（真改了、也真声明了）→ 绿**

```
BASE     …/gate/base.img (1048576 B)
IMG      …/gate/img.img (1048576 B)
DECLARED …/gate/declared.tsv (1 intervals)
DIFF     total=3 outside=0 stale=0
  OK    demo_only_hook_fastboot_init_bl changed=    3 / span=    4
VERDICT: PASS
EXIT=0
```

**[B] 负控制（把 declared.tsv 改一行：区间 `0x2a710..0x2a714` → `0x2a6f0..0x2a6f4`）→ 真红**

```
--- declared.tsv (modified one line) ---
name	kind	coord	start	end
demo_only_hook_fastboot_init_bl	patch	bin	0x2a6f0	0x2a6f4

BASE     …/gate/base.img (1048576 B)
IMG      …/gate/img.img (1048576 B)
DECLARED …/gate/declared.tsv (1 intervals)
DIFF     total=3 outside=3 stale=1
  STALE  demo_only_hook_fastboot_init_bl changed=    0 / span=    4
FAIL outside-union diffs (3): 0x2A911, 0x2A912, 0x2A913
VERDICT: FAIL
EXIT=1
```
（G1 与 G2 同时咬住：3 个字节落在声明之外，且声明的那一段 0 改动 ⇒ `stale`。）

**[C] 改回后复跑（并开 `--selfcheck` 让闸门自己再插一个越界翻转）→ 绿**

```
$ sha256sum declared.tsv declared.tsv.bak
75ce3e52a737838b434374159fa4b83b7cabf18cc59bd23e5b98162220ade354 *declared.tsv
75ce3e52a737838b434374159fa4b83b7cabf18cc59bd23e5b98162220ade354 *declared.tsv.bak

BASE     …/gate/base.img (1048576 B)
IMG      …/gate/img.img (1048576 B)
DECLARED …/gate/declared.tsv (1 intervals)
DIFF     total=3 outside=0 stale=0
  OK    demo_only_hook_fastboot_init_bl changed=    3 / span=    4
SELFCHECK TRUE-RED: outside 1-byte flip at file@0x200 caught
VERDICT: PASS
EXIT=0
```

### 5.3 仓内自带闸门自测

```
$ python verify/diff_gate.py --selftest
PASS diff_gate selftest (pos=PASS, neg1_outside=TRUE-RED, neg2_stale=TRUE-RED)
EXIT=0
```

---

## 6 仓状态（判据 4）

```
$ git status --porcelain
?? docs/DESIGN-20270102-mt6797-profile-checklist.md      <- 他人产出（PROF-20270102），非本单
?? docs/RE-20270102-mt6797-lk-coords.md                  <- 他人产出（RE-20270102），非本单
?? logs/                                                 <- 派活单提供的本地取证件，开工前就在
?? profiles/devices/generic/                             <- 本单（+ 他人骨架，见下）
?? profiles/soc/mt6797.toml                              <- 本单（+ 他人骨架，见下）

$ git diff --stat            # 已跟踪文件：空
$ git diff --cached --stat   # 暂存区：空
```

**改动归属（必须写清，否则这条会被误读）**

- 本单**只写** `profiles/devices/generic/mt6797-wuxga/device.toml`、
  `profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml`、`profiles/soc/mt6797.toml`
  三个文件（都是 PROF-20270102 建的空骨架，**未跟踪**、不是"既有上游文件"），加本报告。
- **没有触碰** `build/`、`core/`、`verify/`、`scripts/`、`slot_c/`、任何既有 profile。
  ⇒ `git diff --stat` 为空，判据「没有我未列出的改动」在**已跟踪文件**层面成立。
- 仓外只在 `%TEMP%\build-20270102-mt6797\` 放了分析中间件（包装 ELF / `.i64` / 闸门演示图），
  全部不在仓内，也不含原厂镜像副本。

公开仓卫生：`python verify/check_public.py` → `PUBLIC-GUARD: PASS`（5/5 PASS，本轮现跑）。

---

## 7 还没验证的东西（正面清单，不掩盖）

### 7.1 结构性缺口（挡住本单的那一条）

- **U-1 8 个必填符号没有证据**（§3.5）。这是构建红的**唯一**原因。
- **U-2 `video_*` / `gd_ptr` / `video_ctx` 很可能在本镜像里不存在**（§3.5 的字形扫描 + 串扫描）。
  若属实，这 4 个不是"还没找到"，而是"**这台机的 LK 没有 cfb_console，ARMv7 mirror 的
  L1ApiTable[21..23] 与 [5]/[23] 在这台机上是空槽**"。

### 7.2 落点相关的未闭合项

- **U-A MMU 页表没有直接读到**（§2.3 末尾）。"mapped RW"是由"dlmalloc 会写这段"反证的，
  不是读页表拿到的。要一手证据：追 `sub_46026724`（唯一 `mcr p15,0,r3,c2,c0,0`）拿到 TTBR0，
  dump 一级页表。
- **U-B 1 MiB 窗口够不够没验**：收窄后堆 = `[0x460A2FDC, 0x46300000)` = 2.36 MiB（原 3.36 MiB）。
  LK 峰值堆占用**没有实测**（要真机或完整仿真）。本轮只保证"少给了 1 MiB，仍留 2.36 MiB"。
  【推测】够用。
- **U-C 窗口里有没有被 LK 硬编码访问的字**：分两半，一半做了一半没做（本轮现跑，如实贴）。
  - **做了一半（PIC 字面量解析）**：把全镜像的 `LDR/LDR.W + ADD Rd,PC` 取址全部解回**绝对 VA**
    （共解出 **2,419** 个目标），再问"有没有落在
    `[0x46300000,0x46306000)` 或 `[0x46310000,0x46320000)`"：
    ```
    PIC-resolved targets inside the two RAM windows: []
    ```
    ⇒ **没有任何 PIC 取址指向我们这两块窗口**。这一条是硬结论。【离线验证】
  - **没做的那一半（ARM 态绝对字面量 / 裸字扫描）**：对全分区 4 字节字做"值落在窗口内"的裸扫描，
    命中 **170+** 处。但抽样反汇编证实这些**全是指令对**、不是指针，正是 RE 单 U9 警告过的假阳性：
    ```
    0x46000A78: 00 95 31 46 -> str r5,[sp]      | mov r1,r6      (字面值 0x46319500)
    0x4602CE78: 21 46 30 46 -> mov r1,r4        | mov r0,r6      (字面值 0x46304621)
    ```
    ⇒ 裸扫描**不能**当证明用。要把这条补成一手证据，必须按控制流逐函数枚举字面量
    （即 RE 单 U9 说的那件事），本单没做。**这是 U-C 的未闭合部分。**

### 7.3 钩点 / 行为相关

- **U-D `stub_slot` 是否可执行（MMU 属性）**：`0x497EC` 在 `.rodata` 段里。它是 RX 还是 RWX，
  没有取证到（RE 单 U15 同）。⇒ Stage-0 stub 落在那里能不能跑，**只有 Unicorn 仿真或真机能答**。
- **U-E `boot_linux_call_bin` 钩子的语义**：改了 `0x2A6F0` 之后，`mt_boot_init` 的早引导路径会先走
  Stage-0 再 decide。这段行为**没有被仿真过**（本单没有产物）。
- **U-F `lk2` 能不能兜底**：仍 UNKNOWN（日志只有 `lk active = 0, lk2 active = 0`）。
- **U-G `set_clr_fastboot_mode` 的机制**：本机不走 `0x5B4`。

### 7.4 闸门相关

- **U-H 产品闸门没跑**（§5.1）。只有机制自证。
- **U-I `out/generic/mt6797-wuxga/lk-stock-a4366a80/` 里没有任何产物**，`out/` 目录不存在。

### 7.5 明确不是本单结论的话

- 本报告里**没有任何"能上机"的判断**。红停在这里；即使将来构建绿了，按 `AGENTS.md` §3
  也还要过 `verify/run_all.py` 全项 + Unicorn 真字节仿真 + 独立审计 + 冷启动回读，
  才谈得上"可以刷工作槽"。
- 本单**零设备动作**：未运行 fastboot / adb / mtkclient，未读写任何设备，未联网。

---

## 8 解除阻塞的两条路（请领导选）

### 方案 A：继续对这颗镜像做逆向，补齐 4 个函数/数据符号

针对 `get_pllk_log_buf` / `log_hdr_ptr` / `set_clr_fastboot_mode` / `g_boot_arg`。

要做的事（纯离线，不需要设备）：

1. 定位 `log_store_init`：`"log_store_init start."`(VA `0x46048992`) 与
   `"LK_LOG_STORE] the mirror buf addr is 0x%x…"`(VA `0x46053E15`) 两条串在**静态引用扫描下都是 0 命中**
   ⇒ 说明它们的引用者不在"16 位 `LDR` + `ADD PC`"或"32 位 `LDR.W` + `ADD PC`"这两种形态里。
   下一步该做的是：反编译 `0x46053DD1` 附近的**整条 `.rodata` 邻域**找同族串的引用者，
   再沿 `dprintf` 的调用者倒推（`dprintf` = `sub_46031568`，RE 单已定名）。
2. `set_clr_fastboot_mode`：先把 `0x1000D0xx`（GPIO/EINT）与 PMIC 访问原语认出来，
   再看"开机标志"的读写在 `sub_46006490` / `sub_460064E0`（`mt_boot` 里的 key 判定族）附近有没有痕迹。
3. `g_boot_arg`：反编译 `sub_460247EC`（写 `boot_mode = 8/0`）与 `0x46006244`（boot menu 环），
   把 `boot_reason` 的偏移钉出来。

产出填回哪里：`profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml` 的 `[[sym]]`，
本报告 §3.5 表逐行消掉。

### 方案 B：先解决「这台机没有 cfb_console」这个结构性问题（**上游改动**，profile 里绕不过去）

针对 `video_putc` / `video_cls` / `gd_ptr` / `video_ctx`。

`core/arm32_mirror.py:80-132` 的 `REQUIRED_FUNC_SYMS` / `REQUIRED_DATA_SYMS` 是**按 MT6768（y7s）**
的 L1ApiTable 形状写死的。MT6797 这颗 LK 没有 `cfb_console` ⇒ 这 4 个槽永远填不出来。

建议（需要维护者点头，本单**没有动上游代码**）：

- 把 `video_putc` / `video_cls` / `video_ctx` / `gd_ptr` 从 REQUIRED 移到 OPTIONAL，
  并规定"缺项时 L1ApiTable 对应槽写 0"，同时在 `slot_c` 侧把"槽为 0 ⇒ 该能力不可用"变成显式返回值
  （现在是 `api->video_putc(...)` 直调，0 会跳飞）。
- 或者新增一个 `[mirror] console = "uart" | "fb"` 的 profile 开关，`uart` 档不要求这 4 个符号。

⚠ 这两条都**改上游**，按 `AGENTS.md` §4 要走独立小分支 + PR + `verify/run_all.py` 全绿 + 人类确认。

---

## 9 附：本单用到的可复跑命令

```bash
# 1) 基座复核
cd "<读回件目录>" && sha256sum lk.img && stat -c '%s bytes' lk.img
xxd -s 0x456B0 -l 4 lk.img        # heap_end 常量 00 00 40 46
xxd -s 0x7C354 -l 4 lk.img        # 堆起点常量 dc 2f 0a 46
xxd -s 0x2A910 -l 4 lk.img        # fastboot_init BL 00 f0 82 fd
xxd -s 0x2A8F0 -l 4 lk.img        # boot_linux    BL ff f7 1c fe
xxd -s 0x499EA -l 2 lk.img        # 串收尾     0a 5b
xxd -s 0x499EC -l 16 lk.img       # stub 槽    "I2C-LK] SLAVE_AD"

# 2) 尾部全零 / 最后一个非零字节
python -c "import pathlib;d=pathlib.Path('lk.img').read_bytes();t=d[0x7C440:0x100000];\
print(len(t),all(b==0 for b in t),max(i for i,b in enumerate(d) if b))"

# 3) 用仓内编码器双向复核两条 BL（应复现原厂字节）
python -c "import sys;sys.path.insert(0,'.');from core.arm32_mirror import encode_thumb2_bl as e;\
print(e(0x4602A710,0x4602B218).hex(), e(0x4602A6F0,0x4602A32C).hex())"

# 4) profile 链 + 落点 + 钩点
python -c "import sys;sys.path.insert(0,'.');\
from core.profile_loader import load_profile_with_meta;import pathlib;\
p=pathlib.Path('profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml');\
pr,ch=load_profile_with_meta(p);print([str(x) for x in ch]);print(pr['layout']);print(pr['hooks'])"

# 5) 构建（应红，且红在符号表）
python build/build_arm32_lk.py --profile profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml \
  --stock "<…>/lk.img" --out out/mt6797/lk-safe.img

# 6) 闸门（机制自证）
python verify/diff_gate.py --selftest
python verify/diff_gate.py --base <base.img> --img <img.img> --declared <declared.tsv> --selfcheck

# 7) 仓状态
git status --porcelain && git diff --stat
python verify/check_public.py
```
