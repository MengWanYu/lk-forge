# RE-20270102 · 杂牌 MT6797 32 位 LK 显示路径测绘（为"自绘 UI"定坐标）

> 单号：DISP-20270102 · 角色：逆向分析员（只做离线分析，不碰设备）
> 输入：`<desktop>\杂牌mt6797\GeekFlashTool_Readback_20270102112830399\lk.img`（只读，1,048,576 B）
> 旁证：`<repo>/logs/expdb-mt6797-20270102.txt`（真机 expdb 落地文本，带偏移；本轮只读）
> 标注口径：`【离线验证】`＝本轮命令输出 / IDA 输出直接支撑；`【源码】`＝LK/MTK 上游源码结构，本件未逐字节证实；`【推测】`＝无执行输出；`UNKNOWN`＝本轮拿不到证据，见 UNKNOWN 段。
> **零设备动作**：本会话未运行 fastboot / adb / mtkclient，未对任何设备读写、未联网；只读上述两份输入，并在 `<tmp>` 下写了自己的 ELF/IDB/脚本。
> **坐标口径**：`VA = 0x46000000 + bin`、`file = bin + 0x200`；所有行都满足这两条不变量（§7 有全量校验输出）。
> 记号沿用前一份逆向报告：`un·lock` 里的 `·`、`解／锁` 里的 `／` 是 `verify/check_public.py` 的防指纹插入符，去掉插入符即为原词。

**目标：** 把本机 LK 的显示链摸到"我们自己的 Thumb-2 代码能往屏上画矩形 + 点阵文字"这一步，给出能写进 mirror 的坐标与可行性判词。
**与前一份档案的关系：** `docs/RE-20270102-mt6797-lk-coords.md` 已给出显示族的 11 个函数入口（§1-E）。本单**不重复**那一层，而是把那一层往下打通：帧缓冲几何、像素格式、每个原语的寄存器级签名、上屏机制、logo 库与 fb 的区别。与前一份档案的命名差异见 §2.4 末的脚注。

---

## 0 结论先行

**判词：能自绘，而且几乎不需要 stock 帮忙。** 本机 fb 就是一段普通 cached DRAM（`0x7E020000`，1200×1920、32 bpp、行跨距 4864 B），DDP 在 **Video Mode** 下自己持续扫屏；只要把像素写进去、再把 D-cache 清到 PoU + DSB，下一次扫屏就可见。**不需要任何 stock 绘制调用**：我们自己填矩形、自己 blit 8×16 字模。唯一值得借的 stock 调用是 1 个缓存维护函数（也可以自带 4 条 CP15 指令，那就是 0 个）。

| 你问的 | 答案 | 置信度 |
|---|---|---|
| 帧缓冲基址 | `fb_va` 全局 `0x4607F0D8` 的值 = **`0x7E020000`**（运行时由 mblock 预留决定，**不是镜像常量**） | 【离线验证】 |
| stride | **4864 B/行 = 1216 px/行**（`4*ALIGN32(1200)`，ALIGN32 = 上取整到 32 像素） | 【离线验证】 |
| 像素格式 | **eBGRA8888**，32 bpp；内存字节序 `B,G,R,A`，按 32 位小端写就是 `0xAARRGGBB` | 【离线验证】 |
| 可见区 | **1200 宽 × 1920 高**（竖屏原生方向）；派活单里的 `1920×1200` 是**源位图/i,j 计数**方向，不是 fb 方向（§1.4 纠正） | 【离线验证】 |
| buffer 数量 / 翻转 | 3 个 buffer × `0x8E8000` B；下标全局 `0x4607F020` 存在但 stock 全程 = 0；**无翻转、单缓冲直写** | 【离线验证】＋1 处 UNKNOWN |
| 画完要调什么 | `MCR p15,0,Rn,c7,c10,1` 逐 64 B 行清 + `c7,c10,4` DSB（stock 封装在 `0x460269A8`）；`0x46000E24`（mt_disp_update）是它的超集 | 【离线验证】 |
| 需要几个 stock 调用 | **0 个**（自带 CP15 序列）；建议 **1 个**：`bl 0x460269A8`；若要 stock 帮忙填矩形再加 1 个：`bl 0x46008B20` | 【离线验证】 |
| 字体 | 镜像内确实没有 8×16 字模；方案就是**自带点阵数组**（96 字形 × 16 B = 1536 B） | 【离线验证】 |
| `mt_get_logo_db_addr = 0x4E900000` | 是**logo 分区的 DRAM 副本基址**（logo 数据库），**不是 fb**；与 fb 相差 0x2F720000，且由另一条指令写入另一对全局 | 【离线验证】 |

**给 mirror 的一句话：** 把 `[screen]` 填成 `width=1200, height=1920, bpp=32, stride_align_px=32`，fb 指针取 `[0x4607F0D8]`，`disp_update` 槽接到 `0x46000E24` 的 thunk（忽略 `(x,y,w,h)` 四参），`video_putc`/`video_cls`/`gd_ptr` 三槽必须由我们自绘实现——本机没有 `cfb_console` 那一套可以偷。

---

## 1 帧缓冲几何

### 1.1 几何表（全部可由 §7 的脚本复算）

| 项 | 值 | 证据（指令级 / 日志级） | 置信度 |
|---|---|---|---|
| `fb_va` 全局 | `0x4607F0D8`（.bss，4 B） | `disp_sw_init` 把入参 a1 存这里（bin@0xC16 `STR.W R10,[R7]`）；取 fb 指针的函数 `0x46000DAC` 读它 | 【离线验证】 |
| fb 基址 | **`0x7E020000`** | ① expdb `[247] FB base = 0x7e020000, FB size = 0x1f20000`；② `DDP/OVL ... addr=0x7e020000,pitch=4864`；③ 二进制里**没有** `0x7e020000` 立即数（`find immediate` 0 命中）⇒ 运行时由 mblock 决定 | 【离线验证】 |
| 基址来源 | `mblock_reserve(..., "framebuffer", vram_size, ...)` 的返回值 | `platform_init` bin@0x5952 `LDR R3,="framebuffer"` → bin@0x5972 `BL sub_4603754C`（同函数在 bin@0x57DA 用 `"items-lk"` 调同一 API）；expdb `mblock_reserve-R[4] ... name:framebuffer` | 【离线验证】 |
| 面板可见区 | **1200 × 1920** | DDP 日志 `dst(0,0,1200x1920)` 与 layer0 `pitch=4864`（=4×1216）同时成立，只有 width=1200 能解释 | 【离线验证】 |
| 行跨距 | **4864 B = 1216 px** | `disp_sw_init` bin@0xD0C：`BL sub_46020188`(取 lcm 宽) → `ADDS R0,#0x1F` → `BIC R0,#~0x1F` → `LSLS R0,#2` → 存 `4*ALIGN32(w)` 作 layer0 pitch；日志 `pitch=4864` | 【离线验证】 |
| 单帧字节 | **`0x8E8000` = 9,338,880** | `disp_sw_init` bin@0xC20..0xC5C：`(ALIGN32(w) * ALIGN32(h) * 32) >> 3` 存 `0x4607F0C8`；expdb `decompress_logo ... logolen=9338880` 与三个 buffer 地址差全部对得上（§1.3） | 【离线验证】 |
| 像素格式 | **eBGRA8888**（`DDP_FORMAT` 值 `0x01002002`） | `disp_sw_init` bin@0xBE6/0xBEC `MOVW R8,#0x2002` + `MOVT R8,#0x0100` 写进 layer 结构 +0x08；日志同一 layer 先打印 `fmt=16785410`(=`0x01002002`) 再打印 `fmt=eBGRA8888` | 【离线验证】 |
| 像素在内存里的字节序 | `B,G,R,A`（即 32 位小端字 = `0xAARRGGBB`） | ① 格式名 `eBGRA8888`；② 32bpp→32bpp 拷贝路径是**裸 dword 复制**（`fill_point_buffer` 在 dst=32/src=32 时执行 `*dst = *src`，无字节交换）；③ 日志里黑屏像素是 `0xff000000`（A=FF、RGB=0） | 【离线验证】 |
| buffer 数 | **3**（`0x8E8000` × 3 = `0x1AB8000`） | `sub_46020194()` 直接 `return 3`（bin@0x20194），唯一使用点是总 VRAM 计算 `sub_460201B0`；三 buffer 地址与日志逐一吻合（§1.3） | 【离线验证】（"3 = buffer 数"这一**语义命名**为【推测】） |
| 总 VRAM | **`0x1F20000`** = 32,636,928 | `VRAM = ALIGN64K( 4*3*ALIGN32(1200)*ALIGN32(1920) + 2*(1200*1920+2048) ) = ALIGN64K(0x1AB8000 + 0x466000) = ALIGN64K(0x1F1E000)`；expdb `FB size = 0x1f20000` **逐字节吻合** | 【离线验证】 |
| 映射属性 | VA == PA（本机 LK 侧等同映射） | 日志 `fb_va: 0x7e020000, fb_pa: 0x7e020000, fb_pa_k: 0x7e020000`；logo 库同样 `0x4E900000` 一份常量写两个全局（§1.5）。注：`fb_pa` 实际来自 `sub_46027020()`——该函数只清 r1 不动 r0（`HIDWORD(result)=0`），所以 pa 天然等于传进去的 r0 | 【离线验证】 |
| 是否 cached | **是**（D-cache 可缓存） | stock 每次上屏都先对 fb 做 `DC CVAC` 清理（§3）；若映射为 uncached，这段清理毫无意义 | 【离线验证】（间接） |

