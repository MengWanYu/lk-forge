# ISSUES-mt6797 — 开放问题清单（活文档，覆盖到 2027-01-02 21:3x）

> 本文件是 MT6797 白牌平板线的**唯一开放问题清单**。修复一条删一条（或标 FIXED + 提交号）。
> 三档：`真机验证` / `离线验证` / `推测`。

## I-1 `fetch:` 传输层 EPIPE —— **FIXED 2027-01-02**（见 `logs/REALDEVICE-20270102-fetch.md`）

> 真因两条：①fetch 模板里的远程 `lit_*` 被解析到错位地址（写野指针→SoC 复位）；②手写 tx 流程不对。
> 修法：模板改 `movw/movt` 绝对立即数 + 直接调 stock `fastboot_tx`（0x4602AE58，Thumb 0x4602AE59）+ 前置 `[0x460807C4]` 门槛。
> 判据【真机验证】：`fastboot fetch lk` 回读 sha256 == 刷入镜像 sha256（`143e0bce…`），expdb 10 MiB 45 s。

## I-1-orig `fetch:` 传输层 EPIPE（原始记录，留档）

- 现状【真机验证】：CLI 已按我们的私有格式发 `fetch:lk:0x00000000:0x00008000`（`publish(max-fetch-size)=0x8000` 生效），
  但首帧响应读取即 `Status read failed (Too many links)`（USB EPIPE），16–20 s 挂等 = handler 卡在 TX 完成事件等待。
- 已试（全部失败，【真机验证】）：①发后等 `sub_460276C0(0x46088F28)` ②改用 stock 全局描述符槽 `[0x46088F00]`
  ③头部缓冲 64 B 对齐静态槽 ④`r0<=0` 双分支回显（tx0/txneg，FAIL 未到达 CLI = 卡在更早）⑤发前置状态字 `[0x46088F04]=2`。
- 离线【离线验证】全绿：`emu_fetch` 契约 PASS（1 头 `DATA00020000` + 4×0x8000、4 条负控制全拒）。
- **下一轮唯一路径（不再盲改）**：IDA 反编译完整响应状态机后照抄实现——
  `sub_460276C0`（等待语义/事件值）、`sub_4602ACD0`（完成回调做什么）、`sub_4602AF70` 命令循环里 `0x46088F04` 的状态迁移、
  `sub_46013A7C` 的 `MEMORY[0x460807C4]` 门槛与 GPD/QMU 要求。IDB 会话：`C:/Users/Administrator/AppData/Local/Temp/re-20270102-mt6797/lk_payload_menu3re.elf`（imagebase 0x46000000）。

## I-2 刷 `lk` 丢载荷 —— **FIXED 2027-01-02**（见 `logs/REALDEVICE-20270102-fetch.md` §3）

> 修法：`--sltx` + `--policy-flags 0x401` 把槽与策略烘进整分区镜像；构建侧 SLTX 校验改用 `[layout].sltx_max_body`。
> 判据【真机验证】：刷 v7 后 `oem stg1` 直接回 `SLTX-C:A32_ALIVE`，不再需要两件套。

## I-2-orig 刷 `lk` 策略每次丢载荷（原始记录，留档）

- 现象【真机验证 3 次复现】：`fastboot flash lk <整镜>` 或 root-dd 整分区写入，会把
  **POLICY 页（file@0xFC000）与 SLTX 窗（file@0x84000..0x98000）一并覆盖成镜像里的空白**
  ⇒ 槽不加载（`LKM0` 而非 `A32_ALIVE`）、首靴 `UI:NONE`，必须手动重装"槽+策略"两件套。
- 本次事故链：v4 诊断轮刷机 → 忘记重装 → 菜单消失/`UI:NONE`。
- **修复方向（未实施）**：构建期把**当前 SLTX + POLICY 直接烘进可刷镜像**（`build_arm32_lk.py` 增 `--embed-sltx/--policy-flags`），
  做到"一次刷 = 镜区+槽+策略全一致"；另配 `scripts/restore_mt6797.sh` 一条命令复位三件套。未落地前：刷后必跑三件套清单（见 REALDEVICE 日志）。

## I-3 Aurora 主题未接管（P1，B 项）—— 进展 2027-01-02 20:3x

