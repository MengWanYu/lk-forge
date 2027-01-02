# REALDEVICE-20270102-DDFLASH · root dd 直写 lk 通道打通 + banner 基线复位（强制 fb 正确形态）

> 覆盖到 2027-01-02 17:5x。取代：无（新通道首录）。上一份上机记录：logs/REALDEVICE-20270102-banner.md §9（menu3 实测，镜区菜单已停用）。
> 标注：**【真机】**=本轮命令输出/设备回读；**【离线验证】**=构建/闸门输出；引用坐标见 docs/RE-20270102-mt6797-lk-coords.md §12。

## 0 一句话结论

**用户给 root 后，`dd` 直写 `lk` 分区成为本机刷镜区的标准通道**（无需先进 LK fastboot）；写入后
`adb reboot` **12 s 枚举 fastboot**，`oem stg1` 应答 `LKM0:ARM32_SAFE`——banner 基线（`50cca481…`）
在机、smart_fbgate 生效：**无人值守每次开机都落在可救援的 fastboot，零自动动作**。

## 1 通道背景（为什么需要 dd）

- 【真机】`adb reboot bootloader` 与 `adb reboot fastboot` 对本机 LK **都不进 fastboot**（重启后直接回安卓，
  两轮 50 s/60 s 轮询零枚举）——BCB 类重启原因被本机 LK 无视（RE §12：boot_mode_select 不读 misc）。
- 原生入口只剩：开机 50 ms 键窗内**按住音量上**进 stock "Select Boot Mode" 菜单选 Fastboot（RE §12 已钉死）。
- 【真机】用户口径（2027-01-02）：lk 已还原原厂（`a4366a80…`），shell 给 root——用 dd 直写，绕开入口问题。

## 2 分区映射（写前双重身份核验，不靠名字猜）

| 分区 | 设备节点 | 判据 | 实测 |
|---|---|---|---|
| **lk**（工作槽） | `/dev/block/mmcblk0p21` | ① sysfs `start=362496`/`size=2048`（INTAKE：lk 起始扇区 362496、1 MiB）② **整分区 sha256 == `a4366a80…f3af`**（当时在机原厂镜像逐字节） | ①② 均【真机】命中 |
| **expdb** | `/dev/block/mmcblk0p3` | ① sysfs `size=20480`（10 MiB，与 expdb 一致）② 8 MiB 偏移处内容为预加载器日志（`Set SRAM to 1.1V...`） | ①② 均【真机】命中 |

- 本机**没有** `/dev/block/by-name/` 符号链接；root=`su -c`（Magisk，`uid=0 ... u:r:magisk:s0`）。
- 设备端 `dd` 不支持 `conv=fsync`（toybox："conv option disabled"），改显式 `sync`。
- Git Bash 主机侧注意：`adb push` 的远端 `/data/...` 会被 MSYS 路径转换改写——`MSYS_NO_PATHCONV=1` +
  本地路径给 `G:/...` 形式（本轮实测可行）。

## 3 写入与验证（全部【真机】原始值）

```
adb push lk-banner.img -> /data/local/tmp/lk-forge.img   设备端 sha256 = 50cca481…41d4ec
su -c 'dd if=/data/local/tmp/lk-forge.img of=/dev/block/mmcblk0p21 bs=4096 && sync'
    => 1048576 bytes transferred in 0.030 secs
su -c 'dd if=/dev/block/mmcblk0p21 bs=4096 count=256 | sha256sum'
    => 50cca481f3fdc0df63a46e76ad06557b320c1747cb606ceb15f70a779b41d4ec   # 回读==产物，逐字节
su -c 'dd if=/dev/zero of=/dev/block/mmcblk0p3 bs=4096 count=2560 && sync'  # 用户口径：擦 expdb
    => 10485760 bytes；首 4 KiB 回读 sha = ad7facb2586fc6e966c004d7d1d16b024f5805ff7cb47c7a85dabd8b48892ca7
       == sha256(4096×00)（全零指纹，现算比对）
adb reboot
=> 12 s 后 fastboot 枚举（`????????????  fastboot`）
fastboot getvar product      => product: X970_T10_FHD_V2_5
fastboot oem stg1           => (bootloader) LKM0:ARM32_SAFE / OKAY   # forge 镜区指纹在线
```

## 4 行为判读（banner 基线 = 强制 fb 的正确形态）

- 【真机】普通 `adb reboot` 后 **12 s 即 fastboot 枚举** ⇒ smart_fbgate 在普通开机强制进 fb 分支（与
  menu3 时代的实测一致：菜单会出；本次无菜单，直接落 fastboot_init）。
- 无人值守终态 = **停在 fastboot**（屏上 banner 五行 + USB 枚举），**没有任何自动进系统的动作**；
  进系统走 `fastboot continue`；异常时 expdb 是干净底（写入前已清）。
- 【真机】`oem stg1` 应答 `LKM0:ARM32_SAFE`：镜区 L1/加载器在线，`oem stg1` 槽区读写命令可用——
  这是后续 slot_c 菜单路线的装机通道。

## 5 后续（已排队，按设计文档路线）

1. slot_c Classic ABL 菜单编 ARMv7 槽模块（瘦身至 SLTX 64 KiB 上限内），`oem stg1` 装槽 + POLICY 启用；
2. 菜单与 fastboot 枚举并存（EVT_FASTBOOT_TICK），零自动动作；
3. 刷写一律走本 dd 通道（不再依赖进 fastboot 手势）。
