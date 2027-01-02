# 证据 — fetch v16（累加读 + 头帧独立）、Aurora 现状、事故 I-4

- **覆盖到**：2027-01-02 晚（用户断电恢复之后这一轮）
- **取代**：`logs/REALDEVICE-20270102-fetch.md` 的 §3「协议缺陷」一节；其余章节（IDA 定位、trace 表）仍有效
- 三档标注：真机验证 / 离线验证 / 推测

## 1. 现状快照（真机验证）

| 动作 | 实测 | 判读 |
|---|---|---|
| `fastboot devices` | `????????????  fastboot` | LK 描述符没有序列号，已知现象，不是故障 |
| `fastboot fetch lk` | 首块 0x8000 OKAY，`cmp -n 32768` 与 `lk-baked-v14.img` **相同**；随后前 288 KiB 也逐字节相同 | 分区内容 = **v14**（用户口径"恢复 14 了"成立） |
| v14 的 fetch 稳定性 | 三次分别断在 `0x8000` / `0x48000` / `0x30000` | 随机短读，⇒ 不是固定坐标问题，是读盘偶发短读 |

## 2. v15 的字节级 bug（离线验证，真红）

v15 把「整段读入」放在「写 DATA 头」之前，但**两件事用的是同一个缓冲**（stock download buffer = `[0x4609E048]`）。
于是头帧 `DATA%08x` 落盘到载荷前 12 字节上，返回给主机的前 12 字节是 `44 41 54 41 30 30 30 32…`（"DATA0002"）。

判据（同一套断言，只换产物）：

| 产物 | `payload bytes 0..11 intact` | 实际字节 |
|---|---|---|
| `lk-baked-v15.img` | **FAIL** | `4441544130303032…` |
| `lk-baked-v16.img` | PASS | `000102030405060708090a0b` |

这是**改产物得到的红**（不是改闸门），README 级证据在 `out/mt6797/emu_fetch.py` 的 `EMU_FETCH_IMG=` 开关：
`EMU_FETCH_IMG=out/mt6797/lk-baked-v15.img python out/mt6797/emu_fetch.py` → `RESULT: FAIL (3)`。

## 3. v16 改了什么（离线验证）

1. **头帧独立**：`FF_HDR_OFF = 0x4900`（mirror window 内 16 B，`mirror_va + 0x4900`），载荷只住 download buffer，互不覆盖。
2. **累加式读盘**：请求「剩余量」，单次 ≤ `0x8000`；`bio_read` 返回部分就读余量；连续 8 次停滞才 FAIL（fail-closed，FAIL 一定在头帧之前）。
3. **失败可分辨**：trace[7] 写 `r`（读盘停滞）/ `t`（发送失败）；trace 形状 = `A P O H 0-9 K D|0 r|t`。
4. 数据：镜像 sha256 `76634fca1397034cc66f67049e0e03747c55fe498fdf16891a4c679d4ad19d6d`，`mirror_code=10976 B`，`sltx=65596 B`，`policy_flags=0x01`。

## 4. 闸门

| 闸门 | 结果 | 实测 |
|---|---|---|
| `verify/diff_gate.py --selfcheck` | **PASS** | `DIFF total=62852 outside=0 stale=0`；`SELFCHECK TRUE-RED: outside 1-byte flip at file@0x200 caught` |
| 闸门负控制（我自己做） | **真红** | tsv 追加 `negctl_unchanged bin 0x0..0x10`（未改动区间）→ `STALE … changed=0` → `VERDICT: FAIL` |
| `out/mt6797/emu_fetch.py` | **PASS** | 头帧 `DATA00020000` + 4×0x8000 + 读覆盖 0x20000 + 载荷完整 + T-SHORT + T-DEAD + 4 条拒绝（大写 0X/裸十六进制/零长度/未注册部件） |
| 容器头 | 一致 | `v16[0:0x200] == stock[0:0x200] == v14[0:0x200]` 全等；magic `58881688`、name `lk`、1,048,576 B |

T-SHORT 的模型说明（离线）：短读按 eMMC 扇区**向下取整到 0x200**，最少返回 0x200；折半到 `want=1` 返回 0 属仿真模型错误，已修。

## 5. 上机（真机验证）

```
fastboot flash lk out/mt6797/lk-baked-v16.img
  Sending 'lk' (1024 KB)   OKAY [ 0.833s]
  Writing 'lk'             OKAY [ 0.101s]
fastboot reboot-bootloader → OKAY
14 s 后 fastboot devices  → 在  ⇒ 没砖（④"可枚举"这一关过）
oem stg1 remote 4         → UI:CLASSIC_OK
oem lkamb                 → getvar lkf-tr: 2500....
```

## 6. Aurora 为什么掉了 —— 不是回归（真机 + 离线）

- `lkf-tr: 2500` ⇒ `asset_state = 0x25`（AMBA **魔数/版本/长度** 校验失败阶段码）、`ui_flags = 0x00`。
- 原因链（真机）：上一轮 `flash lk2`（还原原始 lk2）进行中被工具预算打断 + 随后整机断电 ⇒ **lk2 里现在没有有效 AMBA 包**。
- 设计就是 fail-closed：资产无效 ⇒ 退回 `Classic_OK`。代码路径没变（槽包仍是同一颗 `slot-amb3`，65,596 B）。
- 恢复动作（下轮，断电后）：`fastboot flash lk2 out/mt6797/ambient_assets.amba`（563,876 B = `0x89A94` ≤ 1 MiB）→ `reboot-bootloader` → `oem lkamb` 应回 `0100`、`oem stg1 remote 4` 应回 `AMBIENT_OK`。

## 7. 事故 I-4（我的操作错误，机制写清）

- 我把 `fastboot fetch lk2` 放在**同一条前台命令**里跑，工具 180 s 预算到点 → 主机 `fastboot.exe` 被杀。
- 设备侧此时仍在 stock `fastboot_tx`（`0x4602AE58`）里**等那笔 USB 完成事件**，而该等待**没有超时** ⇒ 事件永不置位 ⇒ LK 命令线程永久阻塞。
- 现象：`fastboot devices` 仍能列出设备（USB 枚举还活着），但任何命令 `FAILED (Write to device failed (no link))`；`getvar` 连续 3 次超时。
- 结论：**软件侧救不了，只能断电**（PENDING-HUMAN P-4）。
- 防再犯（写进纪律）：**任何 ≥10 s 的传输/刷写一律用后台进程（`process.start`）执行**，绝不放进会被工具预算杀掉的前台命令里。

## 8. 下轮待办（不需要人手也能做的标 OFF）

1. 断电重启后：`fetch lk`（后台跑，勿杀）→ sha 应等于 `76634fca…`（同时验证"写进去了"和累加读盘）。
2. `flash lk2 out/mt6797/ambient_assets.amba` → 重启 → `AMBIENT_OK` 回归。
3. AUTO_BOOT 开关实测（`oem stg1 policy`）→ 能直进系统。OFF
4. CAPABILITIES 裁剪（FastbootD/UEFI 等本机无效项）。OFF
5. C 项零回归复跑（`run_all` 基线对证、`emu_arm32_y7s`、`slot_c` 双架构、`emu_keymap`）。OFF
