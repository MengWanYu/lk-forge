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

## P-2 屏上确认（可选，不阻塞）

- 恢复后如需人工确认：屏上应出 Classic 菜单（音量键移动 / 电源键确认）。

---
维护：本文件只记“必须有手才能做”的事；其余继续推进不受影响。
