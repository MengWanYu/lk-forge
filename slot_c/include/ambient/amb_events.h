/* ---- Early-Boot First-Screen Splash Overlays (EVT_BOOT_BANNER) ----
 * Composites lock badge, boot-mode pill, and LK-Forge brand lockup directly over
 * the OEM boot splash framebuffer without clearing or obscuring the center logo.
 * Uses AMBA v2 AA sprites/fonts when available, falling back cleanly to crisp
 * vector + 8x16 bitmap rendering when AMBA v2 is absent or unavailable.
 */
static __attribute__((noinline)) uint32_t amb_boot_banner_core(const L1ApiTable *api, SlotUiExt *ext, uint32_t raw_mode) {
    if (!api) {
        return 0u;
    }
    const UiState *ui = (const UiState *)api->ui_state;
    if (!ui) {
        return 0u;
    }
    uint32_t f = ui->policy_flags;
    uint32_t fine = (f & 0xF0u);
    uint32_t show_lock  = fine ? ((f & POLICY_FLAG_LOCK_BADGE)   != 0u) : ((f & POLICY_FLAG_BOOT_BANNER) != 0u);
    uint32_t show_brand = fine ? ((f & POLICY_FLAG_BRAND_LOCKUP) != 0u) : ((f & POLICY_FLAG_BOOT_BANNER) != 0u);
    uint32_t show_mode  = fine ? ((f & POLICY_FLAG_MODE_BANNER)  != 0u) : ((f & POLICY_FLAG_BOOT_BANNER) != 0u);
    if (!show_lock && !show_brand && !show_mode) {
        return 0u;
    }

    AblFb fb;
    if (abl_resolve_fb(api, &fb) && fb.w >= 480u && fb.h >= 800u) {
        uint32_t boot_mode = raw_mode & 0xFFu;
        uint32_t ticket_used = (raw_mode >> 8) & 1u;

        const char *mode_txt = "NORMAL BOOT";
        uint32_t mode_col = 0xFF10B981u; /* emerald */
        if (boot_mode == 2u) {
            mode_txt = "RECOVERY MODE";
            mode_col = 0xFFF59E0Bu;      /* amber */
        } else if (ticket_used) {
            mode_txt = "ONE-SHOT TICKET";
            mode_col = 0xFF38BDF8u;      /* sky cyan */
        } else if (boot_mode == 8u || boot_mode == 9u) {
            mode_txt = "CHARGER MODE";
            mode_col = 0xFF10B981u;
        }

        int32_t cx = (int32_t)(fb.w / 2u);
        AmbCtx ctx;
        int has_amba = (amb_ensure_assets(api, ext) && amb_init_ctx(api, ext, &ctx));
        if (!has_amba) {
            ctx.api = api;
            ctx.ext = ext;
            ctx.fb = fb;
            ctx.amba = NULL;
            ctx.amba_len = 0u;
            ctx.sprite_count = 0u;
            ctx.sprite_tbl_off = 0u;
            ctx.font_count = 0u;
            ctx.font_tbl_off = 0u;
            ctx.giant_a_off = 0u;
            ctx.giant_b_off = 0u;
            ctx.lut_off = 0u;
            ctx.off_buf = NULL;
            ctx.off_y0 = 0;
            ctx.off_y1 = 0;
        }

        /* 1. Top Open-Padlock Badge (squircle glass capsule @ y = 84) */
        if (show_lock) {
            int32_t bw = 96;
            int32_t bh = 96;
            int32_t bx = cx - bw / 2;
            int32_t by = 84;
            amb_box_rrect(&ctx, bx, by, bw, bh, 26, 0xFF0A0F1Du, 212u, 0xFFF59E0Bu, 140u, 2);
            if (has_amba) {
                amb_blit_sprite(&ctx, AMB_SP_LOCK_54_OPEN, cx, by + bh / 2);
            } else {
                amb_stroke_circle(&ctx, cx + 6, by + 34, 15, 0xFFF59E0Bu, 4);
                amb_fill_rrect_a(&ctx, cx - 20, by + 40, 40, 32, 8, 0xFFF59E0Bu, 255u);
                amb_fill_circle(&ctx, cx, by + 56, 4, 0xFF0A0F1Du);
            }
        }

        /* 2. Boot-Mode Floating Glass Pill */
        if (show_mode) {
            int32_t py = show_lock ? 202 : 96;
            int32_t ph = 56;
            uint32_t mlen = 0u;
            while (mode_txt[mlen] != '\0') mlen++;
            uint32_t tw = has_amba
                ? amb_measure_text(&ctx, mode_txt, AMB_FN_PILL_23B)
                : (mlen * 16u);
            int32_t pw = (int32_t)tw + 74;
            if (pw < 240) pw = 240;
            if (pw > (int32_t)fb.w - 80) pw = (int32_t)fb.w - 80;
            int32_t px = cx - pw / 2;
            amb_box_rrect(&ctx, px, py, pw, ph, ph / 2, 0xFF0A0F1Du, 218u, mode_col, 150u, 2);
            amb_fill_circle(&ctx, px + 30, py + ph / 2, 7, mode_col);
            if (has_amba) {
                amb_draw_text_vc(&ctx, mode_txt, px + 50, py + ph / 2, AMB_FN_PILL_23B, 0xFFF8FAFFu);
            } else {
                abl_draw_ascii(&fb, (uint32_t)(px + 50), (uint32_t)(py + (ph - 32) / 2),
                               2u, 0xFFF8FAFFu, mode_txt);
            }
        }

        /* 3. Bottom LK-Forge Brand Lockup Capsule */
        if (show_brand) {
            int32_t lw = 432;
            int32_t lh = 80;
            int32_t lx = cx - lw / 2;
            int32_t ly = (int32_t)fb.h - 188;
            amb_box_rrect(&ctx, lx, ly, lw, lh, 26, 0xFF0A0F1Du, 224u, 0xFF38BDF8u, 128u, 2);
            if (has_amba) {
                amb_blit_sprite(&ctx, AMB_SP_LOGO_44_SKY, lx + 48, ly + lh / 2);
                amb_blit_sprite(&ctx, AMB_SP_WORD_42, lx + 84 + 77, ly + lh / 2);
                amb_box_rrect(&ctx, lx + lw - 122, ly + 22, 98, 36, 12, 0xFF13223Au, 235u, 0xFF38BDF8u, 140u, 1);
#if defined(__aarch64__)
                amb_draw_text_center(&ctx, "ARM64", lx + lw - 73, ly + lh / 2, AMB_FN_MONO_22B, 0xFF38BDF8u);
#else
                amb_draw_text_center(&ctx, "ARMv7", lx + lw - 73, ly + lh / 2, AMB_FN_MONO_22B, 0xFF38BDF8u);
#endif
            } else {
                abl_draw_ascii(&fb, (uint32_t)(lx + 28), (uint32_t)(ly + 22),
                               2u, 0xFFF8FAFFu, "POWERED BY LK-FORGE");
            }
        }

        abl_flush(api, &fb);
    }

    if (api->info) {
        api->info("SLTX-C:BANNER_OK");
    }
    return 1u;
}
/* arm32 (Y7s mirror): r4 = valid SlotUiExt, raw_mode = ext->ui_sub_sel */
static __attribute__((unused)) uint32_t amb_on_boot_banner(const L1ApiTable *api, SlotUiExt *ext) {
    uint32_t raw_mode = (ext && amb_ext_valid(ext)) ? ext->ui_sub_sel : 0u;
    return amb_boot_banner_core(api, ext, raw_mode);
}