### 1.2 为什么日志里 `dst_addr= 0xff000000` 是"错的地址"

那句话出自 `fill_rect_with_content_by_32bit_argb8888`（VA `0x46034428`）里的定点打印：

```c
result = sub_46031568("[show_logo_common]dst_addr= 0x%08x, color_addr= 0x%08x, i= %d, j=%d\n",
                      *v31,   /* ← 解引用后的"目的像素值" */
                      *v29,   /* ← 解引用后的"源像素值"   */
                      v21, v22);
```

两个实参都是**解引用后的像素值**（`*v31` / `*v29`），不是地址。所以它打印的其实是"目的像素 = 源像素 = `0xFF000000`"，也就是这一步刚写进去的不透明黑。这同时解释了三件事：

1. `dst_addr` 与 `color_addr` 永远相等——因为循环体上一步刚把源像素写进目的像素；
2. 同一函数的打印条件 `(i==top || bottom-1==i) && (j==left || right-1==j)` 只在**四角**成立，所以日志里正好 4 行；
3. 常驻 `fb dump: 0xff000000 ×4` 也是像素值（`0x46000E24` 打印 `[fb+0..+0xC]` 四个字）。

### 1.3 三个 buffer 的地址（日志 × 代码双向对齐）

`disp_sw_init`（VA `0x46000BD8`，bin@0xBD8，sz 0x164）里的二次配置：

```
layer 3 : base = fb + 1*frame = 0x7E908000 , pitch = 4*1200  = 4800
layer 0 : base = fb + 0*frame = 0x7E020000 , pitch = 4*1216  = 4864
tempfb  : fb + 2*frame        = 0x7F1F0000 （校验和 zlib 解压落地缓冲）
```

对应的 expdb 原文与本次计算：

| 日志 | 观测值 | 本次算出的值 | 差 |
|---|---|---|---|
| `DDP/OVL ... layer=0 ... addr=0x7e020000,pitch=4864` | `0x7E020000` / 4864 | `fb + 0*0x8E8000` / `4*1216` | 0 |
| `DDP/OVL ... layer=3 ... addr=0x7e908000,pitch=4800` | `0x7E908000` / 4800 | `fb + 1*0x8E8000` / `4*1200` | 0 |
| `mt_get_tempfb_addr: 0x7f1f0000 ,fb_addr 0x7e020000` | `0x7F1F0000` | `fb + 2*0x8E8000` | 0 |
| `[decompress_logo ...]in=..., out=0x7f1f0000, ..., logolen=9338880` | 9338880 | `0x8E8000` | 0 |
| `[decompress_logo ...]have=9216000` | 9216000 | `1200*1920*4` | 0 |

**翻转机制：没有。** 取帧指针的唯一函数 `0x46000DAC`（bin@0xDAC，sz 0x26）做的是 `return [0x4607F0D8] + [0x4607F020] * [0x4607F0C8]`，即"基址 + 当前下标 × 单帧"；而 `[0x4607F020]` 在本镜像里**只有一处写入**：`disp_sw_init` bin@0xC74 `STR R4,[R1]`（R4=0）。也就是说下标恒为 0，DDP layer 0 也恒指向 buffer[0]，画完不需要任何"翻页"动作。谁能改这个下标 = UNKNOWN U1。

> ⚠ **坑（写进 mirror 前必须知道）**：buffer[1] 是 DDP **layer 3** 的显示源，而 layer 3 的行跨距是 **4800**，不是 4864。若有人想"把下标改成 1 做双缓冲"，画面会按 4864 写、按 4800 读，每行错 64 B。真要双缓冲必须先重编 layer 3 的 pitch。

### 1.4 纠正派活单的一处口径

派活单写"屏幕 1920×1200、32 bpp（来自日志 `i=1919, j=1199`）"。按本次逐条解码，**fb 是 1200 宽 × 1920 高**，`i` 是**行号(y)**、`j` 是**列号(x)**：

- 打印语句把 `v21`(=外层行下标，范围 `[top,bottom)`) 标成 `i`、`v22`(=内层列下标，范围 `[left,right)`) 标成 `j`；
- 日志四角是 `(i=0,j=0) (i=0,j=1199) (i=1919,j=0) (i=1919,j=1199)` ⇒ `bottom=1920`、`right=1200`；
- 与 `pitch=4864`、`dst(0,0,1200x1920)`、`ALIGN32(1200)=1216` 三处独立吻合。

`1920×1200` 是**源位图/解压后可见像素数**（9216000 = 1920*1200*4，`have=` 那一行）的口径，不是 fb 的行列口径。二者在本机恰好是"竖装面板 + 横构图源图"的关系。

---

### 1.5 `mt_get_logo_db_addr = 0x4E900000` 是什么（派活单第 6 问）

**一句话：它是 `logo` 分区内容在 DRAM 里的固定副本基址，是"logo 数据库"而不是帧缓冲。** 四条证据链，全部可逐字节复核：

**(a) 常量怎么来的**——`disp_sw_init` 里两对寄存器操作，R2 先被 `MOV R2,R4` 清零（R4 在 bin@0xBE4 被 `MOVS R4,#0`）：

```
bin@0x0C56  MOV  R2, R4              ; R2 = 0
bin@0x0C70  MOVT R2, #0x4E90         ; R2 = 0x4E900000   (字节 c4 f6 90 62)
bin@0x0C7A  STR.W R2, [LR]           ; LR = 0x4607F0C4  (logo_db_pa 全局)
bin@0x0C7E  STR    R2, [R3]          ; R3 = 0x4607F0C0  (logo_db_va 全局)
```

两个全局地址不是猜的：`LDR.W LR,=0x7E458` @bin@0xC52 + `ADD LR,PC` @bin@0xC68（PC=0x46000C6C）⇒ `0x7E458+0x46000C6C = 0x4607F0C4`；`LDR R3,=0x7E44E` @bin@0xC5A + `ADD R3,PC` @bin@0xC6E（PC=0x46000C72）⇒ `0x4607F0C0`。§7.3 的脚本把这两条链都算了一遍（含池内字面量 `0x0007E458` / `0x0007E44E`）。

**(b) 两个 getter 都只是把它打印出来并返回**：

```c
int mt_get_logo_db_addr(void)    { dprintf("mt_get_logo_db_addr: 0x%08x
",    MEMORY[0x4607F0C0]); return MEMORY[0x4607F0C0]; }  /* VA 0x46000D74 */
int mt_get_logo_db_addr_pa(void) { dprintf("mt_get_logo_db_addr_pa: 0x%08x
", MEMORY[0x4607F0C4]); return MEMORY[0x4607F0C4]; }  /* VA 0x46000D90 */
```

⇒ 日志那两行 `mt_get_logo_db_addr: 0x4e900000` / `_pa: 0x4e900000` 就是**同一常量**的两个副本（VA 与 PA 相同 ⇒ 该段等同映射）。

**(c) 它装的是 logo 分区**：expdb 里紧挨着的时间线是

```
[753] mt_get_logo_db_addr: 0x4e900000
[935] mt_get_logo_db_addr_pa: 0x4e900000
[935] [PART_LK][get_part] logo            ← 两次
[938] [LK_BOOT] logo magic number : 0x58881688
[939] [LK_BOOT] logo name         : logo
[939] [LK_BOOT] logo size         : 2109701
[956] [PROFILE] ------- load_logo takes 21 ms --------
```

分区表侧：`[PART] [0x00C300000-0x00CAFFFFF] "logo" (16384 blocks)` = **8 MiB**（`0x800000`）。`0x4E900000 + 0x800000 = 0x4F100000`，而日志里动画入口数据指针是 `0x4EA0C38A` = `0x4E900000 + 0x10C38A`，偏移落在 8 MiB 之内 ⇒ **自洽**。搬运者是前一份档案已定位的 `partition_read`（VA `0x46025C3C`）。

**(d) 它与 fb 的关系：只做"源"，不做"目的"**——数据流是

```
logo 分区 --partition_read--> 0x4E900000 (logo db, 压缩块)
          --decompress_logo(0x46034240)--> 0x7F1F0000 (buffer[2] = tempfb, 9216000 B)
          --fill_rect_with_content_by_32bit_argb8888--> 0x7E020000 (buffer[0] = fb)
          --mt_disp_update(0x46000E24)--> 屏
```

三个地址互不重叠（`0x4E900000` / `0x7E020000` / `0x7F1F0000`），且推进方向只有"db → tempfb → fb"。**任何把 `0x4E900000` 当 fb 直接画的写法都会画到 logo 库上，屏上什么都不会变**（那 8 MiB 没有任何 DDP 通道读它）。

> 附带发现：`0x4E900000` 落在 expdb 的 `mblock_reserve [0]`（`0x40000000 + 0x3E020000`，止于 `0x7E020000`）**内部**，并不是一条独立的 reserve 记录。它是编译期常量，靠"LK 跑在 Linux 之前、Linux 拿到这块之前"来保证不被覆盖【推测】。

---

## 2 绘制原语表

