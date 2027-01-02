# MT6797 ← Y7s 能力对照与移植计划

- **覆盖到**：2027-01-03（本文件为移植主线索引，逐项推进时更新“结论”列）
- **依据**：`docs/CAPABILITIES.md`（L0–L3）+ 本仓 `core/arm32_mirror.py` / `slot_c/` 实际代码 + 真机证据
- 三档标注：**真机**=真机输出支撑 / **离线**=仿真·闸门·字节比对 / **推测**=未证

## 0. 本机前置约束（血泪写入，后面每一项都受它约束）

| 约束 | 证据 |
|---|---|
| **禁止在 fastboot 命令处理器里做运行时存储读** | 真机五次实验：`fetch` / `oem lkr` 第一次对、随后把 UDC 打死（`Write to device failed (no link)`），必须断电 |
| 验证只走 RAM 通道 | 真机：`getvar lkf-ver`（banner tag）/ `getvar lkf-p0`（boot 期采样的分区字节） |
| 刷写后必判指纹 | 真机：v25 报 `flash write failure` 但 `lkf-ver` 已是 `lkf-v25` ⇒ OKAY/FAILED 都不能当写入判据 |
| 稳定件 | 真机：`lk-banner-v3`(`f5b5c863…`)；零运行时存储 I/O 的菜单版 `lk-stable-v28`(`ab8bdcf3…`) |

## 1. 对照表