/* v64: x4 carries the boot_mode INTEGER (never a pointer); ext is the module's
 * RW-window block. */
static __attribute__((unused)) uint32_t amb_on_boot_banner_arg(const L1ApiTable *api, SlotUiExt *ext, uint32_t arg_mode) {
    return amb_boot_banner_core(api, ext, arg_mode);
}

/* ---- Top-level Event Handlers (fail-closed to Classic ABL when needed) ---- */
static __attribute__((noinline)) uint32_t amb_on_fastboot_logo(const L1ApiTable *api, SlotUiExt *ext) {
    UiState *ui = (UiState *)api->ui_state;
    if (!ui || (ui->policy_flags & POLICY_FLAG_SLOT_EXEC) == 0u) {
        return 0u;
    }
    if ((ui->policy_flags & POLICY_FLAG_UI_CLASSIC) != 0u || !amb_ensure_assets(api, ext)) {
        return abl_on_fastboot_logo(api);
    }

    ui->sel = 0u;
    ui->dlg_open = 0u;
    ui->dlg_choice = 0u; /* Ambient default: 0 = Cancel */
    ui->drawn = 2u; /* 2 = Deep Space Aurora active (1 = Classic ABL) */
    ext->ui_screen = AMB_SCR_MAIN;
    ext->ui_sub_sel = 0u;
    ext->ui_flags = 0u;
    amb_anim_cancel_ext(ext);

    if (api->key_pressed) {
        ui->last_vol_up = api->key_pressed(AMB_KEY_VOL_UP) ? 1u : 0u;
        ui->last_vol_dn = api->key_pressed(AMB_KEY_VOL_DN) ? 1u : 0u;
#if defined(LK_FORGE_RW_EXT)
        ui->last_pwr_seq = amb_pwr_seq_now(api);  /* snapshot counter (Python parity) */
#else
        ui->last_pwr_seq = api->key_pressed(3u) ? 1u : 0u;  /* Y7s adapter boolean */
#endif
    }

    AmbCtx ctx;
    if (amb_init_ctx(api, ext, &ctx)) {
        amb_draw_main_screen(&ctx, ui);
        abl_flush(api, &ctx.fb);
    }
    if (api->info) {
        api->info("SLTX-C:AMB_LOGO_OK");
    }
    return 1u;
}

