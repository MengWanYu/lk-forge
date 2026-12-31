# Release Notes (Illustrated)

**Language:** [简体中文](./README_zh-CN.md)

---

Every LK-Forge release gets a dedicated, illustrated Markdown file here — richer than the condensed [`CHANGELOG.md`](../CHANGELOG.md): highlights, visuals (screenshots, animations, real-hardware captures), porting impact, and links to the relevant docs.

## Releases

| Version | Date | Notes | Highlights |
|---|---|---|---|
| [v2.5.0](./v2.5.0.md) | 2026-12-31 | [EN](./v2.5.0.md) / [中文](./v2.5.0_zh-CN.md) | ARMv7 vivo Y7s (MT6768) support, 60 FPS Aurora micro-animations, capability matrix, community templates |
| [v2.4.0](./v2.4.0.md) | 2026-12-29 | [EN](./v2.4.0.md) / [中文](./v2.4.0_zh-CN.md) | Initial public release — the two-zone platform, RAM `fastboot boot`, dual-theme UI, cross-arch C slot SDK |

## Layout

```
changelog/
├── README.md            # This index (EN)
├── README_zh-CN.md      # Index (zh-CN)
├── v2.5.0.md            # Per-release illustrated notes (EN)
├── v2.5.0_zh-CN.md      # Per-release illustrated notes (zh-CN)
├── v2.4.0.md
├── v2.4.0_zh-CN.md
└── assets/              # Images used only by release notes
```

## Maintainer guide

When cutting a new release:

1. **Create `vX.Y.Z.md` + `vX.Y.Z_zh-CN.md`** here (both languages, keep them in sync). Structure: intro → highlights (with visuals) → porting & ABI impact → links.
2. **Assets**: put release-note-only images in `changelog/assets/`, named `vX.Y.Z-<topic>.<ext>` (e.g. `v2.6.0-aurora-menu.png`). Images shared with the docs live in [`docs/assets/`](../docs/assets/) instead — reference them with relative paths (`../docs/assets/...`).
3. **Videos / large media**: do **not** commit them. Upload via the GitHub Release editor (drag & drop produces a permanent `github.com/user-attachments/...` URL) and hotlink that URL from the notes.
4. **GitHub Release body**: paste the content of `vX.Y.Z.md`. In release bodies, convert relative image links to absolute URLs (`https://github.com/MengWanYu/lk-forge/raw/main/changelog/assets/...`) — relative paths are not always rendered there. `user-attachments` URLs work as-is.
5. **Update this index** and add a condensed entry to [`CHANGELOG.md`](../CHANGELOG.md) (Keep-a-Changelog style) linking to the detailed file.
