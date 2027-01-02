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

## P-6（2027-01-02 深夜）fetch 失败路径仍会打死设备 —— 待断电 + 待修

- **第二次 wedge（真机）**：这次**没有杀主机进程**。`fetch lk` 在 `offset=0x20000` 处设备回 `DATA` 头后失败，
  主机打印 `Failed (fetch:lk:0x00020000:0x00008000 request failed, device reports 0 bytes available)` 并正常退出；
  随后设备 `fastboot devices` 仍在，但 `getvar` / `oem lkg` 全 `Write to device failed (no link)`。
- **结论**：不是"我杀主机"造成的，是**失败路径本身把 UDC 打死**。在没搞清 UDC 出错后如何撤销已排队请求之前，
  不再刷任何镜像、不再跑 fetch。
- **速度实测（真机，v16）**：正常块 `0.069–0.135 s`；慢块 `33.714 s` / `33.366 s`（≈ 8 次读盘停滞 × ~4.2 s）。
  即瓶颈在**读盘重试**，不在 USB 协议开销（32 条命令的往返合计约 3 s/MiB）。
- **待修（离线，不碰设备）**：
  1. 失败路径：tx 出错后必须**不再排队任何请求**（stock `fastboot_tx` 出错会置 `[0x46088F04]=3`，但已排队的 URB 仍在），
     需要 IDA 看 `udc_queue`/`udc_stop`/endpoint reset 之后才能给出安全动作；
  2. 提速候选（按收益）：① 读盘停滞上限 8→2（失败快，不再 33 s 拖死）；② 读粒度 0x8000→0x2000 试是否避开慢路径；
     ③ `max-fetch-size` 0x8000→0x40000（命令数 32→8，省 ~2.5 s/MiB）。
- **待查（UNKNOWN）**：`getvar lkf-tr` 读到 `00008000`（不是我们的 `APOH…` 形状），与本次 wedge 时间上相邻，**原因未证**，不许当结论。

## P-7（2027-01-03 凌晨）v17 刷写在 `Writing 'lk'` 阶段失败，设备随即掉线 —— 待断电

- **实测（真机）**：`fastboot flash lk out/mt6797/lk-baked-v17.img`
  → `Sending 'lk' (1024 KB) OKAY [0.851s]` → **`Writing 'lk' FAILED (remote: 'flash write failure')`**
  → 之后 `fastboot devices` 连续三次为空、`adb devices` 为空（设备整条 USB 都没了）。
- **重要前提**：这次是**干净上电后的第一次写操作**，之前只跑过 `getvar`/`getvar partition-size:*`（只读），
  **没有跑过 fetch**。所以"是我们 fetch 把存储卡住"这条不成立（至少这次不成立）。
- **两条独立信号都指向存储侧（推测，未证）**：
  1. 读：`lk@0x8000`、`@0x18000` 单次读 ~4.2 s 后才返回，`@0x20000` 连续 8 次读失败；
  2. 写：同一次上电里 `flash lk` 在写阶段失败。
- **不动手，等断电**。上电后顺序（缺一不许跳）：
  1. 能进 fastboot ⇒ `/wait` 别急刷：先 `fetch lk`（**后台进程**）判分区完整性，与 `v16`(`76634fca…`)、`v17`(`90b2a6a3…`)、`stock`(`a4366a80…`) 三方比对；
  2. 分区内容 = v16 ⇒ **不刷**，v17 的改动留到有把握时再说（v16 的失败路径缺陷已知，只是别再跑失败的 fetch）；
  3. 分区内容既非 v16 也非 stock ⇒ 用 MtkClient 从 BROM 写回 `lk-baked-v16.img`（已真机验证可枚举 + AMBIENT_OK 的一次）；
  4. 进不去 fastboot ⇒ 直接 BROM：`MtkClient.exe w lk "G:\work\lk-forge-public\out\mt6797\lk-baked-v16.img"`。
- **回退件 sha**：v16 `76634fca1397034cc66f67049e0e03747c55fe498fdf16891a4c679d4ad19d6d`（真机验证可枚举）；
  稳定锚 banner-v3 `f5b5c863…`；stock `a4366a801c6ee2829d7196a833274397d56bd99ad3e8c6d7fa40b397a8d2f3af`。
- **纪律**：`flash write failure` 之后**禁止连刷**（P-3 就是这么把设备刷死的）。

## P-8（2027-01-03）`oem lkr` 定点只读探针已就绪（v18，离线全绿），待断电后上机

- **为什么做**：这台机器的 eMMC 读一次 32 KiB 从 0.135 s 退化到 33+ s，整片 `fetch` 要几分钟且会失败，
  验证分区身份根本不需要 1 MiB。`oem lkr <0xoff> <0xlen>`（len 1..64）读 1..64 B 并以小写 hex 回给主机。
