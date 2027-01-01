/* ---- Compact Unified Local-Region Micro-Animation Engine ---- */
typedef struct {
    int32_t  x;
    int32_t  rw;
    int32_t  base_y;
    int32_t  row_step;
    int32_t  pill_dy;
    int32_t  pill_h;
    int32_t  pill_r;
    int32_t  div_x;
    int32_t  div_w;
    uint32_t inv_step_q16;
    uint32_t first_r;
    uint32_t last_r;
    uint32_t bg_col;
    uint32_t div_col;
    uint32_t g_l;
    uint32_t g_r;
    uint32_t g_stroke;
} AmbListSpec;

static inline int32_t amb_lerp_i32_q8(int32_t a, int32_t b, uint32_t q8) {
    int32_t d = b - a;
    if (d >= 0) {
        return a + (int32_t)(((uint32_t)d * q8 + 128u) >> 8);
    }
    return a - (int32_t)(((uint32_t)(-d) * q8 + 128u) >> 8);
}

static inline int32_t amb_main_pill_y(const AmbCtx *c, uint32_t i) {
    return amb_vs(c, 528) + (int32_t)(i * (uint32_t)amb_vs(c, 212));
}
static inline int32_t amb_tools_pill_y(const AmbCtx *c, uint32_t i) {
    return amb_vs(c, 374) + (int32_t)(i * (uint32_t)amb_vs(c, 204));
}
static inline uint32_t amb_cfg_card_of(uint32_t row) {
    return (row == 0u) ? 0u : ((row <= 4u) ? 1u : 2u);
}
static inline int32_t amb_cfg_row_y0(const AmbCtx *c, uint32_t row) {
    if (row == 0u) return amb_vs(c, 332);
    uint32_t idx = row - 1u;
    int32_t step = amb_vs(c, 146);
    return (idx < 4u) ? (amb_vs(c, 530) + (int32_t)(idx * (uint32_t)step))
                      : (amb_vs(c, 1214) + (int32_t)((idx - 4u) * (uint32_t)step));
}
static inline int32_t amb_cfg_pill_y(const AmbCtx *c, uint32_t row) {
    return (row == 0u) ? amb_vs(c, 332) : (amb_cfg_row_y0(c, row) + amb_vs(c, 6));
}
static inline int32_t amb_cfg_row_clear_h(const AmbCtx *c, uint32_t row) {
    if (row == 0u) return amb_vs(c, 92);
    uint32_t idx = row - 1u;
    return amb_vs(c, (idx < ((idx < 4u) ? 3u : 7u)) ? 148 : 146);
}

static __attribute__((noinline)) void amb_draw_icon_box(const AmbCtx *c, int32_t x, int32_t y,
                                                        int32_t sz, int32_t r, uint32_t dark_col,
                                                        uint32_t af, uint32_t as, uint32_t wt) {
    if (wt < 255u) {
        amb_fill_rrect_a(c, x, y, sz, sz, r, dark_col, 255u - wt);
    }
    if (wt > 0u) {
        amb_fill_rrect_a(c, x, y, sz, sz, r, 0xFFFFFFFFu, (af * wt + 128u) >> 8);
        amb_stroke_rrect_a(c, x, y, sz, sz, r, 0xFFFFFFFFu, (as * wt + 128u) >> 8, 2);
    }
}

static __attribute__((noinline)) void amb_fill_list_spec(const AmbCtx *c, uint32_t kind,
                                                         uint32_t row, int is_crash,
                                                         AmbListSpec *sp) {
    sp->bg_col   = 0xFF0F141Fu;
    sp->div_col  = 0xFF1C2434u;
    sp->g_l      = 0xFF2272FFu;
    sp->g_r      = 0xFF144AC6u;
    sp->g_stroke = 0xFF60A6FFu;
    if (kind == AMB_ANIM_FOCUS_MAIN) {
        sp->x = 72; sp->rw = (int32_t)c->fb.w - 144;
        sp->base_y = amb_vs(c, 518); sp->row_step = amb_vs(c, 212);
        sp->pill_dy = amb_vs(c, 10); sp->pill_h = amb_vs(c, 192); sp->pill_r = 30;
        sp->div_x = 270; sp->div_w = (int32_t)c->fb.w - 362;
        sp->inv_step_q16 = 79092u; sp->first_r = 0u; sp->last_r = 4u;
        if (is_crash) {
            sp->bg_col = 0xFF141015u; sp->div_col = 0xFF2E1E26u;
            sp->g_l = 0xFFC43836u; sp->g_r = 0xFF8A1E26u; sp->g_stroke = 0xFFFF7C76u;
        }
    } else if (kind == AMB_ANIM_FOCUS_TOOLS) {
        sp->x = 72; sp->rw = (int32_t)c->fb.w - 144;
        sp->base_y = amb_vs(c, 364); sp->row_step = amb_vs(c, 204);
        sp->pill_dy = amb_vs(c, 10); sp->pill_h = amb_vs(c, 184); sp->pill_r = 28;
        sp->div_x = 256; sp->div_w = (int32_t)c->fb.w - 348;
        sp->inv_step_q16 = 82193u; sp->first_r = 0u; sp->last_r = 5u;
    } else {
        sp->x = 66; sp->rw = (int32_t)c->fb.w - 132;
        sp->div_x = 192; sp->div_w = (int32_t)c->fb.w - 278;
        sp->inv_step_q16 = 114845u; sp->pill_r = 24;
        if (row == 0u) {
            sp->base_y = amb_vs(c, 332); sp->row_step = amb_vs(c, 92);
            sp->pill_dy = 0; sp->pill_h = amb_vs(c, 92);
            sp->first_r = 0u; sp->last_r = 0u;
        } else if (row <= 4u) {
            sp->base_y = amb_vs(c, 530); sp->row_step = amb_vs(c, 146);
            sp->pill_dy = amb_vs(c, 6); sp->pill_h = amb_vs(c, 134);
            sp->first_r = 1u; sp->last_r = 4u;
        } else {
            sp->base_y = amb_vs(c, 1214); sp->row_step = amb_vs(c, 146);
            sp->pill_dy = amb_vs(c, 6); sp->pill_h = amb_vs(c, 134);
            sp->first_r = 5u; sp->last_r = 8u;
        }
    }
}