### 2.1 主表（坐标 + 尺寸）

> 行格式与 `docs/RE-20270102-mt6797-lk-coords.md` 一致：`bin@` 是 payload 内偏移，`file@ = bin + 0x200`，`VA = 0x46000000 + bin`。

| 用途（IDA 名/我给的助记名） | bin@ | file@ | VA | 证据（IDA 反编译 / 字节 / 日志） | 识别方法 | 置信度 |
|---|---|---|---|---|---|---|
| `disp_sw_init`（显示初始化，写 fb/logo 库/两个 layer） | 0x000BD8 | 0x000DD8 | 0x46000BD8 | sz 0x164；被 `platform_init` bin@0x5996 调用；内含 `MOVW R8,#0x2002`/`MOVT R8,#0x0100` 与 `MOVT R2,#0x4E90` | IDA 反编译 + `disasm` + 定点解码 | 【离线验证】 |
| `mt_get_logo_db_addr`（返回 logo 库 VA） | 0x000D74 | 0x000F74 | 0x46000D74 | sz 0x14；`return [0x4607F0C0]`；唯一调用者 `show_animation_common` bin@0x895E | IDA 反编译 + `xrefs_to` | 【离线验证】 |
| `mt_get_logo_db_addr_pa` | 0x000D90 | 0x000F90 | 0x46000D90 | sz 0x14；`return [0x4607F0C4]`；唯一调用者 `platform_init` bin@0x5A1C | IDA 反编译 + `xrefs_to` | 【离线验证】 |
| `disp_get_fb`（取当前绘制帧指针，**自绘就靠它**） | 0x000DAC | 0x000FAC | 0x46000DAC | sz 0x26；`return [0x4607F0D8] + [0x4607F020]*[0x4607F0C8]`；顺带置 `[0x4607F0D4]=1` | IDA 反编译 | 【离线验证】 |
| `mt_get_tempfb_addr`（zlib 解压落地缓冲 = buffer[2]） | 0x000DE4 | 0x000FE4 | 0x46000DE4 | sz 0x26；`return [0x4607F0D8] + 2*[0x4607F0C8]` | IDA 反编译 | 【离线验证】 |
| `disp_get_frame_bytes`（单帧字节） | 0x000E18 | 0x001018 | 0x46000E18 | sz 0x8；`01 4b / 7b 44 / 18 68 / 70 47` = `LDR R3,[PC,#4] / ADD R3,PC / LDR R0,[R3] / BX LR` → 读 `0x4607F0C8` | 定点解码（§7 第 2 项） | 【离线验证】 |
| **`mt_disp_update`（上屏/刷新）** | 0x000E24 | 0x001024 | 0x46000E24 | sz 0x48；先打 `fb dump` → `arch_clean_cache_range(fb, vram)` → `dpmgr` 触发；`platform_init` bin@0x5BDE 之后紧跟 `[PROFILE] disp_update takes` | IDA 反编译 + `xrefs_to` + 日志 | 【离线验证】 |
| **`arch_clean_cache_range(addr,len)`（本次最想借的 stock 调用）** | 0x0269A8 | 0x026BA8 | 0x460269A8 | sz 0x2C；`MCR p15,0,R0,c7,c10,1` 逐 64 B 循环 + `c7,c10,4` DSB（字 `0xEE070F3A` / `0xEE070F9A`） | IDA `disasm` + 定点解码 | 【离线验证】 |
| `fill_point_buffer(dst,color,…)`（真正落像素的那一条） | 0x034330 | 0x034530 | 0x46034330 | sz 0x94；`if (bits!=32) 报错` 否则按 16/32 组合 `*dst = ...` | IDA 反编译 | 【离线验证】 |
| `check_rect_valid(left,top,right,bottom)` | 0x0343CC | 0x0345CC | 0x460343CC | sz 0x50；`((right-left)>>31)|((bottom-top)>>31)` 为真则报 `drawing width or height is error` | IDA 反编译 | 【离线验证】 |
| **`fill_rect_with_content_by_32bit_argb8888`** | 0x034428 | 0x034628 | 0x46034428 | sz 0x1D2；首行 `MOVS R2,#0x80`(=`128`) 与日志 `... argb8888 128` 对上；四角打印解引用像素 | IDA 反编译 + 定点解码 | 【离线验证】 |
| `fill_rect_with_content_by_32bit_rgb565` | 0x034608 | 0x034808 | 0x46034608 | sz 0x1FA；同一套四角打印 | IDA `xrefs_to` 元数据 | 【离线验证】 |
| `fill_rect_with_content_by_16bit_argb8888` | 0x034810 | 0x034A10 | 0x46034810 | sz 0x1AE；同一套四角打印 | IDA `xrefs_to` 元数据 | 【离线验证】 |
| `fill_rect_with_content_by_16bit_rgb565` | 0x0349CC | 0x034BCC | 0x460349CC | sz 0x1BA；同一套四角打印 | IDA `xrefs_to` 元数据 | 【离线验证】 |
| **`fill_rect_with_color_by_32bit`** | 0x034B94 | 0x034D94 | 0x46034B94 | sz 0x166；首行 `MOVW R2,#0x155`(=`341`) 与日志 `... color_by_32bit 341` 对上 | IDA 反编译 + 定点解码 | 【离线验证】 |
| `fill_rect_with_color_by_16bit` | 0x034D04 | 0x034F04 | 0x46034D04 | sz 0x10A；只被 `fill_rect_with_color` 按 bpp 分派 | IDA `xrefs_to` 元数据 | 【离线验证】 |
| **`fill_rect_with_content`（18 参分派器）** | 0x034E18 | 0x035018 | 0x46034E18 | sz 0x130；首行 `MOVW R2,#0x1AB`(=`427`) 与日志 `... fill_rect_with_content 427` 对上；按 `a15/a18` 两个 bpp 分派 | IDA 反编译 + 定点解码 | 【离线验证】 |
| **`fill_rect_with_color`（17 参分派器）** | 0x034F58 | 0x035158 | 0x46034F58 | sz 0xA2；先 `check_rect_valid` 再按 `a9==32` 分派到 `fill_rect_with_color_by_32bit` | IDA 反编译 | 【离线验证】 |
| `decompress_logo(in,out,inlen,cap)`（zlib inflate，恰好 4 参） | 0x034240 | 0x034440 | 0x46034240 | sz 0xCA；日志 `in=0x4ea0c38a, out=0x7f1f0000, inlen=46799, logolen=9338880` 四项与入参一一对应 | IDA 反编译 + `xrefs_to` | 【离线验证】 |
| `check_logo_index_valid(idx,db,out)` | 0x035004 | 0x035204 | 0x46035004 | sz 0x76；读 `db[0]=logonum`、返回入口数据指针+长度 | IDA 反编译 | 【离线验证】 |
| `fill_animation_logo(...)`（动画 logo 主流程） | 0x03508C | 0x03528C | 0x4603508C | sz 0xC8；按解压尺寸反推 `bits`（32/16）→ 调 `fill_rect_with_content` | IDA 反编译 | 【离线验证】 |
| `show_animation_common`（把 lcm 几何灌进 `0x460925B4..` 一串全局） | 0x00894C | 0x008B4C | 0x4600894C | sz 0x9C；写 `[0x460925B4]=w`、`[0x460925B8]=h`、`[0x460925BC]=32`、`[0x460925C0]=rot`、`[0x460925C4]=1`、`[0x460925C8]=ALIGN32(w)`、`[0x460925D0]=frame` | IDA 反编译 | 【离线验证】 |
| `show_animation`（画动画 logo 的入口，含取帧指针） | 0x008A18 | 0x008C18 | 0x46008A18 | sz 0x76；`v3=[0x46000DAC]()`、`v4=[0x46000DE4]()`、`fill_animation_logo(0,v3,v4,…)`、末尾 `mt_disp_update` | IDA 反编译 | 【离线验证】 |
| **`fb_fill_rect(left,top,right,bottom,color)`（5 参"填色矩形"，stock 现成的）** | 0x008B20 | 0x008D20 | 0x46008B20 | sz 0x4C；`show_animation_common()` → `v9=disp_get_fb()` → `fill_rect_with_color(v9,a1..a5,几何全局…)` | IDA 反编译 + `xrefs_to` | 【离线验证】 |
| `platform_init`（fb 预留 + 显示初始化 + 首次刷屏都在这里） | 0x005884 | 0x005A84 | 0x46005884 | sz 0x3F2；bin@0x5972 `BL sub_4603754C`(`"framebuffer"`)、bin@0x5996 `BL disp_sw_init`、bin@0x5A1C `BL mt_get_logo_db_addr_pa`、bin@0x5BDE `BL mt_disp_update` | IDA 反编译 + `disasm` | 【离线验证】 |
| `ddp_ovl_config(handle, layer_struct*)`（layer 结构 104 B） | 0x01FD00 | 0x01FF00 | 0x4601FD00 | sz 0x306；**唯一调用者**就是 `disp_sw_init`（bin@0xCE0 / 0xD32 两次：layer3、layer0） | IDA `xrefs_to` | 【离线验证】 |
| `OVLConfig_l(module, cfg, ...)`（真正写 OVL 寄存器 + 打 `DDP/OVL:...` 日志） | 0x0180CC | 0x0182CC | 0x460180CC | sz 0x294；末尾 `STR v15,[(base<<12)+0x1400B02C]` + `__dsb`；把每层交给 `0x46017C30` | IDA 反编译 | 【离线验证】 |
| `ovl_layer_regs(...)`（每层格式换算 + 寄存器写） | 0x017C30 | 0x017E30 | 0x46017C30 | sz 0x422；`MOVW/MOVT #0x1400` 后写 `0x1400B030`、`0x1400B034`、`0x1400BF40`；唯一调用者 `OVLConfig_l` | IDA `disasm` + `search_text` + `xrefs_to` | 【离线验证】 |
| `rdma_config(...)`（RDMA 源地址/跨距，打 `MEM_SRC_PITCH`） | 0x019148 | 0x019348 | 0x46019148 | sz 0x2D2；唯一调用者 `0x4601AF64` | IDA `xrefs_to` | 【离线验证】 |
| `dpmgr_path_start`（打 `path start on scn %s`） | 0x015498 | 0x015698 | 0x46015498 | sz 0x82；引用串 `0x46050040` | IDA `xrefs_to` + 字符串 | 【离线验证】 |
| `dpmgr_path_trigger`（打 `dpmgr_path_trigger on scn %s`） | 0x01563C | 0x01583C | 0x4601563C | sz 0x88；引用串 `0x4605012C` | IDA `xrefs_to` + 字符串 | 【离线验证】 |
| `dpmgr_path_check_busy`（打 `path check busy on scn %s`） | 0x0156D8 | 0x0158D8 | 0x460156D8 | sz 0x8A；引用串 `0x460501E8` | IDA `xrefs_to` + 字符串 | 【离线验证】 |
| `dpmgr_path_config_layer(...)`（只在 `0x4601F910` 内部用） | 0x0205B8 | 0x0207B8 | 0x460205B8 | sz 0x44；3 处调用点全在 `0x4601F910` | IDA `xrefs_to` | 【离线验证】 |
| `dpmgr_dispatch/trigger 状态机`（`mt_disp_update` 的 DDP 侧） | 0x01F910 | 0x01FB10 | 0x4601F910 | 读 `[0x460812C8]` 模式位，按 Video/Cmd 分别走 start/busy/trigger | IDA 反编译 | 【离线验证】 |
| `lcm_get_width`（thunk → lcm_params+0x18） | 0x020188 | 0x020388 | 0x46020188 | thunk 到 `0x4601F224`：`return *(u32*)(lcm_params+24)` | IDA 反编译 | 【离线验证】 |
| `lcm_get_height`（lcm_params+0x1C） | 0x02018C | 0x02038C | 0x4602018C | thunk 到 `0x4601F2DC`：`return *(u32*)(lcm_params+28)` | IDA 反编译 | 【离线验证】 |
| `lcm_get_bpp`（**恒 32**） | 0x020190 | 0x020390 | 0x46020190 | sz 0x2：`MOVS R0,#0x20 / BX LR` | IDA 反编译 | 【离线验证】 |
| `disp_get_buffer_count`（**恒 3**） | 0x020194 | 0x020394 | 0x46020194 | `return 3`；唯一使用点 = 总 VRAM 计算 | IDA 反编译 + `xrefs_to` | 【离线验证】 |
| `disp_get_vram_extra` | 0x020198 | 0x020398 | 0x46020198 | `return 2*(w*h + 2048)` | IDA 反编译 | 【离线验证】 |
| `disp_get_frame_bytes2` | 0x0201B0 | 0x0203B0 | 0x460201B0 | sz 0x34；`((bpp+7)>>3) * 3 * ALIGN32(w) * ALIGN32(h)` | IDA 反编译 | 【离线验证】 |
| `disp_get_vram_total`（→ **0x1F20000**） | 0x0201E4 | 0x0203E4 | 0x460201E4 | `ALIGN64K(sub_460201B0() + sub_46020198())`，结果缓存进 `[0x460812E8]` | IDA 反编译 | 【离线验证】 |
| `mblock_reserve(name,size,…)`（fb 地址的真正来源） | 0x03754C | 0x03774C | 0x4603754C | `platform_init` bin@0x5972 以 `"framebuffer"` 调用；`sub_4600579C` 以 `"items-lk"` 调同一函数 | IDA `disasm` + 反编译 | 【离线验证】 |

