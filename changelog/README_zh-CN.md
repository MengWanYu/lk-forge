# 更新日志（图文版）

**语言:** [English](./README.md)

---

每个 LK-Forge 版本在这里都有一篇独立的图文 Markdown 详记——比精简版的 [`CHANGELOG.md`](../CHANGELOG.md) 内容更丰富：亮点特性、配图（截图、动效、实机抓帧）、移植影响以及相关文档链接。

## 版本列表

| 版本 | 日期 | 详记 | 亮点 |
|---|---|---|---|
| [v2.5.0](./v2.5.0_zh-CN.md) | 2026-12-31 | [中文](./v2.5.0_zh-CN.md) / [EN](./v2.5.0.md) | ARMv7 vivo Y7s（MT6768）支持、60 FPS Aurora 微动效、能力矩阵、社区模板 |
| [v2.4.0](./v2.4.0_zh-CN.md) | 2026-12-29 | [中文](./v2.4.0_zh-CN.md) / [EN](./v2.4.0.md) | 首次公开发布——双区平台、内存版 `fastboot boot`、双主题 UI、跨架构 C slot SDK |

## 目录结构

```
changelog/
├── README.md            # 本索引（英文）
├── README_zh-CN.md      # 本索引（中文）
├── v2.5.0.md            # 各版本图文详记（英文）
├── v2.5.0_zh-CN.md      # 各版本图文详记（中文）
├── v2.4.0.md
├── v2.4.0_zh-CN.md
└── assets/              # 仅更新日志使用的图片
```

## 维护指南

发新版本时：

1. **创建 `vX.Y.Z.md` + `vX.Y.Z_zh-CN.md`**（两种语言，内容保持同步）。结构：简介 → 亮点（配图）→ 移植与 ABI 影响 → 相关链接。
2. **素材**：仅更新日志使用的图片放在 `changelog/assets/`，命名 `vX.Y.Z-<主题>.<扩展名>`（如 `v2.6.0-aurora-menu.png`）；与文档共用的图片放在 [`docs/assets/`](../docs/assets/)，用相对路径（`../docs/assets/...`）引用。
3. **视频 / 大体积媒体**：**不要**提交进仓库。通过 GitHub Release 编辑器拖拽上传（会生成永久的 `github.com/user-attachments/...` 链接），在详记里直接热链该 URL。
4. **GitHub Release 正文**：把 `vX.Y.Z.md` 的内容贴进去。注意 Release 正文里要把相对路径图片改成绝对 URL（`https://github.com/MengWanYu/lk-forge/raw/main/changelog/assets/...`），相对路径在那里不保证渲染；`user-attachments` 链接可原样使用。
5. **更新本索引**，并在 [`CHANGELOG.md`](../CHANGELOG.md) 里加一条精简条目（Keep-a-Changelog 风格）链接到详记。
