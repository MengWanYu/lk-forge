# DESIGN 20270102 · MT6797 机型档案骨架与字段清单（PROF-20270102）

> 角色：lk-forge 数据/档案员（**只做离线**，零设备动作、不联网、不写实现代码）。
> 交付：三份新增档案 + 本清单。判据：①三份 TOML 可被 `tomllib` 解析；②清单里每个字段都能指到上游
> `文件:行号`；③仓里除这三份新增件外 0 改动。
>
> 证据等级（全文统一）：**【离线验证】**＝本轮命令/文件字节直接支撑；**【源码】**＝上游源码或注释可查；
> **【推测】**＝无执行输出，只有推理。凡无支撑一律 `UNKNOWN`。
>
> 关于本文件名带日期：`AGENTS.md` §4 要求"不在仓内堆过程日志、不新建带日期的一次性文档"。
> 本文件是派活单 PROF-20270102 **指定路径**的一次性清单（用户口径优先于仓规）；
> 结论稳定后应并入 `docs/PORTING*.md` 并删除本文件，不要长期并存。

---

## 0 目标与失败方向（先写，再动手）

- **目标**：把 MT6797 这台机的三层档案（soc / device / fw）按上游**真实 schema** 建出来，并把
  "哪些字段被谁读、我们有没有值、没值需要什么证据"一次讲清。
  **使用场景**：下一单（RE-20270102）派活时，任何人只看本文件就知道该测什么、测出来往哪填、
  以及哪几项不填就不能上机 —— 不必翻四份脚本，也不会拿 Z8 的 v24 坐标当本机坐标。
- **失败方向**：本单零设备动作（未运行 fastboot / adb / mtkclient，未读写任何设备），
  失败只可能是"文档写错"，**重启即回原厂、不需要 BROM**。
- 本单**不产出**可执行代码、构建器、闸门脚本或任何逆向结论。

---

## 1 一屏结论

### 1.1 已经能填的值（全部有字节/日志支撑）

| 值 | 所在文件 | 等级 |
|---|---|---|
| `[soc].name="MT6797"` / `arch="armv7"` / `isa="arm32"` | `profiles/soc/mt6797.toml` | 【离线验证】 |
| `[image].alias_base = 0x46000000` | `profiles/soc/mt6797.toml` | 【离线验证】 |
| `[slot_policy] mode/work/fallback/auto_fallback/recovery_method`（5 键，逐键证据见 §5.2） | `.../device.toml` | 【离线验证】+【源码】 |
| `[layout].partition_size = 0x100000` | `.../device.toml` | 【离线验证】 |
| `[screen] 1920 × 1200 × 32bpp` | `.../device.toml` | 【离线验证】 |
| `[device].vendor/device/soc` = generic / mt6797-wuxga / MT6797 | `.../device.toml` | 【源码】（目录命名约定，非测量值） |
| `[image].sha256 = a4366a80…` / `payload = {bin=0x200, size=0x7C234}` / `alias_base` / `allow_bin` | `.../fw/lk-stock-a4366a80.toml` | 【离线验证】 |
| 44 个 `[[sym]]` 的**名字**（地址 0 条） | soc（1 条）+ fw（43 条） | 【源码】（清单来自 `core/arm32_mirror.py:80-132`） |

### 1.2 UNKNOWN 一共 4 类 —— 这是"还缺哪些测量"的正面回答

| 类 | 缺什么 | 数量 | 能不能离线拿到 |
|---|---|---|---|
| A 反汇编类 | 44 个符号的 `addr`/`isa`；`[hooks]` 7 个硬取键 + 4 组可选键；`[bdev]` 2 个位移；`[log]` 3 个位移 | 44 + 11 + 5 | **能**：只用仓外那份本地读回件 `lk.img`，零设备 |
| B 镜像内空洞类 | `[[cave]]` 候选与 `exec_verified` 依据 | 全部 | **能**：`scripts/scan_holes.py` 只读 |
| C 运行期内存图类 | `[layout]` 五个槽/POLICY/expdb 坐标 + ARMv7 的 mirror/sltx 六个 | 11 | **半能**：要反汇编出 MMU 映射窗口，不需要刷机 |
| D 机型元数据类 | `model`、`maintainer`、`key_scheme`、`orientation`、`stride_align_px`、`[soc].family` / `page_size` / `block_size` | 8 | **部分不能**：`model` 要一次只读 `getvar`（本单零设备动作 ⇒ 留着） |

### 1.3 三条"先别跑"的红线

1. **不要用 `build/orchestrate.py` 跑本机档案**：它用 `lk_a/lk_b` 词表校验 `[slot_policy]`，
   而本机是 `lk/lk2` ⇒ 必然 `REFUSE`（实测见 §7.3）。它还会在更早一步按架构拒绝（§2.1）。
2. **不要依赖 `[layout]` 的默认值**：默认 `slot_off=0x700000` / `asset_off=0x720000` / `policy_off=0x7F0000`
   （`core/layout.py:22-26`）**都大于本机整个 1 MiB 分区**。本档案故意写 `"UNKNOWN"`，
   让任何 `int()` 立刻抛错（实测见 §7.3）。
3. **不要把分区尾部当"可执行空洞"**：实测 preloader 只装载 `LK addr: 0x46000000, size: 0x7C240`，
   即 `file@0x200..0x7C440`；`file@0x7C440..0x100000`（0x83BC0 = 540,096 B，实测**全零**）**不会进 RAM**。
   `logs/INTAKE-20270102-mt6797.md` §6.1 里"剩余 ~516 KiB 空洞、空间够用"的假设必须按这条修正：
   尾部只能"存数据"，不能当"会被执行的槽区"。等级：长度与零区【离线验证】；
   "不装载即不执行"是【推测】（要 preloader 侧取证才算定论）。

---

## 2 这台机器缺哪几项就无法上机

**判断（与派活单一致，这里给机制级理由）**：下面 4 项，缺任何 1 项都不该上机。
它们不是"同一件事的四个说法"，各自堵的是一条独立的失败路径：
**挂载点**（往哪钩）、**载体位置**（stage-0 放哪）、**内存所有权**（那块 RAM 归谁）、
**运行期地址**（跳过去落在哪）。四者构成一条链，断一环，前面三项都白做。