static __attribute__((noinline)) void amb_draw_list_row_fg(const AmbCtx *c, uint32_t kind, uint32_t r,
                                                           uint32_t pflags, int is_crash,
                                                           uint32_t wt, uint32_t sw_q8, int use_sw) {
    if (kind == AMB_ANIM_FOCUS_MAIN) {
        int32_t cy = amb_main_pill_y(c, r) + amb_vs(c, 96);
        amb_draw_icon_box(c, 104, cy - 64, 128, 30, is_crash ? 0xFF211920u : 0xFF182030u, 44u, 96u, wt);
        amb_blit_sprite(c, AMB_SP_ANDROID_92 + r, 168, cy);
        amb_draw_text_vc(c, amb_main_label(r), 270, cy, AMB_FN_MENU_46B,
                         amb_lerp_rgb_q8(0xFFEAF0FAu, 0xFFFFFFFFu, wt));
        amb_draw_chevron(c, (int32_t)c->fb.w - 108, cy, 14, amb_lerp_rgb_q8(0xFF566680u, 0xFFFFFFFFu, wt));
        return;
    }
    if (kind == AMB_ANIM_FOCUS_TOOLS) {
        int32_t cy = amb_tools_pill_y(c, r) + amb_vs(c, 92);
        amb_draw_icon_box(c, 102, cy - 59, 118, 28, 0xFF182030u, 48u, 102u, wt);
        amb_blit_sprite(c, AMB_SP_LAYERS_84 + r, 161, cy);
        amb_draw_text_vc(c, amb_tools_label(r), 256, cy, AMB_FN_MENU_46B,
                         amb_lerp_rgb_q8(0xFFEAF0FAu, 0xFFFFFFFFu, wt));
#if SLOT_AB_UI
        if (r == 0u) amb_draw_tools_pill(c, cy, amb_ab_slot_b(c) ? "B \xE2\x86\x92 A" : "A \xE2\x86\x92 B");
#else
        if (r == 0u) amb_draw_tools_pill(c, cy, "A \xE2\x86\x92 B");
#endif
        else if (r == 1u || r == 2u) amb_draw_chevron(c, (int32_t)c->fb.w - 108, cy, 13,
                                                      amb_lerp_rgb_q8(0xFF6C7C98u, 0xFFFFFFFFu, wt));
        else if (r == 3u) amb_draw_tools_pill(c, cy, "\xE6\xB7\xB1\xE7\xA9\xBA\xE6\x9E\x81\xE5\x85\x89");
        else if (r == 4u) {
#if SLOT_AB_UI
            char tr[12];
            char *tp = amb_append_u32(tr, amb_ab_tries(c));
            abl_buf_copy(tp, "/7");
            amb_draw_tools_pill(c, cy, tr);
#else
            amb_draw_tools_pill(c, cy, "7/7");
#endif
        }
        else amb_draw_text_right(c, "ESC", (int32_t)c->fb.w - 104, cy, AMB_FN_MONO_22B, 0xFF606E86u);
        return;
    }
    if (r == 0u) {
        int32_t cy = amb_vs(c, 378);
        int32_t by = cy - 34;
        amb_draw_icon_box(c, 90, by, 68, 20, 0xFF182030u, 48u, 102u, wt);
        amb_blit_sprite(c, AMB_SP_BACK_44, 124, cy);
        amb_draw_text_vc(c, "\xE8\xBF\x94\xE5\x9B\x9E\xE5\xB7\xA5\xE5\x85\xB7\xE4\xB8\x8E\xE8\xAE\xBE\xE7\xBD\xAE",
                         182, cy, AMB_FN_CFG_34B, amb_lerp_rgb_q8(0xFFE2EAF6u, 0xFFFFFFFFu, wt));
        amb_draw_text_right(c, "ESC", (int32_t)c->fb.w - 94, cy, AMB_FN_MONO_22B, 0xFF6C7C98u);
        return;
    }
    uint32_t idx = r - 1u;
    int32_t cy = amb_cfg_row_y0(c, r) + amb_vs(c, 73);
    int is_sel = (wt >= 128u) ? 1 : 0;
    amb_draw_icon_box(c, 90, cy - 39, 78, 20, 0xFF182030u, 48u, 102u, wt);
    amb_blit_sprite(c, amb_cfg_sprite(idx, is_sel), 129, cy);
    amb_draw_text_vc(c, amb_cfg_title(idx), 192, cy - 21, AMB_FN_CFG_34B,
                     amb_lerp_rgb_q8(0xFFEEF2FCu, 0xFFFFFFFFu, wt));
    amb_draw_text_vc(c, amb_cfg_desc(idx), 192, cy + 22, AMB_FN_DESC_22,
                     amb_lerp_rgb_q8(0xFF8A9AB4u, 0xFFD6E8FFu, wt));
    uint32_t q8 = use_sw ? sw_q8 : (amb_cfg_is_on(idx, pflags) ? 256u : 0u);
    amb_draw_ios_switch_q8(c, (int32_t)c->fb.w - 90, cy, q8, is_sel);
}

