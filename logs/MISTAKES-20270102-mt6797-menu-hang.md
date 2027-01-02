# 事故 2027-01-02 · MT6797 菜单版挂死（WDT 复位循环）→ 需 BROM 恢复

> 覆盖到 2027-01-02 14:5x。取代：无。
> 结论分档：`【真机】` 用户观察 + 主机侧轮询；`【离线验证】` 反汇编/代码阅读；`【推测】` 无证据。

## 1 事实

| 时间 | 事件 |
|---|---|
| 14:3x | 刷 `out/mt6797/lk-menu.img`（sha `fd9c0017…`），`fastboot flash lk` 报 OKAY；`reboot-bootloader` OKAY |
| 14:3x–14:4x | 主机侧轮询 96 s：`fastboot devices` 0 次、`adb devices` 0 次 |
| 14:4x | 【真机】用户：**菜单画出来了，但按键按不动** |
| 14:50–14:51 | 主机侧再轮询 46 s：`fastboot` 0 次、`adb` 0 次（无任何枚举窗口） |
| 14:5x | 【真机】用户：**设备定期自己重启** ⇒ 看门狗复位循环 |

## 2 判据与推断

- 菜单已绘制 + 无任何 USB 枚举 ⇒ 执行停在 `fastboot_init` **之前**（我们的钩子点），不是 fastboot 或系统问题。`【真机+离线】`
- 循环被 WDT 打断 ⇒ 循环体内有**永不返回**的调用。`【推测（两种独立方法指向同一处）】`

## 3 三个嫌疑（离线核查结果）

1. **`current_time` ABI 用错**（`【离线验证】`）：
   profile 指向 bin `0x833C`，反汇编 = `push {r4,lr}; mov r4,r0; bl 0x460082D0; cmp r0,r4; itee hs; subhs/sublo…`
   ⇒ 语义是 `current_time(start)`（吃起始值返回差值），**不是**无参 `now()`。我们按无参调用 ⇒ 得到垃圾，**超时判据失效**。
2. **`thread_sleep` = bin `0x8350` = `b.w 0x46008280`**（trampoline，`【离线验证】`）：在 boot 线程、`fastboot_init` 之前调用是否安全**未证**，实测表现为不返回。
3. **`mtk_detect_key` 每次调用都 `dprintf`**（`0x46008360..0x46008366`，`【离线验证】`）：轮询期每 100 ms 一次；在 USB/控制台未就绪时是否阻塞**未证**。

## 4 闸门漏在哪（必须写清，不许只认错）

- 仿真用的是**桩时钟**（永远返回递增的值）和**桩 GPIO**，于是"时钟 ABI 语义不符"和"stock 调用在此上下文阻塞"这两类**在仿真里根本不存在**。
- 负控制只覆盖了"声明区间外出现差异"，没覆盖"**调用点上下文不成立**"。
- ⇒ 新增判据（已写进修复单）：**凡是循环里调用 stock 函数，必须给出"该函数在此上下文的可用性证据"，否则只许裸寄存器操作 + 纯计数超时**；并且仿真必须有一条"时钟永远返回 0 也要超时退出"的负控制。

## 5 恢复动作

1. 长按电源 10–15 s 强制断电；
2. GeekFlashTool（BROM/VCOM）只写 `lk` 分区，写回 **banner 版** `out/mt6797/lk-banner.img`（sha `50cca481…41d4ec`，真机已验证能起、能继续引导）；
   或写回原厂 `lk.img`（`a4366a80…f3af`）。
3. 恢复后用 `fastboot devices` + `getvar product` 复核。

## 6 责任与后效

- 这一版是**未过"调用点可用性"判据**就上机的：离线闸门（差异/负控制/仿真）全绿，但仿真没有该上下文的真实性 ⇒ 属于**判据缺口**，不是"运气不好"。
- 已派修复单（FIX-20270102-MENU-HANG）：去掉全部 stock 阻塞调用（裸 GPIO 读 + 纯计数超时 + 喂狗），并加三条针对本事故的仿真回归。

## 7 追加：新取的 expdb 把根因钉死了（14:52 读回，sha `6e064a72…`）

位置：`out/mt6797/GeekFlashTool_Readback_20270102145227521/expdb.img`

```
[1946] boot_get_os_version(0) (boot image header invalid)
[1947] fail to get os version and patch level
[1947] can't find device tree
[1948] gzip header is not correct. Error!
[1948] [PROFILE] ::: lvl(1) decompress_kernel takes 0 ms
[1949] decompress kernel image fail!!!
[10045] lk_wdt_dump(): watchdog timeout in LK....
[10045] current_thread = bootstrap2   PC: 0x46028dc0   SP: 0x460a6178   LR: 0x46028dc1
```

另有成百上千行 `mtk detect key function key = 0 / key = 9`（时间戳 `[913]`…`[945]`）。

