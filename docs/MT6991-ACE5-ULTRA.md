# MT6991（OnePlus Ace 5 Ultra / PLC110）LK-Forge 移植详解

> 面向开发者与 PR 审查者的工程文档，只记录当前代码与当前产物能证明的事实。
> 地址约定：除特别说明外，本文字节偏移均为 **bin 偏移**；`file = bin + 0x200`；
> `VA = bin + 0xFFFF000090700000`。标注“待确认/未验证”的内容不得当作已完成能力。

## 1. 摘要与当前状态

### 1.1 设备、固件与分支

| 项目 | 值 |
|---|---|
| 设备 | OnePlus Ace 5 Ultra（PLC110） |
| SoC / 架构 | MediaTek MT6991 / ARM64（LK2） |
| 固件 | ColorOS 16.0.8.300（CN01），profile ID：`plc110-16.0.8.300` |
| 设备 profile | `profiles/devices/oneplus/ace-5-ultra/device.toml` |
| 固件 profile | `profiles/devices/oneplus/ace-5-ultra/fw/plc110-16.0.8.300.toml` |
| 工作槽 / 兜底槽 | `lk_a` / `lk_b` |
| 当前 PR 分支 | `feat/mt6991-ace5-ultra-pr` |
| PR 基座 | 原厂 `lk.img`，10,727,424 B，SHA-256 `db710b7486676c2dadd9ba3abf0c56892b2a06a95ecebc61f6de5ba525983363` |
| 伪回锁专用分支 | `feat/mt6991-ace5-ultra-relock`（基于旧 universal-patched 基座，不进入 PR） |
| 当前 profile 补丁数 | 44 条 `[[patch]]`（含 Orange Skip 与 UFS SWP 显式补丁） |
| 安全/扩展开关 | `write_guard = true`、`CAP_WRITE_GUARD = 1`、`remote_cmd = true`、`filter_platform_product = true` |

**基线原则**：PR 分支使用原厂镜像作为基线，不依赖 `lk-universal-patch.py`
预处理；`Orange Skip` 与 `UFS write-protect` 旁路作为显式 Forge 补丁写入
profile。伪回锁补丁不在 PR 分支中；需要伪回锁的变体单独维护在
`feat/mt6991-ace5-ultra-relock`。这样 PR 分支的 `lk_a` 与库存 `lk_b` 保持相同
true lock state，避免回退时 TEE 因锁状态变化导致旧数据无法解密。

本次移植目标：在保留原厂启动链的前提下，实现写保护共存（Block 3A）、
槽区热更新、Classic/Aurora 双主题 fbui、fastboot 扩展（boot/fetch:/oem stg1/remote）
以及 expdb/AEE 远程诊断。UEFI/EFI1 因缺固件与布局冲突暂缓。

### 1.2 当前状态分层

- **已在真机验证（历史或当前镜像）**：
  - 早期引导接管、SLTX 加载、POLICY/boot_ticket/AUTO_BOOT 门禁、开机菜单与按键、Boot Config 持久化。
  - Block 3A 写保护共存：通过 `POLICY` 拦截 `preloader*` 与兜底槽的 `flash` / `erase`，按安全方案验证通过。
  - `oem stg1 q/r`、`oem stg1 remote 0x1/0x3/0x4/0x100`、`expdb:0xffbf` 分页读取。
  - RAM `fastboot boot` 完整走通并进入 Android（暂存 → AVB → 解压 → CCCI/modem → 跳转内核）。
  - Classic ABL / Deep Space Aurora 菜单与主题安装；`slot_ctl install-fbui` 写入返回 `M3WR:OK`。
- **离线仿真通过、或仅在旧基线镜像上真机验证，当前原厂基线镜像待整机复验**：
  - 最新原厂基线构建（44 条补丁）已通过 `verify/run_all.py`、`build-verify` 与 MT6991 专用仿真；**尚未在新镜像上完成一次完整真机回归**。
  - `EVT_USB_STATUS(8)` 与 `usb_read` 进度挂钩已实现并通过离线仿真；前一基线镜像上的真机行为已经确认，但原厂基线切换后需要重新刷 `lk_a` 复验。
  - Orange Skip 与 UFS SWP 补丁以显式字节写入原厂基线（与旧 universal-patched 字节一致），当前新原厂基线产物待刷机复验。
- **未完成 / 未验证**：
  - UEFI/EFI1：缺 MT6991 UEFI 固件，且有 4 项布局/地址冲突，见 §3.4。
  - `oem stg1 remote 0x2`（RESET_AB_RETRY）：代码已实现、离线仿真通过，未做真机单独验证。
  - AEE/WDT panic 捕获：离线仿真通过；尚未制造真实 AEE/WDT 事件做真机复验。
  - 60 FPS 局部动画 / Push-Pop：Python 槽未移植；`slot_c` 有完整实现，但未切换 MT6991 槽区。
  - `slot_ctl.py policy` 的当前策略读取仍带有 Z8 私有 fetch / 硬编码偏移路径，MT6991 的 POLICY 热更新未完整适配。
  - `usb_read` 分块进度 wrapper 的挂钩点是常规下载路径 `0xD274`；`0xE220`（`system`/`super` 分支）的下载进度已在真机验证正常。