static __attribute__((noinline)) void amb_draw_list_row(const AmbCtx *c, uint32_t kind, uint32_t r,
                                                        uint32_t sel, uint32_t pflags, int is_crash,
                                                        int clear_bg, uint32_t wt, uint32_t sw_q8, int use_sw) {
    AmbListSpec sp;
    amb_fill_list_spec(c, kind, r, is_crash, &sp);
    if (r < sp.first_r || r > sp.last_r) return;
    int32_t ry0 = sp.base_y + (int32_t)((r - sp.first_r) * (uint32_t)sp.row_step);
    int32_t rh = sp.row_step + ((r < sp.last_r) ? 2 : 0);
    if (clear_bg) {
        amb_fill_rect(c, sp.x, ry0, sp.rw, rh, sp.bg_col);
        if (r > sp.first_r && r != sel && (r - 1u) != sel) {
            amb_fill_rect(c, sp.div_x, ry0, sp.div_w, 2, sp.div_col);
        }
    }
    if (wt > 0u) {
        amb_grad_rrect_h_a(c, sp.x, ry0 + sp.pill_dy, sp.rw, sp.pill_h, sp.pill_r,
                           sp.g_l, sp.g_r, wt);
        amb_stroke_rrect_a(c, sp.x, ry0 + sp.pill_dy, sp.rw, sp.pill_h, sp.pill_r,
                           sp.g_stroke, wt, 2);
    }
    amb_draw_list_row_fg(c, kind, r, pflags, is_crash, wt, sw_q8, use_sw);
    if (r < sp.last_r && r != sel && (r + 1u) != sel) {
        amb_fill_rect(c, sp.div_x, ry0 + sp.row_step, sp.div_w, 2, sp.div_col);
    }
}

static __attribute__((noinline)) void amb_strip_begin(AmbCtx *c, uint32_t *scratch, uint32_t sh,
                                                      int32_t x0, int32_t rw, int32_t y0, int32_t y1,
                                                      int read_fb) {
    if (scratch && sh >= (uint32_t)(y1 - y0)) {
        if (read_fb) {
            amb_strip_blit(c, scratch, x0, x0 + rw, y0, y1, 0);
        }
        c->off_buf = scratch; c->off_y0 = y0; c->off_y1 = y1;
    }
}

static __attribute__((noinline)) void amb_strip_end(AmbCtx *c, uint32_t *scratch,
                                                    int32_t x0, int32_t rw, int32_t y0, int32_t y1) {
    if (c->off_buf) {
        amb_strip_blit(c, scratch, x0, x0 + rw, y0, y1, 1);
        c->off_buf = NULL;
    }
}

