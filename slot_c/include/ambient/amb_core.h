
/* Build-time UI lock: SLOT_FORCE_CLASSIC builds the Classic-only ("pro") variant
 * while keeping the same source. The default (unified) build follows POLICY bit10. */
#ifdef SLOT_FORCE_CLASSIC
#define AMB_UI_CLASSIC(ui)  (1)
#define AMB_UI_ASSETS       0
#else
#define AMB_UI_CLASSIC(ui)  (((ui)->policy_flags & POLICY_FLAG_UI_CLASSIC) != 0u)
#define AMB_UI_ASSETS       1
#endif

#define AMB_AMBA_MAGIC     0x41424D41u /* "AMBA" */
#define AMB_AMBA_VER       2u
#define AMB_AMBA_MAX_LEN   0xC0000u    /* 768 KiB safety ceiling */

/* Screen IDs stored in SlotUiExt.ui_screen */
#define AMB_SCR_MAIN       0u
#define AMB_SCR_TOOLS      1u
#define AMB_SCR_CONFIG     2u
#define AMB_SCR_CRASH      3u
#define AMB_SCR_MODAL      4u

/* AMBA v2 Sprite IDs (must match scripts/bake_ambient_assets.py) */
#define AMB_SP_AVATAR_68       0u
#define AMB_SP_ANDROID_92      2u
#define AMB_SP_UEFI_92         3u
#define AMB_SP_PHONE3D_96      7u
#define AMB_SP_CHIP3D_96       8u
#define AMB_SP_LAYERS_84       9u
#define AMB_SP_PHONE3D_52     15u
#define AMB_SP_BUG_52         16u
#define AMB_SP_SHIELD_52      17u
#define AMB_SP_ALERT3D_52     18u
#define AMB_SP_LOCK_BARE_50   19u
#define AMB_SP_TERMINAL_52    20u
#define AMB_SP_BACK_44        21u
#define AMB_SP_BUG_32         22u
#define AMB_SP_IOS_ALERT_32   23u
#define AMB_SP_LOCK_54_OPEN   24u
#define AMB_SP_LOCK_54_LOCK   25u
#define AMB_SP_SHIELD_54_OK   26u
#define AMB_SP_SHIELD_54_CR   27u
#define AMB_SP_KEY_UD_BLUE    28u
#define AMB_SP_KEY_PW_BLUE    29u
#define AMB_SP_KEY_UD_RED     30u
#define AMB_SP_KEY_PW_RED     31u
#define AMB_SP_GITHUB_BLUE    32u
#define AMB_SP_GITHUB_RED     33u
#define AMB_SP_LOGO_58        34u
#define AMB_SP_WORD_42        35u
#define AMB_SP_LOGO_44_WHITE  36u
#define AMB_SP_LOGO_44_SKY    37u

/* AMBA v2 Font Face IDs (0..8) */
#define AMB_FN_HERO_58B       0u
#define AMB_FN_TITLE_56B      1u
#define AMB_FN_MENU_46B       2u
#define AMB_FN_CFG_34B        3u
#define AMB_FN_LABEL_29       4u
#define AMB_FN_PILL_23B       5u
#define AMB_FN_DESC_22        6u
#define AMB_FN_MONO_22B       7u

/* Versioned signature tail (single source of truth: core/buildinfo.py + profile
 * [device] maintainer; build_slot_c.py injects this as a -D override). */
#ifndef AMB_SIG_TAIL
#define AMB_SIG_TAIL " \xc2\xb7 v2.6.0 \xc2\xb7 2027-01-02 \xc2\xb7 Built by MengWanYu."
#endif

/* Pack/unpack helper macros for SlotUiExt.ui_flags */
#define AMB_UIF_GET_U(f)       ((f) & 0xFFu)
#define AMB_UIF_GET_D(f)       (((f) >> 8) & 0xFFu)
#define AMB_UIF_GET_P(f)       (((f) >> 16) & 0xFFu)
#define AMB_UIF_GET_ACT(f)     (((f) >> 24) & 0x0Fu)
#define AMB_UIF_PREV_TOOLS     (1u << 28)
#define AMB_UIF_COMBO_LATCH    (1u << 29)