| # | 缺的项 | 缺了会怎样（机制） | 消费点 / 失败形态 | 证据要求（RE-20270102） |
|---|---|---|---|---|
| 1 | `[hooks].fastboot_init_call_bin` + `fastboot_init_call_expect` | ARMv7 路线把"强制 fastboot 门"挂在**唯一**那条 `mt_boot_init -> fastboot_init` 的 BL 上（y7s 就是改这 4 字节）。没有它，就没有"能保证进 fastboot"的挂载点；后面所有兜底（POLICY / boot_ticket / A/B 记账）全部无处落脚 | `core/arm32_mirror.py:267-277` **硬取** ⇒ 缺表/缺键直接 `Arm32MirrorConfigError`；即使绕过也写不进镜像 | ① 定位 `mt_boot_init`；② 证明到 `fastboot_init` 只有一条 BL；③ 给出 bin 坐标 + 该处 4 B 原值 + 原 BL 目标 |
| 2 | `[hooks].stub_slot_bin` + `stub_slot_max` + `stub_slot_expect_prefix` | Stage-0 stub 必须落在**已装载 LK 镜像内**的零跑段（y7s：224 B、0 内部引用），因为 preloader 装载完之后它还得留在 RAM 里。写进分区尾部（§1.3-3）根本不会进 RAM | 同上硬取。缺了 ⇒ 没有任何"stage-0 在 RAM 里活着"的位置 ⇒ 每次实验都只能改静态镜像，一次写错就没有第二级 | ① 零跑段扫描（`scripts/scan_holes.py` 只读）；② 段内 0 引用；③ 与 4 KiB RX 页共享；④ 原字节前缀 |
| 3 | `[hooks].heap_end_bin`（+ `heap_end_expect` 4 B + `heap_end_value`） | Mirror/SLTX 要独占一段 RAM，而那段必须在 LK 的 RWX 映射里、又**不许与 dlmalloc 堆重叠** ⇒ 必须把 `_heap_end` 常量收窄（y7s：0x4CD00000 → 0x4CCC0000，腾出 64 KiB） | `core/arm32_mirror.py:315-321`：给了 `heap_end_bin` 就必须有 4 B expect 与 value，且 `mirror_va >= heap_end_value`，否则抛错。不给 ⇒ stage-0 落在堆里，迟早被 malloc 踩掉 | ① 找到唯一引用 `_heap_end` 常量字的指令（y7s 是 `heap_init` 经 GOT 取）；② 证明改它不影响别的分配器路径；③ 给出旧值与新值 |
| 4 | `[layout].mirror_va` 与 `[layout].sltx_va`（配套 `mirror_off` / `mirror_size` / `sltx_off` / `sltx_max_end`） | 这两处是**运行期**落点：file 侧的 `mirror_off`/`sltx_off` 决定"写进分区哪里"，VA 侧决定"跑在哪"。两者对不上 ⇒ 跳进野生内存 | `core/arm32_mirror.py:251-262` 缺省会套 **y7s 的** `0x4CCC0000 / 0x4CCD0000` —— 对本机是**完全错误的地址**；`build/build_arm32_lk.py:85-88` 还要求 `[mirror_off, partition_size)` 在 stock 里 100% 全零，否则拒绝构建 | ① 反汇编出 LK 的 MMU 映射表（哪段 RWX、多大）；② 尾部全零段的准确起点/长度；③ `mirror_va` 必须 ≥ 收窄后的 `heap_end_value` |

### 2.1 为什么这四项不能靠"先跑起来再说"

- 上机判据在 `AGENTS.md` §3：**先离线后真机**，且"冷启动才算闭合"。本机现在连
  `build/build_arm32_lk.py` 都过不去（`[layout]` 是 UNKNOWN ⇒ `Arm32MirrorConfig.from_profile()`
  在 `mirror_off` 就抛错，实测 §7.3），所以**不存在"先跑起来"这个选项**。
- 即便这四项齐了，`lk2` 是否真能兜底仍是 UNKNOWN（§5.2）。所以在拿到 `lk2` 证据之前，
  本机的**唯一**不可自愈风险是"改坏了 `lk`，只能靠 BROM"（`recovery_method="brom_vcom"`）。

### 2.2 四项之外还有"能构建但不敢上机"的软阻塞（分级）

| 级别 | 项 | 缺了的影响 |
|---|---|---|
| 中 | `[bdev].read_off` / `[bdev].read_block_off` | 分区读写钩子落错位移 ⇒ 读盘路径先崩。缺省会静默套 Z8 布局（`core/bdevmap.py:43-63`） |
| 中 | `[log].size_off/start_off/len_off` | 日志环头三位移错 ⇒ 面板/日志功能读到野指针。缺省同样静默套 Z8（`core/logmap.py:36-56`） |
| 中 | `[device].key_scheme` | 按键判定错 ⇒ 物理键进不了菜单（`core/keymap.py:18-27` 只收 legacy/mt6991） |
| 低 | `[screen].stride_align_px` | UI 花屏/错行（`core/fbstride.py:17-34` 只收 1/32） |
| 低 | `[device].model` / `maintainer` / `[soc].family` | 只是显示与归档；不影响启动 |
| 低 | `[[cave]]` | 只影响"有没有别的可执行洞"；四项齐了才谈得上 |

---

## 3 本机走哪条链（**先看这一节**，避免照着 v24 档案填）

| 链条 | 入口 | 对本机 |
|---|---|---|
| v24 / ARM64 镜区编排（`[[patch]]`/`[[trampoline]]`/`[arena]`/`[[slot]]`） | `build/orchestrate.py` + `build/plan.py` | **不适用**：`build/orchestrate.py:1289-1301` 见到 `[device].arch="armv7"` 或基座 `arch=armv7` **直接 refuse**（原文："当前镜区编排与 v24 补丁链仅支持 ARM64 LK2"） |
| **ARMv7 路线（本机主线）** | `build/build_arm32_lk.py` + `core/arm32_mirror.py` | **适用**：`core/arm32_mirror.py:232-236` 要求 `[soc].arch=="armv7"`；构建器读 `[layout]`/`[hooks]`/`[[sym]]`（`Arm32MirrorConfig.from_profile()`，`:228-401`） |
| 主机侧控制（`lk32_ctl.py`） | `scripts/lk32_ctl.py` | 适用但默认指向 y7s（`:81` `DEFAULT_PROFILE`） |
| 通用总闸 | `verify/run_all.py` | 本机**零覆盖**（见 §6.4） |