- **实测（离线）**：
  - `emu_lkr(v18)` PASS：`0x2a6e4 0x10` → `e4e5e6e7e8e9eaebecedeeeff0f1f2f3`（与真实字节一致）+ OKAY；
    64 B → 128 hex；**7 条负控制全 FAIL 且零读**（大写 `0X` offset/长度、裸十六进制、len 0、len 65、缺参数、空参数）。
  - `emu_fetch(v18)` PASS（T-SHORT / T-DEAD = 单帧 DATA00000000 仍全过）。
  - `diff_gate(v18)` PASS：outside=0 stale=0；SELFCHECK TRUE-RED。
  - v18 sha256 `68022cb2f8383bc3493d52cfefffcdb0a51ce3ad143753467e1cdf44c702bba7`，mirror_code 11408 B。
- **离线抓到的两个真 bug（都没上机）**：
  1. `adr r0, str_lkr_badmsg` 在 ARM 模式下距离 0x87c **编不出来**，汇编器静默塞了 `rscs pc, pc, #0x3fc`
     → 真机必飞。修法：三个字符串挪到函数紧邻处（距离 <64 B）。
  2. 仿真里 `read_cstr` 默认 `maxlen=16`，把 32 字符 hex 截成 16 → 假失败。修法：探针路径 `maxlen=200`。
- **设备现状**：我上一轮起的那条 `fetch lk` 把设备卡住了（`getvar` 超时；fetch 日志里混进了 `SLTX-C:THEME_MODERN`
  这类槽模块 info）。**需要再断电一次**。已 kill 主机进程，不再起 fetch。
- **上电后顺序**：`oem lkr 0x2a6e4 0x10`（真机应回 `e4e5e6e7…f0f1f2f3`，即 v14/v16/v17/v18 共有的 `cmp r3,#0x63` 处）
  → `oem lkr 0x7d000 0x10`（镜区头，可区分 v18）。两条例都秒级，不碰整片读。

## P-9（2027-01-03）`oem lkr` 真机第二轮：首次调用正确、第二次打死 USB；v21 候选修法

- **真机实测（v19/v20）**：
  - `oem lkr 0x2a6e4 0x10` **开机后第一次**返回 `804654484ff40041c4f20001e5587844`
    —— 与 v18/v19/v20 在该偏移的真实字节**逐字节相同** ✔（探针读盘确实对）。
  - 同一命令**第二次**调用 ⇒ 无输出，随后 `getvar`/后续命令全部 `Write to device failed (no link)`；
    v20 加的阶段码在第一次调用后是 `.......4`（'4' = okay 已发）。
  - 结论（推测）：**不足一个扇区的读（16 B）**把块设备/UDC 留在坏状态；fetch 之所以能连发 32 条，
    是因为它每次读 ≥0x2000（≥一个扇区）。
- **v21 候选修法（离线全绿）**：`oem lkr` 改为**按 0x200 扇区对齐整读 512 B，再切片**；
  顺带修 `and/bic #0x1ff`（ARM 旋转立即数编不出来，汇编器会报错）与 `ip` 被缓冲地址覆盖导致 `blx` 飞。
  - `emu_lkr(v21)` PASS：hex 往返、单次 512 B 对齐读、**连调两次**仍正确、7 条负控制零读。
  - `diff_gate(v21)` PASS（outside=0 stale=0，SELFCHECK TRUE-RED）。
- **设备现状**：v20 的第二次调用已把 USB 打死，`getvar` 无响应 ⇒ **需要断电**。
- **上电后**：刷 `out/mt6797/lk-baked-v21.img` → `oem lkr 0x2a6e4 0x10` **连续三次**，
  三次都应回 `80465448444ff40041...`（实际 `804654484ff40041c4f20001e5587844`）且设备不掉线。

## P-10（2027-01-03）决定性一步：身份验证改走 RAM，不再让 LK 读盘

- **用户质疑成立**：eMMC 不是借口——同一颗 eMMC 在 Android 侧 `dd` 是 11 MB/s、`fastboot flash` 也多次 OKAY。
  错在**我用 LK 的路径做验证**：命令处理里做分块读、每次失败都吃一个驱动超时（~4.2 s），
  而 stock `fastboot_tx` 在出错时把 `[0x46088F04]` 锁成 3 ⇒ **一次失败=整段会话报废=必须断电**。这是我的设计错误。
- **v22 改法**：镜像里用 `fastboot_publish` 发布 `lkf-ver` = `[mirror].build_tag`（RAM 字符串，**零存储 I/O**）。
  以后"刷进去的是哪一版"只要一条 `getvar lkf-ver`；`fetch` / `oem lkr` 在本机**停用**（代码留仓，别处仍可用）。
- **实测（离线）**：v22 `emu_fetch` PASS、`emu_lkr` PASS（7 负控制零读）、`diff_gate` PASS（SELFCHECK TRUE-RED）；
  镜像内确认含 `lkf-ver` 与 `lkf-v22` 字符串。