- 已证伪一条【真机验证】：策略页 `flags=0x401` 里的 `0x400` 就是 **`POLICY_FLAG_UI_CLASSIC`**（`slot_c/include/lk_l1_api.h:107`），
  等于我们一直在**强制 Classic**。改用 `flags=0x01`（只留 SLOT_EXEC）+ 重装带 `AMB_ASSET_PART="lk2"` 的槽后，
  `oem stg1 remote 4` 仍报 `UI:CLASSIC_OK` ⇒ 强制位不是唯一原因。
- 资产位姿已自查：`lk2@0` 实读头 = `414d 4241 0200 0000 949a 0800 ad05 fb84`（"AMBA" v2 / raw_len 0x89A94 / crc 0x84FB05AD）【真机验证，`fastboot fetch lk2`】；
  槽包 `slot-amb1`（65,628 B，`--amb-asset-part lk2 --amb-asset-off 0` + `SLOT_FB_W/H=1200/1920`，sha 前 16 位 `8a10cb69f818cdd7`）已烘进 `lk-baked-v8/v9`；镜区 SlotUiExt 写的是 `asset_part="lk2"`（`core/arm32_mirror.py:2596`）。
- **已定位（真机验证 2027-01-02 20:2x）**：新增 `oem lkamb` 读出 `SlotUiExt.asset_state=0x26`，即 `memalign` 返回 NULL。
  IDA 反编译 `0x460317F0`（profile 的 `memalign`）：函数首部就是 `((size-1)&size)==0` 的 2 的幂前置检查，**非 2 的幂请求直接不分配**；AMBA 包 0x89A94 B 刚好不是 2 的幂 ⇒ 一直 OOM 假象。
  修法：`amb_core.h` 里把申请长度向上取到 2 的幂（1 MiB），已出 `slot-amb3`(65,596 B, sha `83c33574…`) + `lk-baked-v14`(policy 0x01)，待断电重启后上机验证。
- 遗留（未做）：ambient 的**启动期入场判定**与 memalign/CRC 失败点需要设备侧原因码——
  现状 `REMOTE_CMD_UI_STATE` 只报 `drawn&0xF`，没有原因；建议先加一个 `remote <n>` 原因码（AMB_NOEXT / AMB_BADHDR / AMB_CRC / AMB_OOM），再判。

## I-3-orig Aurora 主题未接管（原始记录，留档）

- 现状【真机验证】：AMBA 包已在 `lk2@0`（`LKF: assets flashed`，563,876 B，AMBA v2 头+CRC 合法，AMBA_MAX_LEN 0xC0000 ✓），
  POLICY 不含 `UI_CLASSIC` 位时 `remote 4` 仍报 `UI:CLASSIC_OK` ⇒ ambient 装载在真机 fail-closed。
- 疑点：①槽侧 `AMB_ASSET_PART/OFF` 与镜区 SlotUiExt（`"lk2"@0`，arm32_mirror 2237-2238 行）一致性 ②`memalign` 分配
  ③资产槽 `asset_state` 状态机。**依赖 I-1 或 root-dd 取证**（读回 lk2@0 头验证包在不在）。

## I-4 槽构建参数靠手抄（P2，已致一次花屏）

- 【真机验证】dual 槽构建漏 `SLOT_FB_W/H=1200/1920` → Classic 回退 1080×2340 → stride 1088≠1216 → **对角花屏**。
- 修复方向：mt6797 的槽/镜区各固化一条**构建配方**（脚本或 profile 驱动），参数不许手抄。

## I-5 诊断构建未验（P2）

- `tx0/状态字/32K 块` 诊断构建（WIP 提交 c80d992 之后的工作区改动）**未上机验证**；设备已回滚稳定版。

## I-6 既有基线红（P3，与本线无关，留档）

- `run_all` 3 红在基线 commit `56144e0` 逐字复现：SLOT_C_BUILD 65596>65536 / EMU_ARM32_Y7S 65616>65536 / EMU_MT6991_SLOT_C assert (3,[2])。
- `SLOT_NO_AMBIENT` 已让 mt6797 侧回避 64 KiB 上限；基线红修复属另一单。

## 稳定性锚（回滚用，勿删）

| 件 | sha256 |
|---|---|
| 稳定镜区 banner-v3 | `f5b5c863509942f1dff238569bd957c3f9a7d41be3ef63baab594b58c1fe357d` |
| 几何槽 slot-both2 | `99aaea47b993bfb3…`（out/mt6797/slot-both2/） |
| 策略 classic | `out/mt6797/slot/policy-classic.bin`（flags=0x401） |
| 稳定态判据 | `SLTX-C:A32_ALIVE` + `UI:CLASSIC_OK` + 8 s 枚举 |