static __attribute__((noinline)) void amb_render_list_focus_step(AmbCtx *c, AmbAnimRt *rt,
                                                                 const UiState *ui,
                                                                 uint32_t p_q8, int skip_flush) {
    int is_crash = (rt->extra & 1u) ? 1 : 0;
    uint32_t pflags = ui ? ui->policy_flags : 0u;
    uint32_t sh = 0u;
    uint32_t *scratch = amb_ensure_scratch(c, rt, &sh);

    if (rt->cross_card) {
        uint32_t rows[2] = { rt->from_idx, rt->to_idx };
        uint32_t t = (p_q8 >= 256u) ? 255u : p_q8;
        uint32_t wts[2] = { 255u - t, t };
        for (uint32_t k = 0u; k < 2u; k++) {
            uint32_t r = rows[k];
            if (k == 1u && r == rows[0]) continue;
            AmbListSpec sp;
            amb_fill_list_spec(c, rt->kind, r, is_crash, &sp);
            if (r < sp.first_r || r > sp.last_r) continue;
            int32_t ry0 = sp.base_y + (int32_t)((r - sp.first_r) * (uint32_t)sp.row_step);
            int32_t rh = sp.row_step + ((r < sp.last_r) ? 2 : 0);
            amb_strip_begin(c, scratch, sh, sp.x, sp.rw, ry0, ry0 + rh, 0);
            amb_draw_list_row(c, rt->kind, r, rt->to_idx, pflags, is_crash, 1,
                              (p_q8 >= 256u) ? ((r == rt->to_idx) ? 255u : 0u) : wts[k], 0u, 0);
            amb_strip_end(c, scratch, sp.x, sp.rw, ry0, ry0 + rh);
            if (!skip_flush) {
                abl_flush_rect(c->api, (uint32_t)sp.x, (uint32_t)ry0, (uint32_t)sp.rw, (uint32_t)rh);
            }
        }
        if (p_q8 >= 256u) rt->cur_y = rt->to_y;
        return;
    }

    AmbListSpec sp;
    amb_fill_list_spec(c, rt->kind, rt->to_idx, is_crash, &sp);
    int32_t cur_y = (p_q8 >= 256u) ? rt->to_y : amb_lerp_i32_q8(rt->from_y, rt->to_y, p_q8);
    rt->cur_y = cur_y;

    int32_t y_lo = (rt->from_y < rt->to_y) ? rt->from_y : rt->to_y;
    int32_t y_hi = ((rt->from_y > rt->to_y) ? rt->from_y : rt->to_y) + sp.pill_h;
    uint32_t min_r = (rt->from_idx < rt->to_idx) ? rt->from_idx : rt->to_idx;
    uint32_t max_r = (rt->from_idx > rt->to_idx) ? rt->from_idx : rt->to_idx;
    for (uint32_t r = sp.first_r; r <= sp.last_r; r++) {
        int32_t r0 = sp.base_y + (int32_t)((r - sp.first_r) * (uint32_t)sp.row_step);
        if (r0 + sp.row_step > y_lo - sp.pill_dy && r0 < y_hi + sp.pill_dy) {
            if (r < min_r) min_r = r;
            if (r > max_r) max_r = r;
        }
    }
    if (min_r < sp.first_r) min_r = sp.first_r;
    if (max_r > sp.last_r)  max_r = sp.last_r;

    int32_t fy0 = sp.base_y + (int32_t)((min_r - sp.first_r) * (uint32_t)sp.row_step);
    int32_t fy1 = sp.base_y + (int32_t)((max_r - sp.first_r + 1u) * (uint32_t)sp.row_step) +
                  ((max_r < sp.last_r) ? 2 : 0);
    int32_t fh = fy1 - fy0;
    int32_t step_h = (scratch && sh > 0u) ? (int32_t)sh : fh;

    for (int32_t sy0 = fy0; sy0 < fy1; sy0 += step_h) {
        int32_t sy1 = (sy0 + step_h > fy1) ? fy1 : (sy0 + step_h);
        amb_strip_begin(c, scratch, sh, sp.x, sp.rw, sy0, sy1, 0);
        amb_fill_rect(c, sp.x, fy0, sp.rw, fh, sp.bg_col);
        for (uint32_t d = min_r; d <= max_r + 1u; d++) {
            if (d <= sp.first_r || d > sp.last_r) continue;
            int32_t dy = sp.base_y + (int32_t)((d - sp.first_r) * (uint32_t)sp.row_step);
            if (dy >= cur_y - sp.pill_dy && dy <= cur_y + sp.pill_h + sp.pill_dy) continue;
            amb_fill_rect(c, sp.div_x, dy, sp.div_w, 2, sp.div_col);
        }
        amb_grad_rrect_h(c, sp.x, cur_y, sp.rw, sp.pill_h, sp.pill_r, sp.g_l, sp.g_r);
        amb_stroke_rrect_a(c, sp.x, cur_y, sp.rw, sp.pill_h, sp.pill_r, sp.g_stroke, 255u, 2);
        for (uint32_t r = min_r; r <= max_r; r++) {
            int32_t py_row = sp.base_y + (int32_t)((r - sp.first_r) * (uint32_t)sp.row_step) + sp.pill_dy;
            int32_t dist = (cur_y >= py_row) ? (cur_y - py_row) : (py_row - cur_y);
            uint32_t wt = 0u;
            if (dist == 0) {
                wt = 255u;
            } else if (dist < sp.row_step) {
                wt = ((uint32_t)(sp.row_step - dist) * sp.inv_step_q16) >> 16;
                if (wt > 255u) wt = 255u;
            }
            amb_draw_list_row_fg(c, rt->kind, r, pflags, is_crash, wt, 0u, 0);
        }
        amb_strip_end(c, scratch, sp.x, sp.rw, sy0, sy1);
    }
    if (!skip_flush) {
        abl_flush_rect(c->api, (uint32_t)sp.x, (uint32_t)fy0, (uint32_t)sp.rw, (uint32_t)fh);
    }
}