## 2. 架构与启动链路

### 2.1 两区模块化架构

LK-Forge 将原厂 LK 当作**极简引导壳**，设备相关的 UI、菜单、远程诊断、热更新等
业务放在工作槽尾部的可替换区域：

- 原厂 LK 本体：只打少量 hook、trampoline 与 cave 代码，保持镜像结构与原厂启动链。
- 尾部槽区：
  - `SLTX`：槽模块（32 B header + PIC body，body 上限 64 KiB）
  - `AMBA v2`：Aurora 资产包（字形/图标/主题资源）
  - `POLICY`：32 B 策略页（magic `PLCY`、version、flags、active_slot、boot_ticket、CRC32）

```text
MT6991 LK container (bin 0x0..0xA3AA80)
+--------------------------------------------------------------+
| stock LK text/data (hooks + caves + L1 API table)            |
|   early boot hook 0x3930 -> loader 0xD9458                   |
|   fastboot register hook 0xCA7C -> 0x2F00                     |
|   gate hook 0x130EC -> 0xD9800                                |
|   guard hook 0xD04C -> 0x1C10                                 |
+--------------------------------------------------------------+
work slot lk_a (16 MiB partition, only lk_a is written by tools):
  0xB00000  SLTX header+body (max 64 KiB body)
  0xB20000  AMBA v2 asset pack
  0xBF0000  POLICY page (32 B, owned 4 KiB page)
+--------------------------------------------------------------+
fallback slot lk_b: 原厂镜像，永不写入；用于回退启动。
```

### 2.2 启动与运行链路

```text
Preloader
   |
   v
Stock LK entry
   |
   +--> drv_video_init call site (bin 0x3930)
   |       -> mt6991_boot_slot_loader (bin 0xD9458)
   |       -> read SLTX + POLICY from work slot
   |       -> map slot pages RO+X, call slot entry EVT_EARLY_INIT / logo
   |
   +--> fastboot init
   |       -> registration trampoline at bin 0xCA7C -> 0x2F00
   |          register boot / fetch: / oem stg1
   |       -> usb_init call site bin 0xE748
   |          -> start independent ticker thread (50 ms)
   |
   +--> mt_boot_init / pre-notify gate (bin 0x130EC -> 0xD9800)
           -> AEE/WDT reason 4 check
           -> POLICY CRC32
           -> boot_ticket consume / AUTO_BOOT check
           -> EVT_BOOT_BANNER(4)
           -> notify_enter_fastboot or notify_boot_linux
```

槽模块事件 ABI：`slot_entry(x0=slot_base, w1=slot_len, x2=&L1ApiTable, w3=event, x4=arg)`。
`L1ApiTable` 在 MT6991 为 28 项（224 B，在前 26 项冻结表之后增加 `vol_down_key_check`
与 `dprintf` 日志入口）；地址偏移见 `core/mt6991_patches.py` 的 `build_mt6991_api_table`。

## 3. 内存布局与地址模型

### 3.1 alias 与 imm

| 设备 | alias 基址 | 说明 |
|---|---|---|
| MT6991 / Ace 5 Ultra | `0xFFFF000090700000` | 本设备 LK 代码与全局地址基准 |
| iQOO Z8 / MT6896 | `0xFFFF000080000000` | 旧参考基线，不可套用 |

`build/orchestrate.py::symbol_map()` 中 **`kind = "imm"` 必须按绝对常量处理**，
不能再与 alias 基址相或。否则 `VA_TOPRGU` 一类 MMIO 常量会被错误重定位；
MT6991 上 WDT base `0xFFFF00001C010000`、页面属性等都由该规则承载。

### 3.2 工作槽布局

MT6991 LK 容器结束于 `0xA3AA80`，默认槽位 `0x700000 / 0x7F0000` 会撞上 `lk_dtbo`，
因此 MT6991 明确改用：

| 区域 | bin 偏移 | 说明 |
|---|---:|---|
| SLTX | `0xB00000` | 32 B header + ≤64 KiB body |
| AMBA v2 assets | `0xB20000` | 资产包（≤0xC0000 安全上限） |
| POLICY | `0xBF0000` | 32 B，独占 4 KiB 页 |
| expdb ring | `0x7C00000` | 128 MiB expdb 分区内，大小 `0x3FF000` |
| expdb header | `0x7FFF000` | `log_emmc_header` |

配置来源：`profiles/devices/oneplus/ace-5-ultra/device.toml` 的 `[layout]`，
由 `core/layout.py` 校验对齐、区间不重叠与 `PARTITION_MAX` 上限。

### 3.3 cave 与代码空洞

文本尾 zero cave 固定为 **`0xD9458..0xDA000`**。所有入口在
`emit_mt6991_minimal_patches()` 中按地址顺序紧排，并有逐项空间断言；
新增入口不得越界或覆盖后续入口：

