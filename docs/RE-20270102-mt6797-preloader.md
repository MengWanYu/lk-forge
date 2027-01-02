# RE-20270102-PRELOADER · 杂牌 MT6797（X970_T10_FHD_V2_5）preloader 四点测绘

> 单号：RE-20270102-PRELOADER · 角色：逆向分析员（只读、离线，零设备动作、不联网）
> 素材：`out/mt6797/preloader_x970_t10_fhd_v2_5.bin`（mtkclient 从真机导出）
> 标注口径：`【离线验证】`＝本轮命令/IDA 输出直接支撑；`【源码】`＝MTK 上游结构推断；`【推测】`＝无直接输出；`UNKNOWN`＝本轮拿不到证据（见 §6）。

## 0 复核前置

### 0.1 sha256 与尺寸（现算）

```
$ sha256sum preloader_x970_t10_fhd_v2_5.bin ; stat -c '%s' preloader_x970_t10_fhd_v2_5.bin
e15ab22e118eff963e21c8cbfacd0637c603e597eebd7054cb665003ab0b55e1 *preloader_x970_t10_fhd_v2_5.bin
189780
```

与派活单给的 `e15ab22e…b55e1` / 189,780 B **逐字符一致**。文件长度 = `0x2E554`。

### 0.2 容器与坐标口径

文件头不是裸代码，是 mtkclient 的 **`MMM` 容器**（`file@0x000 = 4D 4D 4D 01`，`file@0x008 = "FILE_INFO"`），`file@0x1C` 处一个 u32 = `0x0002E554` = 文件长度本身（自证）。

- **`file@` = 文件内偏移**（本报告的权威坐标，可用 `xxd` 直接复核）；
- **`VA = 0x00200000 + file@`**（**假设**，见 0.3）；
- 本节所有表格都写成 `file@ / VA`，两列相差固定 `0x00200000`。

### 0.3 基址假设 `0x00200000` 及其依据

| 依据 | 内容 |
|---|---|
| ① 自引用字面量 | 代码里 4 处字面量 `0x00200008`（`file@0x65A0` / `0x66CC` / `0x8454` / `0x866C`）。若 base=0x00200000，它正好指向 `file@0x008` 的 `"FILE_INFO"` 串首 ⇒ 代码把**整个文件**（含容器头）当作 `0x00200000` 起的内存映象来引用【离线验证】 |
| ② 同族字面量落在镜像内 | `0x00204B43`（5 处，Thumb 指针形态）落在 `[0x200000, 0x22E554]` 内，`& ~1` 后 = `file@0x4B42`【离线验证】 |
| ③ 排除法 | base=0x00100000 / 0x00240000 时上述自引用全部落到文件外，只有 0x00200000 与"指向字符串首"的判据自洽【离线验证】 |

> ⚠️ 基址是**假设**：它不影响本报告的**判据**（所有判定都用 `file@` + 指令内立即数），只影响 `VA` 列的绝对值。若后续证明 MT6797 实际装载到别处（如 `0x00201000`），把整张表的 VA 列平移即可，`file@` 不变。
> 分析方式：把文件原样包进最小 ELF32（`e_machine=EM_ARM`、`e_entry=0x00200400`、单 PT_LOAD 覆盖 `0x00200000..0x0022E554`），`idb_open` 后自动分析出 **691 个函数**；`payload` 与源文件逐字节相同（sha256 复核一致）。

---

## 1 Q1：preloader 会不会自动加载 `lk2`

### 判词（先给结论）

> **不会。** 只有在"`lk` 的 active 位 = 0 **且** `lk2` 的 active 位 ≠ 0"这**唯一一种**组合下才加载 `lk2`；其余全部加载 `lk`。
> **并且没有任何"lk 校验失败/读失败 → 改用 lk2"的回退逻辑**：判据在读/校验之前就用完，`lk` 分区查不到时直接 `return -1`，连 lk2 都不看。
> 本机实测（expdb）：`lk active = 0, lk2 active = 0` ⇒ 恒走 `lk`。⇒ **把 `lk2` 当资产仓库是安全的**，前提是那两位保持现状。

### 判定函数