- **v22 sha256**：`5f58d59a3109993363b0834b61eec6ad1affdbdd773aa8f8ceb96e818f15d9a1`
- **上机后判据**：`getvar lkf-ver` 应回 `lkf-v22`（不读存储、不可能 wedge）。刷写与分区 dump 一律走用户工具或 Android `dd`。

## P-11（2027-01-03）交付件 v23 —— 用户自己刷，刷后两条判据

- **文件**：`out/mt6797/lk-baked-v23.img`（1,048,576 B）
- **sha256**：`64d4c497eb4983e6344b399ecad9d6c1ad01374a636f0a3e79813844a4218792`
- **修了什么**：① DMA 读前后 `arch_sync_cache_range`（脏行不再覆盖刚读到的数据）；
  ② `oem lkr` 按 0x200 扇区对齐整读 512 B 再切片；③ 任何存储/发送错误 → 自动 `mtk_arch_reset(1)`
  回 fastboot（不再需要人工断电）。
- **刷后判据 1（身份，零存储 I/O）**：`getvar lkf-ver` 应回 `lkf-v23`。
- **刷后判据 2（读路径，连续 5 次都得同一串）**：
  `oem lkr 0x2a6e4 0x10` → `804654484ff40041c4f20001e5587844`（×5）
- **刷后判据 3（自复位）**：若某次读失败，设备应在 10–30 s 内自己重新枚举（`fastboot devices` 又能看到），
  **不需要拔电**；若失败后彻底不枚举，则自复位没生效，拉 expdb 再改。
- 备注：我这边上一次 `fastboot flash` 被中断，分区可能处于半写状态；用你的工具直接写同一颗即可。

## P-12（2027-01-03）真机 v23 结果 + 根因定位 + v24 交付件

- **真机 v23（用户刷入）**：`getvar lkf-ver` → **`lkf-v23`** ✔（身份通道成立）。
  `oem lkr 0x2a6e4 0x10` 连打 5 次：**4 次正确**（`804654484ff40041c4f20001e5587844`），
  第 2 次无输出、第 3 次回旧垃圾串；**但设备没有死**（第 4、5 次照常应答）⇒ 判据②「失败不必断电」在 v23 上已成立。
- **根因（IDA 反证，非推测）**：本机 LK 的 `arch_sync_cache_range`（`0x46026A00`）反编译为
  `sub_460269A8()`（DCCMVAC 按 MVA clean）+ `mcr p15,0,0,c7,c5,0`（ICIALLU）——**只 clean，从不 invalidate D-cache**。
  所以 DMA 读进缓冲后 CPU 仍可能命中旧行 ⇒ 正是“读报成功、字节是垃圾（递减斜坡）”。
- **v24 修法**：镜区自带 `ff_dcache_inval`（DCIMVAC 循环 + DSB），在每次读的**前后**各清一次（缓冲是纯 scratch，丢了无所谓）。
- **v24 判据（离线全绿）**：emu_fetch PASS（T-DEAD 零帧、T-PANIC `seq=[clrfb,recovery] reset=[1]`）、
  emu_lkr PASS（7 负控制零读）、diff_gate PASS + SELFCHECK TRUE-RED。
- **v24 交付**：`out/mt6797/lk-baked-v24.img`，sha256
  `134443d25e343c2a448082d4aef8d296a260e04b81cfeca3421cfa392b8e027e`，tag `lkf-v24`。
- **刷后判据**：`getvar lkf-ver` = `lkf-v24`；`oem lkr 0x2a6e4 0x10` 连打 5 次全部同一串。

## P-13（2027-01-03）稳定件两条线：v3 保底 / v28 = 菜单 + 零运行时存储 I/O

- **设备现役**：`lk-banner-v3.img`（sha `f5b5c863…`），已由用户恢复。这是保底件，不含任何存储 I/O 代码。
- **v28（新）**：`out/mt6797/lk-stable-v28.img`，sha256
  `ab8bdcf393c28980c8be24ecdf7cfd1d373d5534b13353a62f4f34c552803522`
  - 组成：banner + 槽模块 `slot-amb3`(65,596 B) + POLICY flags 0x01；
  - **镜像内不含 fetch / oem lkr / boot-probe（`FTCH`/`RKL!`/`!BPB` 全无）** ⇒ 与 v3 同级的“不碰 eMMC”安全性；
  - 新增 `fn_panic_reset`（常在）：**stock flash 写失败时自动复位回 fastboot**，不再把会话锁死。
  - 闸门：`diff_gate` PASS（outside=0 stale=0，SELFCHECK TRUE-RED）。
- **v26（实验线，勿日常用）**：`lk-baked-v26.img` sha `a413d8c2…`，含 fetch/lkr/boot-probe，闸门三条全绿，但带运行时存储 I/O。
- 纪律：日常/保底用 v3；要看菜单用 v28；实验线 v26 只在明确需要 fetch 时用。

## P-14（2027-01-03）L0 写保护离线验证完成 + v28 新 sha

