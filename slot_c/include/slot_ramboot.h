/* slot_ramboot.h -- C-slot RAM `fastboot boot` chain (mirrors the MT6991 Python route).
 *
 * Ported from core/fbui_pro_parts/fb_boot.py (MT6991-verified parameters):
 *   - mblock_alloc + vmm_alloc_physical staging (outside the LK PMM heap)
 *   - optional deferred VA mapping via vmm_free_region + lazy remap
 *   - zero-filled tail plus minimal AVB0/AVBf synthesis for bare boot images
 *   - boot / boot_a / boot_b bdev read redirection
 *   - AvbOps->get_preloaded_partition redirection
 *
 * Enabled only for ARM64 profile builds AND only when the mirror passes a valid
 * L1ApiExtV2 through FastbootBootArgs. Fails closed on invalid/missing primitives.
 */
#ifndef LK_FORGE_SLOT_RAMBOOT_H
#define LK_FORGE_SLOT_RAMBOOT_H

#include "lk_l1_api.h"

#if SLOT_RAMBOOT && defined(__aarch64__)

#define SLOT_RB_STATE_MAGIC          0x424D4152u /* "RAMB" */
#define SLOT_RB_STATE_OFF            0x100u
#define SLOT_RB_ARENA_RW_OFF         0x200000u
#define SLOT_RB_DEFAULT_STAGE_MIN    0x6000000u
#define SLOT_RB_DEFAULT_STAGE_MAX    0x8000000u
#define SLOT_RB_DEFAULT_MBLOCK_ALIGN 0x1000u
#define SLOT_RB_DEFAULT_BDEV_READ    0x68u
#define SLOT_RB_DEFAULT_BDEV_BLOCK   0x70u
#define SLOT_RB_AVB_PRELOAD_OFF      0x20u

typedef struct {
    uint32_t  magic;
    uint32_t  flags;
    uint32_t  stage_size;
    uint32_t  dl_size;
    uintptr_t stage_va;
    uintptr_t stage_pa;
    uintptr_t alloc_size;
    uintptr_t raw_va;
    uintptr_t kernel_aspace;
    uintptr_t vmm_alloc_physical;
    uint64_t  reserved;
} SlotRamBootState;

typedef uintptr_t (*slot_rb_mblock_fn)(size_t size, size_t align, uintptr_t limit,
                                      uintptr_t addr, uint32_t mapping, const char *name);
typedef int (*slot_rb_vmm_alloc_fn)(uintptr_t aspace, const char *name, size_t size,
                                    uintptr_t *va_out, int align_log2, uintptr_t pa,
                                    uint32_t vmm_flags, uint32_t arch_flags);
typedef int (*slot_rb_vmm_free_fn)(uintptr_t aspace, uintptr_t va);
typedef int (*slot_rb_avb_preload_fn)(void *ops, const char *part, uint64_t num_bytes,
                                      void **out_ptr, uint64_t *out_bytes);

static uint32_t slot_rb_rd_le32(const uint8_t *p) {
    return ((uint32_t)p[0]) | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void slot_rb_wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static void slot_rb_wr_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)((v >> 24) & 0xFFu);
    p[1] = (uint8_t)((v >> 16) & 0xFFu);
    p[2] = (uint8_t)((v >> 8) & 0xFFu);
    p[3] = (uint8_t)(v & 0xFFu);
}

static void slot_rb_wr_be64(uint8_t *p, uint64_t v) {
    slot_rb_wr_be32(p, (uint32_t)(v >> 32));
    slot_rb_wr_be32(p + 4, (uint32_t)(v & 0xFFFFFFFFu));
}

/* The SLTX arena is 2 MiB aligned with a 64 KiB RW scratch area at +0x200000. */
static SlotRamBootState *slot_rb_state(void) {
    uintptr_t pc = (uintptr_t)&slot_rb_state;
    uintptr_t base = pc & ~(uintptr_t)0x1FFFFFu;
    return (SlotRamBootState *)(base + SLOT_RB_ARENA_RW_OFF + SLOT_RB_STATE_OFF);
}