| 用途 | file@ | VA | 证据 | 识别方法 | 置信度 |
|---|---|---|---|---|---|
| `lk`/`lk2` 选择 + 装载 | 0x0D4EC | 0x0020D4EC | `sub_20D4EC`（sz 0xBA），唯一引用 4 个 `[BLDR]` 串 | IDA 反编译 | 【离线验证】 |
| 取分区信息 | 0x012908 | 0x00212908 | `sub_212908(name)`：先把 name 拷进 `0x2374BC`（32 B），再查 | IDA 反编译 | 【离线验证】 |
| 取 active 位 | 0x012928 | 0x00212928 | `sub_212928(p) = *(u32*)(p + 8) & 4` | IDA 反编译 | 【离线验证】 |
| 真正的装载 | 0x0129F0 | 0x002129F0 | `sub_2129F0(idx, ptr, dst, 0, len)`，被 0x20D5A2 调用 | IDA 反编译 | 【离线验证】 |
| 上层调度（boot mode switch） | 0x00D748 | 0x0020D748 | `sub_20D748`：`[BLDR] Build Time: 20200422-185729`，末尾 `0x20D8D6` 调 `sub_20D4EC` | IDA 反编译 | 【离线验证】 |

### 原样逻辑（`sub_20D4EC`，IDA 反编译，逐行）

```c
int sub_20D4EC(a1, a2, a3)
{
  if ( !sub_212908("lk") ) goto LABEL_2;          // lk 分区不存在
  v6 = sub_212928( lk_info );                      // lk  active = *(u32*)(p+8) & 4
  v7 = sub_212908("lk2") ? sub_212928(lk2_info) : 0;// lk2 active（分区不存在则 0）
  if (!lk2_exists) dprintf("%s lk2 partition not found\n", "[BLDR]");
  dprintf("%s lk active = %x, lk2 active = %x\n", "[BLDR]", v6, v7);
  if ( v6 || !v7 ) {                               // ★★ 判据 ★★
      dprintf("%s Loading LK Partition...\n", "[BLDR]");
      v8 = sub_212908("lk");
  } else {
      dprintf("%s Loading LK2 Partition...\n", "[BLDR]");
      v8 = sub_212908("lk2");
  }
  return sub_2129F0(a1, v8, a2, 0, a3);            // 只调一次
LABEL_2:
  dprintf("%s lk partition not found\n", "[BLDR]");
  return -1;                                       // 不试 lk2
}
```

### 判据真值表

| `lk` active | `lk2` active | `v6 \|\| !v7` | 装载谁 |
|---|---|---|---|
| 1 | 任意 | 1 | **lk** |
| 0 | 1 | 0 | **lk2** ← 唯一会选 lk2 的行 |
| 0 | 0 | 1 | **lk**（= 本机现状） |
| 0 | lk2 分区不存在 | 1 | **lk** |
| lk 分区不存在 | — | — | 打印 `lk partition not found` 后 **return −1**，不碰 lk2 |

### 三条支撑细节

1. **"active" 的来源**：`sub_212928` 只做 `*(u32*)(part_info + 8) & 4`（bit2）。`part_info` 由 `sub_212908(name)` 返回——即**分区信息结构里的一个标志位**，不是配置文件、也不是 misc 字符串【离线验证】。
2. **没有二次尝试**：整个函数里 `sub_2129F0` 只出现一次（`0x20D5A2`），没有 `if (load_failed) try_other_partition`。
3. **与真机日志一致**：expdb 里 `[BLDR] lk active = 0, lk2 active = 0` 之后跟的是 `Loading LK Partition...`（本机两个都是 0 ⇒ 走 lk），与真值表第 3 行吻合【离线验证】。

> **对"lk2 当资产仓库"的书面判断**：由于 `lk2` 只在 `lk` 让位（active=0）且自己 active=1 时才被装载，而 `active` 位来自分区信息（我们不改它，它就是 0/0），**往 `lk2` 里写数据既不会被 preloader 装载、也不会被执行**。风险只剩一个：谁把 `lk2` 的 part+8 bit2 置 1（谁有权限写这个位 → UNKNOWN U1）。

---

## 2 Q2：按键初始化

### 2.1 坐标

