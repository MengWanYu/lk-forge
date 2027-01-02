# REALDEVICE-20270102-fetch — `fetch:` 真机通了 + 刷写烘入载荷（覆盖到 2027-01-02 20:2x）

> 取代：`logs/ISSUES-mt6797.md` 的 I-1/I-2 两条状态（其余仍有效）。
> 三档标注：真机验证 / 离线验证 / 推测。

## 1. 结果一句话

`fastboot fetch lk` 在真机 fastboot 里**完整读出 1 MiB**，回读 sha256 与刷入镜像**逐字节相同**；
同一条通道 **45 s 读完 expdb 10 MiB**。全程不进安卓。

| 件 | 值 |
|---|---|
| 镜像 | `out/mt6797/lk-baked-v7.img` sha256 `143e0bcec01ba0b41253e35bd333f75ccbf4c13fab8d06a7a57c28c212dc684c` |
| 回读 | `out/mt6797/fetch-lk-v7.bin` sha256 `143e0bce…684c`（**相同**）【真机验证】 |
| 头 32 B | `8816 8858 34c2 0700 6c6b 0000` = magic 0x58881688 / len 0x7C234 / "lk"【真机验证】 |
| expdb | `out/mt6797/fetch-expdb-head.bin` 10,485,760 B，头 `adde e0ae 1000 0000 2810 0000`，45.078 s【真机验证】 |
| 设备侧 trace | `getvar lkf-tr` = `APOH9KDZ`（A 进入 / P 解析 / O bio_open / H 头帧发出 / 9=块计数封顶 / K OKAY / D dl_base≠0 / Z 探针）【真机验证】 |

## 2. 两个真因（都是“代码没跑起来”，不是协议问题）

### 2.1 远程字面量解析错位（主因，已修）
- 现象：任何走 fetch 模板的函数一被调用，USB 立刻 EPIPE + 设备复位；trace 永远停在初始值。
- 取证【离线验证】：反查 `lk-baked-v6.img` 的 mirror blob（`file@0x7D000`，VA `0x46300000`）：
  - 探针函数里 `ldr r3, lit_ff_trace` 编码 `e51f3068` ⇒ 目标 `0x46302378`；
  - 而 `0x46302378` 处的**字节是字符串** `"oem lkh"`（不是指针）；真正的 `0x46302344`（8 个点）在别处；
  - 于是 `strb r2,[r3,#6]` 写 `0x686b6c26` ⇒ 数据异常 ⇒ SoC 复位（host 看到 EPIPE + 重枚举）。
- 处置【离线验证+真机验证】：fetch 模板内**不再使用任何远程 `lit_*`**，全部改成 `movw/movt` 绝对立即数
  （`_ld32()` 在构建期算好）；trace 缓冲固定在 `mirror_va + 0x5000`（`FF_TRACE_OFF`）。
- 判据：修后 `oem lkg` 探针（只写一个字节就返回）**不再复位**，trace 变 `.......Y`【真机验证】。

### 2.2 发送原语：直接照抄 stock `fastboot_tx`（主修）
- 之前手写「填描述符 + `sub_46013A7C` + 自己等事件 + 写状态字=2」是错的：stock 从不写 2。
- IDA（`5042bc06`）反编译链【离线验证】：
  - `fastboot_tx = 0x4602AE58`：填 `[0x46088F00]` 描述符 {buf,len,cb} → `sub_46013A7C([0x46087EF0],desc)` → **阻塞等事件 `0x46088F28`** → 返回发出字节数；失败置 `[0x46088F04]=3` 并返回 -1；
  - `0x46013A7C` 内部门槛 `MEMORY[0x460807C4]==0` 时**直接返回 0 不入队**（此时等事件会永久挂）⇒ 必须前置判空并 FAIL；
  - `fastboot_okay=0x4602B12C` → `sub_4602AEC8("OKAY",arg)`：**只有 `[0x46088F04]==1` 才发送**并置 2；`fastboot_fail=0x4602AF60` 同族。
- 现实现：头帧=12 B `DATA%08x` 从 `download_base`（`[0x4609E048]`，stock RX 用的 DMA 缓冲）发出，随后 0x8000 分块，最后 OKAY。
- Thumb 位【推测→已按其他符号惯例修正】：`fastboot_tx` 是 Thumb，指针写 `0x4602AE59`（与 profile 里其它 `func` 符号一致）。

## 3. 刷写策略：载荷烘入镜像（I-2 已修）

- `build/build_arm32_lk.py`：SLTX 校验改用 `[layout].sltx_max_body`（本机 0x12000），
  之前用格式默认 64 KiB ⇒ **mt6797 的 65,628 B 槽包被自己的构建闸门拒收**（`invalid SLTX package: body_len`）。
- 现在一条命令产出「镜区+槽+策略」一致的整分区镜像：
  `--sltx out/mt6797/slot-both2/slot_universal_armv7.sltx --policy-flags 0x401`。
- 判据【真机验证】：刷 v7（整分区 1 MiB）后 `oem stg1` 立刻回 `SLTX-C:A32_ALIVE`，
  **不需要**再手动 `oem stg1 slot` / `oem stg1 policy` 两件套。
- diff_gate：PASS（8 段声明、outside=0、stale=0、selftest 1 B 外翻 TRUE-RED）；
  另做负控制：往 declared 塞一条未改动区间 ⇒ `STALE` + `VERDICT: FAIL`（真红）。

## 4. 诊断通道（留下，别再靠猜）

| 通道 | 用法 | 判读 |
|---|---|---|
| `getvar lkf-tr` | 8 字符设备侧 trace | `A`进入 `P`解析 `O`bio_open `H/h`头帧成/败 `0-9`块计数 `K`OKAY `D/0` dl_base 非零/零 |
| `oem lkf` | 纯返回探针 | 回 `unknown reason` 说明“进了 mirror 代码又正常返回” |
| `oem lkg` | 只写 trace[7] | trace 末位变 `Y` = 第一个 store 成功 |
| `oem lkh` | 写 trace[7] + OKAY | 回 `OKAY` + 末位 `Z` = 调 stock 应答原语成功 |

## 5. 复现命令

```
python build/build_arm32_lk.py --profile profiles/devices/generic/mt6797-wuxga/fw/lk-stock-a4366a80.toml \
  --stock "<stock lk.img>" --sltx out/mt6797/slot-both2/slot_universal_armv7.sltx --policy-flags 0x401 \
  --out out/mt6797/lk-baked-v7.img
python verify/diff_gate.py --base "<stock>" --img out/mt6797/lk-baked-v7.img --declared out/mt6797/declared-baked-v7.tsv --selfcheck
python out/mt6797/emu_fetch.py
fastboot flash lk out/mt6797/lk-baked-v7.img && fastboot reboot-bootloader
fastboot fetch lk out/mt6797/fetch-lk-v7.bin
```
