# Changelog

All notable changes to **LK-Forge** are documented here.
For release announcements and maintainer notifications, click **Watch → Custom → Releases** on the [GitHub Releases](https://github.com/MengWanYu/lk-forge/releases) page.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [2.5.0] - 2026-12-31

### Added
- **Capability Matrix & Modular Porting Index**: added bilingual [`docs/CAPABILITIES.md`](./docs/CAPABILITIES.md) and [`docs/CAPABILITIES_zh-CN.md`](./docs/CAPABILITIES_zh-CN.md) breaking LK-Forge into cherry-pickable L0–L3 layers with a cross-vendor MTK LK quirk checklist (vivo/iQOO, OPPO/realme/OnePlus, Xiaomi/Redmi, generic LK1/LK2).
- **Community Porting Templates**: added GitHub issue forms (`Device Bring-up Report`, `Vendor LK Quirk`) and `.github/pull_request_template.md` with explicit ABI / upgrade-path checklists.
- **60 FPS Deep Space Aurora micro-animations & Push/Pop transitions**: key-interruptible ~60 Hz burst loop inside `EVT_FASTBOOT_TICK`, zero-FB-readback solid-backdrop strips, horizontal Push/Pop page transitions (`AMB_ANIM_PAGE_X`), focus pill slide, modal pop-in and blue-to-amber button morph, iOS switch glide, and Unicorn real-stock 60 FPS / strict-alignment tests — all within the 64 KiB `SLTX_MAX_BODY` budget on ARM64 and ARMv7.
- **ARMv7 non-A/B vivo Y7s (MT6768) support**: `lk1` mirror/slot builder, `SlotUiExt`, RAM `fastboot boot`, early-boot smart fastboot gate with `boot_ticket` / orange skip / splash overlay, `lk2` AMBA v2 asset staging, Deep Space Aurora & Classic ABL dual themes, 60 s ultra-dim AMOLED Burn-in Saver (AOD), themed bottom USB/flash status bar, and Unicorn ARMv7 gate (`verify/emu_arm32_y7s.py`).
- **Cross-Arch C Slot SDK & Device Porting Toolchain**: freestanding C11 slot SDK (`slot_c/`) compiling one source for ARM64 & ARMv7, frozen 26-entry ABI, strict `0x` fetch validation, three-tier device profile registry, and `port_wizard` CLI.
- **Dual-Theme Bootloader UI**: Classic ABL pure-ASCII Boot Config switch table and Deep Space Aurora (`#6`) Ambient FBUI with POLICY bit8..10 gates.
- **RAM `fastboot boot` & Offline Integrity Gates**: automatic AVB0/AVBf footer synthesis for bare boot images and GitHub Actions offline verification (`verify/run_all.py`).

### Fixed
- **ARMv7 strict alignment hardening**: switched Thumb-2 RAM patchers to halfword `ldrh`/`strh` with 32 B cache-line-aligned syncs and enforced `SCTLR.A=1` in Unicorn ARMv7 tests.
- **ARM64 Z8 bring-up & policy robustness**: preserved `dputc_cb` across `fastboot boot`, fixed pure-stock `v24` profile `[slot_policy]` propagation and `CAP_WRITE_GUARD`, relocated guard cave, and added OS3-preloader compatibility patches.

### Changed
- **Repository architecture & bilingual documentation**: modularized `core/fbui_pro` with fail-closed symbol resolution, streamlined English / Simplified Chinese documentation, and added `.github/release.yml` for categorized GitHub Release notes.
