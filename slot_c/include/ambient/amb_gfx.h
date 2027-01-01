/* ---- Core Pixel & Anti-Aliased Vector Primitives ---- */
static inline __attribute__((always_inline)) void amb_blend_px_hot(volatile uint32_t *dst, uint32_t fg, uint32_t a) {
    if (a == 0u) {
        return;
    }
    if (a >= 255u) {
        *dst = fg | 0xFF000000u;
        return;
    }
    uint32_t bg = *dst;
    uint32_t ia = 255u - a;
    uint32_t rb = (((fg & 0x00FF00FFu) * a + (bg & 0x00FF00FFu) * ia + 0x00800080u) >> 8) & 0x00FF00FFu;
    uint32_t g  = (((fg & 0x0000FF00u) * a + (bg & 0x0000FF00u) * ia + 0x00008000u) >> 8) & 0x0000FF00u;
    *dst = 0xFF000000u | rb | g;
}

static __attribute__((noinline)) void amb_blend_px(volatile uint32_t *dst, uint32_t fg, uint32_t a) {
    amb_blend_px_hot(dst, fg, a);
}

static inline __attribute__((always_inline)) void amb_add_px(volatile uint32_t *dst, uint32_t rgb, uint32_t a) {
    if (a == 0u) {
        return;
    }
    uint32_t bg = *dst;
    uint32_t b = (bg & 0xFFu) + (((rgb & 0xFFu) * a + 128u) >> 8);
    uint32_t g = ((bg >> 8) & 0xFFu) + ((((rgb >> 8) & 0xFFu) * a + 128u) >> 8);
    uint32_t r = ((bg >> 16) & 0xFFu) + ((((rgb >> 16) & 0xFFu) * a + 128u) >> 8);
    if (b > 255u) b = 255u;
    if (g > 255u) g = 255u;
    if (r > 255u) r = 255u;
    *dst = 0xFF000000u | (r << 16) | (g << 8) | b;
}

static inline uint32_t amb_lerp_rgb(uint32_t c0, uint32_t c1, uint32_t t) {
    uint32_t it = 255u - t;
    uint32_t rb = (((c1 & 0x00FF00FFu) * t + (c0 & 0x00FF00FFu) * it + 0x00800080u) >> 8) & 0x00FF00FFu;
    uint32_t g  = (((c1 & 0x0000FF00u) * t + (c0 & 0x0000FF00u) * it + 0x00008000u) >> 8) & 0x0000FF00u;
    return 0xFF000000u | rb | g;
}

static __attribute__((noinline)) uint32_t amb_lerp_rgb_q8(uint32_t c0, uint32_t c1, uint32_t q8) {
    if (q8 == 0u) return c0;
    if (q8 >= 255u) return c1;
    return amb_lerp_rgb(c0, c1, q8);
}

static void amb_fill_rect(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h, uint32_t col) {
    if (w <= 0 || h <= 0) {
        return;
    }
    int32_t x0 = (x < 0) ? 0 : x;
    int32_t y0 = (y < 0) ? 0 : y;
    int32_t x1 = x + w;
    int32_t y1 = y + h;
    if (x1 > (int32_t)c->fb.w) x1 = (int32_t)c->fb.w;
    if (y1 > (int32_t)c->fb.h) y1 = (int32_t)c->fb.h;
    if (x0 >= x1 || y0 >= y1) {
        return;
    }
    uint32_t pxcol = col | 0xFF000000u;
    for (int32_t py = y0; py < y1; py++) {
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        for (int32_t px = x0; px < x1; px++) {
            row[px] = pxcol;
        }
    }
}

static __attribute__((noinline)) void amb_dim_band(const AmbCtx *c, int32_t y0, int32_t y1, uint32_t factor) {
    if (y0 < 0) y0 = 0;
    if (y1 > (int32_t)c->fb.h) y1 = (int32_t)c->fb.h;
    for (int32_t py = y0; py < y1; py++) {
        volatile uint32_t *row = c->fb.fb + (size_t)py * (size_t)c->fb.stride;
        for (uint32_t px = 0u; px < c->fb.w; px++) {
            uint32_t bg = row[px];
            uint32_t rb = (((bg & 0x00FF00FFu) * factor) >> 8) & 0x00FF00FFu;
            uint32_t g  = (((bg & 0x0000FF00u) * factor) >> 8) & 0x0000FF00u;
            row[px] = 0xFF000000u | rb | g;
        }
    }
}