| 层 | 能力 | Y7s | MT6797 现状 | 证据档位 | 下一步 |
|---|---|---|---|---|---|
| L0 | 双区装载器（mirror + SLTX） | ✔ | ✔ 已装槽包 65,596 B | 真机（菜单出图）+ 离线（diff_gate） | 保持 |
| L0 | 强制 fastboot 门（永不撤） | ✔ | ✔ `0x2A6E4` 未改动 | 真机（每次都能停在 fb） | 保持，禁改 |
| L0 | fallback 写保护 `CAP_WRITE_GUARD` | ✔ | **离线 PASS**（10 条用例 + TRUE-RED）：`lk2` 拒(1)、`preloader*` 拒(2)、flags=0 全拒(3)、`lk`/`boot` 放行 | 离线（`out/mt6797/emu_guard.py`） | 真机一次 `fastboot flash lk2` 应被拒（可选） |
| L0 | POLICY 32 B 开关页（CRC） | ✔ | ✔ flags=0x01 生效 | 真机（`oem lkamb` 读到 asset_state）+ 离线 | 保持 |
| L1 | `oem stg1` 热装 | ✔ | ✔ `oem stg1 remote/assets/policy` 可用 | 真机 | 保持 |
| L1 | 严格 `fetch:`（`0x` 解析 + DATA 分块） | ✔ | **本机不可用**（运行时读盘必挂 UDC） | 真机 ×5 失败 | 改成 **boot 期采样**（`lkf-p0` 已通）或明确禁用；PR 里写清裁剪理由 |
| L1 | 远程诊断 `EVT_REMOTE_CMD`（PING/STATUS/expdb 分页） | ✔ | **真机 PASS**：`oem stg1 remote 1` → `REMOTE:PONG_A32`、`remote 3` → `REMOTE:STATUS_A32`、`remote 4` → `UI:AMBIENT_OK`、`remote 0x100` → `FAILED (remote: 'LKF: remote trimmed (no runtime storage read on this target')`（裁剪在真机生效）。镜区离线部分：**镜区离线 PASS**：`remote 1/3/0x1F` 正确分发 (7,val)+OKAY；9 位十六进制/空载荷被拒；**expdb 段（≥0x100）按 CAPABILITIES 裁剪**（`[mirror].remote_max_cmd=255`，越界直接 FAIL 且不分发——因为槽侧会做运行时 expdb 读，本机必挂 UDC）；TRUE-RED 已红。槽侧 PING/STATUS/UI_STATE/EXPDB/`RESET_AB_RETRY` 均有实现，`RESET_AB_RETRY` 在非 A/B 上读 misc 验 `BCAB`+CRC 失败即返回 0（fail-closed，已读码确认） | 离线（`out/mt6797/emu_remote.py`） | 无（本机已裁剪完毕） |
| L1 | AEE panic 取证 | ✔ | 有 expdb dump（用户提供，全零 = 已被擦）；我方读取通道受上一条约束 | 真机（dump 存在） | 走 boot 期采样或用户 dd |
| L2 | RAM `fastboot boot` + AVB0/AVBf 合成 | ✔ | **离线 PASS**（`emu_boot`）：ui.loaded=0 失败即回 FAIL 且不 continue；槽拒 ⇒ 不 continue；裸镜像 ⇒ 合成 `AVB0`(magic 实测) + `has_synth_avb0=1` + 尾调 `cmd_continue`；带 AVBf 尾 ⇒ `has_virt_avbf=1`；TRUE-RED：改 `AVB0` 魔数 ⇒ 合成出 `XVB0` 被检查抓住 | 离线（`out/mt6797/emu_boot.py`）+ 真机待跑 `fastboot boot` | 真机一次 `fastboot boot <bare boot.img>` |
| L2 | EFI1 UEFI 交接 | ✔（A64 参考） | 镜区**无 EFI1 代码** | 离线（grep=0） | 本机不适用（无 UEFI 需求）或在 PR 标 SKIP 并写理由 |
| L2 | Early Smart Gate / `boot_ticket` / Orange skip | ✔ | 代码在（orange 11 处、boot_ticket 2 处），本机未验证 | 离线 | 非 A/B 目标按 CAPABILITIES 裁剪 + 仿真 |
| L3 | Classic ABL 菜单 | ✔ | ✔ 真机出图 + 音量/电源键可用 | 真机 | 保持 |
| L3 | Deep Space Aurora（AMBA 资产） | ✔ | **真机 PASS**：AMBA 包经 adb dd 写入 `lk2@0`，整分区拉回验证前 563,876 B 与源文件 sha 全等（`9a2e5ef0…`）；`lk-stable-v28` 经 dd 写入 `lk` 并回读 sha 全等（`d5bbb5c9…`）后真机 `oem stg1 remote 4` → **`UI:AMBIENT_OK`**。离线能力层亦有照：：`LK_FORGE_SLOT_C_ANIM_ALL=1 build_slot_c --arch armv7 --anim --aod-test` → `[AURORA] PASS: remote UI_STATE -> UI:AMBIENT_OK`（真实 AMBA 资产经分区 mock 加载、CRC 校验、`asset_state=1`）。**部署层仍待把资产写入 lk2**（当前 `asset_state=0x25` 回退 Classic 属设计内 fail-closed） | 离线（`_slotc_anim_a32_full2.log`）+ 真机（此前 `AMBIENT_OK`） | 选一条写入通道把 AMBA 落到 lk2 → 真机复验 `AMBIENT_OK` |
| L3 | 60 FPS 微动画 + Push/Pop | ✔ | **离线 PASS（专用 harness）**：`LK_FORGE_SLOT_C_ANIM_ALL=1` 下 armv7 跑 `[ANIM-A32] PASS: full-event 60FPS animation verification (AMBA v2 real asset path)`；注：不设该环境变量时 anim harness 只跑 arm64，早前那条 `--anim` PASS 并不覆盖动画 | 离线（`_slotc_anim_a32_full2.log`） | 真机目视动画/Push-Pop |
| L3 | 60 s AOD burn-in saver | ✔ | **离线 PASS**：`build_slot_c --arch armv7 --aod-test` 驱动 2059 拍，实测 `[AOD] PASS: predim then AOD at tick 2000`（50 s=1667 拍先出 PREDIM，60 s=2000 拍进 AOD，与 `ABL_AOD_IDLE_TICKS` 一致），`EMU-A32` 同时 PASS、`EXIT=0` | 离线（`out/mt6797/_slotc_aod2.log`） | 真机静置 60 s 目视 |
| L3 | 主题化 USB/刷写状态条（`EVT_USB_STATUS`） | ✔ | **离线 PASS**（`emu_usbstatus`）：`ui.loaded=0` ⇒ 零副作用（args 全零、不分发）；loaded=1 ⇒ magic `USBS`、op/done/total/reason 正确、起始 op `elapsed=0`、`part_name[]` 拷到 `preloader`、分发 `(8,args)` | 离线（`out/mt6797/emu_usbstatus.py`） | 真机刷写时目视状态条 |