### 修正结论（推翻本文 §3 的旧假设）

| 旧假设 | 实测 | 判定 |
|---|---|---|
| 超时没生效 | 日志显示菜单正常轮询，且之后**确实走到了 Start**（boot_linux 被调用） | **超时是生效的**，旧假设错 |
| 按键驱动不工作 | 日志证明轮询在跑；"按不动"是因为 **10 秒后菜单已退出**、代码卡在内核解压失败，屏幕停在最后一帧 | 按键未被证伪，但**不是本次卡死主因** |
| 循环里某个 stock 调用不返回 | 真正卡死点是 **stock `boot_linux_from_storage` 在我们的钩子点上下文不可用**：没有 device tree / boot args，内核解压失败后在 stock `0x46028DC0` 处死等，被 LK WDT 打死 | **真根因** |

### 新的判据（写进流程）

- **"在 A 上下文可用的 stock 函数"不能假设在 B 上下文可用**：尤其 `boot_linux_from_storage` 只能在正常引导路径调用；在 `fastboot_init` 之前的钩子里调用 = 缺 boot args/DTB。
- 菜单里的 "Start" 语义应改为 **清 fastboot 标志 + 复位**（走 stock 自己的复位/重启路径），不许直接调 `boot_linux`。
- 事故取证必须走"读回 expdb"这一步：本次就是靠它把"猜"变成"证据"（耗时 2 分钟，10 MiB）。

## 8 主对话复核（字节级，2027-01-02）

| 断言 | 我的复核（hexdump 基座 `a4366a80…`，`file = bin + 0x200`） | 结果 |
|---|---|---|
| `0x46028DC0` = `B .` | bin `0x28DC0` 前两字节 `fe e7` | ✅ 自跳死等 |
| `cmd_continue` = bin `0x2B8A8` 函数起点 | `15 4a 00 21 08 b5 15 4b 7a 44 …`（`08 b5`=`push {r3,lr}` + 字面量池） | ✅ 形如函数入口 |
| `set_recovery_mode` = bin `0x11CAC` | `10 b5 82 b0 04 46 ff f7 b1 fd …` | ✅ 与 `set_clr_fastboot_mode`(0x11BE8) 同形 |
| `set_clr_fastboot_mode` = bin `0x11BE8` | `10 b5 82 b0 04 46 ff f7 13 fe …` | ✅ 同一模板 |

⇒ 修复方向定为：**Start = `cmd_continue`（noreturn），兜底 = `set_clr_fastboot_mode(0)` + `set_recovery_mode(0)` + `mtk_arch_reset(1)`**。

## 9 用 mtkclient（C# 移植版）恢复 + menu2 复现（2027-01-02 15:1x）

### 9.1 menu2 结果：**仍然失败**（未增强的同一形态）

- 刷 `out/mt6797/lk-menu2.img`（sha `e3c2123f…`）→ `reboot-bootloader`。
- 之后主机侧连续轮询 **102 s**：`adb=0`、`fastboot=0`（全程无枚举）。
  ⇒ menu2 虽然 Start 已改成 `cmd_continue`，但**设备仍然没起来**；根因未定（可能是菜单轮询/GPIO 读、也可能是 `cmd_continue` 在该上下文仍不可用）。

### 9.2 用 mtkclient 写回 banner（成功，有原始输出）

命令（工具目录 `C:\Users\Administrator\Desktop\MtkClientC#移植版命令行_by_J4ck50n`）：

```
mtkclient> w lk G:\work\lk-forge-public\out\mt6797\lk-banner.img
[15:14:25] 正在写入分区: lk
[15:14:25] 镜像格式为RAW ...
进度: 100.0% 写入 (1.0 MB => 1.0 MB) 11.83 MB/s
[15:14:25] 成功写入 ...lk-banner.img 至扇区地址 362496 扇区长度 2048
```

- 同一次会话还自动导出 preloader：`preloader_x970_t10_fhd_v2_5.bin`（**189,780 B，sha256 `e15ab22e118eff963e21c8cbfacd0637c603e597eebd7054cb665003ab0b55e1`**），已复制到 `out/mt6797/`。
- 随后 `mtkclient reset` **抛异常**（工具内部 stack trace）⇒ 设备停在 BROM/断电态，需要人工断电重启；主机侧 40 s / 25 s 两轮轮询仍无枚举。

### 9.3 教训

- 本机 **BROM 通道可用且很快**（写 1 MiB 用 11.83 MB/s，秒级）⇒ 救砖不再是"最坏情况"，而是"1 分钟内的常规操作"。
- 但仍不许盲刷：menu2 已在真机上失败一次，**下一版必须先单独验证"Start 路径"**（例如先出一个"菜单里只有 Fastboot 一项、Start 直接返回"的探针版），把变量拆开。
