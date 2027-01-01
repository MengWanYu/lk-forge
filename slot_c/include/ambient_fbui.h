/*
 * slot_c/include/ambient_fbui.h -- Cross-architecture (ARMv7 + ARM64) Deep Space Aurora v9.2 UI.
 *
 * Layout Y anchors use amb_vs() (identity on 1080x2340/2388, scaled with SLOT_UI_VSCALE=1
 * on taller panels such as 1272x2800).
 * Pure freestanding PIC C11 (zero writable .data/.bss, zero .data.rel.ro pointers, zero libgcc
 * integer divides, strict-alignment-safe for ARMv7 SCTLR.A = 1).
 *
 * Loads the CRC32-verified external AMBA v2 asset pack (41 icons/avatars, 9 multi-size 4bpp AA
 * CJK/Latin/Mono fonts, smooth giant A/B watermarks, aurora/vfade LUTs) from SlotUiExt->asset_part
 * (e.g. "lk2"@0 on vivo Y7s). Fails closed to Classic ABL (`abl_fbui.h`) whenever:
 *   - POLICY_FLAG_UI_CLASSIC is set,
 *   - SlotUiExt ("LXE3") is absent or invalid,
 *   - AMBA v2 header/CRC32/directory check fails, or memalign OOMs.
 */
#ifndef LK_FORGE_AMBIENT_FBUI_H
#define LK_FORGE_AMBIENT_FBUI_H

#include "lk_l1_api.h"
#include "abl_fbui.h"

/* Modularized Deep Space Aurora v9.2 sub-headers (included in strict dependency order). */
#include "ambient/amb_core.h"
#include "ambient/amb_gfx.h"
#include "ambient/amb_screens.h"
#include "ambient/amb_anim.h"
#include "ambient/amb_events.h"

#endif /* LK_FORGE_AMBIENT_FBUI_H */