static __attribute__((noinline)) uint32_t amb_handle_classic_tick(const L1ApiTable *api, UiState *ui, SlotUiExt *ext) {
    uint32_t rc = abl_on_fastboot_tick(api);
    if (ui && (ui->drawn & ABL_DRAWN_WANT_MODERN) != 0u) {
        ui->drawn &= ~ABL_DRAWN_WANT_MODERN;
        if (amb_ext_valid(ext) && ext->asset_state == 2u) {
            ext->asset_state = 0u; /* retry AMBA v2 in case assets were staged live */
        }
        if ((ui->policy_flags & POLICY_FLAG_UI_CLASSIC) == 0u && amb_ensure_assets(api, ext)) {
            (void)amb_on_fastboot_logo(api, ext);
        } else {
            ui->drawn |= ABL_DRAWN_NO_MODERN;
            AblFb f;
            if (abl_resolve_fb(api, &f)) {
                abl_draw_config_panel(&f, ui);
                abl_flush(api, &f);
            }
        }
    }
    return rc;
}

static __attribute__((noinline)) uint32_t amb_on_fastboot_tick(const L1ApiTable *api, SlotUiExt *ext) {
    UiState *ui = (UiState *)api->ui_state;
    if (!ui || (ui->policy_flags & POLICY_FLAG_UI_CLASSIC) != 0u) {
        return amb_handle_classic_tick(api, ui, ext);
    }
    int was_unloaded = (amb_ext_valid(ext) && ext->asset_state == 0u) ? 1 : 0;
    if (!amb_ensure_assets(api, ext)) {
        return amb_handle_classic_tick(api, ui, ext);
    }
    if (was_unloaded) {
        (void)amb_on_fastboot_logo(api, ext);
        return 1u;
    }
    if (!api->key_pressed) {
        return 0u;
    }

    uint32_t vu = api->key_pressed(AMB_KEY_VOL_UP) ? 1u : 0u;
    uint32_t vd = api->key_pressed(AMB_KEY_VOL_DN) ? 1u : 0u;
    uint32_t handled = 0u;
#if defined(LK_FORGE_RW_EXT)
    uint32_t pw = amb_pwr_seq_now(api);  /* monotonic counter: change == press */
    int pw_edge_pre = (pw != ui->last_pwr_seq) ? 1 : 0;
    int any_key = (vu || vd || pw_edge_pre) ? 1 : 0;
#else
    uint32_t pw = api->key_pressed(3u) ? 1u : 0u;  /* Y7s adapter boolean */
    int any_key = (vu || vd || pw) ? 1 : 0;
    int pw_edge_pre = (pw && !ui->last_pwr_seq) ? 1 : 0;
#endif
    int vu_edge_pre = (vu && !ui->last_vol_up) ? 1 : 0;
    int vd_edge_pre = (vd && !ui->last_vol_dn) ? 1 : 0;

    int aod_disabled = ((ui->policy_flags & POLICY_FLAG_AOD_DISABLE) != 0u) ? 1 : 0;

    if ((ui->drawn & ABL_DRAWN_AOD_ACTIVE) != 0u) {
        if (aod_disabled || vu_edge_pre || vd_edge_pre || pw_edge_pre) {
            /* Anti-mispress wake: restore exact previous Ambient page without triggering any action */
            ui->drawn &= ~(ABL_DRAWN_AOD_ACTIVE | ABL_DRAWN_PREDIM_ACTIVE);
            abl_predim_set_sec(ui, 0u);
            abl_aod_set_idle(ui, 0u);
            abl_aod_set_pos(ui, (abl_aod_get_pos(ui) + 1u) & 0xFu);
            if (vu && vd) {
                ext->ui_flags |= AMB_UIF_COMBO_LATCH;
            }
            AmbCtx ctx;
            if (amb_init_ctx(api, ext, &ctx)) {
                amb_redraw_page(&ctx, ui, ext);
            }
            handled = aod_disabled ? 0u : 1u;
        } else if (!any_key) {
            uint32_t idle = abl_aod_get_idle(ui) + 1u;
            if (idle >= ABL_AOD_DRIFT_TICKS) {
                uint32_t next_pos = (abl_aod_get_pos(ui) + 1u) & 0xFu;
                abl_aod_set_idle(ui, 0u);
                abl_aod_set_pos(ui, next_pos);
                AmbCtx ctx;
                if (amb_init_ctx(api, ext, &ctx)) {
                    amb_draw_aod_screen(&ctx, next_pos);
                    abl_flush(api, &ctx.fb);
                }
            } else {
                abl_aod_set_idle(ui, idle);
            }
        }
        ui->last_vol_up = vu;
        ui->last_vol_dn = vd;
        ui->last_pwr_seq = pw;
        return handled;
    }

    if ((ui->drawn & ABL_DRAWN_PREDIM_ACTIVE) != 0u) {
        if (aod_disabled || vu_edge_pre || vd_edge_pre || pw_edge_pre) {
            /* Anti-mispress wake from 50..60s pre-AOD dim: restore 100% brightness, consume key */
            ui->drawn &= ~ABL_DRAWN_PREDIM_ACTIVE;
            abl_predim_set_sec(ui, 0u);
            abl_aod_set_idle(ui, 0u);
            if (vu && vd) {
                ext->ui_flags |= AMB_UIF_COMBO_LATCH;
            }
            AmbCtx ctx;
            if (amb_init_ctx(api, ext, &ctx)) {
                amb_redraw_page(&ctx, ui, ext);
            }
            ui->last_vol_up = vu;
            ui->last_vol_dn = vd;
            ui->last_pwr_seq = pw;
            return aod_disabled ? 0u : 1u;
        }
    }

    if ((ui->drawn & ABL_DRAWN_USB_ACTIVE) != 0u) {
        if ((ui->drawn & ABL_DRAWN_USB_HOLD) == 0u) {
            /* Active USB download/flash/erase: freeze AOD idle timer at 0 */
            abl_aod_set_idle(ui, 0u);
        } else if (any_key || (abl_aod_get_idle(ui) + 1u) >= ABL_USB_AUTOCLEAR_TICKS) {
            ui->drawn &= ~(ABL_DRAWN_USB_ACTIVE | ABL_DRAWN_USB_HOLD);
            AmbCtx ctx;
            if (amb_init_ctx(api, ext, &ctx)) {
                amb_clear_usb_status_card(&ctx, ui, ext);
            }
        }
    }

    if (any_key ||
        ((ui->drawn & (ABL_DRAWN_USB_ACTIVE | ABL_DRAWN_USB_HOLD)) == ABL_DRAWN_USB_ACTIVE) ||
        (aod_disabled && (ui->drawn & ABL_DRAWN_USB_HOLD) == 0u)) {
        abl_aod_set_idle(ui, 0u);
    } else if ((ui->drawn & ABL_DRAWN_MODE_MASK) != 0u) {
        uint32_t idle = abl_aod_get_idle(ui) + 1u;
        if (!aod_disabled && idle >= ABL_AOD_IDLE_TICKS) {
            amb_anim_cancel_ext(ext);
            uint32_t pos = abl_aod_get_pos(ui);
            ui->drawn = (ui->drawn & ~ABL_DRAWN_PREDIM_ACTIVE) | ABL_DRAWN_AOD_ACTIVE;
            abl_predim_set_sec(ui, 0u);
            abl_aod_set_idle(ui, 0u);
            AmbCtx ctx;
            if (amb_init_ctx(api, ext, &ctx)) {
                amb_draw_aod_screen(&ctx, pos);
                abl_flush(api, &ctx.fb);
            }
            ui->last_vol_up = vu;
            ui->last_vol_dn = vd;
            ui->last_pwr_seq = pw;
            return 0u;
        }
        if (idle >= ABL_AOD_WARN_TICKS) {
            uint32_t sec = abl_predim_calc_sec(idle);
            int first_dim = ((ui->drawn & ABL_DRAWN_PREDIM_ACTIVE) == 0u) ? 1 : 0;
            if (first_dim || sec != abl_predim_get_sec(ui)) {
                ui->drawn |= ABL_DRAWN_PREDIM_ACTIVE;
                abl_predim_set_sec(ui, sec);
                AmbCtx ctx;
                if (amb_init_ctx(api, ext, &ctx)) {
                    if (first_dim) {
                        amb_anim_finish_if_running(&ctx, ext, ui);
                        abl_dim_fb_once(&ctx.fb);
                    }
                    amb_draw_predim_toast(&ctx, sec);
                    abl_flush(api, &ctx.fb);
                }
            }
        }
        abl_aod_set_idle(ui, idle);
    }

    for (uint32_t burst_pass = 0u; burst_pass < 16u; burst_pass++) {
        if (burst_pass > 0u) {
            vu = api->key_pressed(AMB_KEY_VOL_UP) ? 1u : 0u;
            vd = api->key_pressed(AMB_KEY_VOL_DN) ? 1u : 0u;
#if defined(LK_FORGE_RW_EXT)
            pw = amb_pwr_seq_now(api);
#else
            pw = api->key_pressed(3u) ? 1u : 0u;
#endif
        }
        int started_anim = 0;
        AmbCtx ctx;
        int has_ctx = 0;

        if (vu && vd) {
            if ((ext->ui_flags & AMB_UIF_COMBO_LATCH) == 0u) {
                ext->ui_flags |= AMB_UIF_COMBO_LATCH;
                has_ctx = amb_init_ctx(api, ext, &ctx);
                if (ext->ui_screen == AMB_SCR_CONFIG || ext->ui_screen == AMB_SCR_CRASH) {
                    ext->ui_screen = AMB_SCR_TOOLS;
                    if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, -1); started_anim = 1; }
                } else if (ext->ui_screen == AMB_SCR_TOOLS) {
                    ext->ui_screen = AMB_SCR_MAIN;
                    if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, -1); started_anim = 1; }
                } else if (ext->ui_screen == AMB_SCR_MODAL) {
                    ext->ui_screen = (ext->ui_flags & AMB_UIF_PREV_TOOLS) ? AMB_SCR_TOOLS : AMB_SCR_MAIN;
                    if (has_ctx) amb_redraw_page(&ctx, ui, ext);
                } else {
                    (void)amb_flip_policy_bit(api, ui, POLICY_FLAG_DEBUG_LOG);
                    if (api->info) api->info("SLTX-C:COMBO_VOL");
                    if (has_ctx) amb_redraw_page(&ctx, ui, ext);
                }
            }
            handled = 2u;
        } else {
            ext->ui_flags &= ~AMB_UIF_COMBO_LATCH;
            int vu_edge = (vu && !ui->last_vol_up) ? 1 : 0;
            int vd_edge = (vd && !ui->last_vol_dn) ? 1 : 0;
#if defined(LK_FORGE_RW_EXT)
            int pw_edge = (pw != ui->last_pwr_seq) ? 1 : 0;
#else
            int pw_edge = (pw && !ui->last_pwr_seq) ? 1 : 0;
#endif

            if (vu_edge || vd_edge || pw_edge) {
                /* Update live key counters packed in ext->ui_flags[23:0] */
                uint32_t cu = AMB_UIF_GET_U(ext->ui_flags) + (uint32_t)vu_edge;
                uint32_t cd = AMB_UIF_GET_D(ext->ui_flags) + (uint32_t)vd_edge;
                uint32_t cp = AMB_UIF_GET_P(ext->ui_flags) + (uint32_t)pw_edge;
                ext->ui_flags = (ext->ui_flags & 0xFF000000u) |
                                (cu & 0xFFu) | ((cd & 0xFFu) << 8) | ((cp & 0xFFu) << 16);

                has_ctx = amb_init_ctx(api, ext, &ctx);
                int is_crash = amb_is_crash(api);

                if (ext->ui_screen == AMB_SCR_MAIN) {
                    uint32_t old_sel = ui->sel;
                    if (vu_edge || vd_edge) {
                        ui->sel = vu_edge
                            ? ((ui->sel == 0u) ? 4u : (ui->sel - 1u))
                            : ((ui->sel >= 4u) ? 0u : (ui->sel + 1u));
                        if (has_ctx) {
                            amb_anim_start_focus(&ctx, ext, ui, AMB_ANIM_FOCUS_MAIN, old_sel, ui->sel, (uint32_t)is_crash);
                            if (!is_crash && (ui->policy_flags & POLICY_FLAG_DEBUG_LOG)) {
                                amb_draw_debug_keys_hdr(&ctx, 52, 1646, (int32_t)ctx.fb.w - 52, 1);
                                abl_flush_rect(api, 116u, 1652u, (uint32_t)((int32_t)ctx.fb.w - 448), 54u);
                            }
                            started_anim = 1;
                        }
                        handled = 1u;
                    } else if (pw_edge) {
                        if (ui->sel == 4u) {
                            ext->ui_screen = AMB_SCR_TOOLS;
                            ext->ui_sub_sel = 0u;
                            if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, +1); started_anim = 1; }
                        } else {
                            ext->ui_flags = (ext->ui_flags & ~(0x0Fu << 24) & ~AMB_UIF_PREV_TOOLS) |
                                            ((ui->sel & 0x0Fu) << 24);
                            ui->dlg_choice = 0u; /* safe default: Cancel */
                            ext->ui_screen = AMB_SCR_MODAL;
                            if (has_ctx) {
                                amb_anim_cancel_ext(ext);
                                amb_draw_main_screen(&ctx, ui);
                                amb_dim_screen(&ctx, 92u);
                                amb_anim_start(&ctx, ext, ui, AMB_ANIM_MODAL_IN, 0u, 0u,
                                               0, 256, AMB_ANIM_DUR_MODAL_MS,
                                               ui->sel & 0x0Fu, 0u, 1);
                                abl_flush(api, &ctx.fb);
                                started_anim = 1;
                            }
                        }
                        handled = 1u;
                    }
                } else if (ext->ui_screen == AMB_SCR_TOOLS) {
                    uint32_t old_sub = ext->ui_sub_sel;
                    if (vu_edge || vd_edge) {
                        ext->ui_sub_sel = vu_edge
                            ? ((ext->ui_sub_sel == 0u) ? 5u : (ext->ui_sub_sel - 1u))
                            : ((ext->ui_sub_sel >= 5u) ? 0u : (ext->ui_sub_sel + 1u));
                        if (has_ctx) {
                            amb_anim_start_focus(&ctx, ext, ui, AMB_ANIM_FOCUS_TOOLS, old_sub, ext->ui_sub_sel, 0u);
                            started_anim = 1;
                        }
                        handled = 1u;
                    } else if (pw_edge) {
                        if (ext->ui_sub_sel == 1u) {
                            ext->ui_screen = AMB_SCR_CONFIG;
                            ext->ui_sub_sel = 0u;
                            if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, +1); started_anim = 1; }
                        } else if (ext->ui_sub_sel == 2u) {
                            ext->ui_screen = AMB_SCR_CRASH;
                            if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, +1); started_anim = 1; }
                        } else if (ext->ui_sub_sel == 3u) {
                            /* Live theme switch: Deep Space Aurora -> Classic ABL */
                            amb_anim_cancel_ext(ext);
                            (void)amb_flip_policy_bit(api, ui, POLICY_FLAG_UI_CLASSIC);
                            if (api->info) api->info("SLTX-C:THEME_CLASSIC");
                            (void)abl_on_fastboot_logo(api);
                        }