| 入口 | bin 范围 |
|---|---:|
| `mt6991_boot_slot_loader` | `0xD9458..0xD97FC` |
| `mt6991_prenotify_gate_entry` | `0xD9800..0xD9959` |
| `mt6991_fastboot_fetch_entry` | `0xD99F4..0xD9C40` |
| `mt6991_l1_api_table` | `0xD9C64..0xD9D44` |
| `mt6991_fastboot_logo_entry` | `0xD9E08..0xD9E7C` |
| `mt6991_dputc_entry` | `0xD9E7C..0xD9F1C` |
| `mt6991_reboot_ticket_entry` | `0xD9F1C..0xD9F74` |
| `mt6991_crc32_ieee` | `0xD9F74..0xD9FBC` |
| `mt6991_fastboot_publish_fetch_entry` | `0xD9FBC..0xD9FFC` |

其他已使用的 `.text` 零区：

- `0x1788..0x2000`：tick dispatcher、ticker 启动/线程、USB 进度 wrapper、guard；
  （其中 `GUARD_ENTRY_BIN=0x1C10`，`USB_READ_PROGRESS_BIN=0x1D20`）
- `0x2788..0x3400`：`oem stg1` executor（`0x2788`）、USB telemetry wrappers（`0x2AA8..0x2DF0`）、
  banner dispatcher（`0x2DF0`）、命令注册 trampoline（`0x2F00`）。

数据零区 `0x1B5D74..0x1B5DC0` 是**可写但 NX**，用于 ticker event、started 与 pause
标志，不能放可执行代码。

### 3.4 UEFI/EFI1 暂缓的 4 个冲突

1. UEFI 槽固定读工作槽 `@0x800000`，但 MT6991 LK 镜像延伸到 `0xA3AA80`，会覆盖 LK 镜像。
2. `efi_mailbox_va = 0x8F000000` 撞上 `scp_aov_reserved`（`0x8F000000..0x8FE00000`）。
3. `uefi_kernel_pa = 0x40000000` / `uefi_dtb_pa = 0x47C80000` 仍是 MT6896 移植默认值，未在 MT6991 验证。
4. `uefi_launch` 的 `mblock_alloc` 对齐要求与 MT6991 的 64 KiB 要求不一致。

此外，EFI1 mailbox 的消费端在 UEFI BDS 侧；当前没有 MT6991 UEFI 固件，
因此 UEFI 路径不是“代码已写完只差测试”，而是**阻塞项**。

## 4. 参数化与设备抽象

### 4.1 `device.toml` 关键值

```toml
[slot_policy]
work     = "lk_a"
fallback = "lk_b"

[features]
write_guard = true
remote_cmd = true               # 仅启用 EVT_REMOTE_CMD(7) 分发与 handler
filter_platform_product = true  # Aurora 设备名过滤 MTK 平台式 product

[layout]
slot_off         = 0xB00000
asset_off        = 0xB20000
policy_off       = 0xBF0000
expdb_ring_off   = 0x7C00000
expdb_ring_size  = 0x3FF000

[screen]
stride_align_px = 1            # 紧排 framebuffer：stride = width * bpp

[log]
size_off  = 0x1C
start_off = 0x54
len_off   = 0x58               # MT6991 PL_LOG_STORE header 布局

[bdev]
read_off       = 0x70
read_block_off = 0x78          # Z8 为 +0x68 / +0x70

[fastboot]
mblock_align    = 0x10000
defer_stage_map = true
```

### 4.2 core 模块分工

| 差异 | 参数化模块 | MT6991 值 |
|---|---|---|
| bdev 读回调偏移 | `core/bdevmap.py` | `+0x70 / +0x78`（Z8 `+0x68 / +0x70`） |
| framebuffer stride | `core/fbstride.py` | 紧排（`stride_align_px=1`） |
| 按键方案 | `core/keymap.py` | `key_scheme="mt6991"`：Vol-Up=`key_pressed(6)`；Vol-Down=L1 API `+0xD0` 的 `vol_down_key_check` |
| PL_LOG_STORE 头 | `core/logmap.py` | size `+0x1C`、start `+0x54`、len `+0x58` |
| 槽位布局 | `core/layout.py` | `0xB00000 / 0xB20000 / 0xBF0000` |
| mblock 对齐 | `core/fastbootcfg.py` | `mblock_align=0x10000`、`defer_stage_map=true` |
| expdb ring | `core/fbui_remote.py` / `core/layout.py` | off `0x7C00000`、size `0x3FF000` |

**为什么用 per-device profile 而不是硬编码**：MT6991 与 Z8 在 alias、bdev 回调、
帧缓冲 stride、日志头、按键、mblock 对齐、槽位偏移上全部不同；这些值一旦写错，
轻则 UI 花屏/菜单无响应，重则启动或写保护失效。profile 让差异集中声明，
并由 `build-verify` 的基线 SHA、claims、补丁回读与冲突检查统一验证。

### 4.3 PR 基线与保留补丁

PR 分支以原厂镜像为基线，profile/claims 中的 `image_sha256` 与
`profiles/devices/oneplus/ace-5-ultra/fw/forbidden_spans.json` 的
`baseline_sha256` 均为原厂 SHA。以下 4 条是显式 Forge 补丁，而不是基线预处理：