static inline void amb_dim_screen(const AmbCtx *c, uint32_t factor) {
    amb_dim_band(c, 0, (int32_t)c->fb.h, factor);
}

/* Smooth 1 px anti-aliased rounded-rectangle coverage (0..255), precomputed inv_4r avoids inner div */
static inline uint32_t amb_rrect_cov_fast(int32_t px, int32_t py,
                                          int32_t x0, int32_t y0, int32_t x1, int32_t y1,
                                          int32_t r, uint32_t inv_4r_q16) {
    if (r <= 0) {
        return 255u;
    }
    int32_t dx = 0;
    if (px < x0 + r) {
        dx = (x0 + r) - px;
    } else if (px > x1 - r - 1) {
        dx = px - (x1 - r - 1);
    } else {
        return 255u;
    }
    int32_t dy = 0;
    if (py < y0 + r) {
        dy = (y0 + r) - py;
    } else if (py > y1 - r - 1) {
        dy = py - (y1 - r - 1);
    } else {
        return 255u;
    }
    int32_t d2 = dx * dx + dy * dy;
    int32_t r_in = (r - 1) * (r - 1);
    if (d2 <= r_in) {
        return 255u;
    }
    int32_t r_out = (r + 1) * (r + 1);
    if (d2 >= r_out) {
        return 0u;
    }
    uint32_t cov = ((uint32_t)(r_out - d2) * inv_4r_q16) >> 16;
    return (cov > 255u) ? 255u : cov;
}

static uint32_t amb_inv_4r_q16(int32_t r) {
    if (r <= 0) {
        return 0u;
    }
    return amb_udiv32(255u << 16, (uint32_t)(4 * r));
}

static void amb_fill_rrect_a(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h,
                             int32_t r, uint32_t col, uint32_t alpha) {
    if (w <= 0 || h <= 0 || alpha == 0u) {
        return;
    }
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    if (r < 0) r = 0;
    uint32_t inv_4r = amb_inv_4r_q16(r);
    int32_t x1 = x + w;
    int32_t y1 = y + h;
    int32_t cx0 = (x < 0) ? 0 : x;
    int32_t cy0 = (y < 0) ? 0 : y;
    int32_t cx1 = (x1 > (int32_t)c->fb.w) ? (int32_t)c->fb.w : x1;
    int32_t cy1 = (y1 > (int32_t)c->fb.h) ? (int32_t)c->fb.h : y1;
    if (c->off_buf != NULL) {
        if (cy0 < c->off_y0) cy0 = c->off_y0;
        if (cy1 > c->off_y1) cy1 = c->off_y1;
    }
    uint32_t solid = col | 0xFF000000u;

    for (int32_t py = cy0; py < cy1; py++) {
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        if (py >= y + r && py < y1 - r) {
            if (alpha >= 255u) {
                for (int32_t px = cx0; px < cx1; px++) {
                    row[px] = solid;
                }
            } else {
                for (int32_t px = cx0; px < cx1; px++) {
                    amb_blend_px_hot(&row[px], col, alpha);
                }
            }
            continue;
        }
        for (int32_t px = cx0; px < cx1; px++) {
            uint32_t cov = amb_rrect_cov_fast(px, py, x, y, x1, y1, r, inv_4r);
            if (cov == 0u) continue;
            uint32_t a = (cov >= 255u) ? alpha : ((alpha * cov + 128u) >> 8);
            amb_blend_px(&row[px], col, a);
        }
    }
}