**样板档案 = y7s**（`profiles/devices/vivo/y7s/device.toml` + `.../fw/a11-k68v1.toml`）：
同为 ARMv7 + non-A/B（lk/lk2），字段形状、`[hooks]` 三件套、符号命名都是现成先例。
**iqoo-z8 那套 v24 档案只作"字段清单"对照，不作模板。**

---

## 4 三层档案：这一单新增了什么

```text
profiles/
├── soc/
│   └── mt6797.toml                                    ← 新增（第 1 层：SoC 共享常量）
└── devices/
    └── generic/
        └── mt6797-wuxga/
            ├── device.toml                            ← 新增（第 2 层：机型共享）
            └── fw/
                └── lk-stock-a4366a80.toml             ← 新增（第 3 层：这一份原厂 LK）
```

- 文件名 `lk-stock-a4366a80` = 基座 sha256 前 8 位，便于同机型多份固件共存时区分版本。
- 继承链（实测 §7.2）：fw → device → soc；`core/profile_loader.py:195-204` 解析多级 `extends`，
  `:238-243` 按 `.../devices/<vendor>/<device>/fw/<fw>.toml` 判为 `layout="tiered"`，
  产物落 `out/generic/mt6797-wuxga/lk-stock-a4366a80/`。
- 目录用 `generic/`：本机没有任何厂商标识（零设备动作，读回件只有 `lk.img`/`expdb.img`）。
  `[device].vendor` 会参与归档目录名与 G2 的 Z8 特判（`build/orchestrate.py:953-958`），
  所以**不能**借用 `vivo`。

---

## 5 实测事实与关键机制

### 5.1 事实溯源（每个数字都可复跑）

行号指 `logs/expdb-mt6797-20270102.txt`（本地取证件，**未入库**，仓规 `AGENTS.md` §6）。

| 事实 | 值 | 来源 | 等级 |
|---|---|---|---|
| PMIC | MT6351（`CHIP Code = 0x5120`） | expdb:15 | 【离线验证】 |
| 存储 | 29820 MB（≈32 GB eMMC；blklen 512、nblks 61071360） | expdb:432 | 【离线验证】 |
| `lk` 分区 | `0x0B100000-0x0B1FFFFF`，2048 blocks = **1 MiB** | expdb:186 | 【离线验证】 |
| `lk2` 分区 | `0x0B200000-0x0B2FFFFF`，2048 blocks = 1 MiB | expdb:187 | 【离线验证】 |
| 双引导器状态 | `[BLDR] lk active = 0, lk2 active = 0` | expdb:255 | 【离线验证】/含义【推测】 |
| LK 装载 | `[PART] load "lk" from 0x000000000B100200 (dev) to 0x46000000 (mem)` | expdb:269 | 【离线验证】 |
| 装载长度 | `LK addr: 0x46000000, size: 0x7C240` | expdb:272 | 【离线验证】 |
| 32 位 ATAG | `[PLFM] boot to LK by ATAG.` | expdb:317 | 【离线验证】 |
| 面板 | `samsung_boe_wuxga_dsi_vdo_34pin_101` | expdb:315 / 561 | 【离线验证】 |
| 位深 / 像素格式 | `bits = 32`；`fill_rect_with_content_by_32bit_argb8888` | expdb:1123 / 1125 | 【离线验证】 |
| 分辨率 | `i= 1919, j= 1199`（含首尾 ⇒ 1920×1200） | expdb:1128-1129 | 【离线验证】 |
| lk.img sha256 | `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af` | 现算（§7.2） | 【离线验证】 |
| 容器 | 唯一 part `lk`：hdr 0x0 / data 0x200 / dsize 0x7C234 / padded 0x7C240 / next 0x7C440 / `img_list_end=0` | `core/lkprofile.py`（§7.2） | 【离线验证】 |
| 容器尾 + 尾部 | `container_end=0x7C440`；`file@0x7C440..0x100000` = 0x83BC0 B **全零**；最后一个非零字节 `0x7C433` | 同上 + 字节统计 | 【离线验证】 |
| 指令集 | `arch='armv7'`，理由"ARMv7 exception vector table at file@0x200 (8/8 vectors)" | `core/lkprofile.py`（§7.2） | 【离线验证】 |

### 5.2 `[slot_policy]`：两套词表，同一张表被两种校验读

| 消费者 | 读法 | 只接受 | 行号 |
|---|---|---|---|
| `build/orchestrate.py` | `validate_pair(work, fallback)`（**不传 mode**） | `lk_a` / `lk_b` | `:155-161` |
| `scripts/check_placement.py` | 同上（同样不传 mode） | `lk_a` / `lk_b` | `:106` |
| `scripts/slot_ctl.py` | `load_slot_policy()`（读 `mode`） | `ab`→`lk_a/lk_b`；`non_ab_lk2`→`lk/lk2` | `:396-397` → `core/slot_policy.py:152-210` |
| `core/arm32_mirror.py`（**本机主线**） | `validate_pair(work, fallback, mode=mode, slot_part=…)` | 同上 | `:243-248` |

⇒ 本机按 `core/arm32_mirror.py` + y7s 先例写 `non_ab_lk2 / lk / lk2`，
并接受 `orchestrate`/`check_placement` 的 `REFUSE`（§7.3 实测）。这是**结构取舍**，不是缺陷：
32 位机型的落点本来就不是 v24 链。建议上游让 `orchestrate.resolve_profile_policy()` 也读 `mode`
（`core/slot_policy.py:152-210` 已经支持），否则这台机永远过不了那条链。

本档案 5 个键逐条的证据来源（**每一键都不是实测，而是"先例 + 日志 + 缺省值"**）：