## 2. 推进顺序（一项一提交，不混）

1. **AMBA 资产重装**（L3 Aurora）——收益最高、已 90%：离线生成 + CRC 校验 → 写 lk2 → 真机 `AMBIENT_OK`。
2. **写保护负控制**（L0）——离线加 emu，保证 `lk2`/`preloader` 写被拒。
3. **`EVT_REMOTE_CMD` + expdb 分页**（L1）——离线仿真 + 真机一次。
4. **RAM `fastboot boot` + AVB**（L2）——离线仿真（真实字节）→ 真机一次。
5. **CAPABILITIES 裁剪**（L2/L3）——本机无效项（FastbootD/UEFI/Orange）在菜单与 PR 里显式标注。
6. **AOD/动画/USB 状态条**（L3）——离线仿真 + 真机目视。
7. **零回归复跑**（C 项）：`emu_arm32_y7s`、`emu_keymap`、`slot_c` 双架构、`diff_gate`、`run_all` 基线对证。
8. **更新 PR #8**（不入 main）。

## 3. 纪律

- 每个能力都要有“真机 / 离线 / 不适用（附理由）”三选一的结论，不许留空。
- 离线三关不绿不上机；上机前先判会话干净（`getvar lkf-ver` 能答）。
- 任何“本机不适用”必须在 PR 描述里给出 CAPABILITIES 裁剪依据。

## 4. 零回归对证记录（criterion ②/④）

| 项 | 结论 | 证据 |
|---|---|---|
| Y7s `emu_arm32_y7s` | **离线 PASS（ALL PASS, EXIT=0）**：T1..T10 正例 + fail-closed 负控制 OK（synthetic 与 clang slot 两条都过）。注：`Real-byte Y7s stock lk.bin gate` 仍是 **SKIP**（本机没有 Y7s 的 stock lk.bin，需 `--stock` 才跑） | `out/mt6797/_y7s_emu_fix5.log`（基线：`_y7s_emu_baseline.log`） |
| 跨机型绝对地址 | 已清除：`fastboot_status_addr` 由 profile 提供，未配则不生成；`set_recovery_mode` 仅在 profile 声明时调用 | `core/arm32_mirror.py` + P-15 |
| Y7s 修红链（4 处） | ①profile 声明 `sltx_max_body=0x12000` ②`compile_arch(max_body=)` ③`verify_slot_package(max_body=)` ×2 ④9b 期望改阶段码 0x22..0x29 | 同上日志 |
| MT6797 三关 | emu_guard / emu_lkr / emu_fetch / diff_gate 全 PASS（含 TRUE-RED） | 见各 emu 输出与 `diff_gate` |

## 6. 零回归：逐字节证据（criterion ②）

| 目标 | 基线 `571e3e8` / `56144e0` | HEAD | 结论 |
|---|---|---|---|
| Y7s ARMv7 mirror code（24576 B） | `7978d8c6…` | `5a19fa5a…` | **仅 1 字节不同**（`0xb69`：`0x12000` vs `0x10000`）⇒ 声明差异 |
| 该字节含义 | `lit_sltx_max_body` | 同 | Y7s 的 SLTX 窗口是 `0x20000`、body 65,584 B，高于 64 KiB 格式默认；不声明这个上限，`emu_arm32_y7s` 与构建闸门都会拒收自己的槽包 |
| 其余 | — | — | 调试锚（`WGD!/DSP!/KMP!/BOT!/EUS!`）、`fn_panic_reset`、`lit_tx_status`、`remote` 裁剪文案全部改为 **profile 开关驱动，默认不生成** |

复跑命令：
```
python /tmp/dump_mirror.py                            # HEAD
cd G:/work/lkf-pre && python /tmp/dump_mirror.py      # 571e3e8
```
期望：两者差 1 字节，偏移 `0xb69`，值 `0x10000` → `0x12000`。