/* Micro-animation runtime state stored 64 B aligned immediately after the AMBA v2 cache
 * (zero writable .data/.bss, zero SlotUiExt ABI changes, strict ARMv7 SCTLR.A=1 aligned). */
#define AMB_ANIM_MAGIC         0x4D494E41u /* "ANIM" */
#define AMB_ANIM_NONE          0u
#define AMB_ANIM_FOCUS_MAIN    1u
#define AMB_ANIM_FOCUS_TOOLS   2u
#define AMB_ANIM_FOCUS_CFG     3u
#define AMB_ANIM_SWITCH_CFG    4u
#define AMB_ANIM_MODAL_IN      5u
#define AMB_ANIM_MODAL_BTN     6u
#define AMB_ANIM_PAGE_X        7u

#define AMB_SCRATCH_MAX_H      240u  /* 1088 * 240 * 4 = 1,044,480 B (~1.0 MiB local strip) */
#define AMB_ANIM_LEAD_MS       6u    /* immediate launch kick without skipping early frames */
#define AMB_ANIM_DUR_FOCUS_MS  180u  /* smooth ~11-frame @60Hz list focus glide */
#define AMB_ANIM_DUR_SW_MS     168u  /* smooth ~10-frame @60Hz iOS switch glide */
#define AMB_ANIM_DUR_MODAL_MS  195u  /* smooth ~12-frame @60Hz modal bloom-in */
#define AMB_ANIM_DUR_PAGE_MS   220u  /* smooth ~13-frame @60Hz Push/Pop page slide */

typedef struct {
    uint32_t  magic;
    uint32_t  kind;
    uint32_t  start_ms;
    uint32_t  last_ms;
    uint32_t  dur_ms;
    int32_t   from_y;
    int32_t   to_y;
    int32_t   cur_y;
    uint32_t  from_idx;
    uint32_t  to_idx;
    uint32_t  extra;
    uint32_t  cross_card;
    uint32_t *scratch_fb;
    uint32_t  scratch_h;
    uint32_t  scratch_stride;
    uint32_t  scratch_tried;
    /* Cached Android A/B bootloader_control (misc@0x800 BCAB) state. */
    uint32_t  ab_state;      /* 0=unloaded, 1=valid, 2=invalid */
    uint32_t  ab_slot_b;     /* active slot_suffix is 'b' */
    uint32_t  ab_tries;      /* active slot tries_remaining (0..7) */
} AmbAnimRt;

typedef struct {
    const L1ApiTable  *api;
    const SlotUiExt   *ext;
    AblFb              fb;
    const uint8_t     *amba;
    uint32_t           amba_len;
    uint32_t           sprite_count;
    uint32_t           sprite_tbl_off;
    uint32_t           font_count;
    uint32_t           font_tbl_off;
    uint32_t           giant_a_off;
    uint32_t           giant_b_off;
    uint32_t           lut_off;
    volatile uint32_t *off_buf;
    int32_t            off_y0;
    int32_t            off_y1;
} AmbCtx;

/* Scale a fixed Y anchor/pitch by the panel's vertical layout factor. */
static inline int32_t amb_vs(const AmbCtx *c, int32_t y) {
#if SLOT_UI_VSCALE
    return (int32_t)(((uint32_t)y * c->fb.vs_q8) >> 8);
#else
    (void)c;
    return y;
#endif
}

/* ---- Strict-alignment-safe little-endian readers & software divides (no libgcc) ---- */
static inline uint16_t amb_le16(const uint8_t *p) {
    return (uint16_t)((uint32_t)p[0] | ((uint32_t)p[1] << 8));
}

static inline int16_t amb_sle16(const uint8_t *p) {
    return (int16_t)amb_le16(p);
}

