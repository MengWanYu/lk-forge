# 真机证据 · 2027-01-02 · MT6797 白牌平板（KX20 / X970_T10_FHD_V2_5）

> 覆盖到 2027-01-02 13:5x。取代：无（首份真机证据）。
> 标注：`【真机】`＝本机实测；`【离线验证】`＝构建/闸门；`【推测】`＝无证据。

## 1 设备身份（【真机】adb / fastboot 现读）

| 项 | 值 |
|---|---|
| fastboot product | `X970_T10_FHD_V2_5` |
| 系统 ro.product.device / board | `KX20` / `mt6797` |
| ro.build.characteristics | `tablet` |
| 屏 | 1200×1920、密度 240 dpi、对角线 9.43"（10 寸级平板） |
| 序列号 | `0123456789ABCDEF`（工程通用串） |
| 分区 | `lk` = `0x100000`，`raw data`；`slot-count` 空 ⇒ **无 A/B** |
| 内核 | Linux 3.18.60（2019-11-22, user1@server8） |

## 2 首刷（骨架版，sha `4fc41af5…38ae89`）

- 途径：GeekFlashTool（用户执行），只写 `lk`。
- 结果：开机后自动停在 fastboot（原厂 `[PLFM] USB/charger boot!` 行为）；`getvar` 全通。
- `fastboot continue` → `Resuming boot OKAY` → **进入系统**（用户确认）⇒ 引导链与 `boot_linux` 钩子未破坏。
- 结论：**PASS**（引导不坏、fastboot 通道正常）。

## 3 效果版（sha `50cca481…41d4ec`）

- 途径：`fastboot flash lk`（0.11 s，Sending 1024 KB / Writing OKAY）→ `fastboot reboot-bootloader`。
- 重启后 **3 s 内 fastboot 在线**，`getvar product` 仍为 `X970_T10_FHD_V2_5` ⇒ 在 USB 初始化之前运行的 banner 代码没有崩。
- **【真机】屏幕出现 5 行自绘文字且停留在屏上**（用户确认「字在，而且留住了」）：
  `LK-FORGE MT6797` / `product X970_T10_FHD_V2_5` / `base a4366a801c6e` / `build 9542822a1383` / `1200x1920 eBGRA8888`
- 结论：自绘控制台**在真机上成立**（fb 基址/跨距/像素序/清缓存全对），且**不被原厂后续绘制覆盖**。

## 4 仍未验证（UNKNOWN）

- 文字朝向是否在物理横屏下正确（用户未报异常 ⇒ 暂按正常，未取照片为证）。
- banner 段耗时（未测）。
- 菜单/按键交互（尚未实现）。
- 平板剖面的排版（当前用的是自绘 8×16，无布局剖面）。


## 5 用户口径（契约，2027-01-02）

- 用户原话：**「lk2 本来就是摆设」**。
  ⇒ ①`lk2` 不作为兜底（`auto_fallback=false` 不变）；②`lk2` 的 1 MiB 可当**资产仓库**
  （极光/AMBA v2 资产包实测 550.7 KiB，可原样放置）；③读资产失败必须回落"无资产"界面，不许崩。
- 该条是**用户契约**，不是真机验证；救砖路径仍为 BROM/VCOM（GeekFlashTool）。
- 由此，之前"极光主题装不下"的硬约束**解除**：资产走 `lk2`，`lk` 分区只留代码（mirror 24 KiB 窗 + SLTX 80 KiB 窗 + POLICY）。

## 6 救砖链演练（2027-01-02，真机，已 PASS）

目的：证明"回退"真的是一条命令就能回来，而不是纸面方案。

| 步骤 | 命令 | 实测 |
|---|---|---|
| 回退件复核 | `sha256sum lk.img` | `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af`（1,048,576 B） |
| 写回原厂 | `fastboot flash lk <原厂 lk.img>` | `Sending 1024 KB OKAY` / `Writing 'lk' OKAY` |
| 重启 | `fastboot reboot-bootloader` | `OKAY` |
| 枚举 | `fastboot devices` | **8 s 内回来**，`product: X970_T10_FHD_V2_5` |
| 恢复效果版 | `fastboot flash lk lk-banner.img` + `reboot-bootloader` | `OKAY`，**8 s 内回来**，product 正常 |

