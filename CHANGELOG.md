# Changelog

All notable changes to **LK-Forge** are documented here.
For release announcements and maintainer notifications, click **Watch → Custom → Releases** on the [GitHub Releases](https://github.com/MengWanYu/lk-forge/releases) page.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

For illustrated, in-depth release notes (screenshots, animations, real-hardware captures), see the [`changelog/`](./changelog/README.md) folder.

## [2.6.0] - 2027-01-02

Illustrated notes: [EN](./changelog/v2.6.0.md) / [中文](./changelog/v2.6.0_zh-CN.md)

### Added
- **iQOO Z8 C11 mainline switch & 60 FPS animations**: switched Z8 `slot_ctl install-fbui --style ambient` default to the single-source C11 `slot_c/` product (60 FPS micro-animations, Push/Pop transitions, A/B slot switch & retry reset UI, full `fb_boot.h` staging + UEFI launch, live `PL_LOG_STORE` debug console; [#4](https://github.com/MengWanYu/lk-forge/pull/4)).
- **OnePlus Ace 5 Ultra (MT6991) C-slot port**: 1272x2800 Aurora/Classic UI, dynamic A/B retry metadata, boot-banner cutout inset, and the complete C-slot RAM `fastboot boot` chain (`mblock` staging, deferred VA remap, automatic `AVB0`/`AVBf` footer synthesis, `bdev`/`AvbOps` redirection); hardware-verified with `fastboot boot boot_a.img` returning `C-SLOT:FBBOOT_OK` ([#5](https://github.com/MengWanYu/lk-forge/pull/5)).
- **Versioned branded footers & per-device maintainer**: `core/buildinfo.py` deterministic version/date stamping + `[device] maintainer` field across Classic ABL, Ambient signature, and M3 standalone ABL.
- **Real-L0 ABI parity & warm-reboot regression gates**: `verify/test_l0_abi_parity.py`, `EMU_V24` E12/E12b (poisoned `x4` + stale warm-reboot `SlotUiExt`), and `LK_FORGE_RW_EXT` self-hosted RW-window `SlotUiExt` rebuilt on every `EVT_EARLY_INIT`.

### Changed
- **Modularized `slot_c/include/ambient_fbui.h`**: split into 5 focused sub-headers under `slot_c/include/ambient/` with 0-byte binary delta on ARM64 & ARMv7; parameterized `fb_boot.h` SoC offsets (`LK_SYM_BDEV_READ_OFF`, `LK_SYM_MBLOCK_ALIGN`).

## [2.5.2] - 2027-01-01

Illustrated notes: [EN](./changelog/v2.5.2.md) / [中文](./changelog/v2.5.2_zh-CN.md)

### Added
- **Verification gate filters**: `verify/run_all.py` gains `--list` / `--only` / `--fast` / `--device` selection (bare invocation still runs the full suite) with per-check timing and device tags (`y7s`/`armv7`).
- **Parallel gate execution**: `--jobs N` (default `min(CPU, 4)`) runs checks as independent processes — full suite 175s → ~122s, `--fast` ~3s.
- **slot_c compile cache**: transparent `compile_arch()` artifact cache keyed by source + headers + linker script + params + toolchain versions (0.5s → 0.03s per arch; stored in gitignored `out/cache/slot_c/`; disable via `LK_FORGE_SLOT_C_CACHE=0`).

## [2.5.1] - 2027-01-01

Illustrated notes: [EN](./changelog/v2.5.1.md) / [中文](./changelog/v2.5.1_zh-CN.md)

### Fixed
- **Documentation parity with v2.5.0 features**: corrected the ARMv7 support status in README & COMPATIBILITY (vivo Y7s is hardware-verified since v2.5.0, not "manual bring-up") and the event-model count (9 events including `EVT_USB_STATUS`, previously documented as 8) across README / HOW-IT-WORKS / SLOT-C-GUIDE / `slot_c` README — in both languages.

### Added
- **Minimal CI**: GitHub Actions workflow running the one-command offline integrity gate (`verify/run_all.py`) on pushes to `main` and all pull requests — public PRs now get automated verification.

### Changed
- Repository metadata & hygiene: About description and topics updated for the dual-architecture (ARM64 & ARMv7) scope; `main` branch protection enabled (no force pushes, conversations must be resolved before merge).


## [2.5.0] - 2026-12-31

Illustrated notes: [EN](./changelog/v2.5.0.md) / [中文](./changelog/v2.5.0_zh-CN.md) · GitHub Release: [v2.5.0](https://github.com/MengWanYu/lk-forge/releases/tag/v2.5.0)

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

## [2.4.0] - 2026-12-29

Illustrated notes: [EN](./changelog/v2.4.0.md) / [中文](./changelog/v2.4.0_zh-CN.md)

### Added
- **Initial public release of LK-Forge (v2.4 two-zone platform)**: mirror loader self-verifies `POLICY`/`SLTX` after `drv_video_init()`, carves a 2 MiB `RO+X` arena + 64 KiB scratch RAM, and dispatches events to a hot-swappable slot — no PC-side staging.
- **ABL-style RAM `fastboot boot`**: in-memory block-device redirection with automatic AVB0/AVBf footer synthesis for bare boot images, verified on real hardware.
- **Fastboot extensions & forensics**: `fetch` partition readback, `expdb` log dump, diagnostics, and `EFI1` mailbox handoff for launching `.efi` payloads via resident UEFI.
- **Dual-theme bootloader UI** (Classic ABL + Deep Space Aurora) with native bitmap font rendering on the real framebuffer.
- **Cross-architecture freestanding C slot SDK** (`slot_c/`): one C11 source → ARM64 & ARMv7 `SLTX` payloads, frozen 26-entry `L1ApiTable` ABI.
- **Host tooling & verification**: bilingual `scripts/forge_remote.py` USB remote console (CLI + web UI), Unicorn emulation gates, and `verify/run_all.py`.
- **Bilingual documentation suite**: HOW-IT-WORKS, PORTING, COMPATIBILITY, SLOT-C-GUIDE, FASTBOOT-BOOT, JOURNEY — with Mermaid diagrams and real-hardware captures.