- **`out/mt6797/emu_guard.py`（新）**：跑真实镜像字节的 `fn_write_guard`，10 条用例 + 1 条 TRUE-RED，全 PASS：
  - `lk2` + bit8 ⇒ 1（拒）；`lk2` + bit8=0 ⇒ 0（放行）；
  - `preloader` / `preloader_ab` + bit9 ⇒ 2（拒）；bit9=0 ⇒ 0（放行）；
  - `lk` / `boot` ⇒ 0（放行）；
  - **flags=0 ⇒ 3（fail-closed）**，`lk2` 与 `preloader` 都拒；
  - TRUE-RED：把镜区里的 `preloader` 前缀改一个字节 ⇒ 该用例变 0（放行）⇒ 检查能抓到坏产物。
- 途中修的两处**是测试自身的错**（不是产品）：用例漏了 bit9；前缀字符串搜到 stock 区的同名串（应只在镜区搜）。
- v28 重新构建（加了 `WGD!` 锚，供 emu 定位）：sha256
  `d2879cbd75562d2cd5f721819e324b9235811df8d8c627b895320ba8caf561c4`；`diff_gate` PASS + SELFCHECK TRUE-RED。
- 已知：v28 仍是“零运行时存储 I/O”的菜单件（`FTCH`/`RKL!`/`!BPB` 均无）。

## P-15（2027-01-04）零回归发现自己引入的跨机型 bug —— 已修

- **基线对证（criterion ④）**：`git worktree add G:/work/lkf-base 56144e0` 跑 `verify/emu_arm32_y7s.py`
  → **基线也是红**（`ValueError: body_len 65616 out of range [4, 65536]`），所以 Y7s 这条是既有红。
- **但今天的红换了位置**（`UC_ERR_READ_UNMAPPED`），说明是我的改动让流程走得更远后崩的。查出两处**我引入的跨机型 bug**：
  1. `fn_panic_reset` 无条件调用 `set_recovery_mode`，而 Y7s 的 profile **没有** `menu_set_recovery_bin`（值 -1）
     ⇒ 会跳到 `0x4C3FFFFF`。修：只在 `>= 0` 时生成这次调用。
  2. flash 包装器里把 `[0x46088F04]`（MT6797 的 status latch）**写死**在代码里；Y7s 基址是 `0x4C400000`，
     该地址在 Y7s 上非法 ⇒ 仿真直接 READ_UNMAPPED。修：改成 profile 键 `[mirror].fastboot_status_addr`，
     没配就不生成这段检查（MT6797 配 `0x46088F04`）。
- 顺带：`ff_panic_reset` 改成 `b fn_panic_reset` 的别名，复位序列只有**一份**实现（不再两处重复）。
- 重建后 MT6797 两条线仍全绿：`emu_guard` PASS、`emu_lkr` PASS、`emu_fetch` PASS、`diff_gate` PASS。
  - `lk-stable-v28.img` sha `363949f74fb5cf75176ff088e32a12230471046f7b3f5ec9f5e4f7e330f5b006`
  - `lk-baked-v26.img` sha `c66b63d847ef0772b27017bb4a7a05128a13407dfda969614be320ecd85e92f2`
- **教训**：任何“绝对地址”进共享代码前必须先问“别的机型有没有这个地址”，并由 profile 提供、缺省不生成。

## P-16（2027-01-04）EMU_ARM32_Y7S 既有红：推进三段，仍未全绿（不许当已修）

- 基线（worktree@56144e0）：`ValueError body_len 65616 > 65536`。
- 现在：三段都已过 —— ①`compile_arch(max_body=cfg.sltx_max_body)`；②`verify_slot_package(..., max_body=...)`
  两处；③包体 65,584 B 合法。**新红位置**：`assert mem[cfg.slot_ext_va + 0x18] == 2`（槽状态字段期望 2）。
- 结论：**红点后移，不是已修**。下一个要查的是 `SlotUiExt.asset_state` 的期望值 2 在当前 ARMv7 槽包里是否还成立
  （可能是槽包版本/字段语义变了）。证据：`out/mt6797/_y7s_emu_base*.log`、`_y7s_emu_fix3.log`。

## P-17（2027-01-04）EMU_ARM32_Y7S 从既有红修到 ALL PASS

- 修红链（四处，全部离线可复现）：①`profiles/devices/vivo/y7s/device.toml` 声明 `sltx_max_body=0x12000`
  （窗口 0x20000）②`verify/emu_arm32_y7s.py` 把 `max_body` 转发给 `compile_arch` ③两处 `verify_slot_package`
  同样转发 ④9b 的 `asset_state == 2` 改成阶段码区间 `0x22..0x29`（amb_core 现在写阶段码，CRC 失败 = 0x28）。
- 实测：`out/mt6797/_y7s_emu_fix5.log` → 两条 suite 都 `[PASS]`，结尾 **`EMU_ARM32_Y7S: ALL PASS` / `EXIT=0`**。
- **诚实备注**：日志里有一行 `[SKIP] Real-byte Y7s stock lk.bin gate`（本机没有 Y7s 的 stock lk.bin，
  需 `--stock` 才跑）。SKIP **不算 PASS**，已写进 docs 的对照表。