static void amb_stroke_rrect_a(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h,
                               int32_t r, uint32_t col, uint32_t alpha, int32_t bw) {
    if (w < 4 || h < 4 || alpha == 0u) {
        return;
    }
    if (bw < 1) bw = 1;
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    if (r < 0) r = 0;
    int32_t ir = (r > bw) ? (r - bw) : 0;
    uint32_t inv_or = amb_inv_4r_q16(r);
    uint32_t inv_ir = amb_inv_4r_q16(ir);

    int32_t x1 = x + w;
    int32_t y1 = y + h;
    int32_t ix0 = x + bw;
    int32_t iy0 = y + bw;
    int32_t ix1 = x1 - bw;
    int32_t iy1 = y1 - bw;

    int32_t cx0 = (x < 0) ? 0 : x;
    int32_t cy0 = (y < 0) ? 0 : y;
    int32_t cx1 = (x1 > (int32_t)c->fb.w) ? (int32_t)c->fb.w : x1;
    int32_t cy1 = (y1 > (int32_t)c->fb.h) ? (int32_t)c->fb.h : y1;
    if (c->off_buf != NULL) {
        if (cy0 < c->off_y0) cy0 = c->off_y0;
        if (cy1 > c->off_y1) cy1 = c->off_y1;
    }

    for (int32_t py = cy0; py < cy1; py++) {
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        if (py >= y + r && py < y1 - r) {
            for (int32_t px = x; px < x + bw; px++) {
                if (px >= 0 && px < (int32_t)c->fb.w) amb_blend_px(&row[px], col, alpha);
            }
            for (int32_t px = x1 - bw; px < x1; px++) {
                if (px >= 0 && px < (int32_t)c->fb.w) amb_blend_px(&row[px], col, alpha);
            }
            continue;
        }
        for (int32_t px = cx0; px < cx1; px++) {
            if (py >= iy0 && py < iy1 && px >= x + r && px < x1 - r) {
                px = x1 - r - 1;
                continue;
            }
            uint32_t ocov = amb_rrect_cov_fast(px, py, x, y, x1, y1, r, inv_or);
            if (ocov == 0u) continue;
            uint32_t icov = 0u;
            if (px >= ix0 && px < ix1 && py >= iy0 && py < iy1) {
                icov = amb_rrect_cov_fast(px, py, ix0, iy0, ix1, iy1, ir, inv_ir);
            }
            if (ocov <= icov) continue;
            uint32_t cov = ocov - icov;
            uint32_t a = (alpha * cov + 128u) >> 8;
            if (a > 0u) {
                amb_blend_px(&row[px], col, a);
            }
        }
    }
}

static __attribute__((noinline)) void amb_box_rrect(const AmbCtx *c, int32_t x, int32_t y, int32_t w,
                                                    int32_t h, int32_t r, uint32_t bg, uint32_t bg_a,
                                                    uint32_t st, uint32_t st_a, int32_t bw) {
    amb_fill_rrect_a(c, x, y, w, h, r, bg, bg_a);
    amb_stroke_rrect_a(c, x, y, w, h, r, st, st_a, bw);
}

static __attribute__((noinline)) void amb_sheet_rrect(const AmbCtx *c, int32_t y, int32_t h, int32_t r) {
    amb_box_rrect(c, 52, y, (int32_t)c->fb.w - 104, h, r, 0xFF0F141Fu, 255u, 0xFF222E44u, 255u, 2);
}

static void amb_grad_rrect_h_a(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h,
                               int32_t r, uint32_t c_left, uint32_t c_right, uint32_t alpha) {
    if (w < 2 || h < 2 || alpha == 0u) {
        return;
    }
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    uint32_t inv_4r = amb_inv_4r_q16(r);
    uint32_t inv_w_q16 = amb_udiv32(255u << 16, (uint32_t)(w - 1));
    int32_t x1 = x + w;
    int32_t y1 = y + h;
    int32_t cx0 = (x < 0) ? 0 : x;
    int32_t cy0 = (y < 0) ? 0 : y;
    int32_t cx1 = (x1 > (int32_t)c->fb.w) ? (int32_t)c->fb.w : x1;
    int32_t cy1 = (y1 > (int32_t)c->fb.h) ? (int32_t)c->fb.h : y1;
    if (c->off_buf != NULL) {
        if (cy0 < c->off_y0) cy0 = c->off_y0;
        if (cy1 > c->off_y1) cy1 = c->off_y1;
    }

    for (int32_t py = cy0; py < cy1; py++) {
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        int mid = (py >= y + r && py < y1 - r);
        for (int32_t px = cx0; px < cx1; px++) {
            uint32_t cov = mid ? 255u : amb_rrect_cov_fast(px, py, x, y, x1, y1, r, inv_4r);
            if (cov == 0u) continue;
            uint32_t t = ((uint32_t)(px - x) * inv_w_q16) >> 16;
            if (t > 255u) t = 255u;
            uint32_t col = amb_lerp_rgb(c_left, c_right, t);
            uint32_t a = (cov >= 255u) ? alpha : ((alpha * cov + 128u) >> 8);
            if (a >= 255u) {
                row[px] = col;
            } else {
                amb_blend_px(&row[px], col, a);
            }
        }
    }
}

static void amb_grad_rrect_h(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h,
                             int32_t r, uint32_t c_left, uint32_t c_right) {
    amb_grad_rrect_h_a(c, x, y, w, h, r, c_left, c_right, 255u);
}