| 键 | 值 | 证据 |
|---|---|---|
| `mode` | `non_ab_lk2` | 本机无 `_a/_b` 分区（expdb:186-187）＋ 先例 `y7s/device.toml:11` |
| `work` | `lk` | 实测 preloader 装载 `lk`（expdb:269）＋ 先例 `y7s/device.toml:12` |
| `fallback` | `lk2` | 分区存在且同 sha（expdb:187 + 现算）＋ 先例 `y7s/device.toml:13`；**能否真兜底 = UNKNOWN** |
| `auto_fallback` | `false` | **本机没有任何自动回退的证据**（不许声称有）＋ 先例 `y7s/device.toml:14` ＋ 缺省 `core/slot_policy.py:197-198` |
| `recovery_method` | `brom_vcom` | 先例 `y7s/device.toml:15` ＋ 缺省 `core/slot_policy.py:199-200`；**本机未实测过该通道** |

### 5.3 `[device].arch` 是毒药键；32 位事实登记在 `[soc].arch`

| 读取点 | 行为 |
|---|---|
| `build/orchestrate.py:1289-1295` | `[device].arch == "armv7"` ⇒ 直接 `refuse(...)`（注释：v24 链仅支持 ARM64 LK2） |
| `core/lkprofile.py:1083-1090` | 同上，写进 `ValidationReport.errors`（构建验证必红） |
| `core/arm32_mirror.py:232-236` | 要求 **`[soc].arch`** 等于 `"armv7"`，否则抛 `Arm32MirrorConfigError` |

y7s 先例正是这么分的：`y7s/device.toml` 没有 `arch`，`profiles/soc/mt6768.toml:11-12` 有
`arch="armv7"`/`isa="arm32"`。我们照抄这个分工。

### 5.4 `[layout]` 是全量构造，且默认值是 Z8 的

- `core/layout.py:88-99` 一次读 5 个键并 `validate()` ⇒ 任一键不可用，整条链不可用；
  **不能"先填一个、其它用默认"**。
- 默认值（`core/layout.py:22-26`）前三个都 ≥ 本机 1 MiB 分区；
  `core/layout.py:45-48` 只校验 `[0x10000, 0x1000000)`，对 1 MiB 分区是**放行**的。
- `core/policy.py:52-57`：声明了 `[layout].partition_size` 后，`policy_off + 0x1000 <= partition_size`
  被强制 ⇒ 缺省 `policy_off=0x7F0000` 直接越界。**这条对我们有利**：忘记填 `policy_off` 会变成硬报错。

### 5.5 `[image].allow_bin` 的口径在上游不一致（源码级观察）

- `y7s/fw/a11-k68v1.toml:19` 写 `[0x200, 0x200+payload.size]`；
- `iqoo-z8/fw/os5-v24.toml:18` 写 `[0x200, payload.size]`；
- 消费者 `build/plan.py:213`、`:244-247` 拿它与 **claims 的 bin 偏移**比较（越界即 REFUSE）。

我们按 y7s 口径写 `[0x200, 0x7C434]`，并在文件里注明"本机无 claims ⇒ 该字段当前无人使用"。
**建议上游先统一口径再让人填。**

---

## 6 字段清单（按消费者分组；行号一律本单 `grep -n` 实得）

格式：**字段路径 | 含义 | 读取点（文件:行号） | 上游先例 | 我们的值 | 缺值时的证据要求**。
A/B/C 三组是派活单点名必查的脚本；E 组是本机主线（同样必须覆盖，否则档案填了也没用）。

### 6.1 A 组 — `build/orchestrate.py`（v24/ARM64 链；对本机不适用，但仍列全）