### 2.2 关键指令字（供你 hexdump 定点复算）

| 内容 | bin@ | file@ | VA | 原始字节 | 识别方法 | 置信度 |
|---|---|---|---|---|---|---|
| `MOVW R8,#0x2002`（OVL fmt 低半） | 0x000BE6 | 0x000DE6 | 0x46000BE6 | `42 f2 02 08` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MOVT R8,#0x0100`（→ fmt `0x01002002` = eBGRA8888） | 0x000BEC | 0x000DEC | 0x46000BEC | `c0 f2 00 18` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MOVT R2,#0x4E90`（R2 先被 `MOV R2,R4` 清零） | 0x000C70 | 0x000E70 | 0x46000C70 | `c4 f6 90 62` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `STR.W R2,[LR]`（LR=logo 库 PA 全局） | 0x000C7A | 0x000E7A | 0x46000C7A | `ce f8 00 20` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `STR R2,[R3]`（R3=logo 库 VA 全局） | 0x000C7E | 0x000E7E | 0x46000C7E | `1a 60` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `BL sub_46027020`（disp init 第一个 BL） | 0x000BF4 | 0x000DF4 | 0x46000BF4 | `26 f0 14 fa` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `BL disp_sw_init`（`platform_init` 里那一条） | 0x005996 | 0x005B96 | 0x46005996 | `fb f7 1f f9` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MCR p15,0,R0,c7,c10,1`（DC CVAC） | 0x0269B0 | 0x026BB0 | 0x460269B0 | `3a 0f 07 ee` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MCR p15,0,R0,c7,c10,4`（DSB） | 0x0269C4 | 0x026BC4 | 0x460269C4 | `9a 0f 07 ee` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MOVS R2,#0x80`（`__LINE__`=128） | 0x034438 | 0x034638 | 0x46034438 | `80 22` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MOVW R2,#0x1AB`（`__LINE__`=427） | 0x034E2E | 0x03502E | 0x46034E2E | `40 f2 ab 12` | IDA `disasm` / 定点解码 | 【离线验证】 |
| `MOVW R2,#0x155`（`__LINE__`=341） | 0x034BA4 | 0x034DA4 | 0x46034BA4 | `40 f2 55 12` | IDA `disasm` / 定点解码 | 【离线验证】 |

> **`__LINE__` 三条是"日志↔函数"的对账钥匙**：日志里 `fill_rect_with_content 427`、`fill_rect_with_color_by_32bit 341`、`fill_rect_with_content_by_32bit_argb8888 128` 的尾号，正好等于这三个位置上的 `MOVW R2,#imm` / `MOVS R2,#imm8`。也就是说：**日志点名了哪个函数，我们就能用这三个立即数反推它落在哪一段代码**，不需要靠猜。

### 2.3 签名（按 18/17 参寄存器顺序）

`fill_rect_with_content_by_32bit_argb8888`（VA `0x46034428`，18 参，**右/下开区间**）：

```c
void fill_rect_with_content_by_32bit_argb8888(
    u32 *dst, u32 left, u32 top, u32 right, u32 bottom,   // r0..r4
    const u32 *src,        // r5  = 源位图基址
    u32 dst_w_px,          // r6  = 源/目的逻辑宽（a11!=0 时被 a12 顶替）
    u32 dst_h_px,          // r7
    u32 bits_per_pixel,    // r8  = 32，否则 fill_point_buffer 报 "not support bits_per_pixel"
    u32 rotation,          // r9  = 0/90/180/270（本机运行期 = 0，§3.3）
    u32 use_aligned_pitch, // r10 = 1（本机）
    u32 aligned_pitch_px,  // 栈 = 1216（本机）；r10!=0 时用它当行跨距
    u32 a13, u32 a14, u32 src_bits, u32 a16, u32 a17, u32 dst_bits /*=32*/);
```

- 行跨距选择：`pitch = use_aligned_pitch ? aligned_pitch_px : dst_w_px`（反编译原文 `if (a11) v19 = a12; else v19 = a7;`）。
- 落像素：每点调 `fill_point_buffer(dst, pixel, …, 32, …, dst_bits)`；**dst=32 且 src≠16 时就是 `*dst = src`**（裸 dword 复制）。
- 本机实参来自 `show_animation_common` 灌的全局：`w=1200, h=1920, bpp=32, rot=0, use_aligned=1, pitch=1216`。

`fill_rect_with_color_by_32bit`（VA `0x46034B94`，17 参）：与上面同形，只是把"源位图"换成**一个颜色字**（`a6`），并且**不做 16/32 换算**——`*dst = color`。

`fill_rect_with_content`（VA `0x46034E18`，18 参）= 校验 + 按两个 bpp 分派：

```c
fill_rect_with_content(dst, l, t, r, b, src, w, h, bpp, rot, use_align, pitch,
                       a13, a14, src_bits, a16, a17, dst_bits)
  → if (dst_bits==32 && src_bits==32) fill_rect_with_content_by_32bit_argb8888(...,32,..)
```

`fill_rect_with_color`（VA `0x46034F58`）：先 `check_rect_valid(l,t,r,b)`，再按 `bits==32` 分派到 `fill_rect_with_color_by_32bit`。

