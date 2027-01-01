# 更新日志（图文版）

**语言:** [English](./README.md)

---

每个 LK-Forge 版本在这里都有一篇独立的图文 Markdown 详记——比精简版的 [`CHANGELOG.md`](../CHANGELOG.md) 内容更丰富：亮点特性、配图（截图、动效、实机抓帧）、移植影响以及相关文档链接。

## 版本列表

| 版本 | 日期 | 详记 | 亮点 |
|---|---|---|---|
| [v2.5.1](./v2.5.1_zh-CN.md) | 2027-01-01 | [中文](./v2.5.1_zh-CN.md) / [EN](./v2.5.1.md) | 文档对齐（ARMv7 状态、9 事件模型）、PR 最小 CI、仓库卫生 |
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

## 版本策略

LK-Forge 遵循[语义化版本](https://semver.org/lang/zh-CN/) `MAJOR.MINOR.PATCH`：

- **PATCH**（如 `2.5.1`）——修复、文档、工具链；不改变上机产物的行为。
- **MINOR**（如 `2.6.0`）——新功能或新模块、新增事件 / API 表项；既有移植不受影响（SLTX 热更新，无需重建镜像）。
- **MAJOR**（如 `3.0.0`）——破坏性 ABI 变更（`L1ApiTable`、`UiState`、SLTX 格式）或任何迫使镜像重建的改动。

节奏：每个 MINOR 对应一个**有主题的特性集**（如 `2.5.0` = ARMv7 + 动效 UI），而非按天数发版——小改动攒进下一个 PATCH/MINOR。

> 项目版本与厂商 LK profile 版本**相互独立**：`z8-v21` … `z8-v24` 指的是 profile 所面向的*原厂 LK 基线*，不是 LK-Forge 的发布版本。

## 维护指南

发新版本时：

1. **创建 `vX.Y.Z.md` + `vX.Y.Z_zh-CN.md`**（两种语言，内容保持同步）。结构：简介 → 亮点（配图）→ 移植与 ABI 影响 → 相关链接。
2. **素材**：仅更新日志使用的图片放在 `changelog/assets/`，命名 `vX.Y.Z-<主题>.<扩展名>`（如 `v2.6.0-aurora-menu.png`）；与文档共用的图片放在 [`docs/assets/`](../docs/assets/)，用相对路径（`../docs/assets/...`）引用。
   **版本封面横幅**：用可复用的数据驱动工具生成，**绝不手工改图**：
   ```bash
   python scripts/make_banner.py --version X.Y.Z \
       --summary "关键词 · 关键词 · 关键词" \
       --summary-en "Keyword · Keyword · Keyword"
   ```
   规矩：副标题是本版新增内容小结，**只写关键词短语——最多 3 组、用 `·` 分隔、不写句子**。输出按命名规范（`vX.Y.Z-hero.png` + `vX.Y.Z-hero-zh.png`），嵌在对应版本图文详记顶部。无字底版（`hero-base.png`）与芯片 logo（向上箭头变体，程序化渲染）全版本共用；排版通过 `scripts/make_banner.py` 顶部的常量自由定制。
3. **视频 / 大体积媒体**：**不要**提交进仓库。通过 GitHub Release 编辑器拖拽上传（会生成永久的 `github.com/user-attachments/...` 链接），在详记里直接热链该 URL。
4. **GitHub Release 正文**：贴入**双语**正文——首行 `**English** · [**简体中文**](#简体中文)` 作为跳转锚点，然后英文区、`---` 分隔线、中文区（GitHub Release 没有原生语言切换，一个 tag 只有一个正文）。注意 Release 正文里要把相对路径图片改成绝对 URL（`https://github.com/MengWanYu/lk-forge/raw/main/changelog/assets/...`），相对路径在那里不保证渲染；`user-attachments` 链接可原样使用。
5. **更新本索引**，并在 [`CHANGELOG.md`](../CHANGELOG.md) 里加一条精简条目（Keep-a-Changelog 风格）链接到详记。
