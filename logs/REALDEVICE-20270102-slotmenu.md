# REALDEVICE-20270102-SLOTMENU · Classic 菜单槽模块真机安装（判据 ①→④）

> 覆盖到 2027-01-02 18:52。取代：无（槽区菜单线首录）。前置：REALDEVICE-20270102-ddflash.md（dd 通道 + banner 基线）。
> 标注：**【真机】**=本轮命令输出；**【离线验证】**=构建/闸门/探针输出。

## ① 镜区按键码位（【离线验证】，commit 4fa7e2d）

- `[mirror] key_code_vol_up=0 / vol_dn=9 / power=8`（RE §10.2 实读）；缺省 1/2/3 恒等。
- 恒等构建 == 旧锚 `50cca481…41d4ec`（逐字节，0 字节变化）；banner-v2 = `4bd378b2…146cc`（mirror 9416→9460 B）。
- diff_gate PASS(7549/outside=0/stale=0) + 负控制真红（STALE→FAIL）；PUBLIC-GUARD PASS。
- 行为探针 `emu_keymap.py`（真实镜像字节，L1[+0x24] key_pressed）：v2 码 1/2/3/4 → `mtk_detect_key` 实参 **0/9/8/4**；恒等 → 1/2/3/4。两条 PASS。

## ② banner-v2 dd 落机（【真机】）

- `adb push` 后设备端 sha = `4bd378b2…146cc`；`dd of=/dev/block/mmcblk0p21` 1,048,576 B →
  **整分区回读 sha = `4bd378b2…146cc` 逐字节一致**。
- 重启 → **12 s fastboot 枚举**；`oem stg1` → `LKM0:ARM32_SAFE`；getvar product = X970_T10_FHD_V2_5。

## ③ oem stg1 装槽 + POLICY 启用（【真机】）

- `fastboot stage slot_universal_armv7.sltx`（23,792 B，classic-only + `SLOT_FB_W=1200/SLOT_FB_H=1920`，
  sha256 前 16 位 `584463b1e872f248`）→ `oem stg1 slot` 首次返回
  `FAILED (remote: 'LKF: reload fail')` —— **顺序判读**：槽体已写入，但 reload 时 POLICY 里还没有
  `FLAG_SLOT_EXEC`，load_slot 按设计 fail-closed（不是槽包坏）。
- 先写 POLICY（`PLCY` v1 flags=0x01(仅 SLOT_EXEC，**不开 AUTO_BOOT**) CRC32=`379c454f`）：
  `stage` + `oem stg1 policy` → `LKF: policy updated+reloaded` ✓。
- `oem stg1`（bare）→ **`(bootloader) SLTX-C:A32_ALIVE`** —— 槽模块已在设备内存运行（EVT_LEGACY_STG1 回报）。

## ④ 重启引导（【真机】）

- `reboot-bootloader` → **8 s fastboot 枚举**；`oem stg1` → `SLTX-C:A32_ALIVE`；`adb devices` 空。
- ⇒ **菜单与枚举并存**的机器侧成立；**零自动动作**（无超时、不自动进系统；无人值守停在可救援 fastboot）。
- 待人工确认：屏上 Classic 菜单是否出图；音量键移动/电源键确认是否生效（操作口径按设计文档：
  音量键移动、**电源键确认**）。

## 本轮槽包构建（【离线验证】）

- `SLOT_NO_AMBIENT` classic-only + `SLOT_FB_W=1200 SLOT_FB_H=1920`（`gd_ptr=0` 时几何注入；
  stride=ALIGN32(1200)=1216 与真机 pitch 一致）→ code=23,760 B / sltx=23,792 B；
  build 自带 Unicorn 8 事件 + 负控制 PASS（`[EMU-A32] PASS`）。
- 装槽协议：`fastboot stage <payload>` → `oem stg1 slot|policy`（镜区侧校验 magic/版本/双 CRC 后才写）。

## ④' 离线视觉与按键行为（【离线验证】：真实槽包字节 + 手工 L1 表驱动槽入口）

- 环境注记：仿真里走完整 mirror 引导链会在 stock PWRAP/早期时钟路径缺页（`0x10008048`，仿真盲区，真机该路径正常）；
  改为手工构造 A32 L1 表（magic `LKA1`、fbbase_ptr、key_pressed/disp_update 桩、ui_state）直接调槽入口
  即可完整验证绘制与按键——过程脚本 `out/mt6797/_slotdraw_probe.py`。