/* Lazily (re)map the staged buffer after vmm_free_region deferred it. */
static uint8_t *slot_rb_ensure_va(SlotRamBootState *st) {
    if (!st || st->magic != SLOT_RB_STATE_MAGIC) {
        return NULL;
    }
    if (st->stage_va != 0u) {
        return (uint8_t *)st->stage_va;
    }
    if (st->stage_pa == 0u || st->alloc_size == 0u ||
        st->kernel_aspace == 0u || st->vmm_alloc_physical == 0u) {
        return NULL;
    }
    uintptr_t va = 0u;
    slot_rb_vmm_alloc_fn fn = (slot_rb_vmm_alloc_fn)st->vmm_alloc_physical;
    int rc = fn(st->kernel_aspace, "fb_boot", (size_t)st->alloc_size, &va,
                12, st->stage_pa, 0u, 0u);
    if (rc != 0 || va == 0u) {
        return NULL;
    }
    st->stage_va = va + 0x1000u;
    return (uint8_t *)st->stage_va;
}

static intptr_t slot_rb_bdev_read(void *bdev, void *buf, int64_t off, size_t len) {
    (void)bdev;
    SlotRamBootState *st = slot_rb_state();
    uint8_t *va = slot_rb_ensure_va(st);
    uint8_t *out = (uint8_t *)buf;
    uint64_t limit = (va != NULL) ? (uint64_t)st->stage_size : 0u;
    for (size_t i = 0u; i < len; i++) {
        uint64_t pos = (uint64_t)off + (uint64_t)i;
        out[i] = (va != NULL && pos < limit) ? va[pos] : 0u;
    }
    return (intptr_t)len;
}

static intptr_t slot_rb_bdev_read_block(void *bdev, void *buf, uint32_t blk, uint32_t cnt) {
    return slot_rb_bdev_read(bdev, buf, (int64_t)blk << 12, (size_t)cnt << 12);
}

/* Exact match for "boot", "boot_a" or "boot_b". */
static int slot_rb_is_boot_part(const char *p) {
    if (!p) return 0;
    if (p[0] != 'b' || p[1] != 'o' || p[2] != 'o' || p[3] != 't') return 0;
    if (p[4] == '\0') return 1;
    if (p[4] != '_') return 0;
    if (p[5] != 'a' && p[5] != 'b') return 0;
    return p[6] == '\0';
}

static int slot_rb_avb_preloaded(void *ops, const char *part, uint64_t num_bytes,
                                 void **out_ptr, uint64_t *out_bytes) {
    (void)ops;
    if (out_ptr) *out_ptr = NULL;
    if (out_bytes) *out_bytes = 0u;
    if (!slot_rb_is_boot_part(part)) {
        return 0;
    }
    SlotRamBootState *st = slot_rb_state();
    uint8_t *va = slot_rb_ensure_va(st);
    if (!va || num_bytes > (uint64_t)st->stage_size) {
        return 0;
    }
    if (out_ptr) *out_ptr = va;
    if (out_bytes) *out_bytes = num_bytes;
    return 0;
}