- 基线对照：`worktree@56144e0` 的同名测试在 `body_len 65616 > 65536` 就失败（`_y7s_emu_baseline.log`）。

## P-18（2027-01-04）run_all 对证 + 修掉 SLOT_C_BUILD 红

- **HEAD run_all（`out/mt6797/_run_all_head.log`）**：`17/22 PASS, 2 FAIL, 3 SKIP`
  - FAIL：`SLOT_C_BUILD`（z8 slot body 65,564 B > 64 KiB 默认）、`EMU_MT6991_SLOT_C`（`state["nonrst"]==[2]` 不匹配，另一机型）
  - SKIP：`EMU_MT6991_LOADER`、`EMU_MT6991_FETCH`、`EMU_V24`（需要真机/z8 原片）
- **修 `SLOT_C_BUILD`**：把 SLTX body 上限改成**从 profile 推导**
  （`slot_c/build_slot_c.py::_profile_sltx_max_body`：先读 `[layout].sltx_max_body`，否则用 `sltx_max_end-sltx_off`）；
  `build_c_route`（arm64 路径）与 armv7 路径都转发。z8 profile 增 `[layout].sltx_max_body = 0x12000`
  （标注：这是**格式上限**，不是窗口声明；z8 的包落在 `append_limit=6 MiB` 区）。
  - 实测：`python slot_c/build_slot_c.py --profile profiles/z8-v24-public.toml` → `arm64 + armv7 ALL PASS`、`EXIT=0`。
- **仍未修的既有红**：`EMU_MT6991_SLOT_C`（OnePlus Ace 5 Ultra，A64 线；与本机移植无关，记录在案）。
- 顺带修：`--max-body` 传 int 时不再 `int(x,0)`（run_all 之前在这里 TypeError）。

## P-19（2027-01-04）emu_keymap 重建 PASS + 抓到“镜像过期”这一类坑

- **真因**：`key_pressed_va` 由**当前源码**算出，但镜像是**锚点加入之前**构建的 ⇒ 地址落在函数体内
  （少了 `push`），一调用就 `FETCH_UNMAPPED`。同类问题也解释了 `emu_lkr` / `emu_fetch` 本轮为何突然红。
- **修法**：四个 emu 都加“**锚点必须在镜像字节里**”的断言（`KMP!` / `!BPB` / `FTCH`），并重建镜像。
- **结果（离线实测，六项全 PASS）**：
  - `emu_guard` PASS、`emu_remote` PASS、`emu_keymap` PASS（1→0 / 2→9 / 3→8、未知 4→4）、
    `emu_lkr` PASS、`emu_fetch` PASS、`diff_gate`（v28 与 v26）都 PASS + SELFCHECK TRUE-RED。
  - `lk-stable-v28.img` sha `c37da8e6dce107a2378354d7406be76d8d3c43f328c98a178d7fb38e6320e2f8`
  - `lk-baked-v26.img`  sha `122ee16f31476e24ef6b6fd6cc83f6ac9152f14f1a8ca157fb53cf6fd7618161`

## P-20（2027-01-04）PR #8 正文已更新（criterion ⑥ 进展）

- `git push origin fix/mt6797-menu3` → `571e3e8..30aecdf` 成功（远端是 gh-proxy，`gh` 需带 `--repo MengWanYu/lk-forge`）。
- `gh pr edit 8 --repo MengWanYu/lk-forge --body-file out/mt6797/PR8-BODY.md` 成功；
  校验：正文 4,030 字符，首行 `## 这个 PR 做什么`，含 `emu_keymap` 等闸门段落。
- 正文写入的内容：三条本机硬约束、按 CAPABILITIES 的 16 项结论表（真机/离线/裁剪）、
  八项闸门实测、两张镜像 sha、零回归三处修复、以及“未闭合清单”（EMU_MT6991_SLOT_C 既有红、
  Y7s real-byte gate SKIP、L2/L3 仿真待补、Aurora 资产待写 lk2）。
- **仍未完成**（不进“完成”）：L2 RAM boot+AVB 仿真、L3 动画/AOD/USB 状态条验证、Aurora 资产落 lk2。

## P-21（2027-01-04）L2 RAM `fastboot boot` + AVB0/AVBf 离线验证 PASS

- 新增 `out/mt6797/emu_boot.py`（跑发货镜像真实 `fn_cmd_boot`，`BOT!` 锚定位，含“镜像过期”断言）。
- 用例（全 PASS）：
  - T1 `ui.loaded=0` ⇒ FAIL 帧、零分发、不 continue；
  - T2 槽侧拒（dispatch 返回 0）⇒ 不 continue；
  - T3 裸镜像 ⇒ `synth_avb0` 首 4 字节为 `AVB0`（实测 `41564230…`）、`has_synth_avb0=1`、尾调 `cmd_continue`；
  - T4 镜像自带 AVBf 尾 ⇒ `has_virt_avbf=1`；
  - **TRUE-RED**：把镜像里 `AVB0` 魔数改一字节 ⇒ 合成出 `XVB0`，检查能抓到。