static void amb_grad_rrect_v(const AmbCtx *c, int32_t x, int32_t y, int32_t w, int32_t h,
                             int32_t r, uint32_t c_top, uint32_t c_bot) {
    if (w < 2 || h < 2) {
        return;
    }
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    uint32_t inv_4r = amb_inv_4r_q16(r);
    uint32_t inv_h_q16 = amb_udiv32(255u << 16, (uint32_t)(h - 1));
    int32_t x1 = x + w;
    int32_t y1 = y + h;
    int32_t cx0 = (x < 0) ? 0 : x;
    int32_t cy0 = (y < 0) ? 0 : y;
    int32_t cx1 = (x1 > (int32_t)c->fb.w) ? (int32_t)c->fb.w : x1;
    int32_t cy1 = (y1 > (int32_t)c->fb.h) ? (int32_t)c->fb.h : y1;
    if (c->off_buf != NULL) {
        if (cy0 < c->off_y0) cy0 = c->off_y0;
        if (cy1 > c->off_y1) cy1 = c->off_y1;
    }

    for (int32_t py = cy0; py < cy1; py++) {
        uint32_t t = ((uint32_t)(py - y) * inv_h_q16) >> 16;
        if (t > 255u) t = 255u;
        uint32_t col = amb_lerp_rgb(c_top, c_bot, t);
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        if (py >= y + r && py < y1 - r) {
            for (int32_t px = cx0; px < cx1; px++) {
                row[px] = col;
            }
            continue;
        }
        for (int32_t px = cx0; px < cx1; px++) {
            uint32_t cov = amb_rrect_cov_fast(px, py, x, y, x1, y1, r, inv_4r);
            if (cov == 0u) continue;
            amb_blend_px(&row[px], col, cov);
        }
    }
}

static void amb_fill_circle(const AmbCtx *c, int32_t cx, int32_t cy, int32_t r, uint32_t col) {
    amb_fill_rrect_a(c, cx - r, cy - r, r * 2, r * 2, r, col, 255u);
}

static void amb_stroke_circle(const AmbCtx *c, int32_t cx, int32_t cy, int32_t r, uint32_t col, int32_t bw) {
    amb_stroke_rrect_a(c, cx - r, cy - r, r * 2, r * 2, r, col, 255u, bw);
}

static void amb_draw_chevron(const AmbCtx *c, int32_t cx, int32_t cy, int32_t sz, uint32_t col) {
    for (int32_t dy = -sz; dy <= sz; dy++) {
        int32_t ady = (dy < 0) ? -dy : dy;
        int32_t x_off = (sz - ady) - (sz >> 1);
        amb_fill_rect(c, cx + x_off - 1, cy + dy, 3, 1, col);
    }
}

static void amb_add_radial_glow(const AmbCtx *c, int32_t cx, int32_t cy,
                                int32_t rx, int32_t ry, uint32_t rgb, uint32_t strength) {
    if (rx < 4 || ry < 4 || strength == 0u) {
        return;
    }
    const uint8_t *exp_lut = c->amba + c->lut_off + 256u;
    uint32_t inv_rx2 = amb_udiv32(100u << 20, (uint32_t)rx * (uint32_t)rx);
    uint32_t inv_ry2 = amb_udiv32(100u << 20, (uint32_t)ry * (uint32_t)ry);

    int32_t bx0 = cx - (rx + (rx >> 1));
    int32_t bx1 = cx + (rx + (rx >> 1));
    int32_t by0 = cy - (ry + (ry >> 1));
    int32_t by1 = cy + (ry + (ry >> 1));
    if (bx0 < 0) bx0 = 0;
    if (by0 < 0) by0 = 0;
    if (bx1 > (int32_t)c->fb.w) bx1 = (int32_t)c->fb.w;
    if (by1 > (int32_t)c->fb.h) by1 = (int32_t)c->fb.h;
    if (c->off_buf != NULL) {
        if (by0 < c->off_y0) by0 = c->off_y0;
        if (by1 > c->off_y1) by1 = c->off_y1;
    }

    for (int32_t py = by0; py < by1; py++) {
        int32_t dy = py - cy;
        uint32_t y_term = (uint32_t)(dy * dy) * inv_ry2;
        if ((y_term >> 20) > 255u) {
            continue;
        }
        volatile uint32_t *row = amb_row_ptr(c, py);
        if (!row) continue;
        for (int32_t px = bx0; px < bx1; px++) {
            int32_t dx = px - cx;
            uint32_t idx = (y_term + (uint32_t)(dx * dx) * inv_rx2) >> 20;
            if (idx > 255u) {
                continue;
            }
            uint32_t e = exp_lut[idx];
            if (e == 0u) continue;
            uint32_t a = (e * strength + 128u) >> 8;
            if (a > 0u) {
                amb_add_px(&row[px], rgb, a);
            }
        }
    }
}