static void slot_rb_synth_avb(uint8_t *stage, uint32_t dl, uint32_t stage_size) {
    if (stage_size < 0x2000u || dl > stage_size - 0x2000u) {
        return;
    }
    uint8_t *end = stage + stage_size;
    uint8_t *footer = end - 0x40u;
    if (slot_rb_rd_le32(footer) == 0x66425641u) { /* existing "AVBf" */
        return;
    }
    uint8_t *vb = end - 0x2000u;
    slot_rb_wr_le32(vb + 0x00u, 0x30425641u); /* "AVB0" */
    slot_rb_wr_be32(vb + 0x04u, 1u);
    slot_rb_wr_be64(vb + 0x14u, 0x100u);
    slot_rb_wr_be64(vb + 0x68u, 0xA8u);
    uint8_t *d = vb + 0x100u;
    slot_rb_wr_be64(d + 0x00u, 2u);
    slot_rb_wr_be64(d + 0x08u, 0x98u);
    slot_rb_wr_be64(d + 0x10u, (uint64_t)dl);
    d[0x18] = 's'; d[0x19] = 'h'; d[0x1Au] = 'a';
    d[0x1B] = '2'; d[0x1C] = '5'; d[0x1D] = '6';
    d[0x1E] = 0u; d[0x1F] = 0u;
    slot_rb_wr_be32(d + 0x38u, 4u);
    slot_rb_wr_be32(d + 0x40u, 32u);
    d[0x84] = 'b'; d[0x85] = 'o'; d[0x86] = 'o'; d[0x87] = 't';
    slot_rb_wr_le32(footer + 0x00u, 0x66425641u); /* "AVBf" */
    slot_rb_wr_be32(footer + 0x04u, 1u);
    slot_rb_wr_be64(footer + 0x0Cu, (uint64_t)dl);
    slot_rb_wr_be64(footer + 0x14u, (uint64_t)(stage_size - 0x2000u));
    slot_rb_wr_be64(footer + 0x1Cu, 0x1000u);
}

static void slot_rb_hook_one(const L1ApiTable *api, const char *name,
                             uint32_t read_off, uint32_t blk_off) {
    if (!api || !api->bio_open) {
        return;
    }
    uint8_t *bdev = (uint8_t *)api->bio_open(name);
    if (!bdev) {
        return;
    }
    *(uintptr_t *)(bdev + read_off) = (uintptr_t)&slot_rb_bdev_read;
    *(uintptr_t *)(bdev + blk_off) = (uintptr_t)&slot_rb_bdev_read_block;
}