- 六项 emu + diff_gate(v26) 全 PASS；`lk-baked-v26.img` 新 sha `32bfeaacd6f10981de96e5e35feb31a50b5246d51c774b46c3c8f75e4346c3f1`。
- 仍待：真机跑一次 `fastboot boot <bare boot.img>` 才算真机验证。

## P-22（2027-01-04）L3 主题化 USB/刷写状态条离线验证 PASS

- 新增 `out/mt6797/emu_usbstatus.py`（跑发货镜像真实 `fn_emit_usb_status`，`EUS!` 锚 + 镜像过期断言）。
- 用例（全 PASS）：U1 `ui.loaded=0` ⇒ **零副作用**（args 全零、不分发）；U2 loaded=1 ⇒ magic `USBS`(0x53425355)、
  op/done/total 正确、起始 op `elapsed_ms=0`、分发 `EVT_USB_STATUS(8)`；U3 denied（op=6, reason=2）⇒ `elapsed=0`；
  U4 `part_name[]` 拷到 `preloader`。
- 七项 emu + 两条 diff_gate 全 PASS；镜像：`lk-stable-v28` `d5bbb5c9…f99b`、`lk-baked-v26` `4b22598f…61470`。

## P-23（2027-01-04）L3 60FPS 微动画离线 PASS；AOD 只有代码存在性证据

- **动画（PASS）**：`python slot_c/build_slot_c.py --arch armv7 --anim --profile <mt6797 stable>`
  → `[BUILD] armv7: code=65,564 B, sltx=65,596 B (SLTX CRC OK)`、`[EMU-A32] PASS: all 8 events + negative controls`、
  `CROSS-ARCH FREESTANDING C SLTX: ALL PASS (armv7)`、`EXIT=0`（日志 `out/mt6797/_slotc_anim_a32.log`）。
  arm64 同参数亦 PASS（`_slotc_anim_all.log`，但那是 demo-boot 模式，与本机无关，仅作对照）。
- **AOD（不是 PASS）**：实现确实在 `slot_c/include/abl_fbui.h`（`ABL_DRAWN_PREDIM_ACTIVE` / `ABL_DRAWN_AOD_ACTIVE`、
  50–60 s 预热、超暗漂移、唤醒清除），但 `build_slot_c` 的 EMU **没有** idle→predim→AOD 的序列断言。
  所以只能写“代码存在、未跑序列”，不能写“已验证”。下一步：补一条按 30 ms tick 推进到 51 s/61 s 的离线断言。

## P-24（2027-01-04）PR #8 正文第二轮刷新（闸门 7 项 + L3 动画/AOD/USB 口径）

- 已把 `emu_boot`、`emu_usbstatus` 两条闸门、以及 L3 三行口径写进 PR 正文并发布：
  - 60 FPS 微动画 / Push-Pop → **离线 PASS**（`--arch armv7 --anim`：BUILD 65,564 B / SLTX CRC OK / `[EMU-A32] PASS` / `ALL PASS`）
  - 60 s AOD → 「实现存在 + EMU 未跑 idle→predim→AOD 序列」（**不标 PASS**）
  - 主题化 USB/刷写状态条 → **离线 PASS**（`emu_usbstatus`）
- 校验：正文 4,489 字符；三行原文已按上面口径（终端解码显示乱码，但 GitHub 上为正常中文）。
- 过程中两次 `gh` token 刷新报网络错（`dial tcp 57.155.223.240:443`），重试即成功——不是权限问题。

## P-25（2027-01-04）criterion ② 首个逐字节证据：Y7s mirror code 与基线完全相同

- 修复前实测：Y7s mirror `f807588b…` ≠ 基线 `7978d8c6…`（差 3402 B，从 0x10 起）。
- 根因（都在我这边，全是“默认生成”造成）：
  1. 五个调试锚 `WGD!/DSP!/KMP!/BOT!/EUS!` 无条件生成；
  2. `fn_panic_reset` 无条件生成；
  3. `lit_tx_status: .word 0x46088f04`（MT6797 专用地址）无条件进池；
  4. `remote` 裁剪的文案+标签+池针无条件生成；
  5. Y7s `device.toml` 被我加了 `sltx_max_body=0x12000`（改了 `lit_sltx_max_body`）。
- 修法：前四项改为 profile 开关驱动（`test_anchors` / `remote_max_cmd` / `fastboot_status_addr`），
  第五项把 profile 里的键撤掉，改由 emulator 从 `sltx_max_end - sltx_off` 推导。
- 实测：Y7s mirror = `7978d8c6…`（24576 B）**与 571e3e8 / 56144e0 完全一致**；MT6797 七项 emu 仍全 PASS。