static __attribute__((noinline)) void amb_render_cfg_switch_step(AmbCtx *c, AmbAnimRt *rt,
                                                                 const UiState *ui, const SlotUiExt *ext,
                                                                 uint32_t p_q8, int skip_flush) {
    uint32_t row = rt->to_idx;
    if (row == 0u || row >= AMB_CFG_ROW_COUNT) return;
    int32_t rw = (int32_t)c->fb.w - 132;
    int32_t ry0 = amb_cfg_row_y0(c, row);
    int32_t rh = amb_cfg_row_clear_h(c, row);
    uint32_t pflags = ui ? ui->policy_flags : 0u;
    uint32_t sel = ext ? ext->ui_sub_sel : row;
    int32_t on_q8_i = (p_q8 >= 256u) ? rt->to_y : amb_lerp_i32_q8(rt->from_y, rt->to_y, p_q8);
    if (on_q8_i < 0) on_q8_i = 0;
    if (on_q8_i > 256) on_q8_i = 256;
    rt->cur_y = on_q8_i;

    uint32_t sh = 0u;
    uint32_t *scratch = amb_ensure_scratch(c, rt, &sh);
    amb_strip_begin(c, scratch, sh, 66, rw, ry0, ry0 + rh, 0);
    amb_draw_list_row(c, AMB_ANIM_FOCUS_CFG, row, sel, pflags, 0, 1,
                      (row == sel) ? 255u : 0u, (uint32_t)on_q8_i, (p_q8 < 256u) ? 1 : 0);
    amb_strip_end(c, scratch, 66, rw, ry0, ry0 + rh);
    if (!skip_flush) {
        abl_flush_rect(c->api, 66u, (uint32_t)ry0, (uint32_t)rw, (uint32_t)rh);
    }
}

static __attribute__((noinline)) void amb_render_modal_in_step(AmbCtx *c, AmbAnimRt *rt,
                                                               const UiState *ui,
                                                               uint32_t p_q8, int skip_flush) {
    uint32_t inv = (p_q8 >= 256u) ? 0u : (256u - p_q8);
    int32_t dx = (int32_t)((40u * inv) >> 8);
    int32_t dy_top = (int32_t)((36u * inv) >> 8);
    int32_t dy_bot = (int32_t)((16u * inv) >> 8);
    int32_t cx0 = ((int32_t)(c->fb.w >> 1) - 376) + dx;
    int32_t cy0 = amb_vs(c, 920) + dy_top;
    int32_t cw = 752 - 2 * dx;
    int32_t ch = amb_vs(c, 520) - dy_top - dy_bot;

    uint32_t sh = 0u;
    uint32_t *scratch = amb_ensure_scratch(c, rt, &sh);
    int32_t step_h = (scratch && sh > 0u) ? (int32_t)sh : ch;

    for (int32_t sy0 = cy0; sy0 < cy0 + ch; sy0 += step_h) {
        int32_t sy1 = (sy0 + step_h > cy0 + ch) ? (cy0 + ch) : (sy0 + step_h);
        amb_strip_begin(c, scratch, sh, cx0, cw, sy0, sy1, 1);
        amb_draw_modal_card_step(c, rt->extra & 0x0Fu, ui ? ui->dlg_choice : 0u, p_q8);
        amb_strip_end(c, scratch, cx0, cw, sy0, sy1);
    }
    rt->cur_y = (int32_t)p_q8;
    if (!skip_flush) {
        abl_flush_rect(c->api, (uint32_t)cx0, (uint32_t)cy0, (uint32_t)cw, (uint32_t)ch);
    }
}