| 字段路径 | 含义 | 读取点 | 上游先例 | 我们的值 | 缺值时的证据要求 |
|---|---|---|---|---|---|
| `schema_version` | 档案格式版本 | 本文件**不读**（`build/plan.py:395-397` 才校验）；经 loader 合并 | 全部 | `2` | — |
| `[slot_policy].work` | 工作槽 | `:155-161` | `iqoo-z8/device.toml:10`、`y7s/device.toml:12` | `"lk"` | —（见 §5.2） |
| `[slot_policy].fallback` | 兜底槽 | `:155-161` | 同上 `:11` / `:13` | `"lk2"` | `lk2` 可兜底的证据（preloader 选槽分支 / `lk active = 1` 日志） |
| `[slot_policy].mode` | A/B 形态 | **本文件不读**（`core/slot_policy.py:175-176`） | `y7s/device.toml:11` | `"non_ab_lk2"` | — |
| `[features].write_guard` | 写保护守卫 | `:162-166`、`:244`、`:709` | `iqoo-z8/device.toml:15`、`ace-5-ultra/device.toml:12` | 省略（缺省 `True`，`:166`） | ARM64 v24 机制，ARMv7 不消费 ⇒ 不写 |
| `[image].sha256` | 基座指纹（G1） | `:707`、`:1076`、`:1534` | `z8 fw:16`、`y7s fw:16` | `a4366a80…` ✅ | — |
| `[image].path` | 基座文件路径 | `:1281` | `z8 fw:19` | **省略** | 由 `--base/--stock` 传入；仓规禁止本机绝对路径入库（`AGENTS.md` §6） |
| `[image].alias_base` | VA 别名基址 | `:427`、`:444`、`:488`、`:517` | `mt6768.toml:17`、`y7s fw:17` | `0x46000000` ✅ | — |
| `[image].append_limit` | `[[append]]` 上界 | `:920` | `mt6896.toml:18`、`mt6991.toml:28` | **省略** | 属 v24 链；本机不用，实测事实记在档案注释里（§1.3-3） |
| `[[sym]].name` | 符号名 | `:437` | 全部 fw | 44 条 ✅ | — |
| `[[sym]].addr` | 地址 | `:430`、`:432` | 全部 fw | **0 条有值** | §8 批 1 |
| `[[sym]].kind` | 决定拼接方式 | `:433-439`（`func`→`alias+addr`；`imm`→绝对值；其它→`alias\|low32`） | 全部 fw | 已按语义声明 | 与 `core/m3_payloads.py:178-183` 一起看（那里 `global` 固定 `0xFFFF000000000000\|addr`，ARMv7 不能用） |
| `[[sym]].hits` | 唯一性（多解=无解） | 本文件不读；`build/plan.py:130` | `z8 fw:23` | 省略（`None != 1` ⇒ 报缺口） | 反汇编后统计命中数 |
| `[[sym]].status`/`.why` | 显式标 UNKNOWN | 本文件不读；`build/plan.py:128` | — | 省略（无 `addr` 即 UNKNOWN） | — |
| `[[patch]].name` | 补丁名 | `:178`、`:210`、`:726` | `z8 fw:341`、`ace5 fw:455` | **无 `[[patch]]`** | 每条补丁要"原字节→新字节+站点坐标"实证 |
| `[[patch]].feature` | 与 `[features]` 联动 | `:712` | z8 | 无 | 同上 |
| `[[patch]].requires` | 依赖模块 | `:716` | z8 | 无 | 同上 |
| `[[patch]].container`+`.body_off` | 主键坐标（重签后成立） | `:672-679`（`patch_write_off()`） | `ace5 fw:457-458` | 无 | 先证明该 part 在镜像里（本机只有 `lk`） |
| `[[patch]].file` | 老口径坐标 | `:680-681`、`:723-730`（stock 上漂移必须 0） | z8 | 无 | 同上 |
| `[[patch]].expect_bytes` | 原字节断言 | `:733`、`:741-745` | z8/ace5 | 无 | 贴实测十六进制 |
| `[[patch]].write_bytes` | 替换字节（必须等长） | `:734-738` | z8/ace5 | 无 | 同上 |
| `[[trampoline]].builder`/`.owner` | 钩点由哪个模块发射 | `:529`、`:824`、`:827` | z8 | 无 | z8 专用机制，MT6797 无先例 |
| `[[trampoline]].home_off` | 蹦床偏移 | `:835`、`:838-841` | z8 | 无 | 同上 |
| `[[trampoline]].site_bin` | 钩点 bin 坐标 | `:842-843`（`file=0x200+site`） | z8 | 无 | 反汇编 |
| `[[trampoline]].expect_bytes` | 站点原字节 | `:844-849` | z8 | 无 | 反汇编 |
| `[[trampoline]].target` | 原 `bl` 目标 | `:851-856` | z8 | 无 | 反汇编 |
| `[[append]].name` | 追加段标签 | `:892` | — | 无 | — |
| `[[append]].src` | 源文件 | `:893-896` | — | 无 | — |
| `[[append]].sha256` | 源文件指纹（缺则 REFUSE） | `:898-904` | — | 无 | — |
| `[[append]].offset`/`.size` | 落点与长度 | `:906-907`、`:908-930`（≥容器尾、≤`append_limit`、基座该段全零） | — | 无 | 属 v24 链；本机尾部不进 RAM（§1.3-3） |
| `[device].arch` | 架构防呆 | `:1290-1295` | `ace-5-ultra/device.toml:36`（`arm64`） | **故意省略** | 见 §5.3 |
| `[device].vendor`/`.device` | Z8 特判 | `:956-958` | 全部 | `generic`/`mt6797-wuxga` | — |
| `[device].vendor/device`+`[firmware].version` | 归档目录名 | `core/profile_loader.py:248-272`（`:1593` 调用） | 全部 | ✅（§7.2 实测） | — |
| `[gates].g2_file_off` | Z8 专用 G2 坐标 | `:969-982` | **无先例** | 省略（G2 判 N/A） | 要有本机"补丁落点回读"判据才能定义 |
| `[firmware].claims` | claims 台账路径 | `:1320-1328` | `ace5 fw:14` | 省略 | §8 批 1（claims 是反汇编产物） |
| `[cave].bin`/`.end`（老式单表） | 洞边界 | `:1411-1421` | `z8 fw:328`、`template-minimal.toml` | 省略 | `[[cave]]` 列表形态由 `core/lkprofile.py:1061` 校验；先扫零跑段 |
| `[[slot]].{name,file,size,body_max,align,container_end,header.{magic,ver,entry_off}}` | 分区槽（32 B 头+body） | `:1442`、`:1456-1460` → `build/slot.py:62-95` | **无任何已入库 profile 使用** | 省略 | 属 v24 链 |
| `[slot].body_params` | 槽 body 生成参数 | `:1460` | 无先例 | 省略 | — |
| `[module].expected_sha` | 产物指纹参考 | `:1650` | `z8-v24-public.toml` | 省略 | 有产物才有意义 |

### 6.2 B 组 — `build/plan.py`（只出计划、不写镜像）

| 字段路径 | 含义 | 读取点 | 上游先例 | 我们的值 | 缺值时的证据要求 |
|---|---|---|---|---|---|
| `schema_version` | 必须 `== 2`（比 `:58` 的上限） | `:395-397` | 全部 | `2` ✅ | — |
| `[image].sha256` | 与 `--img` 比对 | `:406-408`、`:491` | 全部 | ✅ | — |
| `[image].allow_bin` | bootstrap 区间 | `:213`、`:244-247` | `z8 fw:18`、`y7s fw:19` | `[0x200, 0x7C434]` | 口径见 §5.5 |
| `[[sym]].name` | needs 查表 | `:121`、`:469` | 全部 | ✅ 44 条 | — |
| `[[sym]].addr`/`.status`/`.why`/`.hits` | 三条判据（没符号 / 无 addr 或 status=UNKNOWN / hits≠1） | `:126-130` | 全部 | 44 条全命中"缺口"（有意） | §8 批 1 |
| `[arena].ram_va`/`.size`/`.block`/`.align` | 模块区（RAM） | `:271-279`、`:489-490`、`:488`（缺 `[arena]` 而模块需要 ⇒ REFUSE） | `mt6896.toml:20-26`、`mt6991.toml:30-37` | **整个 `[arena]` 省略** | `lk_subimage:mods` + 2 MiB 块打包是 ARM64 机制；ARMv7 需要自己的内存图证据（§8 批 2） |
| `[[slot]]` | 槽坐标只许来自 profile | `:321-345`、`:342`、`:469` | 无先例 | 省略 | 属 v24 链 |

### 6.3 C 组 — `scripts/slot_ctl.py`（含 import 的 6 个 helper）