| 补丁 | bin 偏移 | 原厂字节 → 写入字节 | 作用 |
|---|---:|---|---|
| Orange Skip | `0x61CB4` | `e1030054` → `1f000014` | `orange(2)` 警告分支改为无条件跳过 |
| UFS SWP gate 1 | `0xD8AF4` | `e82f40b9` → `28008052` | 跳过写保护门控（`mov w8,#1`） |
| UFS SWP gate 2 | `0xD8B54` | `e12f80b9` → `21008052` | 跳过写保护门控（`mov w1,#1`） |
| UFS ioctl arg | `0xD8B5C` | `02f945b9` → `02008052` | ioctl 参数 `ldr w2` → `mov w2,#0` |

伪回锁补丁（`lock_state_check`、`global_state_read`、`rpmb_state_read`、
`csel_force`、`state_write_stub`、`bl2_security_check`）不在 PR 基线中；
专用分支 `feat/mt6991-ace5-ultra-relock` 保留旧 universal-patched 基线。
仿真 `verify/emu_mt6991_loader.py` 会断言 PR 产物中保留补丁存在、伪回锁偏移与原厂一致，
防止误把锁状态伪装带回 PR。

## 5. 主循环、WDT 与并发

### 5.1 原厂问题

- MT6991 原厂 LK 的 fastboot 主循环与 USB recv 路径耦合；不连主机或拔线时，
  超时/接收事件不会按预期持续触发。
- 默认 WDT 约 30 s，长时间下载、快照、AVB 合成或无人操作时存在被看门狗复位风险。

### 5.2 独立 ticker 线程

最终选择**自写独立 ticker 循环**，不依赖原厂 USB 主循环：

- 在 `usb_init` 的 phy 初始化调用点 **`bin@0xE748`** 做一次性启动（replay 原调用）。
- `event_init(event, 0, 1)` + `thread_create` / `thread_prep` / `thread_resume` 创建 `lk_tick` 线程。
- 线程入口 **`0x1900`** 首条为 `BTI C`，循环调用 `event_wait(event, 50 ms)`；
  每次超时进入 `mt6991_tick_dispatch`（`0x1788`）：

```text
wk 50 ms:
  wdt_pet()                                  // bin 0x46C8C
  if UI_STATE.loaded == 1:
      key_pressed(2) edge -> power key counter
      slot_entry(slot_base, slot_len, &api, EVT_FASTBOOT_TICK=3)
```

- 关键地址/常量：`TICK_DISPATCH_BIN=0x1788`、`TICKER_START_BIN=0x1820`、
  `TICKER_ENTRY_BIN=0x1900`、`TICKER_EVENT_BIN=0x1B5D74`、
  `TICKER_PAUSE_BIN=0x1B5DBC`、`TICK_INTERVAL_MS=50`。
- 线程事件结构、`started`、`pause` 标志位于 `0x1B5D74..0x1B5DC0`，该区可写但 NX。
- ticker 不依赖 USB recv/主机连接；不连主机或拔线期间仍持续每 50 ms 喂狗，
  避免原厂主循环在无人操作时触发约 30 s WDT 复位。

### 5.3 WDT 延长与 EVT_FASTBOOT_BOOT 并发保护

`fastboot boot` handler（`0x1A00`）执行顺序：

1. `BTI C` 落点；保存 `(dl_base, dl_size)` 到栈上。
2. 置 `TICKER_PAUSE_BIN` 为 1，停止 ticker 线程，避免与启动交接并发。
3. `wdt_setlen(0x78)`（`WDT_EXTENDED_TICKS = 0x78`，对应 120 s 窗口）并立即 `wdt_pet`。
4. 从 `UI_STATE` 取 `slot_base / slot_entry / slot_len`，调用 `EVT_FASTBOOT_BOOT (5)`。
5. 成功：`state=1`，通过 raw transport send `OKAY`，等待 100 ms，调用原厂 `state=4`
   路径后尾跳到 `notify_boot_linux`。
6. 失败：清 `TICKER_PAUSE_BIN` 恢复 ticker，回复 `FAIL bad`。

`cmd_continue` 的 `0xBAD4` 处另有 100 ms 延时钩子，兼容其他 continue 路径。
历史真机验证结果：连接、拔线、重连、直接 `fastboot boot`、`fastboot fetch` 后
`fastboot boot` 均正常，ticker 持续工作且未触发 WDT；当前 PR 原厂基线镜像仍需整机复验。

## 6. RAM `fastboot boot` 修复链

以下修复来自 MT6991 真机调试记录（旧基线镜像已验证进入 Android）；
当前 PR 镜像保留了相同实现，但需在最新基线产物上复验。

1. **BTI C 落点**：fastboot handler 是间接分支目标，入口必须为
   `.word 0xD503245F`（`BTI C`）；缺少时首条指令触发异常。
2. **`mblock_alloc` 64 KiB 对齐**：MT6991 的 mblock 分配要求大小与对齐均为
   64 KiB 倍数；暂存大小向上取整并对齐到 `0x10000`（`core/fastbootcfg.py`）。
3. **AVB 172 MiB 映射失败**：96 MiB 暂存 VA 占住 `kernel_aspace`，原厂
   `vmm_alloc_physical` 失败并触发 `ASSERT g_boot_info.hdr_loaded`。
   修复：暂存/合成 AVB 后立即 `vmm_free_region(kernel_aspace, raw_va)`，
   只保留 mblock 物理数据；将 `stage_pa`/`alloc_size` 存到 arena `+0x118/+0x120`，
   暂存 VA 清零；`ram_bdev_read` 与 `avb_get_preloaded_boot` 首次使用时按需重映射
   （`defer_stage_map = true`）。新增符号 `vmm_free_region = 0x84120`。