/* ---- AMBA v2 Sprite Decoder (fmt=1 Indexed-256 PackBits RLE & fmt=2 Lossless BGRA32) ---- */
static const uint8_t *amb_get_sprite_rec(const AmbCtx *c, uint32_t sp_id) {
    if (sp_id >= c->sprite_count) {
        return NULL;
    }
    uint32_t off = amb_le32(c->amba + c->sprite_tbl_off + sp_id * 4u);
    if (off + 16u > c->amba_len) {
        return NULL;
    }
    return c->amba + off;
}

static uint32_t amb_sprite_w(const AmbCtx *c, uint32_t sp_id) {
    const uint8_t *rec = amb_get_sprite_rec(c, sp_id);
    return rec ? (uint32_t)amb_le16(rec + 0u) : 0u;
}

static void amb_blit_sprite(const AmbCtx *c, uint32_t sp_id, int32_t cx, int32_t cy) {
    const uint8_t *rec = amb_get_sprite_rec(c, sp_id);
    if (!rec) {
        return;
    }
    uint32_t sw  = amb_le16(rec + 0u);
    uint32_t sh  = amb_le16(rec + 2u);
    uint32_t fmt = amb_le16(rec + 4u);
    uint32_t pal_n = amb_le16(rec + 6u);
    uint32_t dlen  = amb_le32(rec + 8u);
    int32_t x0 = cx - (int32_t)(sw >> 1);
    int32_t y0 = cy - (int32_t)(sh >> 1);
    if (c->off_buf != NULL && (y0 + (int32_t)sh <= c->off_y0 || y0 >= c->off_y1)) {
        return;
    }

    if (fmt == 2u) {
        const uint8_t *pxp = rec + 16u;
        for (uint32_t ry = 0u; ry < sh; ry++) {
            int32_t py = y0 + (int32_t)ry;
            if (py < 0) {
                pxp += sw * 4u;
                continue;
            }
            if (py >= (int32_t)c->fb.h) break;
            volatile uint32_t *row = amb_row_ptr(c, py);
            if (!row) {
                pxp += sw * 4u;
                continue;
            }
            for (uint32_t rx = 0u; rx < sw; rx++, pxp += 4u) {
                uint32_t bgra = amb_le32(pxp);
                uint32_t a = bgra >> 24;
                if (a == 0u) continue;
                int32_t px = x0 + (int32_t)rx;
                if (px >= 0 && px < (int32_t)c->fb.w) {
                    amb_blend_px(&row[px], bgra, a);
                }
            }
        }
        return;
    }

    if (fmt != 1u || sw == 0u || sh == 0u) {
        return;
    }
    const uint8_t *pal = rec + 16u;
    const uint8_t *cur = pal + pal_n * 4u;
    const uint8_t *end = cur + dlen;
    uint32_t rx = 0u;
    uint32_t ry = 0u;

    while (cur < end && ry < sh) {
        uint8_t ctrl = *cur++;
        if (ctrl < 128u) {
            uint32_t cnt = (uint32_t)ctrl + 1u;
            while (cnt > 0u && cur < end && ry < sh) {
                uint8_t idx = *cur++;
                if (idx != 0u && idx < pal_n) {
                    int32_t px = x0 + (int32_t)rx;
                    int32_t py = y0 + (int32_t)ry;
                    if (px >= 0 && px < (int32_t)c->fb.w && py >= 0 && py < (int32_t)c->fb.h) {
                        volatile uint32_t *row = amb_row_ptr(c, py);
                        if (row) {
                            uint32_t bgra = amb_le32(pal + (uint32_t)idx * 4u);
                            uint32_t a = bgra >> 24;
                            if (a > 0u) {
                                amb_blend_px(row + (size_t)px, bgra, a);
                            }
                        }
                    }
                }
                rx++;
                if (rx >= sw) {
                    rx = 0u;
                    ry++;
                }
                cnt--;
            }
        } else {
            uint32_t cnt = 257u - (uint32_t)ctrl;
            if (cur >= end) break;
            uint8_t idx = *cur++;
            if (idx == 0u || idx >= pal_n) {
                rx += cnt;
                while (rx >= sw) {
                    rx -= sw;
                    ry++;
                }
            } else {
                uint32_t bgra = amb_le32(pal + (uint32_t)idx * 4u);
                uint32_t a = bgra >> 24;
                if (a == 0u) {
                    rx += cnt;
                    while (rx >= sw) {
                        rx -= sw;
                        ry++;
                    }
                } else {
                    while (cnt > 0u && ry < sh) {
                        int32_t px = x0 + (int32_t)rx;
                        int32_t py = y0 + (int32_t)ry;
                        if (px >= 0 && px < (int32_t)c->fb.w && py >= 0 && py < (int32_t)c->fb.h) {
                            volatile uint32_t *row = amb_row_ptr(c, py);
                            if (row) {
                                amb_blend_px(row + (size_t)px, bgra, a);
                            }
                        }
                        rx++;
                        if (rx >= sw) {
                            rx = 0u;
                            ry++;
                        }
                        cnt--;
                    }
                }
            }
        }
    }
}