| 字段路径 | 含义 | 读取点 | 上游先例 | 我们的值 | 缺值时的证据要求 |
|---|---|---|---|---|---|
| `[slot_policy].{mode,work,fallback,auto_fallback,recovery_method,slot_part}` | 槽策略全集 | `:396-397` → `core/slot_policy.py:152-210`（各键 `:175-188`；缺省 `:197-200`；`slot_part` 缺省=work `:210`） | `y7s/device.toml:8-15` | 五键显式给（§5.2）；`slot_part` 省略 | — |
| `[layout].{slot_off,asset_off,policy_off,expdb_ring_off,expdb_ring_size}` | 槽/POLICY/expdb 五坐标 | `:407-416` → `core/layout.py:88-99` | `ace-5-ultra/device.toml:41-47`、`y7s/device.toml:17-30` | 全部 `"UNKNOWN"` | §8 批 2 |
| `[screen].stride_align_px` | 行跨距对齐（只收 1/32） | `:410`、`:417` → `core/fbstride.py:17-34` | `ace-5-ultra/device.toml:53` | `"UNKNOWN"`（→ 抛错，§7.3） | 面板 DSI/DBI 配置或显示驱动的 stride 口径 |
| `[device].key_scheme` | 按键方案（只收 legacy/mt6991） | `:411`、`:418` → `core/keymap.py:18-34` | `ace-5-ultra/device.toml:39` | `"UNKNOWN"`（→ 抛错） | board 层按键读取点反汇编（与 `mtk_detect_key` 同批） |
| `[log].{size_off,start_off,len_off}` | 日志环头三位移 | `:411`、`:419` → `core/logmap.py:36-56`（缺省套 Z8 `:38-42`） | `ace-5-ultra/device.toml:56-60` | **省略**（⚠ 见下） | LK 里 `PL_LOG_STORE` 头三字段位移 |
| `[bdev].{read_off,read_block_off}` | bio 读回调位移 | `:412`、`:420` → `core/bdevmap.py:43-63`（缺省套 Z8） | `ace-5-ultra/device.toml:62-65` | **省略**（⚠） | bio 结构体布局（`partition_read` 附近反汇编） |
| `[fastboot].{mblock_align,defer_stage_map}` | 分阶段装载参数 | `:413`、`:421` → `core/fastbootcfg.py:35-55`（缺省套 Z8） | `ace-5-ultra/device.toml:67-71` | **省略**（⚠） | ARM64 机制；MT6797 不适用 |
| `[[sym]]` | 目标符号表 | `:422` → `core/m3_payloads.py:164-186` | `y7s fw:57-431` | 44 条（无 addr） | §8 批 1；⚠ 该函数 `global` 固定 `0xFFFF000000000000\|addr`（`:180-181`）⇒ **ARMv7 会算错**，本机必须走 `core/arm32_mirror.py:333-395` |
| `[image].alias_base` | 拼 VA 用 | `core/m3_payloads.py:172` | 同上 | `0x46000000` ✅ | — |
| `[device].{model,soc,ambient_asset_off,maintainer}` | UI 页脚与资产落点 | `:99-117`、`:453-454` → `core/fbui_ambient_parts/assets.py:52-70`；`core/slot_c_build.py:140-152`（非字符串即抛错） | `ace-5-ultra/device.toml:31-39`、`y7s/device.toml:32-38` | `model`/`maintainer`=`"UNKNOWN"`；`ambient_asset_off` 省略 | `model`：一次只读 `getvar product` 或 DT model；`maintainer`：由真正维护者填（页脚显示 "Built by UNKNOWN"，可见失败） |
| `[features].slot_c` | 是否启用 C 槽 | `:458`、`:499` → `core/profile_loader.py:209-225`（非 bool 即抛错） | `ace-5-ultra/device.toml:13` | 省略（缺省 `False`） | 本机 UI 参数（1920×1200）还没出 ⇒ 不启用 |

⚠ `[log]`/`[bdev]`/`[fastboot]` 三组"省略"会**静默套用 Z8/ARM64 布局**
（`core/logmap.py:38-42`、`core/bdevmap.py:45-47`、`core/fastbootcfg.py:37-41`）。
本机在没取证前**不允许**用这三组去生成任何写设备的产物。写"省略"是为了不造假，不是"默认值也能跑"。

### 6.4 D 组 — `verify/run_all.py`（唯一总闸）

**结论：它一个 profile 字段都不直接读**，只消费两样：

| 消费对象 | 读取点 | 我们的状态 | 缺值时的证据要求 |
|---|---|---|---|
| profile **路径**（子进程参数） | `:50`（`SLOT_C_BUILD`）、`:52-53`（`SLOT_C_ANIM`）、`:140`（`EMU_V24`）—— 三处**全部写死** `profiles/z8-v24-public.toml` | 本机没有对应条目 | 新机型要进总闸，必须新增一条 `CHECKS` 项（`--profile` 指向本机 fw）＋ 一条 `DEVICE_TAGS`，否则"没跑"会被误读成"通过" |
| **设备标签表** | `DEVICE_TAGS` `:66-70`（`z8`/`y7s`/`mt6991`）；`--device` 的 choices `:154`；过滤 `:188` | **没有 `mt6797` 这个 key** ⇒ `--device mt6797` 直接 argparse 拒 | 新增 `mt6797: frozenset({"mt6797","armv7"})` ＋ 至少一条带该标签的检查 |
| 现有 armv7 标签的两条检查 | `:57`（`EMU_ARM32_Y7S`，heavy）、`:58`（`LK32_CTL_TEST`） | 都只认 y7s（`scripts/lk32_ctl.py:81` `DEFAULT_PROFILE`） | 本机要有自己的 ARMv7 检查；在此之前本机在总闸里**零覆盖** |

⇒ 这是"`SKIP` ≠ `PASS`"在档案层的体现：档案缺失不会让总闸变红，只会让本机**不被测**。

### 6.5 E 组 — **本机主线**：`build/build_arm32_lk.py` + `core/arm32_mirror.py`

（派活单只点名四份脚本；但本机是 ARMv7，真正消费这套档案的就是下面这些，
不覆盖它们则档案填了也没用。样板：`y7s`。）