#if defined(LK_FORGE_AB_SLOTS)
                        else if (ext->ui_sub_sel == 0u || ext->ui_sub_sel == 4u) {
                            /* Row 0 = switch active slot (act 5), Row 4 = reset A/B retries (act 6):
                             * open the shared confirm modal, safe default Cancel. */
                            uint32_t tool_act = (ext->ui_sub_sel == 0u) ? 5u : 6u;
                            ext->ui_flags = (ext->ui_flags & ~(0x0Fu << 24) & ~AMB_UIF_PREV_TOOLS) |
                                            (tool_act << 24) | AMB_UIF_PREV_TOOLS;
                            ui->dlg_choice = 0u; /* safe default: Cancel */
                            ext->ui_screen = AMB_SCR_MODAL;
                            if (has_ctx) {
                                amb_anim_cancel_ext(ext);
                                amb_draw_tools_screen(&ctx, ui, ext->ui_sub_sel);
                                amb_dim_screen(&ctx, 92u);
                                amb_anim_start(&ctx, ext, ui, AMB_ANIM_MODAL_IN, 0u, 0u,
                                               0, 256, AMB_ANIM_DUR_MODAL_MS,
                                               tool_act, 0u, 1);
                                abl_flush(api, &ctx.fb);
                                started_anim = 1;
                            }
                        }