| 用途 | file@ | VA | 证据 | 识别方法 | 置信度 |
|---|---|---|---|---|---|
| `mtk_kpd_gpio_set` | 0x0C254 | 0x0020C254 | `sub_20C254`（sz 0x8E），首行打印 `Enter mtk_kpd_gpio_set! ` | IDA 反编译 + 串 xref | 【离线验证】 |
| KPD 引脚表（硬编码 3 组） | 0x0C214 | 0x0020C214 | `sub_20C214`：返回 `0x8000006A` / `0x8000006B` / `0x8000006D` + mode 字节 `0x11` | IDA 反编译 | 【离线验证】 |
| GPIO 方向原语（按 pin 查表取寄存器） | 0x0AF60 | 0x0020AF60 | `sub_20AF60(pin, dir)`：`dword_22DB08[pin]` 是**寄存器指针**，位号 = `dword_22CD18+234+pin` | IDA 反编译 | 【离线验证】 |
| `mtk_detect_key`（preloader 版） | 0x0C330 | 0x0020C330 | `sub_20C330`：`>0x47→0`；`==8→PMIC`；`==17→PMIC homekey`；否则读 `0x10010004` | IDA 反编译 | 【离线验证】 |
| `download_keys_pressed` | 0x0C3A8 | 0x0020C3A8 | `sub_20C3A8`：先 `mtk_kpd_gpio_set()`，再要求 0/9/8/17 **四键全按** | IDA 反编译 + 串 xref | 【离线验证】 |
| KP_SEL 使能 | 0x0C2E8 | 0x0020C2E8 | `sub_20C2E8`：`MEM[0x10010020] &= ~1; MEM[0x10010024] = 1;` 再打印 KP_SEL | IDA 反编译 | 【离线验证】 |

### 2.2 `mtk_kpd_gpio_set` 干了什么（`sub_20C254`）

```c
dprintf("Enter mtk_kpd_gpio_set! \n");
sub_20C214(v4, v5, v6);                 // 3 组 {A_pin, B_pin, mode_byte}
for (i = 0; i < 3; i++) {
  if (v5[i]) {                          // B 组：0x8000006D
    sub_20B2F6(v5[i], v6[i] >> 4);      // 设 mode   = 0x11>>4 = 1
    sub_20B286(v5[i], 0);               // 设 dir    = 0
    sub_20B2A2(v5[i], 1);               // 设 pull_en= 1
    sub_20B2BE(v5[i], 1);               // 设 pull_sel=1
  }
  if (v4[i]) {                          // A 组：0x8000006A / 0x8000006B
    sub_20B2F6(v4[i], v6[i] & 0xF);     // 设 mode   = 0x11&0xF = 1
    sub_20B286(v4[i], 1);               // 设 dir    = 1
    sub_20B2A2(v4[i], 0);               // 设 pull_en= 0
    sub_20B2BE(v4[i], 0);               // 设 pull_sel=0
  }
}
return sub_219760(33);                  // 延时/时钟相关，未定名
```

- 引脚号是 `0x8000006A / 0x8000006B / 0x8000006D`（高字节 `0x80` 是"有效"标记，低字节 **0x6A=106 / 0x6B=107 / 0x6D=109** 是 GPIO 号；与 `sub_20AF60` 的 `if (a1 >= 0x106) return -2` 上界自洽）【离线验证】。
- **寄存器不是固定基址**：`sub_20AF60` 用 `dword_22DB08[pin]`（每 pin 一个**寄存器地址指针**）+ `byte[(&dword_22CD18)+234+pin]`（位号）去置/清位 ⇒ MT6797 的 GPIO 是"每个 pin 一条 REG+BIT 表"，`0x10010000` 只是这张表映射到的一片窗口【离线验证】。
- **确实配了 `0x10010000` 一带**：同一函数族的 `sub_20C2E8` 直接写 `0x10010020`（KP_SEL）与 `0x10010024`；键读又是 `0x10010004` —— 三者同窗口【离线验证】。

### 2.3 preloader 判"音量键按下"读什么（与 LK 对照）

```c
int sub_20C330(unsigned key) {
  if (key > 0x47) return 0;
  if (key == 8)  return (sub_214028(8,8) == 1);      // PMIC 电源键
  if (key == 17) return (sub_214068()   == 1);       // PMIC homekey
  if ((*(u16*)(4*(key>>4) + 0x10010004) & (1 << (key & 0xF))) == 0) {
      dprintf("key %d is pressed\n", key); return 1;  // 位为 0 = 按下
  }
  return 0;
}
```