| 字段路径 | 含义 | 读取点 | 上游先例 | 我们的值 | 缺值时的证据要求 |
|---|---|---|---|---|---|
| `[soc].arch` | 必须 `"armv7"` | `core/arm32_mirror.py:232-236` | `mt6768.toml:11` | `"armv7"` ✅ | — |
| `[soc].name` | SoC 名 | `core/profile_loader.py:280-295`、`core/arm32_mirror.py:437` | `mt6768.toml:9` | `"MT6797"` ✅ | — |
| `[device].model`/`.soc` | UI 显示名 | `core/arm32_mirror.py:436-437` | `y7s/device.toml:35-36` | `"UNKNOWN"` / `"MT6797"` | 见 §6.3 `model` |
| `[image].alias_base` | 身份映射基址 | `core/arm32_mirror.py:238-241` | `y7s fw:17` | `0x46000000` ✅ | — |
| `[slot_policy].{mode,work,fallback,slot_part}` | 槽策略 | `core/arm32_mirror.py:243-248` | `y7s/device.toml:8-15` | ✅（`slot_part` 省略=work） | — |
| `[layout].{mirror_size,mirror_va,sltx_va}` | Stage-0/SLTX 尺寸与运行期 VA | `core/arm32_mirror.py:251-254`（**缺省值是 y7s 的** `0x6000/0x4CCC0000/0x4CCD0000` ⇒ 不可省略） | `y7s/device.toml:20-28` | 三个 `"UNKNOWN"`（→ 抛错） | §2 第 4 项 / §8 批 2 |
| `[layout].{partition_size,mirror_off,sltx_off,sltx_max_end,policy_off,expdb_ring_off}` | 分区内布局 | `core/slotfmt.py:33-70` → `build/build_arm32_lk.py:80-90`、`:186-215`、`:314`；`scripts/lk32_ctl.py:147-149`（expdb 页数 = `expdb_ring_size/64`） | `y7s/device.toml:17-30` | `partition_size` ✅；其余 `"UNKNOWN"` | §8 批 2 |
| `[hooks]` 7 个硬取键 | 钩点三件套 | `core/arm32_mirror.py:267-277`（硬取）、`:311-330`（配套校验） | `y7s fw:21-31` | **整表省略**（缺表即 `missing [hooks] table in ARMv7 profile`） | §2 第 1/2/3 项 |
| `[hooks]` 4 组可选键（`heap_end_*`、`fastboot_logo_*`、`boot_linux_*`、`download_usb_read_*`） | 可选钩点（给了必须配套） | `core/arm32_mirror.py:278-306`、`:315-330` | `y7s fw:34-51` | 省略 | 同上 |
| `[[sym]]`（19 必填 func + 6 必填 data + 16 可选 func + 2 可选 data） | 名字清单与取值 | 清单 `core/arm32_mirror.py:80-132`；取值与 `isa` 校验 `:333-395` | `y7s fw:57-431` | 44 条名字已占位、**0 条有 addr** | §8 批 1；`isa` 必须 `thumb`/`arm`（写 `UNKNOWN` 会让"有 addr 没定指令集"立刻报错） |
| `[hooks].fastboot_logo_call_bin` × `g_menu_thread_created` | 给了前者就必须有后者 | `core/arm32_mirror.py:399-401` | y7s | 两者都没给 | — |

---

## 7 复现（判据里的每一条都贴输出）

### 7.1 改前 / 改后 `git status --porcelain`

改前（本单开始时，`HEAD = 42d7b7c409bf3a798d6a6c07cfee10c299cd2e15` = v2.6.0）：

```text
?? logs/
```

改后（三份新增件；`logs/` 是派活单提供的本地取证件，本来就未入库，**不是本单创建的**）：

```text
?? logs/
?? profiles/devices/generic/
?? profiles/soc/mt6797.toml
```

⇒ `git diff --stat` 为空（没有任何**跟踪文件**被改动）。

### 7.2 TOML 解析 + 继承链 + 身份（判据 1）

```text
$ python -c "import tomllib,pathlib; d=tomllib.loads(pathlib.Path(p).read_text(encoding='utf-8'))"
OK profiles/soc/mt6797.toml                                        ['image','schema_version','soc','sym']  1 syms
OK profiles/devices/generic/mt6797-wuxga/device.toml               ['device','extends','layout','schema_version','screen','slot_policy']  0 syms
OK profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml ['extends','firmware','image','schema_version','sym']  43 syms
```

用仓自己的 loader 复跑合并（`core/profile_loader.py`）：

```text
chain        [profiles/soc/mt6797.toml, profiles/devices/generic/mt6797-wuxga/device.toml,
              profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml]
identity     {'layout': 'tiered', 'vendor': 'generic', 'device': 'mt6797-wuxga', 'fw': 'lk-stock-a4366a80'}
artifact_dir out/generic/mt6797-wuxga/lk-stock-a4366a80
alias_base   0x46000000    soc_arch armv7
n_syms 44   with_addr 0
```

读回件字节复核（`core/lkprofile.py`，只读，不落盘）：

```text
sha256 a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
len 0x100000
parts [MtkPart(index=0, header_off=0, data_off=512, dsize=508468, padded_size=508480,
               next_off=508992, name='lk', maddr=0xFFFFFFFF, mode=0xFFFFFFFF, hdr_sz=512,
               img_type=0, img_list_end=0, align_sz=16)]
arch armv7   archv7 (32-bit LK; ARMv7 exception vector table at file@0x200 (8/8 vectors))
payload_off 0x200   payload_size 0x7c234   container_end 0x7c440
tail file@0x7C440..0x100000 = 0x83bc0 B, all_zero = True, last_nonzero_file_off = 0x7c433
```

### 7.3 fail-closed 探针（证明"UNKNOWN 不会被静默当成 0"）

