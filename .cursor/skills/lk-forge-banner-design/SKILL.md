---
name: lk-forge-banner-design
description: Generate LK-Forge release-note cover banners and follow the project's banner UI design spec. Use when creating release covers, changelog hero images, or modifying banner layout in the lk-forge repository.
---

# LK-Forge Banner Design

## Principles (non-negotiable)

- Banners are **code, not hand-edited images**: always generate via `scripts/make_banner.py`; never edit output PNGs directly.
- **Data-driven**: version, summary, badges, showcase come from CLI args; nothing release-specific is hardcoded in the script.
- **Shared assets**: text-free base `changelog/assets/hero-base.png` + programmatically rendered chip logo (up-arrow variant) are reused by every release.
- **Naming**: outputs are `vX.Y.Z-hero.png` / `vX.Y.Z-hero-zh.png` in `changelog/assets/` (follows the repo's `vX.Y.Z-<topic>` convention).

## Usage

```bash
python scripts/make_banner.py --version X.Y.Z \
    --summary "关键词 · 关键词 · 关键词" \
    --summary-en "Keyword · Keyword · Keyword" \
    [--showcase shot.png [--showcase shot2.png]] \
    [--badge "Custom badge"] [--out-dir changelog/assets]
```

Embed the result at the top of that version's illustrated notes (`changelog/vX.Y.Z.md` + `_zh-CN.md`).

## Content rules

- Title is auto-generated: `LK-Forge vX.Y.Z 更新日志` / `LK-Forge vX.Y.Z Release Notes`.
- Summary subtitle: **keyword phrases only — at most 3 groups joined by `·`, no sentences** (the script rejects anything longer).
- Showcase forms: `0` images = docs/tooling patch; `1` = single feature highlight (phone h 264); `2` = theme comparison (h 240 each, gap 24). Typical dual showcase: `docs/assets/ui-classic-abl.png` + `docs/assets/ui-ambient-aurora.png`.

## Design spec v1 (1280×420)

- Safe margin 48px on all sides; 8pt spacing scale (8/16/24/32/40/48/64).
- Type scale: pill 16 · title 84 (auto-fit down) · summary 32 · badge 17 · footer 13.
- Logo 148px at x=48, **ink-center optical alignment** with the title line; 40px gap to the text column.
- Vertical bands: pill y 54..84 · title y 110..198 · summary y 216..260 · bottom band y 334..372.
- Bottom band: badges right-aligned, footer left-aligned, both vertically centered in the band.
- Showcase zone: right side, right margin 48, must end above the bottom band (y ≤ 326); the text column auto-narrows to `showcase_left − 40 − TEXT_X`.

## Changing the layout

Edit the `DESIGN SPEC v1` constants block at the top of `scripts/make_banner.py` — never scatter magic numbers inside drawing code. Update the spec comment in the same commit. Font chains cover Windows / Linux / macOS (Noto Sans CJK fallback).