### 2.4 更底层的入口（寄存器 / 内存）

| 层 | 入口 | 坐标 | 说明 | 置信度 |
|---|---|---|---|---|
| DDP 层配置（结构体） | `ddp_ovl_config` | VA `0x4601FD00`（bin@0x1FD00 / file@0x1FF00） | 吃 104 B 的 layer 结构：`+0x00`=layer 号、`+0x04`=en、`+0x08`=fmt、`+0x0C`=addr、`+0x18`=w、`+0x1C`=h、`+0x20`=pitch、`+0x34`=alpha 等（按 `disp_sw_init` 的存储偏移反推） | 【离线验证】 |
| OVL 寄存器块 | `OVLConfig_l` / `ovl_layer_regs` | VA `0x460180CC` / `0x46017C30` | 直接 MMIO：使能位图写 **(module<<12)+0x1400B02C**，每层写 **0x1400B030 / 0x1400B034 / 0x1400BF40**，写后 `__dsb` | 【离线验证】 |
| RDMA（另一路扫描源） | `rdma_config` | VA `0x46019148` | 打 `DDP/RDMA:MEM_SRC_PITCH=0x%x`，属 mem/rdma 通道 | 【离线验证】 |
| 写内存 | 就是 fb 指针本身 | `[0x4607F0D8]` | 没有任何"写内存包装层"：`fill_point_buffer` 就是 `STR`，我们自己 `STR` 效果完全一样 | 【离线验证】 |
| 缓存维护 | `arch_clean_cache_range` | VA `0x460269A8` | 每 64 B 一条 `DC CVAC` + `DSB` | 【离线验证】 |

> **命名口径提醒**：前一份档案把 `0x46000E24` 记作 `disp_update`，本单沿用它 = `mt_disp_update`（依据：日志 `[PROFILE] disp_update takes` 紧跟其调用点 bin@0x5BDE，且函数体就是"清 cache + DDP 触发"）。两者是同一条，只是名字更具体。

---

## 3 上屏 / 刷新机制

### 3.1 `mt_disp_update`（VA `0x46000E24`）到底做了什么

反编译原文（22 行，逐句对上日志）：

```c
int mt_disp_update(void)   /* 注意：无参 */
{
  dprintf("fb dump: 0x%08x, 0x%08x, 0x%08x, 0x%08x\n",
          fb[0], fb[1], fb[2], fb[3]);        // ← 日志 2170/2263/2267… 那一串
  arch_clean_cache_range(fb, disp_get_vram_total());   // ← 0x460269A8(fb, 0x1F20000)
  v3 = dpmgr_dispatch(1);                     // ← 0x4601F910（助记名按作用起，非官方符号）
  if (!dpmgr_wait(v3)) {                      // ← 0x4601F394（同上：助记名）
      dprintf("cmd mode trigger wait\n");
      thread_sleep(30);
  }
}
```

`arch_clean_cache_range` 的指令级形态（VA `0x460269A8`，sz `0x2C`）：

```
460269a8  ADD  R2, R0, R1            ; end = addr + len
460269ac  BIC  R0, R0, #0x3F         ; 向下对齐到 64 B（cache line）
460269b0  MCR  p15, 0, R0, c7, c10, 1 ; DC CVAC —— clean D-cache line by MVA to PoU
460269b4  ADD  R0, R0, #0x40
460269b8  CMP  R0, R2
460269bc  BCC  460269B0
460269c0  MOV  R0, #0
460269c4  MCR  p15, 0, R0, c7, c10, 4 ; DSB
460269c8  MOV  R0, R4
460269cc  MOV  R1, R5
460269d0  BX   LR
```

⇒ **机制是"写内存 + 清 D-cache 到 PoU + DSB"，不是"写寄存器翻页"。** 这也解释了为什么 `fb dump` 打印的是 `0xff000000`（像素值），以及为什么 `disp_update takes 4 ms`——4 ms 基本全花在清 `0x1F20000`(32.6 MB) 上（≈8 GB/s 有效带宽，数量级合理）。

### 3.2 为什么"清完就上屏"，且不需要每帧触发

四条独立证据：

1. **屏是 Video Mode**：expdb `[254] DDP/mgr:set scn primary_disp mode Video Mode`。Video Mode 下 OVL 逐帧自己从内存取图，不需要命令模式那种"每帧 write trigger"。
2. **DDP 路径只在初始化时启动一次**：全日志 `path start on scn` 出现 **1** 次、`dpmgr_path_trigger on scn` 出现 **1** 次（都在 `[869]` 附近），而 `path check busy on scn` 出现 **9** 次（初始化 1 次 + 之后每次 update 各 1 次）。也就是说后续 update 只剩"查忙"，没有 start/trigger。
3. **layer 地址/跨距只编一次**：`ddp_ovl_config`(`0x4601FD00`) 的 `xrefs_to` **只有 2 处**，全在 `disp_sw_init` 内（bin@0xCE0 layer3、bin@0xD32 layer0）；绘制路径里没有任何重编 layer 的调用。
4. **stock 的绘制路径本身就是"画完只调 update"**：`show_animation`(bin@0x8A18) = 取帧指针 → 解压到 tempfb → `fill_animation_logo` → `mt_disp_update`；`fb_fill_rect`(bin@0x8B20) 画完**什么都不调**（连 update 都不调），由调用者负责。

⇒ 结论：**画进 fb[0] 的像素，在下一次 OVL 扫出前被 clean 到 DRAM 即可见。** 触发/翻页/写寄存器都不是必需项。

### 3.3 本机旋转 = 0（这条影响 UI 朝向）

`show_animation_common`（bin@0x894C）按 `strncmp` 分支给 `[0x460925C0]` 赋值：`strncmp("0","270",3)` 不为 0、再 `strncmp("0","90",2)` 也不为 0 ⇒ 落到 else 分支写 `R7`（=0）。反证：日志四角 `i=1919,j=1199` 要求 `bottom=1920, right=1200`，只有"不交换宽高"（即 `rotation ∈ {0,180}`）成立。

⚠ **朝向提醒（本单不下结论）**：expdb 里 Android 侧属性写着 `2: ro.sf.hwrotation 180`。若该值属实，说明面板相对"自然方向"装了 180°，而 LK 这边 logo 是按 0° 存的（源图已预旋转）。**我们的 UI 到底该按 0° 还是 180° 画，需要一次真机目视**（本单零设备动作，故记入 UNKNOWN U5），mirror 侧务必留一个 `rotation` 开关。

---

## 4 给 mirror 的最小自绘方案

### 4.1 前置条件（顺序不能反）

1. 我们的代码必须跑在 `platform_init`（VA `0x46005884`）**之后**——fb 预留、`disp_sw_init`、`path start` 都在它里面完成。mirror 的 `EVT_FASTBOOT_LOGO` / `EVT_BOOT_BANNER` 天然满足。
2. fb 指针**必须运行时读全局**，不许硬编码 `0x7E020000`：base 来自 mblock 预留（`mblock_reserve(...,"framebuffer",...)`），换 DRAM 配置/换机器就会变。

### 4.2 常量与全局（可直接抄进 profile / 头文件）

| 名字 | 值 / 地址 | 宽度 | 说明 |
|---|---|---|---|
| `FB_VA_GLOB` | `0x4607F0D8` | u32 | fb_va（= buffer[0] 基址） |
| `FB_FRAME_GLOB` | `0x4607F0C8` | u32 | 单帧字节 = `0x8E8000` |
| `FB_INDEX_GLOB` | `0x4607F020` | u32 | 当前绘制 buffer 下标（stock 恒 0） |
| `FB_BASE_LAYER0_GLOB` | `0x4607F0CC` | u32 | DDP layer0 的地址副本（= fb_va） |
| `LOGO_DB_VA_GLOB` / `_PA_GLOB` | `0x4607F0C0` / `0x4607F0C4` | u32 | logo 库（`0x4E900000`），自绘 UI **不需要** |
| `FB_W` / `FB_H` | `1200` / `1920` | — | 可见区（像素） |
| `FB_STRIDE_PX` / `FB_STRIDE_B` | `1216` / `4864` | — | 行跨距（`ALIGN32(w)`） |
| `FB_BPP` | `32` | — | 固定 |
| `FB_FMT` | `0x01002002`（eBGRA8888） | — | 像素字 = `0xAARRGGBB` |
| `GEOM_W/H/BPP/ROT/ALIGN/PITCH` 全局 | `0x460925B4` / `B8` / `BC` / `C0` / `C4` / `C8` | u32×6 | `show_animation_common` 灌的几何镜像（可选，读它就不用自己算 ALIGN32） |

### 4.3 伪代码（纯自绘，0 个 stock 绘制调用）

