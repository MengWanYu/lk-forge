# Release Notes (Illustrated)

**Language:** [简体中文](./README_zh-CN.md)

---

Every LK-Forge release gets a dedicated, illustrated Markdown file here — richer than the condensed [`CHANGELOG.md`](../CHANGELOG.md): highlights, visuals (screenshots, animations, real-hardware captures), porting impact, and links to the relevant docs.

## Releases

| Version | Date | Notes | Highlights |
|---|---|---|---|
| [v2.6.0](./v2.6.0.md) | 2027-01-02 | [EN](./v2.6.0.md) / [中文](./v2.6.0_zh-CN.md) | Z8 C11 mainline + 60 FPS UI, OnePlus Ace 5 Ultra (MT6991) port, real-L0 ABI gates, modular `slot_c/` |
| [v2.5.2](./v2.5.2.md) | 2027-01-01 | [EN](./v2.5.2.md) / [中文](./v2.5.2_zh-CN.md) | run_all gate filters, parallel execution, slot_c compile cache |
| [v2.5.1](./v2.5.1.md) | 2027-01-01 | [EN](./v2.5.1.md) / [中文](./v2.5.1_zh-CN.md) | Docs parity (ARMv7 status, 9-event model), minimal CI on PRs, repo hygiene |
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

## Versioning policy

- Releases iterate inside the current **`2.5.x` series**: every release bumps the patch number only (`2.5.1`, `2.5.2`, …), whether it carries fixes, docs, tooling, or new features.
- A **minor** (`2.6.0`) or **major** (`3.0.0`) bump is reserved for exceptionally large changes and **requires explicit maintainer approval** before planning. Rationale: after `2.9` comes `3.0`, not `2.10` — the minor number is a scarce resource and is not spent on feature size.
- Anything that would force a mirror rebuild or break the frozen ABI (`L1ApiTable`, `UiState`, SLTX format) belongs to MAJOR territory and must be proposed to the maintainer first.
- Cadence: a release ships when a coherent set of changes is ready, not per calendar day.

> The project version is **independent** of vendor LK profile versions: `z8-v21` … `z8-v24` name the *stock LK baselines* a profile targets, not LK-Forge releases.

## Maintainer guide

When cutting a new release:

1. **Create `vX.Y.Z.md` + `vX.Y.Z_zh-CN.md`** here (both languages, keep them in sync). Structure: intro → highlights (with visuals) → porting & ABI impact → links.
2. **Assets**: put release-note-only images in `changelog/assets/`, named `vX.Y.Z-<topic>.<ext>` (e.g. `v2.6.0-aurora-menu.png`). Images shared with the docs live in [`docs/assets/`](../docs/assets/) instead — reference them with relative paths (`../docs/assets/...`).
   **Release cover banner**: generate it with the reusable, data-driven tool — never edit images by hand:
   ```bash
   python scripts/make_banner.py --version X.Y.Z \
       --summary "Keyword · Keyword · Keyword" \
       --summary-en "Keyword · Keyword · Keyword"
   ```
   Rules: the subtitle is the release summary in **keyword phrases only — at most 3 groups joined by ` · `, no sentences**. Output follows the naming convention (`vX.Y.Z-hero.png` + `vX.Y.Z-hero-zh.png`); embed it at the top of that version's illustrated notes. The text-free base (`hero-base.png`) and the chip logo (up-arrow variant, rendered programmatically) are shared across all releases. Layout is customized via the constants at the top of `scripts/make_banner.py`.
3. **Videos / large media**: do **not** commit them. Upload via the GitHub Release editor (drag & drop produces a permanent `github.com/user-attachments/...` URL) and hotlink that URL from the notes.
4. **GitHub Release body**: paste a **bilingual** body — top line `**English** · [**简体中文**](#简体中文)` as jump anchors, then the English section, a `---` divider, and the Chinese section (GitHub Releases have no native language switch; one tag = one body). In release bodies, convert relative image links to absolute URLs (`https://github.com/MengWanYu/lk-forge/raw/main/changelog/assets/...`) — relative paths are not always rendered there. `user-attachments` URLs work as-is.
5. **Update this index** and add a condensed entry to [`CHANGELOG.md`](../CHANGELOG.md) (Keep-a-Changelog style) linking to the detailed file.