static uint32_t slot_rb_stage(const L1ApiTable *api, const FastbootBootArgs *args,
                              const uint8_t *src, uint32_t dl, const L1ApiExtV2 *ext) {
    (void)args;
    if (!ext || ext->ext_magic != LK_L1_API_EXT_MAGIC ||
        ext->size < (uint32_t)sizeof(L1ApiExtV2)) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:no-ext");
        return 0u;
    }
    if (!ext->mblock_alloc || !ext->vmm_alloc_physical ||
        !ext->kernel_aspace || !ext->avb_ops) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:no-ramboot");
        return 0u;
    }
    uint32_t smin = ext->stage_min ? ext->stage_min : SLOT_RB_DEFAULT_STAGE_MIN;
    uint32_t smax = ext->stage_max ? ext->stage_max : SLOT_RB_DEFAULT_STAGE_MAX;
    if (smax < smin || dl > smax || dl < 0x100u) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:too-big");
        return 0u;
    }
    uint32_t stage_size = (dl + 0xFFFu) & ~0xFFFu;
    if (stage_size < smin) {
        stage_size = smin;
    }
    uint32_t align = ext->mblock_align;
    if (align == 0u || (align & (align - 1u)) != 0u || align > 0x1000000u) {
        align = SLOT_RB_DEFAULT_MBLOCK_ALIGN;
    }
    uint32_t alloc_size = (stage_size + 0x1000u + align - 1u) & ~(align - 1u);
    slot_rb_mblock_fn mblock = (slot_rb_mblock_fn)ext->mblock_alloc;
    uintptr_t pa = mblock((size_t)alloc_size, (size_t)align, (uintptr_t)~(uintptr_t)0u,
                          0u, 0u, "fb_boot");
    if (pa == 0u) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:mblock-fail");
        return 0u;
    }
    uintptr_t raw_va = 0u;
    slot_rb_vmm_alloc_fn vmm = (slot_rb_vmm_alloc_fn)ext->vmm_alloc_physical;
    if (vmm(ext->kernel_aspace, "fb_boot", (size_t)alloc_size, &raw_va,
            12, pa, 0u, 0u) != 0 || raw_va == 0u) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:vmm-fail");
        return 0u;
    }
    uintptr_t stage_va = raw_va + 0x1000u;
    if (!api->memalign) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:no-memalign");
        return 0u;
    }
    uint8_t *hdr = (uint8_t *)api->memalign(16u, 32u);
    if (!hdr) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:oom");
        return 0u;
    }
    uint8_t *stage = (uint8_t *)stage_va;
    for (uint32_t i = 0u; i < 32u; i++) {
        stage[-16 + (int32_t)i] = hdr[-16 + (int32_t)i];
    }
    for (uint32_t i = 0u; i < dl; i++) {
        stage[i] = src[i];
    }
    for (uint32_t i = dl; i < stage_size; i++) {
        stage[i] = 0u;
    }
    slot_rb_synth_avb(stage, dl, stage_size);

    SlotRamBootState *st = slot_rb_state();
    st->magic = SLOT_RB_STATE_MAGIC;
    st->flags = ext->ramboot_flags;
    st->stage_size = stage_size;
    st->dl_size = dl;
    st->stage_va = stage_va;
    st->stage_pa = pa;
    st->alloc_size = alloc_size;
    st->raw_va = raw_va;
    st->kernel_aspace = ext->kernel_aspace;
    st->vmm_alloc_physical = ext->vmm_alloc_physical;
    st->reserved = 0u;

    uint32_t ro = ext->bdev_read_off ? ext->bdev_read_off : SLOT_RB_DEFAULT_BDEV_READ;
    uint32_t bo = ext->bdev_read_block_off ? ext->bdev_read_block_off : SLOT_RB_DEFAULT_BDEV_BLOCK;
    if (bo != ro + 8u || (ro & 7u) != 0u) {
        ro = SLOT_RB_DEFAULT_BDEV_READ;
        bo = SLOT_RB_DEFAULT_BDEV_BLOCK;
    }
    slot_rb_hook_one(api, "boot_a", ro, bo);
    slot_rb_hook_one(api, "boot_b", ro, bo);
    slot_rb_hook_one(api, "boot", ro, bo);
    *(uintptr_t *)(ext->avb_ops + SLOT_RB_AVB_PRELOAD_OFF) = (uintptr_t)&slot_rb_avb_preloaded;

    if ((ext->ramboot_flags & RAMBOOT_FLAG_DEFER_MAP) != 0u && ext->vmm_free_region != 0u) {
        slot_rb_vmm_free_fn vfree = (slot_rb_vmm_free_fn)ext->vmm_free_region;
        if (vfree(ext->kernel_aspace, raw_va) == 0) {
            st->stage_va = 0u;
        }
    }
    return 1u;
}

static uint32_t slot_rb_handle(const L1ApiTable *api, const FastbootBootArgs *args,
                               const uint8_t *src, uint32_t dl, int is_efi) {
    if (is_efi) {
        /* No MT6991 UEFI firmware/EFI1 mailbox consumer exists: fail closed. */
        if (api->fastboot_fail) api->fastboot_fail("c-slot:efi-unsupported");
        return 0u;
    }
    if (!args || args->magic != FBBOOT_ARGS_MAGIC || args->ext == 0u) {
        if (api->fastboot_fail) api->fastboot_fail("c-slot:no-ext");
        return 0u;
    }
    const L1ApiExtV2 *ext = (const L1ApiExtV2 *)args->ext;
    slot_draw_handoff_screen(api, LK_HANDOFF_RAM_BOOT, dl, 1u);
    if (!slot_rb_stage(api, args, src, dl, ext)) {
        return 0u;
    }
    slot_draw_handoff_screen(api, LK_HANDOFF_RAM_BOOT, dl, 2u);
    if (api->info) api->info("C-SLOT:FBBOOT_OK");
    return 1u;
}

#endif /* SLOT_RAMBOOT && __aarch64__ */
#endif /* LK_FORGE_SLOT_RAMBOOT_H */