- **EVT_FASTBOOT_LOGO**：真实槽包在 1200×1920/stride 1216 帧上点亮 **98,637 px**（`preview-slot-classic.png`）。
- **按键**：tick 查询码 [1,2,3]（armv7 classic 默认 scheme）；按 VolUp → `sel` 0→4（上移、按 5 项回卷）、
  松开不重复触发（edge 语义）、再按 4→3，帧随选择重绘（102,221 px，`preview-slot-classic-nav.png`）。
- 与真机的接合：镜区适配层把 1/2/3 映射到本板 0/9/8（⑧见 ① 的 emu_keymap 探针）——两段均有真字节行为证据。

## ④'' 人工确认（【真机验证】，用户口径 2027-01-02 19:1x）

- 用户原话：**"菜单出图和按键都正常"**。
- ⇒ 判据 ④ 全部闭合：开机菜单出屏 ✓、fastboot 同时可枚举 ✓（8 s 枚举 + 本会话 `oem stg1 remote 1` 在菜单在线时返回
  `REMOTE:PONG_A32`）、音量键导航/电源键确认生效 ✓、零自动动作 ✓（adb 空、无超时）、无人值守停可救援态 ✓。

## ⑤ MENU-AURORA 第一步：SLTX 上限参数化 + 双主题槽上机（2027-01-02 19:3x，【真机】+【离线验证】）

- 【离线】`core/slotfmt.py` 打包/校验加 `max_body` 参数（缺省 64 KiB，z8 零变化）；
  镜区 `[layout].sltx_max_body`（缺省 0x10000）→ `lit_sltx_max_body`；mt6797 device.toml 设 **0x12000（72 KiB）**。
- 【离线】banner-v3 = `f5b5c863…357d`（mirror 9460 B，lit_sltx_max_body=0x12000）；
  diff_gate PASS(7550/outside=0/stale=0) + 负控制真红。
- 【离线】双主题槽：`code=65,596 B / sltx=65,628 B`（72 KiB 上限内，余量 ≈7.9 KiB），`[EMU-A32]` 8 事件 PASS。
- 【真机】dd v3 → 回读 sha 逐字节 == `f5b5c863…` → 重启 12 s 强制 fb 枚举 + `LKM0:ARM32_SAFE`。
- 【真机】dd 会**覆盖 POLICY 页为镜像内空页（flags=0）** ⇒ 槽不加载、`stg1 slot` reload fail-closed；
  补 `oem stg1 policy`（flags=0x01）后 **`SLTX-C:A32_ALIVE` + `REMOTE:PONG_A32`** —— 65,628 B 双主题槽在机运行。
  （教训：dd 整镜像 = 连 POLICY 一起覆盖；刷后必须重写 POLICY。）
- 待办：AMBA v2 资产包落 `lk2`（用户已授权"lk2 随便干"）+ `oem stg1 assets` + 主题切换/AOD/动画真机验证。

## ⑥ fetch: 移植进展与稳定版回滚（2027-01-02 20:3x）

- 【离线验证】IDA 定位上行发送原语：`sub_46013A7C(ctx=[0x46087EF0], {buf,len,cb=0x4602ACD0})`，单请求上限 `0xFC00`；
  OKAY/INFO 走 `sub_4602AE58`；描述符由全局槽 `[0x46088F00]` 持有。
- 【离线验证】`fetch:` 模块（严格小写 `0x` 解析 + `DATA%08x` + 0x8000 块）契约仿真 PASS（1 头 + 4 体、4 条负控制全拒）。
- 【真机验证】`publish(max-fetch-size)` 生效：CLI 按我们的格式发出 `fetch:lk:0x0:0x100000`；
  但传输层三轮修复（TX 完成等待 / 全局描述符槽 / 64B 对齐头缓冲）后仍 **EPIPE（Too many links）**，失败在首帧响应读取阶段。
- 处置：按纪律停手，**设备回滚到认证稳定版**：banner-v3 `f5b5c863…` + 几何槽 `99aaea47…` + POLICY=0x401 →
  `SLTX-C:A32_ALIVE` + `UI:CLASSIC_OK` + 8 s 枚举（真机复验 ✓）。fetch 代码在分支 WIP，诊断构建（udc 返回值回显）未上机。