/* ---- Smooth Giant Slot A/B Watermark (4x Bloom + 1x RLE Body + 4 px Top Specular Rim) ---- */
static void amb_draw_giant_slot(const AmbCtx *c, int is_slot_b, int32_t right_shift,
                                int32_t top_y, int32_t vfade_bot,
                                uint32_t top_rgb, uint32_t mid_rgb, uint32_t glow_rgb) {
    uint32_t g_off = is_slot_b ? c->giant_b_off : c->giant_a_off;
    if (g_off + 32u > c->amba_len) {
        return;
    }
    const uint8_t *g = c->amba + g_off;
    const uint8_t *vfade_lut = c->amba + c->lut_off;

    uint32_t gw = amb_le16(g + 0u);
    uint32_t gh = amb_le16(g + 2u);
    uint32_t bw = amb_le16(g + 4u);
    uint32_t bh = amb_le16(g + 6u);
    int32_t bdx = amb_sle16(g + 8u);
    int32_t bdy = amb_sle16(g + 10u);
    uint32_t mask_off  = amb_le32(g + 12u);
    uint32_t mask_len  = amb_le32(g + 16u);
    uint32_t rim_off   = amb_le32(g + 20u);
    uint32_t rim_len   = amb_le32(g + 24u);
    uint32_t bloom_off = amb_le32(g + 28u);

    int32_t gx = (int32_t)c->fb.w - (int32_t)gw - right_shift;
    int32_t span = vfade_bot - top_y;
    if (span < 1) span = 1;
    uint32_t inv_span_q16 = amb_udiv32(255u << 16, (uint32_t)span);

    uint32_t rr = ((top_rgb >> 16) & 0xFFu) + 68u;
    uint32_t rg = ((top_rgb >> 8) & 0xFFu) + 68u;
    uint32_t rb = (top_rgb & 0xFFu) + 68u;
    if (rr > 255u) rr = 255u;
    if (rg > 255u) rg = 255u;
    if (rb > 255u) rb = 255u;
    uint32_t rim_rgb = 0xFF000000u | (rr << 16) | (rg << 8) | rb;

    if (c->off_buf != NULL && (vfade_bot <= c->off_y0 || top_y + bdy >= c->off_y1)) {
        return;
    }

    /* Pass 1: 4x Bloom */
    int32_t bx0 = gx + bdx;
    int32_t by0 = top_y + bdy;
    const uint8_t *bloom = g + bloom_off;
    uint32_t full_bw = bw << 2;
    uint32_t full_bh = bh << 2;
    for (uint32_t dy = 0u; dy < full_bh; dy++) {
        int32_t py = by0 + (int32_t)dy;
        if (py < 0) continue;
        if (py >= (int32_t)c->fb.h || py >= vfade_bot) break;
        volatile uint32_t *fb_row = amb_row_ptr(c, py);
        if (!fb_row) continue;
        uint32_t vi = (py > top_y) ? (((uint32_t)(py - top_y) * inv_span_q16) >> 16) : 0u;
        if (vi > 255u) vi = 255u;
        uint32_t vf_scale = ((uint32_t)vfade_lut[vi] * 61u) >> 8; /* 0.24 * vfade */
        if (vf_scale == 0u) continue;
        const uint8_t *brow = bloom + (size_t)(dy >> 2) * (size_t)bw;
        for (uint32_t dx = 0u; dx < full_bw; dx++) {
            uint32_t bval = brow[dx >> 2];
            if (bval == 0u) continue;
            int32_t px = bx0 + (int32_t)dx;
            if (px < 0) continue;
            if (px >= (int32_t)c->fb.w) break;
            uint32_t a = (bval * vf_scale + 128u) >> 8;
            if (a > 0u) amb_add_px(&fb_row[px], glow_rgb, a);
        }
    }

    /* Pass 2 (mask body) & Pass 3 (4 px top specular rim) */
    for (int pass = 0; pass < 2; pass++) {
        const uint8_t *cur = g + ((pass == 0) ? mask_off : rim_off);
        const uint8_t *end = cur + ((pass == 0) ? mask_len : rim_len);
        uint32_t rx = 0u;
        uint32_t ry = 0u;
        int32_t cached_ry = -1;
        uint32_t row_scale = 0u;
        uint32_t row_col = rim_rgb;

        while (cur < end && ry < gh) {
            uint8_t ctrl = *cur++;
            uint32_t cnt = (ctrl < 128u) ? ((uint32_t)ctrl + 1u) : (257u - (uint32_t)ctrl);
            int is_run = (ctrl >= 128u);
            uint8_t run_val = 0u;
            if (is_run) {
                if (cur >= end) break;
                run_val = *cur++;
                if (run_val == 0u) {
                    rx += cnt;
                    while (rx >= gw) { rx -= gw; ry++; }
                    continue;
                }
            }
            while (cnt > 0u && ry < gh) {
                uint8_t val = is_run ? run_val : ((cur < end) ? *cur++ : 0u);
                if (val > 0u) {
                    if ((int32_t)ry != cached_ry) {
                        cached_ry = (int32_t)ry;
                        int32_t py = top_y + (int32_t)ry;
                        if (py >= vfade_bot) {
                            row_scale = 0u;
                        } else {
                            uint32_t vi = (ry * inv_span_q16) >> 16;
                            if (vi > 255u) vi = 255u;
                            uint32_t vf = vfade_lut[vi];
                            if (pass == 0) {
                                row_scale = vf >> 1; /* 0.50 * vfade */
                                row_col = amb_lerp_rgb(top_rgb, mid_rgb, vi);
                            } else {
                                row_scale = (vf * 112u) >> 8; /* 0.44 * vfade */
                                row_col = rim_rgb;
                            }
                        }
                    }
                    if (row_scale > 0u) {
                        int32_t px = gx + (int32_t)rx;
                        int32_t py = top_y + (int32_t)ry;
                        if (px >= 0 && px < (int32_t)c->fb.w && py >= 0 && py < (int32_t)c->fb.h) {
                            volatile uint32_t *rowp = amb_row_ptr(c, py);
                            if (rowp) {
                                uint32_t a = ((uint32_t)val * row_scale + 128u) >> 8;
                                if (a > 0u) {
                                    if (pass == 0) amb_blend_px(&rowp[px], row_col, a);
                                    else           amb_add_px(&rowp[px], row_col, a);
                                }
                            }
                        }
                    }
                }
                rx++;
                if (rx >= gw) {
                    rx = 0u;
                    ry++;
                }
                cnt--;
            }
        }
    }
}