4. **CCCI/modem 512 MiB 重复初始化**：fastboot app 启动时先在 `bin@0xAF68`
   调用 `ccci_init(NULL, 0x63)` 占用 `md_mem_usage`；随后 `boot_linux_fdt` 再调
   `ccci_init(FDT)` 时找不到连续 512 MiB，打印 mblock 列表后复位。
   修复：把 `0xAF68` 的 `bl ccci_init` 改为 `mov w0, #0`，只在 FDT 启动路径初始化一次。
5. 上述修复后，RAM `fastboot boot` 才完整走通并进入 Android。

## 7. `fastboot fetch` / expdb / 远程诊断

### 7.1 `fetch:` 与 `max-fetch-size`

原厂 MT6991 LK 没有 `fetch` 命令，也没有 `max-fetch-size` 变量。

- 在 fastboot 注册 trampoline（`0xCA7C` → `0x2F00`）中注册：`boot`、`fetch:`、
  `oem stg1`。**`fetch:` 必须带冒号**，这样 dispatch 传给 handler 的参数才是
  `partition:0x...:0x...`；不带冒号时首字符会变成 `:`，导致首次真机 `fetch:bad`。
- handler（`0xD99F4`）使用严格 `^0x[0-9a-fA-F]{1,16}$` 地址解析；
  按 `DATA%08x` + 每块 `≤0x8000` 发送；使用 fastboot 已分配的 download buffer
  作临时块缓冲（不额外 `memalign`）；越界、坏参数、读失败均 fail-closed。
  发送 DATA 后若读失败，先把广告长度用 0 补齐再 `FAIL`，避免主机 USB 卡死。
- 在发布 `max-download-size` 的 `bin@0xB050` 钩子中额外发布
  `max-fetch-size = 8000`（值对十进制/十六进制解析都安全，且不超过分块上限）。

### 7.2 expdb 与日志

- `expdb` 不在原厂 getvar 固定分区列表中；在 getvar 入口 `0xB7AC` 保留
  `BTI C` 落点，`0xB7B0` 跳到通用入口 `0x1B30`：匹配 `partition-size:<name>`
  时用 `bio_open` 读取 bdev 大小并返回 `OKAY<hex>`，未匹配/失败则恢复现场、
  补回原厂 `sub sp,sp,#0x60` 后跳回 `0xB7B4`。由此 `fastboot getvar partition-size:expdb`
  返回 `8000000`，`fastboot fetch expdb` 可用。
- MT6991 expdb 是 128 MiB 分区：

| 项 | 值 |
|---|---:|
| 镜像总大小 | `0x8000000`（128 MiB） |
| ring 窗口 | `0x7C00000 .. 0x7FFF000` |
| ring 大小 | `0x3FF000` |
| header | `0x7FFF000` |
| 64 B 分页数 | `0xFFC0`（65,472） |
| 最高页号 | `0xFFBF` |
| 对应 remote 命令 | `0x100BF` |

- 解析工具：`scripts/diag_expdb.py --layout auto|z8|mt6991` 识别 128 MiB 全镜像，
  只解析 ring 窗口；`--selftest` 覆盖 MT6991 布局与 wrap 语义。
- 主机侧 `scripts/lk32_ctl.py` 的 `expdb` / `remote expdb:<page>` 分页上限由
  profile `[layout].expdb_ring_size` 动态计算，不再固定 2 MiB。
- 实时日志入口是 `scripts/forge_remote.py pllk-log` → `fastboot oem dump_pllk_log`，
  从 ram_console 取 PL/LK 日志摘要；它不是完整 expdb 分区。

### 7.3 `oem stg1 remote`

`oem stg1 remote <hex>` 解析 `0x` 或纯十六进制（≤8 位），校验 `UI_STATE.loaded=1`
及槽入口，调用 resident slot entry（`w3=7`、`x4=u32`）：

> 该能力受 profile 的 `[features].remote_cmd` 控制（默认 `false`）：未开启时
> `EVT_REMOTE_CMD` 的分发与 handler 都不会生成。MT6991 profile 显式设为 `true`；
> 现有 Z8/Y7s 默认产物的 `fbui_pro` / `fbui_ambient` 字节与上游保持一致。

| 命令 | 动作 | 输出/结果 |
|---:|---|---|
| `0x1` | PING | `REMOTE:PONG_A64` |
| `0x2` | RESET_AB_RETRY | 校验 `misc@0x800` BCAB magic + CRC32，写 `tries=7/7` 后回写 CRC，回 `TOOL:RETRY_RESET_OK`（离线仿真通过，真机未单独验证） |
| `0x3` | STATUS | `REMOTE:STATUS_A64` |
| `0x4` | UI_STATE | `UI:AMBIENT_OK` / `UI:CLASSIC_OK` / `UI:NONE` |
| `>=0x100` | expdb 64 B 分页 | 页号 `cmd - 0x100`，按 profile ring 边界检查 |