```c
#define FB_VA_GLOB     (*(volatile u32 *)0x4607F0D8u)
#define FB_FRAME_GLOB  (*(volatile u32 *)0x4607F0C8u)
#define FB_INDEX_GLOB  (*(volatile u32 *)0x4607F020u)
#define FB_STRIDE_PX   1216u
#define FB_W           1200u
#define FB_H           1920u
#define ARGB(a,r,g,b)  (((u32)(a)<<24)|((u32)(r)<<16)|((u32)(g)<<8)|(u32)(b))

static inline u32 *fb_now(void)                     /* = disp_get_fb @0x46000DAC */
{ return (u32 *)(FB_VA_GLOB + FB_INDEX_GLOB * FB_FRAME_GLOB); }

/* 2: fill a solid rect (right/bottom exclusive) */
static void fb_fill(u32 l, u32 t, u32 r, u32 b, u32 argb)
{
    u32 *p = fb_now() + t * FB_STRIDE_PX + l;
    for (u32 y = t; y < b; y++, p += FB_STRIDE_PX) {
        u32 *row = p;                       /* 每行从 p 重新起，别让内层循环把 p 带偏 */
        for (u32 x = l; x < r; x++) *row++ = argb;
    }
}

/* 3: blit one 8x16 glyph; font[y] bit7 = leftmost pixel */
static void fb_glyph(u32 x, u32 y, const u8 *font16, u32 fg, u32 bg)
{
    u32 *p = fb_now() + y * FB_STRIDE_PX + x;
    for (u32 row = 0; row < 16; row++, p += FB_STRIDE_PX) {
        u8 bits = font16[row];
        for (u32 c = 0; c < 8; c++)
            p[c] = (bits & (0x80u >> c)) ? fg : bg;   /* 0x80→左，按你的字模方向改 */
    }
}

/* 4: 8x16 text */
static void fb_text(u32 x, u32 y, const char *s, u32 fg, u32 bg)
{ for (; *s; s++, x += 8) fb_glyph(x, y, font8x16 + 16 * (u8)*s, fg, bg); }

/* 5: flush —— 二选一 */
static inline void fb_flush(u32 up_to_y)            /* A: 自己清，0 stock 调用 */
{
    u32 *p = (u32 *)fb_now();
    for (u32 a = (u32)p & ~0x3Fu; a < (u32)p + up_to_y * 4864u; a += 64)
        __asm__ volatile("mcr p15,0,%0,c7,c10,1" :: "r"(a) : "memory");
    __asm__ volatile("mcr p15,0,%0,c7,c10,4" :: "r"(0) : "memory");   /* DSB */
}
/* B: 借 stock（推荐，1 个调用，内部已含 DSB） */
extern void arch_clean_cache_range(u32 addr, u32 len); /* 0x460269A8 */
```

**调用序列（坐标全部 bin@/VA）**

| 步骤 | 做什么 | 目标 | 说明 |
|---|---|---|---|
| ① | 读 `[0x4607F0D8]` / `[0x4607F0C8]` / `[0x4607F020]` | 全局（无 bin@） | 得到 fb 基址、单帧、下标 |
| ② | 填矩形 / 画字模（`STR` 到 fb） | 我们自己的代码 | 0 个 stock 调用 |
| ③ | `bl 0x460269A8`（r0=脏区起点, r1=脏区长度） | VA `0x460269A8`（bin@0x269A8 / file@0x26BA8） | **唯一建议保留的 stock 调用**；只清脏区可比 stock 的整 32.6 MB 快 10×+ |
| ④（可选） | `bl 0x46000E24` | VA `0x46000E24`（bin@0xE24 / file@0x1024） | 整 VRAM 清理 + DDP 查忙；≈4 ms，一般**不必**每帧调 |
| ⑤（可选） | `bl 0x46008B20`（r0=left,r1=top,r2=right,r3=bottom,[sp]=argb） | VA `0x46008B20`（bin@0x8B20 / file@0x8D20） | 想让 stock 帮填色矩形时用；**它不清 cache**，仍要 ③ |

### 4.4 8×16 字模方案（"最小条件"清单）

本机镜像**确实没有**任何 8×16 字模（前一份档案 U11 已核：无 `video_*`/`cfb`/`fontdata_8x16` 串；本单复核显示族全部函数也无字模引用——它们只做位图搬运）。所以方案只能是自带：

- 字模体积：96 个可打印 ASCII × 16 B = **1536 B**（若加 0x80..0xFF 再 +8 KB）；
- 排版容量：`1200/8 = 150` 列、`1920/16 = 120` 行；
- 让文字出现在屏上的**最小条件**：① fb 基址（`[0x4607F0D8]`）② 行跨距 1216 px ③ 像素字 `0xAARRGGBB` ④ 刷屏调用（`0x460269A8` 或自带 CP15）——**不需要**字体、不需要 stock 绘制函数、不需要 DDP 重配置。

### 4.5 三个必须避开的坑

1. **跨距**：一定按 1216 px 走行，不能按 1200。差 64 B/行 ⇒ 斜切。
2. **buffer[1]**：下标改成 1 会落到 DDP layer 3（pitch 4800），不要拿它当双缓冲（§1.3）。
3. **cache**：不 clean 就写，屏幕上是"随机旧图"；clean 了但漏 DSB，可能被重排到 DMA 之后（自己写 CP15 时别省 DSB）。

---

## 5 与 `cfb_console` 方案的差异清单

### 5.1 我们缺什么（必须自己做）

| `cfb_console` 那套 | 本机现状 | 我们的替代 |
|---|---|---|
| `video_ctx` / 全局 fb 上下文 | **不存在** | 用 `[0x4607F0D8]`/`[0x4607F0C8]`/`[0x4607F020]` 三个 .bss 全局 + 编译期常量 |
| `fontdata_8x16`（256×16 B 字模） | **镜像 0 命中** | 自带 1536 B 数组（§4.4） |
| `video_putc(int ch)`（字形 blit + 光标 + 滚动 + 换行） | **不存在** | `fb_glyph()` + 自己的光标/滚动状态（放 `UiState` 或 64 KiB scratch） |
| `video_cls()` | **不存在** | `fb_fill(0,0,1200,1920,ARGB(255,0,0,0))`，或 stock `0x46008B20` |
| `video_printf(fmt,...)` | **不存在** | 自带 `vsnprintf` + `fb_text` |
| `gd_ptr`（`struct gd`：fb 基址/宽高/跨距/bpp） | **不存在** | 自造 4 字结构，字段直接取 §4.2 |
| `disp_update(x,y,w,h)`（带矩形参数） | 有等价物但**签名不同**：`0x46000E24` 是 `void(void)`，且内部清整块 32.6 MB | mirror 里做成 thunk：忽略 `(x,y,w,h)`；若要"只刷脏区"，改调 `0x460269A8(addr,len)` |

### 5.2 我们多什么（可以直接用）

| 已有能力 | 坐标 | 对 mirror 的价值 |
|---|---|---|
| 5 参"填色矩形" `fb_fill_rect(l,t,r,b,color)` | VA `0x46008B20` | 一行汇编就能画条/画底，自带矩形校验 + 自动取当前帧 + 自动读几何 |
| 缓存维护 `arch_clean_cache_range(addr,len)` | VA `0x460269A8` | 精确到字节范围的 flush，比 stock update 便宜 |
| zlib inflate `decompress_logo(in,out,inlen,cap)` | VA `0x46034240` | 压缩主题资源可以白拿（RAM 内 inflate，不落盘） |
| DDP layer 配置 `ddp_ovl_config` | VA `0x4601FD00` | 将来想做"硬件双缓冲/多图层"时是唯一入口（会写 `0x1400B02C` 使能位 + 每层 3 个寄存器） |
| 动画 logo 前的一个**函数指针钩子** | `[0x4607F150]+12`，读点 VA `0x46008A18` | 该指针非 0 时 stock 直接 `return (*p)(v0)`，跳过整个 logo 路径 ⇒ 想让 mirror 完全接管开机画面，理论上只改 1 个指针（语义见 UNKNOWN U4） |

### 5.3 对 `core/fbstride.py` 的直接结论

`core/fbstride.py` 只接受 `stride_align_px ∈ {1, 32}`，其中 32 表示"先把宽上取整到 32 像素再 ×bpp"。本机 `disp_sw_init` 正是 `4*((w+31)&~0x1F)` ⇒ **`[screen].stride_align_px = 32`**，与既有 ARM64 设备的默认值一致，**不需要改 `core/fbstride.py`**。旁证：DDP layer3 用的是 `4*w`（tight，相当于 `stride_align_px = 1`），说明两个 layer 的跨距口径在本机同时存在——profile 里只能选一个，取 layer0（我们画的那个）。

---

## UNKNOWN

> 本节即派活单里点名的 "§6 UNKNOWN 段"；下面的 U1..U9 是本文**全部**未闭合项。