| | preloader | LK（本报告主表 §10） | 是否同构 |
|---|---|---|---|
| 寄存器公式 | `0x10010004 + 4*(key>>4)` | `0x10010004 + 4*(key>>4)` | ✅ 完全相同 |
| 位 | `1 << (key & 0xF)` | `1 << (key & 0xF)` | ✅ |
| 极性 | 位 == 0 即按下 | 位 == 0 即按下 | ✅ |
| 上界 | `key > 0x47 → 0` | `key > 0x47 → 0` | ✅ |
| 特判 | `key==8` PMIC、`key==17` PMIC | `key==8` PMIC、`key==17` PMIC | ✅ |
| 键码语义 | 0/9/8/17 四键组合进下载 | 0=音量上、9=音量下、8=电源、17=HOME | ✅ 一致 |

**"download keys are pressed" = 四键全按**（`sub_20C3A8` 用 `&&` 串起来：`if (!k(0) || !k(9) || !k(8) || !k(17)) return 0;`）——这就是 MTK 的"四键进下载模式"组合【离线验证】。

### 2.4 结论：LK 里裸读 `0x10010004` 是否依赖 preloader 的初始化

| 判断 | 依据 | 置信度 |
|---|---|---|
| **依赖**。preloader 在**每一次**读键之前都先跑 `mtk_kpd_gpio_set()`（`sub_20C3A8` 与 `sub_20C2E8` 的第一条都是它），说明这些引脚必须先被配置成"输入 + 上拉/下拉"才有稳定电平 | 两处调用点的反编译 | 【离线验证】 |
| LK 的 `mtk_detect_key`(0x4600835C) **只读不配**（全函数只有 1 条 `LDRH` + 1 条 `TST`，没有任何 store） | 主表 §10 的 disasm 全文 | 【离线验证】 |
| ⇒ 若我们要在 LK 里**自己补一次**同样的初始化，必须复刻：3 组引脚描述 `0x8000006A/6B/6D` + 四个原语（mode/dir/pull_en/pull_sel）的顺序与取值 | 本节 2.2 | 【源码】+【离线验证】 |
| 但"不补也一定能读"在我们机器上**已被实测反证不了**（stock LK 自己就不补，却在 boot 菜单里读得到键）⇒ **实测上 preloader 的初始化足以让 LK 读到**，补初始化只是为了"不依赖上电顺序/深休眠场景" | stock 菜单 `sub_46008B70` 能正常轮询 | 【推测】 |

> 给下一阶段的建议：**不要在 LK 里重配引脚**（重配要写 GPIO 寄存器，风险大于收益）；若菜单读不到键，先查"是不是 `0x10010004` 被别处改过"，而不是急着补初始化。

---

## 3 Q3：看门狗（preloader 给 LK 留的周期）

### 3.1 找到了什么

| 用途 | file@ | VA | 证据 | 识别方法 | 置信度 |
|---|---|---|---|---|---|
| RGU 寄存器转储 | 0x1CC74 | 0x0021CC74 | `sub_21CC74`（sz 0x2AC）：打印 `==== Dump RGU Reg ========` 与 8 行寄存器值 | IDA 反编译 | 【离线验证】 |
| 平台初始化（含 WDT 设置） | 0x1D50C | 0x0021D50C | `sub_21D50C`（sz 0x82E）；字面量池 `0x21DD44` 含 `0x10007004` | IDA `xrefs_to` + 反编译 | 【部分】 |

**寄存器语义（由转储函数自己打印的字符串直接给出，不是猜的）**：

```
"RGU MODE:     %x"  <- 0x10007000
"RGU LENGTH:   %x"  <- 0x10007004
"RGU STA:      %x"  <- 0x1000700C
"RGU INTERVAL: %x"  <- 0x10007010
"RGU SWSYSRST: %x"  <- 0x10007018
"RGU DEBUG_CTL: %x" <- 0x10007508
"RGU LATCH_CTL: %x" <- 0x10007044
"RGU DEBUG1:   %x"  <- 0x10007504
```

⇒ TOPRGU 的窗口就是 **`0x10007000`**，与我们 LK 侧 `mtk_arch_reset`(0x4601169C) 写的是同一组寄存器（LK 写 `0x10007008`/`0x10007000`/`0x10007014`）【离线验证】。

### 3.2 结论