static __attribute__((noinline)) void amb_render_modal_btn_step(AmbCtx *c, AmbAnimRt *rt,
                                                                uint32_t p_q8, int skip_flush) {
    int32_t mx0 = (int32_t)(c->fb.w >> 1) - 376;
    int32_t rx0 = mx0 + 48;
    int32_t ry0 = amb_vs(c, 1090);
    int32_t rw = 656;
    int32_t rh = amb_vs(c, 214);

    int32_t pos_i = (p_q8 >= 256u) ? rt->to_y : amb_lerp_i32_q8(rt->from_y, rt->to_y, p_q8);
    if (pos_i < 0) pos_i = 0;
    if (pos_i > 256) pos_i = 256;
    rt->cur_y = pos_i;

    uint32_t sh = 0u;
    uint32_t *scratch = amb_ensure_scratch(c, rt, &sh);
    amb_strip_begin(c, scratch, sh, rx0, rw, ry0, ry0 + rh, 0);

    int32_t grad_y0 = amb_vs(c, 920);
    uint32_t inv_h_q16 = amb_udiv32(255u << 16, (uint32_t)amb_vs(c, 519));
    for (int32_t py = ry0; py < ry0 + rh; py++) {
        uint32_t gt = ((uint32_t)(py - grad_y0) * inv_h_q16) >> 16;
        if (gt > 255u) gt = 255u;
        uint32_t col = amb_lerp_rgb(0xFF182134u, 0xFF0E131Eu, gt);
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        for (int32_t px = rx0; px < rx0 + rw; px++) row[px] = col;
    }

    amb_draw_modal_btns_ex(c, mx0 + 52, amb_vs(c, 1094), 648, (uint32_t)pos_i, 255u);
    amb_strip_end(c, scratch, rx0, rw, ry0, ry0 + rh);
    if (!skip_flush) {
        abl_flush_rect(c->api, (uint32_t)rx0, (uint32_t)ry0, (uint32_t)rw, (uint32_t)rh);
    }
}

static __attribute__((noinline)) void amb_draw_page_raw(const AmbCtx *c, const UiState *ui,
                                                        const SlotUiExt *ext) {
    switch (ext->ui_screen) {
        case AMB_SCR_TOOLS:
            amb_draw_tools_screen(c, ui, ext->ui_sub_sel);
            break;
        case AMB_SCR_CONFIG:
            amb_draw_config_screen(c, ui, ext->ui_sub_sel);
            break;
        case AMB_SCR_CRASH:
            amb_draw_crash_screen(c, ui);
            break;
        case AMB_SCR_MODAL:
            amb_draw_modal_screen(c, ui, AMB_UIF_GET_ACT(ext->ui_flags),
                                  ui ? ui->dlg_choice : 0u,
                                  (ext->ui_flags & AMB_UIF_PREV_TOOLS) ? 1 : 0);
            break;
        default:
            amb_draw_main_screen(c, ui);
            break;
    }
}

static __attribute__((noinline)) void amb_render_page_x_step(AmbCtx *c, AmbAnimRt *rt,
                                                             const UiState *ui, const SlotUiExt *ext,
                                                             uint32_t p_q8, int skip_flush) {
    uint32_t sh = 0u;
    uint32_t *scratch = amb_ensure_scratch(c, rt, &sh);
    int32_t dx = (p_q8 >= 256u) ? 0 : amb_lerp_i32_q8(rt->from_y, 0, p_q8);
    rt->cur_y = dx;
    if (p_q8 >= 256u || dx == 0 || !scratch || sh == 0u) {
        amb_draw_page_raw(c, ui, ext);
        if (!skip_flush) abl_flush(c->api, &c->fb);
        return;
    }
    int32_t cy0 = 128;
    int32_t cy1 = (int32_t)c->fb.h - 172;
    if (cy1 <= cy0) cy1 = (int32_t)c->fb.h;
    int32_t step_h = (int32_t)sh;
    for (int32_t sy0 = cy0; sy0 < cy1; sy0 += step_h) {
        int32_t sy1 = (sy0 + step_h > cy1) ? cy1 : (sy0 + step_h);
        amb_strip_begin(c, scratch, sh, 0, (int32_t)c->fb.w, sy0, sy1, 0);
        amb_draw_page_raw(c, ui, ext);
        c->off_buf = NULL;
        amb_strip_blit_shift(c, scratch, sy0, sy1, dx);
    }
    if (!skip_flush) {
        abl_flush_rect(c->api, 0u, (uint32_t)cy0, c->fb.w, (uint32_t)(cy1 - cy0));
    }
}

static __attribute__((noinline)) void amb_anim_draw_step(AmbCtx *c, AmbAnimRt *rt,
                                                         const UiState *ui, const SlotUiExt *ext,
                                                         uint32_t p_q8, int skip_flush) {
    if (rt->kind == AMB_ANIM_FOCUS_MAIN || rt->kind == AMB_ANIM_FOCUS_TOOLS || rt->kind == AMB_ANIM_FOCUS_CFG) {
        amb_render_list_focus_step(c, rt, ui, p_q8, skip_flush);
    } else if (rt->kind == AMB_ANIM_SWITCH_CFG) {
        amb_render_cfg_switch_step(c, rt, ui, ext, p_q8, skip_flush);
    } else if (rt->kind == AMB_ANIM_MODAL_IN) {
        amb_render_modal_in_step(c, rt, ui, p_q8, skip_flush);
    } else if (rt->kind == AMB_ANIM_MODAL_BTN) {
        amb_render_modal_btn_step(c, rt, p_q8, skip_flush);
    } else if (rt->kind == AMB_ANIM_PAGE_X) {
        amb_render_page_x_step(c, rt, ui, ext, p_q8, skip_flush);
    }
}