真机串口/主机观察：`0x1`、`0x3`、`0x4`、`0x100` 均返回 `OKAY [0.001s]` 量级；
`0x100` 可看到 `Boot Arg`、`MT6373` 与 `vefuse` 等文本。`0x1`/`0x3`/`0x4`/`0x100`
以及 `expdb:0xffbf` 已在真机确认。

## 8. fbui 与槽区热更新

### 8.1 `oem stg1`

MT6991 原厂没有 `oem stg1`，由 Forge 注册：

- 执行器 `0x2788`，注册 trampoline 在 `0x2F00`。
- `q`：查询返回 `OKAY`。
- `r`：校验 `x0/x1` 下载缓冲参数与 `STG1RUN\0` magic；遍历 TTBR1 页表，
  把覆盖载荷的 4 KiB page 或 2 MiB block 临时改 RO+X，保存原 PTE；refresh cache，
  跳到 `dl_base + 8`；返回后恢复 PTE/TLB；非法参数或 magic 回 `FAIL stg1: bad`。
- `remote <hex>`：按 §7.3 派发 `EVT_REMOTE_CMD`。
- 热更新写的是槽区；当前运行中的槽模块不会自动替换，**必须 `reboot-bootloader`**。

### 8.2 `slot_ctl.py` 与镜像布局

```bash
out/.venv/bin/python scripts/slot_ctl.py --serial <SN> \
  --profile profiles/devices/oneplus/ace-5-ultra/fw/plc110-16.0.8.300.toml \
  install-fbui --style ambient

out/.venv/bin/python scripts/slot_ctl.py --serial <SN> \
  --profile profiles/devices/oneplus/ace-5-ultra/fw/plc110-16.0.8.300.toml \
  install-fbui --style pro
```

- `work=lk_a`、`fallback=lk_b` 来自 profile；工具拒绝写兜底槽/`preloader`。
- `--style ambient` 计划：AMBA v2 资产按 chunk 写入 `lk_a@0xB20000` 起，
  共 9 块（前 8 块 65,536 B，末块 39,588 B；安装日志出现 `AMBA chunk 1/9..9/9`，
  例如 `1/9..4/9` 每块均为 65,536 B），
  随后写统一 ambient SLTX（约 60 KiB 载荷）到 `lk_a@0xB00000`。
- `--style pro` 写 Classic 专用 `fbui_pro.sltx` 到 `lk_a@0xB00000`，会**覆盖**
  ambient SLTX；之后要用 `--style ambient` 重新安装再 `reboot-bootloader` 才能恢复 Aurora。
- 热更新成功标记：`(bootloader) M3WR:OK`；64 KiB 粒度校验与失败回退由 slot 模块完成。
- `slot_ctl install-fbui` 不依赖 `slot_ctl policy` 的 Z8 私有 fetch 路径；后者仍是
  未适配项。

### 8.3 fbui 模块

- `core/fbui_pro.py`：Classic ABL 菜单、Boot Config、确认框、UEFI/RAM boot 入口。
- `core/fbui_ambient.py`：Deep Space Aurora 卡片、AMBA v2 资产、主题切换、AOD、
  USB/Flash 状态栏；缺 AMBA/CRC 失败时 fail-closed 回退 Classic。
- 当前模块大小（profile 参数构建）：ambient body 60,364 B（SLTX 60,396 B），
  pro body 42,380 B（SLTX 42,412 B）；AMBA 资产 563,876 B。ambient 距 64 KiB 上限
  仅余 5,172 B，这也是 60 FPS 动画未直接移植的主要约束。

## 9. L1 / L2 / L3 差距审计（Gap Analysis）

> “真机”指已在 OnePlus Ace 5 Ultra（PLC110）实机完成复验；“离线”指 Unicorn/静态/构建仿真通过。
> 当前 PR 原厂基线切换后的整机复验尚未执行，表中功能级真机证据来自切换前镜像；
> 工程审查时必须区分这两个维度。

### L1

| 能力 | 状态 | 验证 | 备注 |
|---|---|---|---|
| `oem stg1 q/r` + 页表临时 RO+X | 已移植 | 真机 | 需 `reboot-bootloader` 使槽更新生效 |
| strict `0x` fetch / `max-fetch-size` | 已移植 | 真机（旧基线） | 当前基线镜像待复验 |
| expdb 取证 / 128 MiB layout | 已移植 | 真机 + `--selftest` | 主机分页上限按 profile |
| `EVT_REMOTE_CMD` PING/STATUS/UI/EXPDB | 已移植 | 真机 | 需 profile `[features].remote_cmd=true`（默认关闭）；`0x1/0x3/0x4/0x100` 已验证 |
| `REMOTE_CMD_RESET_AB_RETRY (0x2)` | 已实现 | 离线仿真 | 真机未单独验证 |
| AEE/WDT panic 捕获（reason 4 + rc） | 已实现 | 离线仿真 | 真机未触发 AEE 事件复验 |

### L2