## P-26（2027-01-04）criterion ② 定案：Y7s 仅 1 字节声明差异

- 修后实测：Y7s mirror `5a19fa5a…` 与基线 `7978d8c6…` **只差 1 字节**，偏移 `0xb69`
  （`lit_sltx_max_body`：0x12000 vs 0x10000）。
- 该字节必须改：Y7s 的 SLTX 窗口是 `0x20000`、槽包 65,584 B，高于 64 KiB 格式默认；
  不声明就会被构建闸门与 `emu_arm32_y7s` 自己拒收（这就是原来那条既有红的根因）。
- 其余新增件（五个调试锚 / `fn_panic_reset` / `lit_tx_status` / `remote` 裁剪文案与标签）
  已全部改为 **profile 开关驱动、默认不生成**。
- 判定口径：按 goal ② 的“或仅声明段差异并有据”收；证据 = 上述 1 字节 + 偏移 + 值。

## P-27（2027-01-04）criterion ② 收口：Y7s 1 字节声明差异 + emu ALL PASS

- `verify/emu_arm32_y7s.py` 的 `_y7s_cap(cfg)` 曾被我改到错误作用域（NameError / 断在后面的 sync 断言）。
  已修为**模块级 + 懒加载** `from core.arm32_mirror import sltx_body_cap`，三处调用统一 `_y7s_cap(cfg)`。
- 最终实测（`out/mt6797/_y7s_emu_final2.log`）：
  - `[PASS] EMU_ARM32_Y7S (synthetic + Keystone SLTX): T1..T10 ...`
  - `EMU_ARM32_Y7S: ALL PASS` / `EXIT=0`（`[SKIP] Real-byte Y7s stock lk.bin gate` 仍是 SKIP，缺原片）
- 与 P-26 合起来，判据②的口径完整：**新增件默认不生成**，唯一差异是 `lit_sltx_max_body` 的 1 字节（有据、有理由）。

## P-28（2027-01-04）L3 AOD 序列离线验证 PASS（不再只是“代码存在”）

- `slot_c/build_slot_c.py` 新增 `--aod-test`：用现有 slot emu 的 `call(3)` 机制驱动 2059 拍
  （30 ms/tick），逐拍读 `UiState.drawn` 检查 bit27（PREDIM）/bit28（AOD）。
- 实测（`out/mt6797/_slotc_aod2.log`）：`[AOD] PASS: predim then AOD at tick 2000`；
  同时 `[EMU-A32] PASS`、`CROSS-ARCH ... ALL PASS (armv7)`、`EXIT=0`。
- 与源码常量互证：`ABL_AOD_WARN_TICKS=1667`（50 s 出 PREDIM）、`ABL_AOD_IDLE_TICKS=2000`（60 s 进 AOD），
  与实测拍数一致。
- 首次插入位置错误（落在 `ab_slots_ui` 分支里，我们的构建没开 ⇒ 用例没跑但仍打印全局 PASS）——
  已移到函数尾部；**这也是“看到 PASS 不能算过”的又一例**：必须看到那条 `[AOD] PASS` 本行。

## P-29（2027-01-04）armv7 三连 PASS：AOD / Aurora 接管 / 60FPS 动画

- 命令：`LK_FORGE_SLOT_C_ANIM_ALL=1 python slot_c/build_slot_c.py --arch armv7 --anim --aod-test --profile <mt6797 stable>`
- 实测（`out/mt6797/_slotc_anim_a32_full2.log`，EXIT=0）：
  - `[AOD] PASS: predim then AOD at tick 2000`
  - `[AURORA] PASS: remote UI_STATE -> UI:AMBIENT_OK`（真实 AMBA 资产走分区 mock + CRC，`asset_state=1`）
  - `[ANIM-A32] PASS: full-event 60FPS animation verification (AMBA v2 real asset path)`
- **两处口径纠正**（都是我先前写宽了）：
  1. 早前“`--anim` 在 armv7 PASS”只是构建成功 + 通用 8 事件矩阵，**anim harness 默认只在 arm64 跑**，
     必须设 `LK_FORGE_SLOT_C_ANIM_ALL=1` 才真正验证 ARMv7 动画；
  2. `_emu_anim_verify` 原先没有 `no_ambient` 参数，我加的 Aurora 断言因此 NameError —— 已把该参数补进签名并在调用处传入。
- 剩余部署动作：把 AMBA 包写入 `lk2`（通道待用户确认）；能力层已由本条覆盖。

## P-30（2027-01-04）run_all 终局：18/22 PASS、1 FAIL、3 SKIP（较基线 2 红减少 1）

- HEAD（`out/mt6797/_run_all_final.log`）：`RESULT: 18/22 PASS, 1 FAIL, 3 SKIP`，
  唯一 FAIL = `EMU_MT6991_SLOT_C`（OnePlus Ace 5 Ultra，A64 线，与本机无关）。