static void amb_anim_finish_if_running(AmbCtx *c, const SlotUiExt *ext, const UiState *ui) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt || rt->kind == AMB_ANIM_NONE) return;
    amb_anim_draw_step(c, rt, ui, ext, 256u, 0);
    rt->kind = AMB_ANIM_NONE;
}

static __attribute__((noinline)) void amb_anim_start(AmbCtx *c, const SlotUiExt *ext, const UiState *ui,
                                                     uint32_t kind, uint32_t from_idx, uint32_t to_idx,
                                                     int32_t from_y, int32_t to_y, uint32_t dur_ms,
                                                     uint32_t extra, uint32_t cross_card, int skip_flush) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt) {
        AmbAnimRt tmp;
        uint8_t *tb = (uint8_t *)&tmp;
        for (size_t i = 0u; i < sizeof(tmp); i++) tb[i] = 0u;
        tmp.magic = AMB_ANIM_MAGIC; tmp.kind = kind;
        tmp.from_idx = from_idx; tmp.to_idx = to_idx;
        tmp.from_y = from_y; tmp.to_y = to_y; tmp.cur_y = to_y;
        tmp.extra = extra; tmp.cross_card = cross_card; tmp.scratch_tried = 1u;
        amb_anim_draw_step(c, &tmp, ui, ext, 256u, skip_flush);
        return;
    }
    if (rt->kind != AMB_ANIM_NONE && (rt->kind != kind || rt->cross_card != cross_card)) {
        amb_anim_draw_step(c, rt, ui, ext, 256u, skip_flush);
    }
    rt->kind = kind; rt->from_idx = from_idx; rt->to_idx = to_idx;
    rt->from_y = from_y; rt->to_y = to_y; rt->cur_y = from_y;
    rt->dur_ms = dur_ms; rt->extra = extra; rt->cross_card = cross_card;

    if (!c->api || !c->api->current_time || dur_ms == 0u) {
        amb_anim_draw_step(c, rt, ui, ext, 256u, skip_flush);
        rt->kind = AMB_ANIM_NONE;
        return;
    }
    uint32_t now = c->api->current_time();
    rt->start_ms = now;
    rt->last_ms = now;

    uint32_t p0_q8 = amb_ease_out_q8(amb_udiv32(AMB_ANIM_LEAD_MS * 256u, dur_ms));
    amb_anim_draw_step(c, rt, ui, ext, p0_q8, skip_flush);
    if (p0_q8 >= 256u) rt->kind = AMB_ANIM_NONE;
}

static __attribute__((noinline)) void amb_anim_start_focus(AmbCtx *c, const SlotUiExt *ext, const UiState *ui,
                                                           uint32_t kind, uint32_t old_i, uint32_t new_i,
                                                           uint32_t extra) {
    uint32_t cross = 0u;
    int32_t old_y = 0, new_y = 0;
    if (kind == AMB_ANIM_FOCUS_MAIN) {
        cross = ((old_i == 0u && new_i == 4u) || (old_i == 4u && new_i == 0u)) ? 1u : 0u;
        old_y = amb_main_pill_y(c, old_i);
        new_y = amb_main_pill_y(c, new_i);
    } else if (kind == AMB_ANIM_FOCUS_TOOLS) {
        cross = ((old_i == 0u && new_i == 5u) || (old_i == 5u && new_i == 0u)) ? 1u : 0u;
        old_y = amb_tools_pill_y(c, old_i);
        new_y = amb_tools_pill_y(c, new_i);
    } else {
        cross = (amb_cfg_card_of(old_i) != amb_cfg_card_of(new_i)) ? 1u : 0u;
        old_y = amb_cfg_pill_y(c, old_i);
        new_y = amb_cfg_pill_y(c, new_i);
    }
    AmbAnimRt *rt = amb_get_rt(ext);
    int32_t fy = old_y;
    if (!cross && rt && rt->kind == kind && !rt->cross_card &&
        (kind != AMB_ANIM_FOCUS_CFG || amb_cfg_card_of(rt->to_idx) == amb_cfg_card_of(new_i))) {
        fy = rt->cur_y;
    }
    amb_anim_start(c, ext, ui, kind, old_i, new_i, fy, new_y, AMB_ANIM_DUR_FOCUS_MS, extra, cross, 0);
}

static __attribute__((noinline)) void amb_anim_start_page(AmbCtx *c, const SlotUiExt *ext,
                                                          const UiState *ui, int dir) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt || !c->api || !c->api->current_time) {
        amb_anim_cancel_ext(ext);
        amb_draw_page_raw(c, ui, ext);
        abl_flush(c->api, &c->fb);
        return;
    }
    /* Cancel any prior animation without drawing its old-page pixels onto the new screen */
    rt->kind = AMB_ANIM_NONE;
    int32_t cy1 = (int32_t)c->fb.h - 172;
    if (cy1 > 128) amb_dim_band(c, 128, cy1, 136u);
    amb_anim_start(c, ext, ui, AMB_ANIM_PAGE_X, 0u, ext ? ext->ui_screen : 0u,
                   (dir >= 0) ? 480 : -480, 0, AMB_ANIM_DUR_PAGE_MS,
                   (uint32_t)(ext ? ext->ui_screen : 0u), 0u, 0);
}