/* ---- 4bpp Anti-Aliased UTF-8 Font Engine ---- */
static uint32_t amb_utf8_next(const char **ps) {
    const uint8_t *p = (const uint8_t *)(*ps);
    uint8_t b0 = p[0];
    if (b0 == 0u) {
        return 0u;
    }
    if (b0 < 0x80u) {
        *ps = (const char *)(p + 1);
        return (uint32_t)b0;
    }
    if (b0 < 0xE0u) {
        uint32_t cp = (((uint32_t)b0 & 0x1Fu) << 6) | ((uint32_t)p[1] & 0x3Fu);
        *ps = (const char *)(p + 2);
        return cp;
    }
    uint32_t cp = (((uint32_t)b0 & 0x0Fu) << 12) |
                  (((uint32_t)p[1] & 0x3Fu) << 6) |
                  ((uint32_t)p[2] & 0x3Fu);
    *ps = (const char *)(p + 3);
    return cp;
}

static const uint8_t *amb_get_font(const AmbCtx *c, uint32_t font_id) {
    if (font_id >= c->font_count) {
        return NULL;
    }
    uint32_t off = amb_le32(c->amba + c->font_tbl_off + font_id * 4u);
    if (off + 20u > c->amba_len) {
        return NULL;
    }
    return c->amba + off;
}

static const uint8_t *amb_find_glyph(const uint8_t *fp, uint32_t cp) {
    uint32_t gcnt = amb_le16(fp + 0u);
    if (gcnt == 0u) {
        return NULL;
    }
    const uint8_t *cp_tbl = fp + amb_le32(fp + 8u);
    int32_t lo = 0;
    int32_t hi = (int32_t)gcnt - 1;
    while (lo <= hi) {
        int32_t mid = (lo + hi) >> 1;
        uint32_t cur = amb_le16(cp_tbl + (uint32_t)mid * 2u);
        if (cur == cp) {
            return fp + amb_le32(fp + 12u) + (uint32_t)mid * 12u;
        }
        if (cur < cp) {
            lo = mid + 1;
        } else {
            hi = mid - 1;
        }
    }
    return NULL;
}