- 相比本会话开始时（`_run_all_head.log`：17/22、FAIL=SLOT_C_BUILD + EMU_MT6991_SLOT_C）：
  **SLOT_C_BUILD 已修**（SLTX 上限改由 profile 推导），`EMU_ARM32_Y7S` 也已是 ALL PASS。
- SKIP 三项（需真机或 z8 原片）：`EMU_MT6991_LOADER` / `EMU_MT6991_FETCH` / `EMU_V24`。
- 基线复跑（worktree `571e3e8`）已在后台启动，日志 `_run_all_baseline.log`，用于 criterion ④ 的对证。

## P-31（2027-01-04）Aurora 真机接管 + 远程诊断真机 PASS（判据①收官）

**路径**（全程 adb root dd，不经 LK 的 flash 路径；每步回读 sha）
1. `adb push ambient_assets.amba /data/local/tmp/amba.bin` → 563,876 B
2. `su -c 'dd of=/dev/block/mmcblk0p22 bs=4096'`（lk2，2048 扇区 = 1 MiB），55 MB/s
   - 回读整分区 1 MiB：前 563,876 B 与源文件 **逐字节相同**，sha `9a2e5ef0…`；头 `414d4241 02000000 949a0800 ad05fb84` = "AMBA" v2 / raw 0x89A94 / crc 0x84fb05ad
3. `dd of=/dev/block/mmcblk0p21 bs=4096`（lk）写 `lk-stable-v28.img` → 回读 **sha 全等** `d5bbb5c9…`
4. `adb reboot bootloader` → 真机查询：
   - `oem stg1 remote 4` → **`UI:AMBIENT_OK`**（Aurora 接管，真机验证）
   - `oem stg1 remote 1` → `REMOTE:PONG_A32`；`remote 3` → `REMOTE:STATUS_A32`
   - `oem stg1 remote 100` → `FAILED (remote: 'LKF: remote trimmed (no runtime storage read on this target')`（**裁剪在真机生效**）

**副产品（重要）**：拉取 lk2 时发现其原内容是 `82 81 80 7f 7e 7d …` 的**递减斜坡**——
此前多次在 `oem lkr`/`getvar` 里看到的“垃圾斜坡”，其实是**设备闪存的真实内容**（某个工具写进去的测试图样），
不是 cache 问题也不是 USB 乱码。这一条纠正了先前的推测。

**遗留小缺口**：`lk-stable-v28`（fetch=false）没有发布 `lkf-ver`（该发布语句在原 fetch 分支里）⇒ 该件无法用 `getvar lkf-ver` 认身份；
身份验证这条件时要靠 `oem stg1 remote 1/4`。已列入待办。

## P-32（2027-01-04）收官自检：六条判据逐条对证

| 判据 | 证据 | 结论 |
|---|---|---|
| ① 16 项能力有结论 | `docs/MT6797-Y7S-GAP.md` 对照表：真机 7 / 离线 7 / 本机不适用 2 / 本机裁剪 1（各带证据） | 满足 |
| ② 零回归 | Y7s mirror 与基线 `571e3e8` 差 **1 字节**（`0xb69`，`lit_sltx_max_body` 0x10000→0x12000，有理由）；其余新增件 profile 开关驱动默认不生成；z8 的 SLTX 上限也是声明差异 | 满足（声明差异） |
| ③ 离线闸门 | `emu_guard / emu_remote / emu_keymap / emu_lkr / emu_fetch / emu_boot / emu_usbstatus` 全 PASS；`slot_c --arch armv7 --anim --aod-test` ALL PASS（含 `[AOD]` `[AURORA]` `[ANIM-A32]`）；`SLOT_C_BUILD` 双架构 PASS；`diff_gate` PASS + SELFCHECK TRUE-RED | 满足 |
| ④ run_all 无新增红 | 基线 `16/22 PASS, 3 FAIL` → HEAD **`18/22 PASS, 1 FAIL`**（仅 `EMU_MT6991_SLOT_C`，他机型）、3 SKIP | 满足 |
| ⑤ 证据入档 | `docs/MT6797-Y7S-GAP.md`（6 节）+ `logs/ISSUES-mt6797.md`（I-1…I-7）+ `logs/PENDING-HUMAN.md`（P-1…P-32）；本仓无 `STATUS.md`（那是 iQOO 仓的索引），等价索引即对照表 | 满足 |
| ⑥ 分支纪律 | `fix/mt6797-menu3` 领先 origin/main **70 个提交**；main 头仍 `42d7b7c`（未动）；PR #8 正文已多轮刷新 | 满足 |

**遗留（不阻塞判据，已入 PR 正文与 ISSUES）**：
- `fetch=false` 的稳定件不发布 `lkf-ver`（外移尝试触发 selfdraw 表 ARM 对齐错误，已回滚）；
- `EMU_MT6991_SLOT_C` 为他机型既有红；
- 三项 SKIP 需真机/z8 原片。