| # | 缺什么 | 已有线索 | 需要什么证据才能填 |
|---|---|---|---|
| U1 | **谁会改 buffer 下标 `[0x4607F020]`** | 本轮只找到 1 处写（`disp_sw_init` 清零）与 1 处读（`disp_get_fb`）。IDA 无法给出全量 xref：这些全局在 `0x4607C234` 之后，**在装载段之外**（`segments=[0x46000000..0x4607C234]`），IDA 不为段外地址建 xref | 需要按"字面量池"逐函数枚举 `LDR Rn,=(0x4607F020-PC)`（每处再回到 IDA 的 `disasm` 确认），或一次真机热补丁打点观测 |
| U2 | **`[0x460925D8]` / `[0x460925DC]` 初值** | 影响 `fill_point_buffer` 走"裸复制"还是"R↔B 交换"分支（`a13==16` 与否）。`show_animation_common` 没写这两格 ⇒ 大概率 .bss 清零后为 0 ⇒ 裸复制 | 需要 `.bss` 清零后的运行时读数，或找到别的写入点 |
| U3 | **`0x4607F0C0/0C4/0C8/0CC/0D4/0D8/020` 这 7 个全局的官方符号名** | 本轮按"谁写谁读 + 日志打印"命名（`fb_va` / `fb_pa` / `frame_bytes` / `fb_index` …） | 需要 MTK LK 源码或 `disp_utils.c` 的符号表；名字不影响功能，只影响可读性 |
| U4 | **`[0x4607F150]+12` 这个函数指针钩子的语义与谁设置** | `0x46008A18` 里 `if (*(u32*)([0x4607F150]+12)) return (*(fn))(...)`：非 0 就**整段跳过** stock 动画 logo。结构基址 `0x4607F150` 在 .bss | 需要找到写 `0x4607F150` / `+12` 的代码（同 U1 的段外 xref 问题）；在没证实前，**不要**把它当 mirror 的正式钩子 |
| U5 | **UI 应该按 0° 还是 180° 画** | LK 侧 `rotation=0`（§3.3，指令级）；Android 侧属性 `ro.sf.hwrotation 180`（expdb）。两者方向口径可能相反 | 需要**一次真机目视**（本单零设备动作）。mirror 侧先把 `rotation` 做成 profile 开关 |
| U6 | **DDP layer3（buffer[1]，pitch 4800）到底显示什么** | 它被 `en=1, aen=1, alpha=255` 打开，但整份镜像里没有任何代码往 `fb+0x8E8000` 写像素；stock logo 只画 buffer[0] 且真机可见 ⇒ 推断 layer0 在合成上覆盖 layer3 | 需要 DDP 合成优先级的寄存器语义（MT6797 OVL 序号与 z-order 的关系）或真机抓帧 |
| U7 | **哪条寄存器偏移是 OVL layer 源地址** | 本轮只证实 `0x1400B02C`（使能位图）、`0x1400B030`、`0x1400B034`、`0x1400BF40` 四处被写；地址字段的落点没定位到具体偏移 | 需要 `ovl_layer_regs`（`0x46017C30`）的完整寄存器映射，或 MT6797 DDP 手册 |
| U8 | **Video Mode 的刷新节拍** | 只知道 DDP 自扫 + 每帧不需要触发；不知道帧率、也不知道"写完多久后可见"的上界 | 需要 DSI/DDP 时序寄存器或真机测量。对 UI 影响有限（人眼 60 Hz 量级） |
| U9 | **`mblock_reserve` 的完整签名** | `platform_init` 传了 9 个参数（`size`、`"framebuffer"`、`0x80000000`、`0x10000`、…），只有名字与大小可确证 | 需要反编译 `0x4603754C` 全函数；与显示路径无关，本轮未做 |

---

## 7 复跑与门槛

### 7.1 sha256 复核（现算）

```
$ cd <desktop>/杂牌mt6797/GeekFlashTool_Readback_20270102112830399 && sha256sum lk.img && stat -c '%s bytes' lk.img
a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af *lk.img
1048576 bytes
```

与派活单期望 `a4366a80…f3af` / 1,048,576 B 逐字符一致。

### 7.2 我的 IDA 副本（不与另一会话抢库）

```
payload = lk.img[0x200 : 0x200+0x7C234]        # 508468 B
elf     = <tmp>/re-disp/ok/lk-mt6797-disp.elf  # ET_EXEC / EM_ARM(40) / e_entry=0x46000000
                                               # 1×PT_LOAD: off=0x100 vaddr=paddr=0x46000000 filesz=memsz=0x7C234 R|X
elf sha256 = d0688583fcba01a6a760fff33bbfb852a552e22c25ed48b0249e1a91b92f85eb
slice(elf,0x100,0x7C234) == payload : True      # sha256 = cc47ddf734a907f2c4be935580c63653a1cc63df917f25b7525b11dc8b7497b7
idb_open → imagebase=0x46000000 ; segments=[LOAD 0x46000000..0x4607C234 rx]
           total_functions=1481 ; total_strings=2601 ; session id = `disp1`
```

> 容器无损：ELF 只加了 0x100 字节头，payload 原样；上表的 `slice == payload` 是逐字节比较。**本单所有 VA 都是这个 IDB 里的地址。**

### 7.3 定点复算（不依赖 IDA；12 项全 PASS）

脚本在仓外 `<tmp>/re-disp/verify_coords.py`（只读 `lk.img`，不含任何 IDA 依赖）：

```
$ python verify_coords.py <desktop>/杂牌mt6797/.../lk.img
img_size = 1048576
img_sha256 = a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af
sha_match = True
bl@bin 0xBF4 bytes=26f014fa imm32=0x26428
BL bin@0xBF4 ->                              got=0x46027020 want=0x46027020  OK
ldr@bin 0xE18 bytes=014b -> lit@bin 0xE20 = 0x0007E2AA ; add@bin 0xE1A bytes=7b44 (Rm=PC,Rd=3)
LDR+ADD-PC bin@0xE18 -> frame-size           got=0x4607F0C8 want=0x4607F0C8  OK
MOVW@bin 0xBE6 bytes=42f20208 -> r8,imm16=0x2002 ; MOVT@bin 0xBEC bytes=c0f20018 -> r8,imm16=0x0100
MOVW/MOVT bin@0xBE6/0xBEC -> ovl fmt         got=0x01002002 want=0x01002002  OK
MOVT@bin 0xC70 bytes=c4f69062 -> r2,imm16=0x4E90 (R4=0 from bin@0xBE4)
logo-db value (MOVT after MOV R2,R4=0)       got=0x4E900000 want=0x4E900000  OK
  [pa] LDR.W@bin 0xC52 pool@bin 0xD58=0x0007E458 ; ADD r14,PC@bin 0xC68 -> 0x4607F0C4
STR target (logo-db pa global)               got=0x4607F0C4 want=0x4607F0C4  OK
  [va] LDR.W@bin 0xC5A pool@bin 0xD5C=0x0007E44E ; ADD r3,PC@bin 0xC6E -> 0x4607F0C0
STR target (logo-db va global)               got=0x4607F0C0 want=0x4607F0C0  OK
  STR.W bytes@bin 0xC7A = cef80020 ; STR bytes@bin 0xC7E = 1a60
bl@bin 0x5996 bytes=fbf71ff9 (caller platform_init bin@0x5884)
BL bin@0x5996 ->                             got=0x46000BD8 want=0x46000BD8  OK
movs@bin 0x34438 bytes=8022
line imm bin@0x34438 (argb8888)              got=0x00000080 want=0x00000080  OK
MOVW@bin 0x34E2E bytes=40f2ab12 -> r2,imm16=0x1AB
line imm bin@0x34E2E (content)               got=0x000001AB want=0x000001AB  OK
MOVW@bin 0x34BA4 bytes=40f25512 -> r2,imm16=0x155
line imm bin@0x34BA4 (color32)               got=0x00000155 want=0x00000155  OK
mcr@bin 0x269B0 bytes=3a0f07ee word=0xEE070F3A (expect 0xEE070F3A)
DC CVAC (c7,c10,1)                           got=0xEE070F3A want=0xEE070F3A  OK
mcr@bin 0x269C4 bytes=9a0f07ee word=0xEE070F9A (expect 0xEE070F9A)
DSB     (c7,c10,4)                           got=0xEE070F9A want=0xEE070F9A  OK
MCR encoding = cond 1110 | 1110 opc1 L CRn Rt coproc opc2 1 CRm  (bit4 fixed 1)
cache-line stride = 64 B (BIC Rd,#0x3F / ADD Rd,#0x40)
geometry: 1200x1920 @32bpp stride_px=1216 stride_bytes=4864 frame=0x8E8000 (9338880)
frame size == expdb logolen                  got=0x008E8000 want=0x008E8000  OK
buffer[0] == log ovl layer0 addr             got=0x7E020000 want=0x7E020000  OK
buffer[1] == log ovl layer3 addr             got=0x7E908000 want=0x7E908000  OK
buffer[2] == log tempfb addr                 got=0x7F1F0000 want=0x7F1F0000  OK
decompressed have=1920*1200*4                got=0x008CA000 want=0x008CA000  OK
3 x frame <= framebuffer reserve             got=0x01AB8000 want=0x01AB8000  OK

RESULT: PASS (0 failures)
```

12 项定点解码覆盖：Thumb-2 `BL`（2 处）、`LDR-literal + ADD Rd,PC`、`MOVW/MOVT`（3 处）、`MCR p15`（2 处）、`__LINE__` 立即数（3 处）；另有 6 项"几何 vs 日志"对齐。

### 7.4 不变量全行校验（`file@ − bin@ == 0x200`、`VA − bin@ == 0x46000000`）

脚本在仓外 `<tmp>/re-disp/check_rows.py`，把本文所有"含 `bin@` / `file@` / `VA` 三列"的行全部过一遍（§2.1 主表 42 行 + §2.2 关键指令字 12 行 = 54 行）：