| 问题 | 结论 | 置信度 |
|---|---|---|
| 周期值是多少 | **UNKNOWN**。`sub_21D50C`（0x82E，平台初始化大函数）里含 `0x10007004`（LENGTH）的写入，但这轮没拆到那几条指令；另外全镜像**搜不到** `0x1971` / `0x1209` / `0x22000000` 这些 WDT 密钥字面量（可能用 `MOVW/MOVT` 组合或不同取值） | UNKNOWN（见 U2） |
| LK 需要多久喂一次 | **UNKNOWN**，由上一条决定 | UNKNOWN |
| 能确定的替代事实 | preloader **确实武装了看门狗**（真机 expdb 里 LK 卡死 8 s 后被 `lk_wdt_dump(): watchdog timeout in LK....` 打死，说明计数器在 preloader 阶段就起跑且 LK 没喂） | 【离线验证】（expdb 现象）+【推测】（归属） |

> 给下一阶段的实操建议：**不要指望改 LK 的 WDT**。要在 LK 里"活得久"，正确做法是**别进死循环**（比如 §11 里那条 `B .` @0x46028DC0），而不是去改周期——因为周期值我们还没测出来，动它等于盲改。

---

## 4 Q4：LK 装载地址 / 长度

### 4.1 关键否证：地址**不是**镜像里的常量

```
$ python  # 对整文件做 4 字节对齐的精确字面量扫描
exact literal 0x46000000 : 0 处
exact literal 0x4607C240 : 0 处
区间 [0x46000000,0x46100000) 的 4 字节命中 : 470 个
```

这 470 个命中**全是 Thumb 指令字**，不是地址：抽查 `file@0xFB0 = 02 05 06 46` → 半字 `0x4606` = Thumb `MOV R6,R0`（`0100 0110 D Rm Rd`）、`0x0502` = `LSL R2,R0,#20`；因为 ARM 的 `0x46xx` 正是 MOV 类编码，任何 4 字节对齐窗口都会切出这种"像 0x46xxxxxx 的值"【离线验证】。

⇒ **preloader 里没有把 `0x46000000` 硬编码成 LK 装载地址**。

### 4.2 那它从哪来

| 用途 | file@ | VA | 证据 | 识别方法 | 置信度 |
|---|---|---|---|---|---|
| 打印实际装载参数 | 0x24972 | 0x00224972 | 串 `LK addr: 0x%x, size: 0x%x` | 字符串普查（无 xref，见 U3） | 【离线验证】 |
| 越界检查 | 0x2498D | 0x0022498D | 串 `Warning: LK out of boundary.`，被 `sub_20D748` 引用（`0x20D8FA/0x20D8FC`） | IDA `xrefs_to` | 【离线验证】 |
| 装载参数传参 | 0x0D4EC | 0x0020D4EC | `sub_20D4EC(a1,a2,a3)` 里 `sub_2129F0(a1, lk_info, a2, 0, a3)` —— **a1/a2/a3 都是入参**，函数内没有任何地址常量 | IDA 反编译 | 【离线验证】 |
| 上层调用 | 0x0D748 | 0x0020D748 | `sub_20D748`（boot mode switch 大函数）在 `0x20D8D6` 调 `sub_20D4EC` | IDA 反编译 | 【离线验证】 |

**结论**：LK 的目标地址与长度是**运行期传参**（由 `sub_20D748` 从某张运行期表/配置算出后传入），preloader 只负责"打印 + 越界告警 + 交给 `sub_2129F0` 去搬"。这与真机 expdb 的 `[PART] load "lk" ... to 0x46000000` / `LK addr: 0x46000000, size: 0x7C240` 完全一致，但**那张表的坐标本轮没定位**（UNKNOWN U3）。

> 对"`0x7C240` 对齐"的回答：**对得上**。我们 LK 侧算出的 `payload 0x7C234 + 头 0x200 = 0x7C434`、loader 记录 `size: 0x7C240`（0x7C234+0xC 的头部对齐）与 preloader 打印的 size 一致；但**长度上限**（"out of boundary" 比的是谁）未证。

---

## 5 坐标总表（可直接 hexdump 复核）

> 全部 `file@` 偏移，`xxd -s <file@> -l 16 preloader_x970_t10_fhd_v2_5.bin` 即可复核。