static inline uint32_t amb_le32(const uint8_t *p) {
    return ((uint32_t)p[0]) |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static inline void amb_put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static inline uint32_t amb_udiv32(uint32_t n, uint32_t d) {
    return (d == 0u) ? 0u : (n / d);
}

static uint32_t amb_umod32(uint32_t n, uint32_t d) {
    if (d == 0u) {
        return 0u;
    }
    uint32_t q = amb_udiv32(n, d);
    return n - q * d;
}

static char *amb_append_u32(char *dst, uint32_t v) {
    char tmp[12];
    uint32_t n = 0u;
    if (v == 0u) {
        *dst++ = '0';
        *dst = '\0';
        return dst;
    }
    while (v > 0u && n < 10u) {
        uint32_t q = amb_udiv32(v, 10u);
        tmp[n++] = (char)('0' + (v - q * 10u));
        v = q;
    }
    while (n > 0u) {
        *dst++ = tmp[--n];
    }
    *dst = '\0';
    return dst;
}

static int amb_ext_valid(const SlotUiExt *ext) {
    return (ext != NULL &&
            ext->ext_magic == LK_SLOT_EXT_UI_MAGIC &&
            ext->size >= (uint32_t)sizeof(SlotUiExt)) ? 1 : 0;
}

/* ---- Fail-closed AMBA v2 loader & CRC32 verifier (caches in ext->asset_cache) ---- */
static int amb_ensure_assets(const L1ApiTable *api, SlotUiExt *ext) {
    if (!api || !amb_ext_valid(ext)) {
        return 0;
    }
    if (ext->asset_state == 1u && ext->asset_cache != NULL && ext->asset_cache_len >= 64u) {
        return 1;
    }
    if (ext->asset_state == 2u) {
        return 0;
    }
    if (!ext->asset_part || !api->bio_open || !api->bio_read || !api->bio_close || !api->memalign) {
        ext->asset_state = 0x22u; /* diag stage */
        return 0;
    }

    void *h = api->bio_open(ext->asset_part);
    if (!h) {
        ext->asset_state = 0x23u; /* diag stage */
        return 0;
    }

    uint8_t hdr[16];
    intptr_t rd = api->bio_read(h, hdr, (int64_t)ext->asset_off, sizeof(hdr));
    if (rd != (intptr_t)sizeof(hdr)) {
        api->bio_close(h);
        ext->asset_state = 0x24u; /* diag stage */
        return 0;
    }

    uint32_t magic   = amb_le32(hdr + 0u);
    uint32_t ver     = amb_le32(hdr + 4u);
    uint32_t raw_len = amb_le32(hdr + 8u);
    uint32_t exp_crc = amb_le32(hdr + 12u);
    if (magic != AMB_AMBA_MAGIC || ver != AMB_AMBA_VER ||
        raw_len < 64u || raw_len > AMB_AMBA_MAX_LEN) {
        api->bio_close(h);
        ext->asset_state = 0x25u; /* diag stage */
        return 0;
    }

    uint32_t rt_off = (raw_len + 63u) & ~63u;
    size_t alloc_len = (size_t)rt_off + sizeof(AmbAnimRt);
    /* LK's memalign (bin 0x317F0 / VA 0x460317F0) rejects a non-power-of-two request
     * size: its first check is "((size - 1) & size) == 0" and it returns without
     * carving anything otherwise. The AMBA pack is 0x89A94 B, so asking for
     * rt_off + sizeof(AmbAnimRt) silently returned NULL and ambient fell back to
     * Classic. Round the request up to a power of two (1 MiB here). */
    size_t alloc_req = 64u;
    while (alloc_req < alloc_len && alloc_req < (size_t)0x4000000u) {
        alloc_req <<= 1u;
    }
    uint8_t *buf = NULL;
    if (ext->asset_cache != NULL && ext->asset_cache_len == raw_len) {
        buf = (uint8_t *)ext->asset_cache;
    } else {
        buf = (uint8_t *)api->memalign(4096u, alloc_req);
    }
    if (!buf) {
        api->bio_close(h);
        ext->asset_state = 0x26u; /* diag stage */
        return 0;
    }

    rd = api->bio_read(h, buf, (int64_t)ext->asset_off + 16, (size_t)raw_len);
    api->bio_close(h);
    if (rd != (intptr_t)raw_len) {
        ext->asset_state = 0x27u; /* diag stage */
        return 0;
    }

    if (abl_crc32_ieee(buf, raw_len) != exp_crc) {
        ext->asset_state = 0x28u; /* diag stage */
        return 0;
    }

    /* Basic directory sanity check so malformed packs cannot read out-of-bounds */
    uint32_t sp_cnt = amb_le32(buf + 0x00u);
    uint32_t sp_tbl = amb_le32(buf + 0x04u);
    uint32_t fn_cnt = amb_le32(buf + 0x08u);
    uint32_t fn_tbl = amb_le32(buf + 0x0Cu);
    uint32_t lut_o  = amb_le32(buf + 0x18u);
    if (sp_cnt < 38u || fn_cnt < 8u ||
        sp_tbl + sp_cnt * 4u > raw_len ||
        fn_tbl + fn_cnt * 4u > raw_len ||
        lut_o + 512u > raw_len) {
        ext->asset_state = 0x29u; /* diag stage */
        return 0;
    }

    AmbAnimRt *rt = (AmbAnimRt *)(buf + rt_off);
    uint8_t *rt_bytes = (uint8_t *)rt;
    for (size_t i = 0u; i < sizeof(AmbAnimRt); i++) {
        rt_bytes[i] = 0u;
    }
    rt->magic = AMB_ANIM_MAGIC;

    ext->asset_cache = buf;
    ext->asset_cache_len = raw_len;
    ext->asset_state = 1u;
    return 1;
}

static AmbAnimRt *amb_get_rt(const SlotUiExt *ext) {
    if (!amb_ext_valid(ext) || ext->asset_state != 1u || !ext->asset_cache || ext->asset_cache_len < 64u) {
        return NULL;
    }
    uint32_t rt_off = (ext->asset_cache_len + 63u) & ~63u;
    AmbAnimRt *rt = (AmbAnimRt *)((uint8_t *)ext->asset_cache + rt_off);
    return (rt->magic == AMB_ANIM_MAGIC) ? rt : NULL;
}

#if SLOT_AB_UI
/* Read and validate Android A/B bootloader_control from misc@0x800.
 * Layout used by the MTK bootloader: slot_suffix[4] @0, "BCAB" magic @4,
 * slot metadata bytes @0x0C (A) / @0x0E (B), IEEE CRC32 over [0,28) @0x1C. */
static int amb_ab_read_misc(const L1ApiTable *api, uint8_t *buf) {
    if (!api || !buf || !api->bio_open || !api->bio_read || !api->bio_close) {
        return 0;
    }
    void *h = api->bio_open("misc");
    if (!h) {
        return 0;
    }
    intptr_t rd = api->bio_read(h, buf, 0x800, 32);
    api->bio_close(h);
    if (rd != (intptr_t)32) {
        return 0;
    }
    if (amb_le32(buf + 4) != 0x42414342u ||
        amb_le32(buf + 28) != abl_crc32_ieee(buf, 28u)) {
        return 0;
    }
    return (buf[1] == 'a' || buf[1] == 'b') ? 1 : 0;
}

static void amb_ab_cache(const SlotUiExt *ext, const uint8_t *buf) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt) {
        return;
    }
    if (!buf) {
        rt->ab_state = 2u;
        rt->ab_slot_b = 0u;
        rt->ab_tries = 7u;
        return;
    }
    rt->ab_state = 1u;
    rt->ab_slot_b = (buf[1] == 'b') ? 1u : 0u;
    rt->ab_tries = ((uint32_t)buf[rt->ab_slot_b ? 0x0E : 0x0C] >> 4) & 7u;
}