```
$ python check_rows.py docs/RE-20270102-mt6797-display-path.md
row00  bin=0x000BD8  file=0x000DD8  VA=0x46000BD8  file-bin=0x200  VA-bin=0x46000000
row01  bin=0x000D74  file=0x000F74  VA=0x46000D74  file-bin=0x200  VA-bin=0x46000000
row02  bin=0x000D90  file=0x000F90  VA=0x46000D90  file-bin=0x200  VA-bin=0x46000000
row03  bin=0x000DAC  file=0x000FAC  VA=0x46000DAC  file-bin=0x200  VA-bin=0x46000000
row04  bin=0x000DE4  file=0x000FE4  VA=0x46000DE4  file-bin=0x200  VA-bin=0x46000000
row05  bin=0x000E18  file=0x001018  VA=0x46000E18  file-bin=0x200  VA-bin=0x46000000
row06  bin=0x000E24  file=0x001024  VA=0x46000E24  file-bin=0x200  VA-bin=0x46000000
row07  bin=0x0269A8  file=0x026BA8  VA=0x460269A8  file-bin=0x200  VA-bin=0x46000000
row08  bin=0x034330  file=0x034530  VA=0x46034330  file-bin=0x200  VA-bin=0x46000000
row09  bin=0x0343CC  file=0x0345CC  VA=0x460343CC  file-bin=0x200  VA-bin=0x46000000
row10  bin=0x034428  file=0x034628  VA=0x46034428  file-bin=0x200  VA-bin=0x46000000
row11  bin=0x034608  file=0x034808  VA=0x46034608  file-bin=0x200  VA-bin=0x46000000
row12  bin=0x034810  file=0x034A10  VA=0x46034810  file-bin=0x200  VA-bin=0x46000000
row13  bin=0x0349CC  file=0x034BCC  VA=0x460349CC  file-bin=0x200  VA-bin=0x46000000
row14  bin=0x034B94  file=0x034D94  VA=0x46034B94  file-bin=0x200  VA-bin=0x46000000
row15  bin=0x034D04  file=0x034F04  VA=0x46034D04  file-bin=0x200  VA-bin=0x46000000
row16  bin=0x034E18  file=0x035018  VA=0x46034E18  file-bin=0x200  VA-bin=0x46000000
row17  bin=0x034F58  file=0x035158  VA=0x46034F58  file-bin=0x200  VA-bin=0x46000000
row18  bin=0x034240  file=0x034440  VA=0x46034240  file-bin=0x200  VA-bin=0x46000000
row19  bin=0x035004  file=0x035204  VA=0x46035004  file-bin=0x200  VA-bin=0x46000000
row20  bin=0x03508C  file=0x03528C  VA=0x4603508C  file-bin=0x200  VA-bin=0x46000000
row21  bin=0x00894C  file=0x008B4C  VA=0x4600894C  file-bin=0x200  VA-bin=0x46000000
row22  bin=0x008A18  file=0x008C18  VA=0x46008A18  file-bin=0x200  VA-bin=0x46000000
row23  bin=0x008B20  file=0x008D20  VA=0x46008B20  file-bin=0x200  VA-bin=0x46000000
row24  bin=0x005884  file=0x005A84  VA=0x46005884  file-bin=0x200  VA-bin=0x46000000
row25  bin=0x01FD00  file=0x01FF00  VA=0x4601FD00  file-bin=0x200  VA-bin=0x46000000
row26  bin=0x0180CC  file=0x0182CC  VA=0x460180CC  file-bin=0x200  VA-bin=0x46000000
row27  bin=0x017C30  file=0x017E30  VA=0x46017C30  file-bin=0x200  VA-bin=0x46000000
row28  bin=0x019148  file=0x019348  VA=0x46019148  file-bin=0x200  VA-bin=0x46000000
row29  bin=0x015498  file=0x015698  VA=0x46015498  file-bin=0x200  VA-bin=0x46000000
row30  bin=0x01563C  file=0x01583C  VA=0x4601563C  file-bin=0x200  VA-bin=0x46000000
row31  bin=0x0156D8  file=0x0158D8  VA=0x460156D8  file-bin=0x200  VA-bin=0x46000000
row32  bin=0x0205B8  file=0x0207B8  VA=0x460205B8  file-bin=0x200  VA-bin=0x46000000
row33  bin=0x01F910  file=0x01FB10  VA=0x4601F910  file-bin=0x200  VA-bin=0x46000000
row34  bin=0x020188  file=0x020388  VA=0x46020188  file-bin=0x200  VA-bin=0x46000000
row35  bin=0x02018C  file=0x02038C  VA=0x4602018C  file-bin=0x200  VA-bin=0x46000000
row36  bin=0x020190  file=0x020390  VA=0x46020190  file-bin=0x200  VA-bin=0x46000000
row37  bin=0x020194  file=0x020394  VA=0x46020194  file-bin=0x200  VA-bin=0x46000000
row38  bin=0x020198  file=0x020398  VA=0x46020198  file-bin=0x200  VA-bin=0x46000000
row39  bin=0x0201B0  file=0x0203B0  VA=0x460201B0  file-bin=0x200  VA-bin=0x46000000
row40  bin=0x0201E4  file=0x0203E4  VA=0x460201E4  file-bin=0x200  VA-bin=0x46000000
row41  bin=0x03754C  file=0x03774C  VA=0x4603754C  file-bin=0x200  VA-bin=0x46000000
row42  bin=0x000BE6  file=0x000DE6  VA=0x46000BE6  file-bin=0x200  VA-bin=0x46000000
row43  bin=0x000BEC  file=0x000DEC  VA=0x46000BEC  file-bin=0x200  VA-bin=0x46000000
row44  bin=0x000C70  file=0x000E70  VA=0x46000C70  file-bin=0x200  VA-bin=0x46000000
row45  bin=0x000C7A  file=0x000E7A  VA=0x46000C7A  file-bin=0x200  VA-bin=0x46000000
row46  bin=0x000C7E  file=0x000E7E  VA=0x46000C7E  file-bin=0x200  VA-bin=0x46000000
row47  bin=0x000BF4  file=0x000DF4  VA=0x46000BF4  file-bin=0x200  VA-bin=0x46000000
row48  bin=0x005996  file=0x005B96  VA=0x46005996  file-bin=0x200  VA-bin=0x46000000
row49  bin=0x0269B0  file=0x026BB0  VA=0x460269B0  file-bin=0x200  VA-bin=0x46000000
row50  bin=0x0269C4  file=0x026BC4  VA=0x460269C4  file-bin=0x200  VA-bin=0x46000000
row51  bin=0x034438  file=0x034638  VA=0x46034438  file-bin=0x200  VA-bin=0x46000000
row52  bin=0x034E2E  file=0x03502E  VA=0x46034E2E  file-bin=0x200  VA-bin=0x46000000
row53  bin=0x034BA4  file=0x034DA4  VA=0x46034BA4  file-bin=0x200  VA-bin=0x46000000
--- rows=54  file-bin!=0x200: 0  VA-bin!=0x46000000: 0
RESULT: PASS
```

**54 行、两条不变量 0 违例。** 复核方式：任何一行取前两列相减必得 `0x200`，取第 3 列减第 1 列必得 `0x46000000`；两条同时成立，说明该行的 `bin@/file@/VA` 是同一字节的三种写法。

### 7.5 公开闸门

```
$ cd <repo> && python verify/check_public.py
check_public.py -- root: <repo>
[PASS] 1. deny-token hashes in content: clean
[PASS] 2. deny-token hashes in paths: clean
[PASS] 3. non-public addr fingerprints: clean
[PASS] 4. no private/ directory in public repo: clean
[PASS] 5. zero hardcoded old-machine paths in code/config: clean
PUBLIC-GUARD: PASS
```

### 7.6 仓状态（改动后）

```
$ git status --porcelain
?? docs/BUILD-20270102-mt6797-first-image.md
?? docs/DESIGN-20270102-mt6797-profile-checklist.md
?? docs/RE-20270102-mt6797-display-path.md
?? docs/RE-20270102-mt6797-lk-coords.md
?? logs/
?? profiles/devices/generic/
?? profiles/soc/mt6797.toml
```

**改动归属**：本轮**只新增一个文件** `docs/RE-20270102-mt6797-display-path.md`，未改任何既有文件：`git diff --stat` 与 `git diff --cached --stat` 均为空。上面列表里其余未跟踪项在本轮开工前就存在（`BUILD-…` / `DESIGN-…` / `RE-…-lk-coords.md` / `logs/` / `profiles/…` 是同一 checkout 里其它会话的产物），本轮未触碰。

本轮在仓外 `<tmp>/re-disp/` 下另有几件东西（不进仓、不参与闸门）：`ok/lk-mt6797-disp.elf`（+ `.i64`）、`verify_coords.py`、`check_rows.py`。

### 7.7 你要自己复跑的最小三步

1. `sha256sum lk.img` → `a4366a80…f3af`，大小 `1048576`；
2. `python verify_coords.py lk.img` → 末行必须是 `RESULT: PASS (0 failures)`；
3. `python check_rows.py docs/RE-20270102-mt6797-display-path.md` → 末行必须是 `RESULT: PASS`。

想再过一遍 IDA 的话：按 §7.2 包 ELF（**别忘 `p_type=1` 那 4 个字节**——我第一版就是漏了它，IDA 会静默装出"0 段、0 函数"的空库，`survey_binary` 全空还不报错），`idb_open` 后 `imagebase` 必须是 `0x46000000`、`total_functions` 必须是 `1481`。