结论：**回退 = 一条 fastboot 命令，8 秒回到原厂 LK 且通道正常**（真机验证）。
注意：这只覆盖"LK 还能起、fastboot 还能枚举"的情形；若 LK 完全不枚举，仍只能走 BROM/VCOM（GeekFlashTool）。

## 7 preloader 到手（2027-01-02 15:14，mtkclient 自动导出）

| 项 | 值 |
|---|---|
| 文件 | `out/mt6797/preloader_x970_t10_fhd_v2_5.bin` |
| 大小 | **189,780 B** |
| sha256 | **`e15ab22e118eff963e21c8cbfacd0637c603e597eebd7054cb665003ab0b55e1`** |
| 来源 | mtkclient（C# 移植版 V0.5.22.601）在写 `lk` 时自动 `[DA]成功提取该设备的Preloader` |

**为什么它重要**：preloader 管着"选哪颗 LK / 看门狗周期 / 按键 GPIO 初始化"，字符串里已见
`%s Loading LK2 Partition...`、`%s lk active = %x, lk2 active = %x`、`Enter mtk_kpd_gpio_set!`、
`download keys are pressed`。⇒ 之前关于 `lk2` 与"LK 里读 GPIO 是否需要初始化"的 UNKNOWN，有望用这个件关掉。
分析单：RE-20270102-PRELOADER。

## 8 GPIO 探针版（2027-01-02 15:4x，真机）

| 项 | 值 |
|---|---|
| 镜像 | `out/mt6797/lk-probe-gpio.img`，sha256 `fd728c91be47d5648e465ea5f53a8826b7f0d64266ab0bc3fd8a8115033eda22` |
| 与 banner 的差异 | **1,564 B**，全在 `file@0x7EDDC..0x7F53F`（mirror 段内） |
| 新增内容 | 唯一一条 `ldrh` 读 `0x10010004` + 一行文字 `gpio 10010004 = 0xXXXX`（画在 `(64,160)`） |
| 刷入 | `fastboot flash lk` OKAY → `reboot-bootloader` |
| **真机结果** | **9 秒内 fastboot 枚举成功** ⇒ “在钩子点读一次该寄存器”是安全的，且不影响 USB |
| 仍缺 | 屏上 `0xXXXX` 的**读数**（只有人眼能读；机器可读通道要等 menu3 把值写进 POLICY 页后用 mtkclient 回读） |

结论：探针版**PASS**（安全、不破坏枚举）；它把“读寄存器”这一变量从“菜单卡死”里排除了。

## 9 菜单 v3（menu3）真机：**Start 路径通了**（2027-01-02 16:0x）

| 项 | 值 |
|---|---|
| 镜像 | `out/mt6797/lk-menu3.img`，sha256 **`a3a03a29bb79f53a0ae4b4bbdc57783f01fa6c6733e55ae2e90979b6e6e5410e`** |
| 我的复核 | 差异 8,115 B，**声明外 0**，7 段；mirror 内 **0 处** `boot_linux` 目标、2 处 `cmd_continue|1`；`diff_gate` PASS；我自造负控制**真红** |
| 刷入 | `fastboot flash lk` OKAY → `reboot-bootloader` |
| 真机时序 | t=0 复位；**t≈55 s `adb devices` 出现 `device`**（菜单 20 s 超时 → Start → stock `cmd_continue` → 引导系统成功） |
| 结论 | **上一次让设备复位循环的 Start 路径，这次通了**：`cmd_continue` 在钩子点可用（前提：循环必须有界、不许等松键、每轮喂狗） |

仍未验证：按键（Vol Up 上移 / Vol Down 确认）在真机上是否生效 —— 需要设备进 fastboot 期间人工按键。