| 能力 | 状态 | 验证 | 备注 |
|---|---|---|---|
| RAM `fastboot boot` + AVB 尾 | 已移植 | 真机（旧基线） | 当前 PR 镜像保留同一实现，待复验 |
| smart gate / `boot_ticket` / AUTO_BOOT | 已移植 | 真机 | 与 gate 同链路 |
| Orange Skip | 保留显式补丁 | 离线 + 旧基线真机 | 当前原厂基线补丁字节一致，待复验 |
| UFS SWP 旁路 | 保留显式补丁 | 离线 + 旧基线真机 | 3 个显式补丁点 |
| `EVT_BOOT_BANNER (4)` | 已实现 | 离线 + 前基线真机 | 原厂基线切换后待复验 |
| UEFI / EFI1 | **未移植（阻塞）** | — | 缺 MT6991 UEFI 固件；见 §3.4 |

### L3

| 能力 | 状态 | 验证 | 备注 |
|---|---|---|---|
| Classic ABL 菜单 / Boot Config | 已移植 | 真机 | `fbui_pro` |
| Deep Space Aurora + AMBA v2 | 已移植 | 真机 | `fbui_ambient`；缺资产回退 Classic |
| 主题切换 / 双主题 | 已移植 | 真机 | 注意 `pro` 安装会覆盖 ambient SLTX |
| AOD（50s pre-dim / 60s 防烧屏） | 已实现 | 离线 / 部分真机 | 未做独立专项真机复验 |
| `EVT_USB_STATUS (8)` 状态栏 | 已实现 | 离线 + 前基线真机 | 原厂基线切换后待整机复验 |
| download `usb_read` 分块进度 | 已实现 | 离线 + 真机 | 分块 wrapper 挂钩 `0xD274`；`0xE220` 路径下载进度真机验证正常 |
| 60 FPS 动画 / Push-Pop | **未移植** | 可行性评估完成 | Python ambient 余量不足；`slot_c` 有实现但未切换 |

## 10. 实机验证证据

以下输出来自本移植过程记录；不包含设备序列号与镜像本体。

| 场景 | 命令/条件 | 观察结果 |
|---|---|---|
| `oem stg1` 注册 | `fastboot oem stg1 q` | `OKAY`，`0.001s` 量级 |
| remote PING | `fastboot oem stg1 remote 0x1` | `REMOTE:PONG_A64` |
| remote STATUS | `fastboot oem stg1 remote 0x3` | `REMOTE:STATUS_A64` |
| remote UI | `fastboot oem stg1 remote 0x4` | `UI:AMBIENT_OK` |
| remote expdb 页 0 | `fastboot oem stg1 remote 0x100` | `Boot Arg`、`MT6373`、`vefuse` 文本 |
| remote expdb 最高页 | `fastboot oem stg1 remote 0x100bf` | 从 `0x7FFEFC0` 返回 64 B |
| 槽热更新（pro） | `slot_ctl ... install-fbui --style pro` | `Sending ... OKAY`、`M3WR:OK` |
| 槽安装计划（ambient） | `build_ambient_install_plan` | AMBA 9 块 + 1 个 SLTX；写入 `lk_a` |
| RAM fastboot boot | 旧基线镜像 `fastboot boot <boot.img>` | 走通进入 Android |
| fetch boot_a | 旧基线镜像 `fastboot fetch boot_a ...` | 成功；`max-fetch-size=8000` |
| expdb 整镜像取证 | 真实 128 MiB `expdb` 文件 | 28 个 boot 段解析正常 |

**离线验证（当前 PR 原厂基线）**：

- `verify/emu_mt6991_loader.py`：PASS（含 stock 基线保留补丁、伪回锁未触碰、AEE gate、banner、USB telemetry、usb_read progress、oem stg1、guard）
- `verify/emu_mt6991_fetch.py`：PASS
- `verify/emu_fbui_remote.py`：PASS
- `scripts/diag_expdb.py --selftest`：7/7 PASS
- `verify/run_all.py`：14/14 PASS，1 SKIP（EMU_V24，需本地原厂镜像）
- `build-verify`：PASS，44 条补丁回读一致

当前构建产物（`out/` 不入库，哈希会随代码变化重新计算）：

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `lk-forged.img` | 10,727,424 B | `73d2e9dbc0761bc17aba47df6522d9881f3905bfc11072834bf9891cb58950c1` |
| `lk_a_menu_ambient.img` | 16,777,216 B | `226e772a8add019ea9859dd752503abf7ae90dd97e54ca67539b5ea598fe51ca` |
| `lk_a_menu_pro.img` | 16,777,216 B | `46ad6aefe93082a6f2e597b3f94f71f4588b23d83abe65996af5ef6410f3ea36` |
| `lk_a_clean.img` | 16,777,216 B | `1837c98be2a097d642f7a0a873c8c83f2387f57367b706929d519daa858b9151` |

## 11. 风险与未完成项

1. **写保护 Block 3A**：`flash:` / `erase:` 共用 `0xD048` 可写检查，`0xD04C`
   跳到 `0x1C10`；`preloader*` 看 `POLICY` bit9，兜底槽 `lk_b` 看 bit8；
   `POLICY` 读取/CRC/魔数任何失败都 fail-closed。WRITE GUARD 与伪回锁补丁无逻辑
   依赖；但 **绝对不能**把“工具不写 lk_b”当作唯一防线，刷机前仍须确认 profile 与
   POLICY 位。