static uint32_t amb_measure_text(const AmbCtx *c, const char *s, uint32_t font_id) {
    if (!s) return 0u;
    const uint8_t *fp = amb_get_font(c, font_id);
    if (!fp) return 0u;
    uint32_t sp_adv = amb_le16(fp + 6u);
    uint32_t w = 0u;
    const char *p = s;
    for (;;) {
        uint32_t cp = amb_utf8_next(&p);
        if (cp == 0u) break;
        const uint8_t *g = amb_find_glyph(fp, cp);
        w += g ? (uint32_t)g[8] : sp_adv;
    }
    return w;
}

static void amb_draw_text_vc_a(const AmbCtx *c, const char *s, int32_t x, int32_t cy,
                               uint32_t font_id, uint32_t col, uint32_t alpha) {
    if (!s || alpha == 0u) return;
    const uint8_t *fp = amb_get_font(c, font_id);
    if (!fp) return;
    uint32_t sp_adv = amb_le16(fp + 6u);
    const uint8_t *pix_base = fp + amb_le32(fp + 16u);
    int32_t pen_x = x;
    const char *p = s;

    for (;;) {
        uint32_t cp = amb_utf8_next(&p);
        if (cp == 0u) break;
        const uint8_t *g = amb_find_glyph(fp, cp);
        if (!g) {
            pen_x += (int32_t)sp_adv;
            continue;
        }
        uint32_t bw  = g[4];
        uint32_t bh  = g[5];
        uint32_t adv = g[8];
        if (bw > 0u && bh > 0u) {
            const uint8_t *gp = pix_base + amb_le32(g + 0u);
            int32_t gx0 = pen_x + (int8_t)g[6];
            int32_t gy0 = cy + (int8_t)g[7];
            uint32_t rbytes = g[9];
            for (uint32_t ry = 0u; ry < bh; ry++) {
                int32_t py = gy0 + (int32_t)ry;
                if (py < 0) continue;
                if (py >= (int32_t)c->fb.h) break;
                volatile uint32_t *fb_row = amb_row_ptr(c, py);
                if (!fb_row) continue;
                const uint8_t *grow = gp + (size_t)ry * (size_t)rbytes;
                for (uint32_t rx = 0u; rx < bw; rx++) {
                    uint8_t byte = grow[rx >> 1];
                    uint32_t a4 = (rx & 1u) ? (uint32_t)(byte & 0x0Fu) : (uint32_t)(byte >> 4);
                    if (a4 == 0u) continue;
                    int32_t px = gx0 + (int32_t)rx;
                    if (px < 0) continue;
                    if (px >= (int32_t)c->fb.w) break;
                    uint32_t a = a4 | (a4 << 4);
                    if (alpha < 255u) {
                        a = (a * alpha + 128u) >> 8;
                    }
                    amb_blend_px(&fb_row[px], col, a);
                }
            }
        }
        pen_x += (int32_t)adv;
    }
}

static void amb_draw_text_vc(const AmbCtx *c, const char *s, int32_t x, int32_t cy,
                             uint32_t font_id, uint32_t col) {
    amb_draw_text_vc_a(c, s, x, cy, font_id, col, 255u);
}

static void amb_draw_text_center_a(const AmbCtx *c, const char *s, int32_t cx, int32_t cy,
                                   uint32_t font_id, uint32_t col, uint32_t alpha) {
    uint32_t tw = amb_measure_text(c, s, font_id);
    amb_draw_text_vc_a(c, s, cx - (int32_t)(tw >> 1), cy, font_id, col, alpha);
}

static void amb_draw_text_center(const AmbCtx *c, const char *s, int32_t cx, int32_t cy,
                                 uint32_t font_id, uint32_t col) {
    amb_draw_text_center_a(c, s, cx, cy, font_id, col, 255u);
}

static void amb_draw_text_right(const AmbCtx *c, const char *s, int32_t xr, int32_t cy,
                                uint32_t font_id, uint32_t col) {
    uint32_t tw = amb_measure_text(c, s, font_id);
    amb_draw_text_vc(c, s, xr - (int32_t)tw, cy, font_id, col);
}