static void amb_ab_ensure(const L1ApiTable *api, const SlotUiExt *ext) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt || rt->ab_state != 0u) {
        return;
    }
    amb_ab_cache(ext, NULL);
    uint8_t buf[32];
    if (amb_ab_read_misc(api, buf)) {
        amb_ab_cache(ext, buf);
    }
}

static uint32_t amb_ab_tries(const AmbCtx *c) {
    if (c && c->ext) {
        amb_ab_ensure(c->api, c->ext);
        AmbAnimRt *rt = amb_get_rt(c->ext);
        if (rt && rt->ab_state == 1u) {
            return rt->ab_tries;
        }
    }
    return 7u;
}

static uint32_t amb_ab_slot_b(const AmbCtx *c) {
    if (c && c->ext) {
        amb_ab_ensure(c->api, c->ext);
        AmbAnimRt *rt = amb_get_rt(c->ext);
        if (rt && rt->ab_state == 1u) {
            return rt->ab_slot_b;
        }
    }
    return 0u;
}

static uint32_t amb_ab_write_misc(const L1ApiTable *api, const SlotUiExt *ext, uint8_t *buf) {
    if (!api || !buf || !api->bio_open || !api->bio_write || !api->bio_close) {
        return 0u;
    }
    amb_put_le32(buf + 28, abl_crc32_ieee(buf, 28u));
    void *h = api->bio_open("misc");
    if (!h) {
        return 0u;
    }
    intptr_t wr = api->bio_write(h, buf, 0x800, 32);
    api->bio_close(h);
    if (wr != (intptr_t)32) {
        return 0u;
    }
    amb_ab_cache(ext, buf);
    return 1u;
}