| # | 用途 | file@ | VA | 该处原始字节（前 8 B） | 看点 |
|---|---|---|---|---|---|
| ① | `sub_20D4EC`（lk/lk2 判定） | 0x0D4EC | 0x0020D4EC | `2d e9 f7 46 81 46 2d 48` | Thumb-2 函数序言 `PUSH.W {R0-R2,R4-R7,LR}`；`2d 48` = `LDR R0,=<"lk">` |
| ② | `sub_20C214`（KPD 引脚表） | 0x0C214 | 0x0020C214 | `00 23 10 b5 1c 46 40 f8` | 表体在 `+0x34`：`6a 00 00 80 / 6b 00 00 80 / 6d 00 00 80` = **0x8000006A / 6B / 6D** |
| ③ | `sub_20C330`（键读） | 0x0C330 | 0x0020C330 | `47 28 01 46 10 b5 01 d9` | `47 28` = `CMP R0,#0x47`；`01 d9` = `BLS`（>0x47 直接返回 0） |
| ④ | `sub_20C254`（`mtk_kpd_gpio_set`） | 0x0C254 | 0x0020C254 | `f0 b5 8b b0 22 48 01 ad` | `PUSH.W {R4-R7,LR}` + `SUB SP,#0x2C`；`22 48` = `LDR R0,=<"Enter mtk_kpd_gpio_set! ">` |
| ⑤ | `sub_21CC74`（RGU 转储） | 0x1CC74 | 0x0021CC74 | 见 §3 | 字面量池 `0x21CF20` 起是 `0x10007000 / 0x10007010 / 0x10007018` |
| ⑥ | 串 `LK addr: 0x%x, size: 0x%x` | 0x24972 | 0x00224972 | ASCII `4C 4B 20 61 64 64 72` | `"LK addr:"` 明文 |

---

## 6 UNKNOWN

| # | 缺什么 | 需要什么证据才能填 |
|---|---|---|
| U1 | **谁写 `part_info + 8` 的 bit2（active）** | 只证到"判定读的是这个位"。要回答"我们能不能安全把 lk2 当仓库"，还需知道它来自 GPT 分区属性、还是烧录工具的 scatter 配置、还是某次 OTA 写入。缺：改一次分区属性再读 `[BLDR] lk active/lk2 active` 的对照实验（需真机，本单不做）。 |
| U2 | **preloader 设定的 WDT 周期（LENGTH/INTERVAL 实际值）** | `sub_21D50C`(0x21D50C) 里含 `0x10007004` 的写入，但函数 0x82E 字节、本轮只反编译了前段。缺：定点拆 `sub_21D50C` 中写 `0x10007004`/`0x10007010` 的指令（给出 imm 就能算周期）。 |
| U3 | **LK 装载地址/长度那张运行期表在哪** | `sub_20D4EC` 只收参数；`sub_20D748` 是 0x27C 的调度函数（本轮只读了前 2600 字符）。缺：把 `sub_20D748` 读全，找 `0x20D8D6` 之前给 a1/a2/a3 赋值的来源；另外 `LK addr: 0x%x` 那条串**没有 xref**，说明它所在函数未被 IDA 识别成函数（可能需要手工 `define_func`）。 |
| U4 | `0x8000006A` 里低字节是否就是"GPIO 号" | 只证到"`sub_20AF60` 用 `dword_22DB08[pin]` 查寄存器、`dword_22CD18+234+pin` 取位"；`0x80` 前缀位的含义未证。缺：读 `dword_22DB08` 表内容（每个 pin 指向 `0x1001xxxx` 的哪个寄存器）——这也能顺带证明"LK 的 `0x10010004` 是不是同一片窗口"。 |
| U5 | `sub_219760(33)`（`mtk_kpd_gpio_set` 末尾）、`sub_214028(8,8)`、`sub_214068()` 的语义 | 分别是"设完引脚后的收尾"与两个 PMIC 键读封装；本轮未反编译。缺：逐个反编译，才能说清"电源键在 preloader 里到底读 PMIC 的哪个寄存器/位"（LK 侧是 `0x220` bit1，preloader 未必相同）。 |
| U6 | 本报告 §0.3 的基址假设 `0x00200000` | 三条自洽证据（自引用字面量指向 `FILE_INFO`、`0x204B43` 落在镜像内、其他候选基址不自洽）支持它，但**没有从 BROM 头或真机日志的直接证据**。缺：BROM/preloader 头里的 load-addr 字段，或真机 `expdb` 里 preloader 自报基址的行。 |