static __attribute__((noinline)) void amb_anim_step_now(AmbCtx *c, AmbAnimRt *rt,
                                                        const UiState *ui, const SlotUiExt *ext,
                                                        uint32_t now) {
    rt->last_ms = now;
    uint32_t elapsed = (now - rt->start_ms) + AMB_ANIM_LEAD_MS;
    uint32_t p_q8 = (rt->dur_ms == 0u || elapsed >= rt->dur_ms)
        ? 256u : amb_ease_out_q8(amb_udiv32(elapsed * 256u, rt->dur_ms));
    amb_anim_draw_step(c, rt, ui, ext, p_q8, 0);
    if (p_q8 >= 256u) rt->kind = AMB_ANIM_NONE;
}

static __attribute__((noinline)) int amb_anim_tick(AmbCtx *c, const SlotUiExt *ext, const UiState *ui) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt || rt->kind == AMB_ANIM_NONE) return 0;
    uint32_t k = rt->kind;
    uint32_t scr = ext ? ext->ui_screen : 0xFFu;
    int match = ((k == AMB_ANIM_FOCUS_MAIN && scr == AMB_SCR_MAIN) ||
                 (k == AMB_ANIM_FOCUS_TOOLS && scr == AMB_SCR_TOOLS) ||
                 ((k == AMB_ANIM_FOCUS_CFG || k == AMB_ANIM_SWITCH_CFG) && scr == AMB_SCR_CONFIG) ||
                 ((k == AMB_ANIM_MODAL_IN || k == AMB_ANIM_MODAL_BTN) && scr == AMB_SCR_MODAL) ||
                 (k == AMB_ANIM_PAGE_X && scr == rt->to_idx));
    if (!match) {
        rt->kind = AMB_ANIM_NONE;
        return 0;
    }
    uint32_t now = (c->api && c->api->current_time) ? c->api->current_time() : rt->last_ms;
    if (!c->api || !c->api->current_time || rt->dur_ms == 0u || now == rt->last_ms) {
        amb_anim_draw_step(c, rt, ui, ext, 256u, 0);
        rt->kind = AMB_ANIM_NONE;
        return 1;
    }
    amb_anim_step_now(c, rt, ui, ext, now);
    return 1;
}

/* Key-interruptible 60 FPS animation burst loop.
 * On real hardware, current_time() advances across disp_update() so the loop drives ~60 Hz
 * frames directly without returning to LK's 30 ms poll sleep, polling keys every frame so
 * rapid clicks interrupt immediately. In single-tick emulators with a frozen clock, cur_t ==
 * prev_t exits immediately so external tick-driven callers advance frame by frame. */
static __attribute__((noinline)) int amb_anim_burst(AmbCtx *c, const SlotUiExt *ext,
                                                    const UiState *ui,
                                                    uint32_t *io_vu, uint32_t *io_vd, uint32_t *io_pw) {
    AmbAnimRt *rt = amb_get_rt(ext);
    if (!rt || rt->kind == AMB_ANIM_NONE || !c->api || !c->api->current_time) return 0;
    uint32_t prev_t = rt->last_ms;
    uint32_t cur_t = c->api->current_time();
    if (cur_t == prev_t) return 0;
    for (uint32_t iter = 0u; iter < 32u && rt->kind != AMB_ANIM_NONE; iter++) {
        if (c->api->key_pressed) {
            uint32_t nvu = slot_key_vol_up(c->api);
            uint32_t nvd = slot_key_vol_down(c->api);
            uint32_t npw = slot_key_power(c->api);
            if ((nvu && nvd) || (nvu && !*io_vu) || (nvd && !*io_vd) || SLOT_KEY_PWR_EDGE(npw, *io_pw)) {
                return 1;
            }
            *io_vu = nvu; *io_vd = nvd; *io_pw = npw;
        }
        uint32_t spins = 0u;
        cur_t = c->api->current_time();
        while ((uint32_t)(cur_t - prev_t) < 16u && spins < 200000u) {
            cur_t = c->api->current_time();
            spins++;
        }
        if (cur_t == prev_t) break;
        prev_t = cur_t;
        amb_anim_step_now(c, rt, ui, ext, cur_t);
    }
    return 0;
}

static __attribute__((noinline)) void amb_redraw_page(const AmbCtx *c, const UiState *ui, const SlotUiExt *ext) {
    amb_anim_cancel_ext(ext);
    amb_draw_page_raw(c, ui, ext);
    abl_flush(c->api, &c->fb);
}