static uint32_t amb_ab_reset_retries(const L1ApiTable *api, const SlotUiExt *ext) {
    uint8_t buf[32];
    if (!amb_ab_read_misc(api, buf)) {
        return 0u;
    }
    buf[0x0C] = (uint8_t)(buf[0x0C] | 0x70u);
    buf[0x0E] = (uint8_t)(buf[0x0E] | 0x70u);
    if (!amb_ab_write_misc(api, ext, buf)) {
        return 0u;
    }
    if (api->info) {
        api->info("TOOL:RETRY_RESET_OK");
    }
    return 1u;
}

static uint32_t amb_ab_switch_slot(const L1ApiTable *api, const SlotUiExt *ext) {
    uint8_t buf[32];
    if (!amb_ab_read_misc(api, buf)) {
        return 0u;
    }
    if (buf[1] == 'b') {
        buf[1] = 'a';
        buf[0x0C] = 0x7Fu;
        buf[0x0E] = 0x7Eu;
    } else {
        buf[1] = 'b';
        buf[0x0C] = 0x7Eu;
        buf[0x0E] = 0x7Fu;
    }
    if (!amb_ab_write_misc(api, ext, buf)) {
        return 0u;
    }
    if (api->info) {
        api->info("TOOL:SLOT_SWITCH_OK");
    }
    return 1u;
}
#else
static inline uint32_t amb_ab_tries(const AmbCtx *c) {
    (void)c;
    return 7u;
}

static inline uint32_t amb_ab_slot_b(const AmbCtx *c) {
    (void)c;
    return 0u;
}
#endif

static void amb_anim_cancel_ext(const SlotUiExt *ext) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (rt) {
        rt->kind = AMB_ANIM_NONE;
    }
}

/* Cubic ease-out in Q8 (t_q8 in 0..256 -> 0..256): 1 - (1 - u)^3 */
static inline uint32_t amb_ease_out_q8(uint32_t t_q8) {
    if (t_q8 >= 256u) {
        return 256u;
    }
    uint32_t inv = 256u - t_q8;
    uint32_t inv3 = (inv * inv * inv + 32768u) >> 16;
    return (inv3 >= 256u) ? 0u : (256u - inv3);
}

static uint32_t *amb_ensure_scratch(const AmbCtx *c, AmbAnimRt *rt, uint32_t *out_h) {
    if (!c || !rt || !c->api || c->fb.stride == 0u || c->fb.stride > 2048u) {
        if (out_h) *out_h = 0u;
        return NULL;
    }
    if (rt->scratch_fb && rt->scratch_stride == c->fb.stride && rt->scratch_h > 0u) {
        if (out_h) *out_h = rt->scratch_h;
        return rt->scratch_fb;
    }
    if (rt->scratch_tried || !c->api->memalign) {
        if (out_h) *out_h = 0u;
        return NULL;
    }
    rt->scratch_tried = 1u;
    uint32_t sh = AMB_SCRATCH_MAX_H;
    size_t bytes = (size_t)c->fb.stride * (size_t)sh * sizeof(uint32_t);
    uint32_t *p = (uint32_t *)c->api->memalign(64u, bytes);
    if (!p) {
        rt->scratch_fb = NULL;
        rt->scratch_h = 0u;
        if (out_h) *out_h = 0u;
        return NULL;
    }
    rt->scratch_fb = p;
    rt->scratch_h = sh;
    rt->scratch_stride = c->fb.stride;
    if (out_h) *out_h = sh;
    return p;
}