```text
$ python <探针：load_profile(fw) 后逐个调用消费者>
slot_policy_resolved {'mode': 'non_ab_lk2', 'work': 'lk', 'fallback': 'lk2', 'work_letter': '',
                      'fallback_letter': '', 'auto_fallback': False,
                      'recovery_method': 'brom_vcom', 'slot_part': 'lk'}
orchestrate.resolve_profile_policy  REFUSE: SlotPolicyError unsupported slot 'lk' for mode 'ab'; expected lk_a or lk_b
core.layout.layout_from_profile     REFUSE: ValueError invalid literal for int() with base 10: 'UNKNOWN'
Arm32MirrorConfig.from_profile      REFUSE: ValueError [layout].mirror_off must be a non-negative integer, got 'UNKNOWN'
stride_align_from_profile           REFUSE: ValueError stride_align_px must be 1 or 32
key_scheme_from_profile             REFUSE: ValueError unsupported key_scheme: 'UNKNOWN'
core.policy.resolve_policy_off      REFUSE: ValueError [layout].policy_off must be a non-negative integer, got 'UNKNOWN'
```

### 7.4 公开仓卫生（新增档案**不破坏**现有闸门）

逐文件判据（用 `verify/check_public.py` 自己的三个匹配器跑到我这四个文件上）：

```text
PASS profiles/soc/mt6797.toml                                        | deny_tokens: 0 | serial: 0 | addr_fp: 0 | path_fp: 0 | old_path: False
PASS profiles/devices/generic/mt6797-wuxga/device.toml               | deny_tokens: 0 | serial: 0 | addr_fp: 0 | path_fp: 0 | old_path: False
PASS profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml | deny_tokens: 0 | serial: 0 | addr_fp: 0 | path_fp: 0 | old_path: False
PASS docs/DESIGN-20270102-mt6797-profile-checklist.md                | deny_tokens: 0 | serial: 0 | addr_fp: 0 | path_fp: 0
```

`python verify/check_public.py` 的全仓结果：在**只有本单三份档案**的时候是
`[PASS] ×5 / PUBLIC-GUARD: PASS`（本单过程中实测过一次）。
**注意**：本轮工作期间，工作树里出现了另一个单号的产出 `docs/RE-20270102-mt6797-lk-coords.md`
（作者=逆向分析员，不是本单产物）。它会触发第 1 条（2 个 deny-token 指纹）并带一条本机
Windows 绝对路径（违反 `AGENTS.md` §6），因此**现在的全仓结果会是 FAIL** —— 但命中项与本单三份档案无关，
本单没有也不应改动该文件。请由它的作者修；修法对第 1 条是换掉那两处用词、对路径是改成仓内相对路径。

（`verify/check_public.py:182-183` 第 5 条会扫 `.toml` 里的 Windows 绝对路径 ⇒ 三份档案里
没有任何本机路径，只有仓内相对路径。）

---

## 8 下一轮的测量清单（按"能不能离线做"排序；本单不做）

| 批次 | 做什么 | 需要设备 | 产出（填回哪） |
|---|---|---|---|
| **批 1**（RE-20270102 主体） | 对本机 `lk.img` 反汇编：定位 44 个符号、7 个 `[hooks]` 钩点、`[bdev]`/`[log]` 位移；产出 `claims.json` | 否（纯离线） | `[[sym]].addr/isa/hits`、`[hooks]`、`[bdev]`、`[log]` |
| **批 2** | `scripts/scan_holes.py` 扫零跑段；从反汇编/日志推出 LK 的 MMU 映射窗口 | 否（纯离线） | `[[cave]]`（含 provenance）、`[layout]` 全部 6 键、`mirror_va`/`sltx_va` |
| **批 3** | 一次**只读**设备会话：`fastboot getvar product/version-bootloader/…`；`lk active` 语义验证 | 是（须另行放行，且只读） | `model`、`codec name`、`lk2` 兜底能力判据 |

只有批 3 碰设备，必须另开派活单、另做可逆性设计并写明"失败 ⇒ 先拉 expdb"（`AGENTS.md` §3）。

---

## 9 本单自查（对着 lk-device-safety 与派活单硬约束逐条）

| 要求 | 本单做法 |
|---|---|
| 不许改仓里任何既有文件 | 只新增 3 份；`git status` 改前/改后见 §7.1；`git diff --stat` 为空 |
| 不许编数值 | 44 个符号 0 个地址；`[layout]` 除 `partition_size` 全 UNKNOWN；`[hooks]`/`[[slot]]`/`[[cave]]`/`[arena]` 一律不写；只有 §1.1 那批有字节/日志支撑的值被填 |
| 不许写实现代码 | 未新增/修改任何 `.py`；只调用仓内既有 API 做**只读**探针（§7.2/§7.3），探针不落盘 |
| 零设备动作、不联网 | 未运行 fastboot/adb/mtkclient；证据只来自磁盘读回件 + 仓内源码/日志 |
| 三档标注 | 全文【离线验证】/【源码】/【推测】；【推测】只用在两处（`lk active=0` 的含义、"尾部不装载即不执行"），都写明补证方式 |
| 结论可复跑 | §7 每条命令可直接重跑；字段给到 `文件:行号` |
| 分工边界 | 本单产物是**档案与清单**，不含任何逆向结论或可执行补丁；批 1/2 属"实施类"，必须另派子 agent |

### 遗留与紧张点（不掩盖）

1. `[slot_policy]` 两套词表（§5.2）是**上游结构性张力**：建议 `orchestrate.resolve_profile_policy()`
   改成读 `mode`（`core/slot_policy.py:152-210` 已支持）。
2. `[image].allow_bin` 口径不一致（§5.5），建议统一后再让人填。
3. `[log]`/`[bdev]`/`[fastboot]` "省略即静默套 Z8"（§6.3 ⚠）对本机暂时无害
   （整条链已被 `[layout]` 卡住），但对未来机型仍是隐患，建议补一条"缺 key 就报错"的负控制。
4. `[hooks]` 硬取键的报错文案是 `invalid or incomplete [hooks] table`（`core/arm32_mirror.py:267-277`
   把 `KeyError/ValueError/TypeError` 一起包了），对"到底缺哪个键"不够友好 —— 建议上游改成逐键报。
5. 本文件按仓规本不该存在（`AGENTS.md` §4）；值填完后请把结论并入 `docs/PORTING_zh-CN.md` 并删除本文件。