2. **伪回锁分支的 TEE 一致性**：PR 分支不伪装锁状态，`lk_a` 与库存 `lk_b` 状态一致。
   `feat/mt6991-ace5-ultra-relock` 若被使用，必须保证所有可启动 LK 槽位（`lk_a` 与
   `lk_b`）使用相同的锁状态补丁；否则回退会让 TEE 观察到不同的 lock state，
   导致旧数据无法解密。本文只记录架构边界，不提供锁状态伪装/回锁破解步骤。
3. **兜底机制与变砖风险**：只写 `lk_a`；`lk_b` 与 `preloader` 永不写；
   禁止 `fastbootd`、禁止 `--disable-verification`；测试前优先清 `expdb`，
   异常先取证（`fetch expdb` / `diag_expdb.py`）再决定重刷。
4. **UEFI/EFI1 暂缓**：不是代码遗留占位，而是缺外部固件与 4 项布局/地址冲突；
   不要在当前 profile 上直接切换 UEFI 槽或 mailbox。
5. **待验证项**：当前原厂基线镜像的整机复验；AEE 真实触发；`remote 0x2`；
   AOD 专项；`slot_ctl policy` 的 MT6991 适配；
   UEFI 固件与地址布局。
6. **不夸大范围**：MT6991 的 `expdb`、AEE、RAM boot、slot hot update 是
   `lk-forge` 适配后的扩展能力，不是原厂 LK 原生功能；未适配的新机不能直接假设命令存在。

## 12. 复现与移植 Checklist

### 12.1 开工前

- [ ] 确认设备/固件与 profile 匹配；记录原厂 `lk.img` 的 SHA-256。
- [ ] 确认 `alias_base`（MT6991 = `0xFFFF000090700000`）与 `kind="imm"` 的绝对常量处理。
- [ ] 解出 LK 容器布局、分区名、`lk_dtbo` 等占用区，确认槽位不与 `lk_dtbo` 重叠。
- [ ] 确认 bdev 回调偏移（MT6991 `+0x70/+0x78`）、stride、日志头、按键方案与 mblock 64 KiB 对齐。
- [ ] 在 IDA/Ghidra 核对每个 hook 的原厂指令并写入 `expect_bytes`；zero cave 入口必须按地址顺序断言。
- [ ] 确定是否使用伪回锁；若使用，先解决 A/B 槽锁状态一致性，否则保持原厂 true lock state。

### 12.2 实施顺序

- [ ] 先实现 L0：loader、POLICY、mandatory fastboot gate、write guard，并通过负控制仿真。
- [ ] 先验证远程基础：`oem stg1 q` → `remote 0x1`（PING）→ `remote 0x3`（STATUS）。
- [ ] 再验证 `remote 0x4`（UI）与 `remote 0x100`（expdb 64 B 页）；注意 expdb ring 参数来自 profile。
- [ ] 热更新只写 `lk_a`；`slot_ctl install-fbui` 成功后 `reboot-bootloader`，禁止把 `lk_b` 当工作槽。
- [ ] 不要复用原厂 fastboot 主循环中的 USB 条件判断；使用独立 50 ms ticker 线程并验证不连主机/拔线稳定性。
- [ ] WDT 延长（`0x78`）与 `EVT_FASTBOOT_BOOT` 的 ticker pause 并发保护必须成对验证成功/失败路径。
- [ ] RAM `fastboot boot` 注意 BTI C、mblock 64 KiB、AVB `vmm_free_region` 延迟映射、CCCI 重复初始化四类问题。
- [ ] `fetch:` 注册名必须带冒号；`max-fetch-size` 与 getvar `partition-size` 回退要一起测。
- [ ] 新代码改动后在原厂基线上运行 `verify/run_all.py` 与 `build-verify`，确认 G0/G1/P3 全绿。
- [ ] `slot_ctl` 的 `policy` 路径若未适配 MT6991，不要把它当成已验证的 POLICY 热更新流程。
- [ ] UEFI 之前先解决 4 项冲突并准备带 EFI1 mailbox 消费端的 MT6991 UEFI 固件。

### 12.3 常用命令

```bash
# 离线回归
out/.venv/bin/python verify/emu_mt6991_loader.py
out/.venv/bin/python verify/emu_mt6991_fetch.py
out/.venv/bin/python verify/emu_fbui_remote.py
out/.venv/bin/python verify/run_all.py
out/.venv/bin/python scripts/diag_expdb.py --selftest

# 构建验证（原厂基线；G5 无 mtksign 时按约定 skip）
out/.venv/bin/python scripts/port_wizard.py build-verify \
  --device oneplus/ace-5-ultra --fw plc110-16.0.8.300 \
  --stock out/mt6991/base/lk_acc5u_stock.img --allow-skip G5

# 真机（仅 lk_a；先确认包 SHA）
fastboot flash lk_a out/oneplus/ace-5-ultra/plc110-16.0.8.300/lk_a_menu_ambient.img
fastboot reboot-bootloader
fastboot oem stg1 q
fastboot oem stg1 remote 0x1
fastboot oem stg1 remote 0x3
fastboot oem stg1 remote 0x4
fastboot getvar max-fetch-size
fastboot fetch expdb expdb.img
```

> 重要：`fastboot fetch`/`oem dump_pllk_log` 只读；任何 flash/erase 操作前
> 先确认目标分区与 `[slot_policy]`，绝不写 `lk_b` / `preloader`。
