# PENDING-HUMAN — 需要一次性物理动作（覆盖到 2027-01-02 20:4x）

## P-1 平板需要断电重启一次（阻塞下一步上机）

- 现状【真机验证】：`fastboot devices` 仍能看到 `????????????	 fastboot`，但**任何命令**都返回
  `FAILED (Write to device failed (no link))`；`continue` / `reboot` 同样失败 ⇒ fastboot 线程已死，只能断电。
- 触发动作：`oem lkmem 0x10000`（我们新加的堆探针）第一次调用后发生。嫌疑：`cfg.funcs['memalign']`
  与 LK 实现签名/模式不完全一致（IDA 显示它有 `((size-1)&size)==0` 的 2 的幂前置检查与两次入参处理），
  探针按 `memalign(boundary,size)` 调；**这条是推测**，未证。
- 恢复办法（任选其一，都是一次）：
  1. **长按电源键断电**，再开机（会正常进 LK → 出屏 → fastboot 可枚举）；
  2. 或直接拔电池/USB 供电再上电。
- 恢复后**不要**再跑 `oem lkmem`；把上机镜像换成 `out/mt6797/lk-baked-v14.img`
  （`--sltx out/mt6797/slot-amb3/...sltx --policy-flags 0x01`，am_ensure_assets 已按 2 的幂申请 1 MiB）。

## P-1（更新 2027-01-02 21:0x）：断电已由用户手动做过；eMMC 写/读通道随后异常

- 真机复验顺序（全部【真机验证】）：
  1. 用户手动复位后设备回线，跑的是 `lk-baked-v13`（`oem lkamb` 可答，`getvar lkf-tr` = `2600`）。
  2. 刷 `lk-baked-v14`：`Sending 'lk' (1024 KB) OKAY` → **`Writing 'lk' FAILED (remote: 'flash write failure')`**。
  3. 按纪律停手取证：`fastboot fetch lk` 在 offset 0x8000 处失败（`Failed to read all 32768 bytes`），
     已经落盘的 32,768 B 内容为 **下降字节序列 `82 81 80 7f 7e 7d…`**，**不是** v13 的镜像头（`8816 8858…`）。
  4. 设备侧 trace 该次 fetch = `APOH/KD.`：进了 handler、bio_open 成功、头帧发出、**只发了 1 块就 OKAY**，
     ⇒ 读通道返回的字节数与内容都不可信（要么 bio 句柄坏了，要么分区真被写坏）。
- **风险**：分区可能是坏的 ⇒ 下次上电可能起不来（需要 BROM 救，工具：`MtkClient.exe w lk <镜像>`）。
- **需要一个动作**：**彻底断电**（不是复位）：拔 USB 供电 + 长按电源 ≥10 s，再上电。
- 之后分支处理：
  - 若还能进 fastboot ⇒ 先 `fastboot fetch lk` 回读判真伪，再刷 `lk-baked-v13.img`（已知稳）并回读 sha 对证；
  - 若进不去 fastboot ⇒ BROM 走 mtkclient 写回 `lk-baked-v13.img`（或稳定锚 `lk-banner-v3.img`）。

## P-3（2027-01-02 21:3x）设备再次掉线：`flash lk` 写失败后无枚举

- 时间线（全部【真机验证】）：
  1. 我刷 `lk2` 负控制件期间，执行被工具 60 s 预算**打断**（`flash lk2` 进行中）→ 可能留下半写的 lk2 + 传输残态。
  2. 随后 `fastboot flash lk lk-baked-v15.img` → **`FAILED (remote: 'flash write failure')`**。
  3. 之后 `fastboot devices` 与 `adb devices` 均**空**（设备不再枚举）。
- 判定：**未证**是否分区被写坏；两次 `flash write failure` 都出现在“上一次传输被中断”之后，**推测**是 UDC/eMMC 状态残留而非介质坏。
- 需要一个动作：**彻底断电**（拔 USB 供电 + 长按电源 ≥10 s），再上电。
  - 若回 fastboot ⇒ 先 `fastboot fetch lk` 判真伪；再刷 `lk-baked-v14.img`（已回读 sha 对证、AMBIENT_OK 的那颗）；
  - 若不回 ⇒ BROM：`cd "C:\Users\Administrator\Desktop\MtkClientC#移植版命令行_by_J4ck50n"` → `MtkClient.exe w lk "G:\work\lk-forge-public\out\mt6797\lk-baked-v14.img"`。

## P-2 屏上确认（可选，不阻塞）

- 恢复后如需人工确认：屏上应出 Classic 菜单（音量键移动 / 电源键确认）。

---
维护：本文件只记“必须有手才能做”的事；其余继续推进不受影响。

## P-4（2027-01-02 晚）需要一次断电 —— fetch lk2 把 LK 命令线程卡死

- **现象**：`fastboot devices` 仍列出设备，但任何命令回 `FAILED (Write to device failed (no link))`；`getvar` 三次超时。
- **机制（真机 + IDA）**：我把 `fastboot fetch lk2` 放在前台命令里，工具 180 s 预算到点杀掉主机 `fastboot.exe`；
  设备侧仍在 stock `fastboot_tx`（`0x4602AE58`）里等那笔 USB 完成事件，而**这个等待没有超时** ⇒ 线程永久阻塞。
- **软件侧救不了**：只能彻底断电（拔 USB 供电 + 长按电源 ≥10 s）再上电。
- **恢复后顺序**（每步都要判据）：
  1. `fastboot fetch lk out/mt6797/lk-after-v16.bin`（**后台进程跑，别放在会被预算杀的命令里**）→
     `sha256sum` 应等于 `76634fca1397034cc66f67049e0e03747c55fe498fdf16891a4c679d4ad19d6d`（v16 写入成功 + 累加读盘可用）。
  2. `fastboot flash lk2 out/mt6797/ambient_assets.amba`（563,876 B）→ `reboot-bootloader` →
     `oem lkamb` 应回 `lkf-tr: 0100`，`oem stg1 remote 4` 应回 `UI:AMBIENT_OK`。
  3. 若第 1 步 sha 不符 ⇒ 先 `fetch lk` 取全量对证、再决定重刷，不许连刷。
- **回退件**：`out/mt6797/lk-baked-v14.img`（sha `e809430c…`，真机验证 AMBIENT_OK 的那颗）、稳定锚 `lk-banner-v3.img`（`f5b5c863…`）。

## P-5 当前 lk2 状态（判读）

- `oem lkamb` → `lkf-tr: 2500` ⇒ `asset_state=0x25`（AMBA 魔数/版本/长度校验失败）、`ui_flags=0x00`。
- 即 **lk2 里没有有效 AMBA 包**（上一轮 `flash lk2` 还原进行中被预算打断 + 随后断电）。Aurora 因此按设计 fail-closed 退 Classic。