#endif
                        else if (ext->ui_sub_sel == 5u) {
                            ext->ui_screen = AMB_SCR_MAIN;
                            if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, -1); started_anim = 1; }
                        }
                        handled = 1u;
                    }
                } else if (ext->ui_screen == AMB_SCR_CONFIG) {
                    uint32_t old_sub = ext->ui_sub_sel;
                    if (vu_edge || vd_edge) {
                        ext->ui_sub_sel = vu_edge
                            ? ((ext->ui_sub_sel == 0u) ? (AMB_CFG_ROW_COUNT - 1u) : (ext->ui_sub_sel - 1u))
                            : ((ext->ui_sub_sel >= (AMB_CFG_ROW_COUNT - 1u)) ? 0u : (ext->ui_sub_sel + 1u));
                        if (has_ctx) {
                            amb_anim_start_focus(&ctx, ext, ui, AMB_ANIM_FOCUS_CFG, old_sub, ext->ui_sub_sel, 0u);
                            started_anim = 1;
                        }
                        handled = 1u;
                    } else if (pw_edge) {
                        if (ext->ui_sub_sel == 0u) {
                            ext->ui_screen = AMB_SCR_TOOLS;
                            ext->ui_sub_sel = 1u;
                            if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, -1); started_anim = 1; }
                        } else {
                            uint32_t idx = ext->ui_sub_sel - 1u;
                            int was_on = amb_cfg_is_on(idx, ui->policy_flags);
                            uint32_t bit = amb_cfg_policy_bit(idx);
                            uint32_t flipped = amb_flip_policy_bit(api, ui, bit);
                            if (has_ctx) {
                                int now_on = amb_cfg_is_on(idx, ui->policy_flags);
                                if (flipped && now_on != was_on) {
                                    AmbAnimRt *rt = amb_get_rt(ext);
                                    int32_t fq8 = (rt && rt->kind == AMB_ANIM_SWITCH_CFG && rt->to_idx == ext->ui_sub_sel)
                                        ? rt->cur_y : (was_on ? 256 : 0);
                                    amb_anim_start(&ctx, ext, ui, AMB_ANIM_SWITCH_CFG,
                                                   ext->ui_sub_sel, ext->ui_sub_sel,
                                                   fq8, now_on ? 256 : 0, AMB_ANIM_DUR_SW_MS,
                                                   (uint32_t)now_on, 0u, 0);
                                    started_anim = 1;
                                } else {
                                    amb_draw_cfg_row(&ctx, ext->ui_sub_sel, ext->ui_sub_sel, ui->policy_flags, 1);
                                    abl_flush(api, &ctx.fb);
                                }
                            }
                        }
                        handled = 1u;
                    }
                } else if (ext->ui_screen == AMB_SCR_CRASH) {
                    if (pw_edge) {
                        ext->ui_screen = AMB_SCR_TOOLS;
                        ext->ui_sub_sel = 2u;
                        if (has_ctx) { amb_anim_start_page(&ctx, ext, ui, -1); started_anim = 1; }
                        handled = 1u;
                    }
                } else if (ext->ui_screen == AMB_SCR_MODAL) {
                    if (vu_edge || vd_edge) {
                        uint32_t old_ch = ui->dlg_choice ? 1u : 0u;
                        ui->dlg_choice = old_ch ? 0u : 1u;
                        if (has_ctx) {
                            AmbAnimRt *rt = amb_get_rt(ext);
                            int32_t fq8 = (rt && rt->kind == AMB_ANIM_MODAL_BTN)
                                ? rt->cur_y : (old_ch ? 256 : 0);
                            amb_anim_start(&ctx, ext, ui, AMB_ANIM_MODAL_BTN,
                                           old_ch, ui->dlg_choice,
                                           fq8, ui->dlg_choice ? 256 : 0, AMB_ANIM_DUR_FOCUS_MS,
                                           0u, 0u, 0);
                            started_anim = 1;
                        }
                        handled = 1u;
                    } else if (pw_edge) {
                        amb_anim_cancel_ext(ext);
                        uint32_t ch = ui->dlg_choice;
                        uint32_t act = AMB_UIF_GET_ACT(ext->ui_flags);
                        ext->ui_screen = (ext->ui_flags & AMB_UIF_PREV_TOOLS) ? AMB_SCR_TOOLS : AMB_SCR_MAIN;
                        ui->dlg_choice = 0u;
                        if (ch != 0u) {
                            if (act == 0u && has_ctx) {
                                amb_draw_main_screen(&ctx, ui);
                            }
                            amb_execute_action(api, has_ctx ? &ctx : NULL, act);
                            if (act != 0u && has_ctx) {
                                amb_redraw_page(&ctx, ui, ext);
                            }
                        } else if (has_ctx) {
                            amb_redraw_page(&ctx, ui, ext);
                        }
                        handled = 1u;
                    }
                }
            } else if (burst_pass == 0u) {
                AmbAnimRt *rt = amb_get_rt(ext);
                if (rt && rt->kind != AMB_ANIM_NONE) {
                    has_ctx = amb_init_ctx(api, ext, &ctx);
                    if (has_ctx) {
                        (void)amb_anim_tick(&ctx, ext, ui);
                        started_anim = 1;
                    }
                }
            }
        }

        if (started_anim && has_ctx && amb_anim_burst(&ctx, ext, ui, &vu, &vd, &pw)) {
            ui->last_vol_up = vu;
            ui->last_vol_dn = vd;
            ui->last_pwr_seq = pw;
            continue;
        }
        break;
    }

    ui->last_vol_up = vu;
    ui->last_vol_dn = vd;
    ui->last_pwr_seq = pw;
    return handled;
}