static __attribute__((noinline)) void amb_strip_blit(const AmbCtx *c, uint32_t *scratch,
                                                     int32_t x0, int32_t x1,
                                                     int32_t sy0, int32_t sy1, int to_fb) {
    if (!scratch || x0 >= x1 || sy0 >= sy1) {
        return;
    }
    for (int32_t py = sy0; py < sy1; py++) {
        volatile uint32_t *fb_row = c->fb.fb + (size_t)py * (size_t)c->fb.stride;
        uint32_t *sc_row = scratch + (size_t)(py - sy0) * (size_t)c->fb.stride;
        if (to_fb) {
            for (int32_t px = x0; px < x1; px++) fb_row[px] = sc_row[px];
        } else {
            for (int32_t px = x0; px < x1; px++) sc_row[px] = fb_row[px];
        }
    }
}

/* Write-only horizontal-shift strip blit for Push (dx > 0) / Pop (dx < 0) page transitions.
 * Monotonically shrinking |dx| glides the incoming page over the dimmed previous page with
 * a crisp 2 px sheet edge and zero framebuffer readback. */
static __attribute__((noinline)) void amb_strip_blit_shift(const AmbCtx *c, const uint32_t *scratch,
                                                           int32_t sy0, int32_t sy1, int32_t dx) {
    int32_t w = (int32_t)c->fb.w;
    if (!scratch || sy0 >= sy1 || w <= 4) return;
    if (dx >= w || dx <= -w) return;
    for (int32_t py = sy0; py < sy1; py++) {
        volatile uint32_t *fb_row = c->fb.fb + (size_t)py * (size_t)c->fb.stride;
        const uint32_t *sc_row = scratch + (size_t)(py - sy0) * (size_t)c->fb.stride;
        if (dx > 0) {
            int32_t n = w - dx;
            fb_row[dx] = 0xFF324A72u;
            if (n > 1) fb_row[dx + 1] = 0xFF1A2840u;
            for (int32_t i = 2; i < n; i++) fb_row[dx + i] = sc_row[i];
        } else if (dx < 0) {
            int32_t s = -dx;
            int32_t n = w - s;
            for (int32_t i = 0; i < n - 2; i++) fb_row[i] = sc_row[s + i];
            if (n >= 2) fb_row[n - 2] = 0xFF1A2840u;
            if (n >= 1) fb_row[n - 1] = 0xFF324A72u;
        } else {
            for (int32_t i = 0; i < w; i++) fb_row[i] = sc_row[i];
        }
    }
}

static inline volatile uint32_t *amb_row_ptr(const AmbCtx *c, int32_t py) {
    if (c->off_buf != NULL) {
        if (py < c->off_y0 || py >= c->off_y1) {
            return NULL;
        }
        return c->off_buf + (size_t)(py - c->off_y0) * (size_t)c->fb.stride;
    }
    return c->fb.fb + (size_t)py * (size_t)c->fb.stride;
}

static int amb_init_ctx(const L1ApiTable *api, const SlotUiExt *ext, AmbCtx *ctx) {
    if (!api || !amb_ext_valid(ext) || ext->asset_state != 1u || !ext->asset_cache) {
        return 0;
    }
    if (!abl_resolve_fb(api, &ctx->fb)) {
        return 0;
    }
    const uint8_t *a = (const uint8_t *)ext->asset_cache;
    ctx->api            = api;
    ctx->ext            = ext;
    ctx->amba           = a;
    ctx->amba_len       = ext->asset_cache_len;
    ctx->sprite_count   = amb_le32(a + 0x00u);
    ctx->sprite_tbl_off = amb_le32(a + 0x04u);
    ctx->font_count     = amb_le32(a + 0x08u);
    ctx->font_tbl_off   = amb_le32(a + 0x0Cu);
    ctx->giant_a_off    = amb_le32(a + 0x10u);
    ctx->giant_b_off    = amb_le32(a + 0x14u);
    ctx->lut_off        = amb_le32(a + 0x18u);
    ctx->off_buf        = NULL;
    ctx->off_y0         = 0;
    ctx->off_y1         = 0;
    return 1;
}

