#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/make_banner.py -- Reusable, data-driven hero banner generator.

Generates bilingual (EN + zh-CN) release-note cover banners on the shared
text-free base (changelog/assets/hero-base.png), with the LK-Forge chip logo
(up-arrow variant) rendered programmatically.

Everything is parameterized; nothing about a specific release is hardcoded.

Usage:
  python scripts/make_banner.py --version 2.5.1 \
      --summary "文档对齐 · CI 门禁 · 分支保护" \
      --summary-en "Docs parity · CI gate · Branch protection"

  # custom badges / output:
  python scripts/make_banner.py --version 2.6.0 --summary "..." --summary-en "..." \
      --badge "新架构" --badge "60 FPS" --out-dir changelog/assets

Output (per naming convention vX.Y.Z-<topic>.<ext>):
  changelog/assets/v<version>-hero.png       (English)
  changelog/assets/v<version>-hero-zh.png     (简体中文)

Subtitle rules (keep it tight):
  keyword phrases only, joined by " · ", at most 3 groups, no sentences.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = ROOT / "changelog" / "assets" / "hero-base.png"
DEFAULT_OUT = ROOT / "changelog" / "assets"

# ----------------------------------------------------------------------------
# Layout framework -- tweak freely; all sizes in px on a 1280x420 canvas.
# ----------------------------------------------------------------------------
W, H = 1280, 420

# === DESIGN SPEC v1 (1280x420) =============================================
# Safe margin:      48px on all four sides
# Spacing scale:    8 / 16 / 24 / 32 / 40 / 48 / 64  (8pt system)
# Type scale:       pill 16 · title 84 (auto-fit down) · summary 32 ·
#                   badge 17 · footer 13
# Horizontal zones: logo (x=48, 148px) --40px gap-- text column --48px-- right edge
# Vertical bands:   header  y 54..84    pill
#                   title   y 110..198  title (logo ink-center aligned)
#                   summary y 216..260  release summary
#                   bottom  y 334..372  badges right-aligned + footer left-aligned,
#                                       vertically centered in the band
# Showcase zone:    optional, right side; right margin 48; MUST end above the
#                   bottom band (<= y 326); single h=264, dual h=240 gap 24;
#                   text column auto-narrows to (showcase_left - 40 - TEXT_X)
# ============================================================================

MARGIN = 48
LOGO_SIZE = 148
LOGO_X = MARGIN
TEXT_X = LOGO_X + LOGO_SIZE + 40          # 236
PILL_Y = 54
PILL_H = 30
PILL_SIZE = 16
TITLE_Y = 110
TITLE_SIZE_MAX = 84
TITLE_MAX_W = W - MARGIN - TEXT_X         # text-only form
SUB_Y = 216
SUB_SIZE = 32
BOTTOM_Y = 334                             # bottom band top
BOTTOM_H = 38                              # badge pill height
BADGE_SIZE = 17
BADGE_RIGHT = MARGIN
FOOT_SIZE = 13
SCRIM_W = 1050                             # left readability scrim width

# showcase (optional 0-2 phone mockups on the right)
SHOWCASE_BOTTOM = 326                      # must stay above the bottom band
SHOWCASE_TOP = MARGIN
SHOWCASE_H_SINGLE = 264
SHOWCASE_H_DUAL = 240
SHOWCASE_GAP = 24
SHOWCASE_RIGHT = W - MARGIN
SHOWCASE_BEZEL = (16, 21, 30)
SHOWCASE_BORDER = (42, 58, 82)
SHOWCASE_PAD = 7
SHOWCASE_RADIUS = 20
SHOWCASE_SHOT_RADIUS = 14

TITLE_FILL = (255, 255, 255, 255)
SUB_FILL = (228, 236, 248, 255)
PILL_TXT = (150, 200, 255, 255)
PILL_BRD = (70, 140, 250, 230)
PILL_BG = (10, 22, 44, 175)
BADGE_BG = (10, 18, 34, 190)
BADGE_BRD = (255, 255, 255, 46)
BADGE_TXT = (228, 234, 244, 255)
FOOT_FILL = (146, 158, 180, 255)
BADGE_COLORS = [(96, 165, 250), (125, 211, 252), (74, 222, 128), (251, 146, 60)]

DEFAULT_BADGES_ZH = ["双语图文详记", "与 Releases 同步", "GPL-3.0"]
DEFAULT_BADGES_EN = ["Bilingual & Illustrated", "Synced with Releases", "GPL-3.0"]
FOOTER = "github.com/MengWanYu/lk-forge/changelog · GPL-3.0"

# ----------------------------------------------------------------------------
# Font discovery (Windows / Linux / macOS fallback chains)
# ----------------------------------------------------------------------------
_FONT_CHAINS = {
    "zh-bold": [
        r"C:\Windows\Fonts\msyhbd.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ],
    "zh": [
        r"C:\Windows\Fonts\msyh.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ],
    "latin-bold": [
        r"C:\Windows\Fonts\segoeuib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
    "latin": [
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
}


def load_font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CHAINS[kind]:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    raise FileNotFoundError(
        f"no font found for {kind!r}; install Noto Sans CJK / DejaVu, or edit _FONT_CHAINS"
    )


# ----------------------------------------------------------------------------
# LK-Forge chip logo (up-arrow variant), rendered from geometry -- no asset.
# Faithful to docs/assets/lk-forge-logo.svg structure with the hammer/anvil
# replaced by an up arrow (the "update" glyph).
# ----------------------------------------------------------------------------
def hex2rgb(s: str):
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def _lerp(c1, c2, t):
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def _grad(stops, t):
    if t <= stops[0][0]:
        return stops[0][1]
    if t >= stops[-1][0]:
        return stops[-1][1]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if p0 <= t <= p1:
            return _lerp(c0, c1, (t - p0) / max(p1 - p0, 1e-6))
    return stops[-1][1]


AURORA = [(0.0, hex2rgb("#8CE0FF")), (0.45, hex2rgb("#38BDF8")), (1.0, hex2rgb("#2272FF"))]
ARROW = [(0.0, hex2rgb("#F8FAFF")), (0.55, hex2rgb("#9BE2FF")), (1.0, hex2rgb("#38BDF8"))]
CORE = [(0.0, hex2rgb("#121E36")), (1.0, hex2rgb("#090F1D"))]
BGLOW = [(0.0, hex2rgb("#173D82")), (0.48, hex2rgb("#0B1933")), (1.0, hex2rgb("#07090D"))]


def render_logo(size: int = 512) -> Image.Image:
    SS = 4
    C = size * SS

    yy, xx = np.mgrid[0:C, 0:C]
    d = np.clip(np.sqrt((xx - 0.50 * C) ** 2 + (yy - 0.46 * C) ** 2) / (0.54 * C), 0, 1)
    col = np.zeros((C, C, 3), dtype=np.uint8)
    for lo, hi, c0, c1 in [(0.0, 0.48, BGLOW[0][1], BGLOW[1][1]),
                           (0.48, 1.0, BGLOW[1][1], BGLOW[2][1])]:
        m = (d >= lo) & (d <= hi)
        t = ((d - lo) / (hi - lo))[:, :, None]
        col[m] = (np.array(c0) * (1 - t) + np.array(c1) * t)[m].astype(np.uint8)
    bgm = Image.new("L", (C, C), 0)
    ImageDraw.Draw(bgm).rounded_rectangle([0, 0, C - 1, C - 1], 96 * SS, fill=255)
    logo = Image.new("RGBA", (C, C), (0, 0, 0, 0))
    logo.paste(Image.fromarray(col), (0, 0), bgm)

    def T(p):
        return ((24.6 + p[0] * 5.2) * SS, (24.6 + p[1] * 5.2) * SS)

    gx0, gy0, gx1, gy1 = 0.12 * 88, 0.08 * 88, 0.88 * 88, 0.92 * 88
    ax, ay = gx1 - gx0, gy1 - gy0
    gn = ax * ax + ay * ay

    def g_t(gx, gy):
        return ((gx - gx0) * ax + (gy - gy0) * ay) / gn

    layer = Image.new("RGBA", (C, C), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)

    for (px_, py_), pw, ph in [
        *((p, 7, 11) for p in [(28, 8), (42, 8), (56, 8), (28, 70), (42, 70), (56, 70)]),
        *((p, 11, 7) for p in [(8, 28), (8, 42), (8, 56), (70, 28), (70, 42), (70, 56)]),
    ]:
        c = _grad(AURORA, g_t(px_ + pw / 2, py_ + ph / 2))
        b0, b1 = T((px_, py_)), T((px_ + pw, py_ + ph))
        ld.rounded_rectangle([b0[0], b0[1], b1[0], b1[1]], 1.2 * 5.2 * SS, fill=c + (255,))

    # chip frame ring (rounded outer 18..71 r5.5, inner 24..65)
    f0, f1 = T((18, 18)), T((71, 71))
    fb = [int(f0[0]), int(f0[1]), int(f1[0]), int(f1[1])]
    fw, fh = fb[2] - fb[0] + 1, fb[3] - fb[1] + 1
    fg = Image.new("RGB", (fw, fh))
    fp = fg.load()
    for py in range(fh):
        for px in range(fw):
            gx = ((fb[0] + px) / SS - 24.6) / 5.2
            gy = ((fb[1] + py) / SS - 24.6) / 5.2
            fp[px, py] = _grad(AURORA, g_t(gx, gy))
    ring = Image.new("L", (fw, fh), 0)
    rd = ImageDraw.Draw(ring)
    rd.rounded_rectangle([0, 0, fw - 1, fh - 1], 5.5 * 5.2 * SS, fill=255)
    i0, i1 = T((24, 24)), T((65, 65))
    rd.rectangle([int(i0[0]) - fb[0], int(i0[1]) - fb[1],
                  int(i1[0]) - fb[0], int(i1[1]) - fb[1]], fill=0)
    layer.paste(fg, (fb[0], fb[1]), ring)

    # core (vertical gradient)
    c0, c1 = T((24, 24)), T((65, 65))
    cw, ch = int(c1[0] - c0[0]) + 1, int(c1[1] - c0[1]) + 1
    core = Image.new("RGB", (cw, ch))
    cp = core.load()
    for py in range(ch):
        cc = _grad(CORE, py / max(ch - 1, 1))
        for px in range(cw):
            cp[px, py] = cc
    layer.paste(core, (int(c0[0]), int(c0[1])))

    # gradient polygon fill (mask-local coordinates!)
    def diag_fill(poly, stops):
        pts = [T(p) for p in poly]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        gw, gh = int(x1 - x0) + 2, int(y1 - y0) + 2
        g = Image.new("RGB", (gw, gh))
        gp = g.load()
        for py in range(gh):
            for px in range(gw):
                gx = ((x0 + px) / SS - 24.6) / 5.2
                gy = ((y0 + py) / SS - 24.6) / 5.2
                gp[px, py] = _grad(stops, g_t(gx, gy))
        mask = Image.new("L", (gw, gh), 0)
        ImageDraw.Draw(mask).polygon([(p[0] - x0, p[1] - y0) for p in pts], fill=255)
        layer.paste(g, (int(x0), int(y0)), mask)

    # up arrow (update glyph), centered in the core
    diag_fill([(44.5, 25), (56, 41), (49.5, 41), (49.5, 59),
               (39.5, 59), (39.5, 41), (33, 41)], ARROW)

    glow = layer.filter(ImageFilter.GaussianBlur(1.6 * 5.2 * SS / 2))
    logo.alpha_composite(glow)
    logo.alpha_composite(layer)
    return logo.resize((size, size), Image.LANCZOS)


# ----------------------------------------------------------------------------
# Banner compositor
# ----------------------------------------------------------------------------
def fit_font(kind: str, text: str, max_w: int, start_size: int) -> ImageFont.FreeTypeFont:
    size = start_size
    while size > 20:
        f = load_font(kind, size)
        if ImageDraw.Draw(Image.new("RGB", (8, 8))).textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return load_font(kind, 20)


def shadow_text(draw, xy, text, fnt, fill):
    x, y = xy
    draw.text((x + 2, y + 2), text, font=fnt, fill=(0, 0, 0, 170))
    draw.text((x, y), text, font=fnt, fill=fill)


def rounded_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0]-1, size[1]-1], radius, fill=255)
    return m


def draw_phone(canvas, draw, img, x, y, h):
    """Draw a phone bezel with screenshot `img` scaled to height h at (x, y)."""
    w = round(img.width * h / img.height)
    pad = SHOWCASE_PAD
    bw, bh = w + pad * 2, h + pad * 2
    draw.rounded_rectangle([x, y, x + bw, y + bh], SHOWCASE_RADIUS,
                           fill=SHOWCASE_BEZEL, outline=SHOWCASE_BORDER, width=2)
    shot = img.resize((w, h), Image.LANCZOS).convert("RGB")
    canvas.paste(shot, (x + pad, y + pad), rounded_mask((w, h), SHOWCASE_SHOT_RADIUS))
    return bw


def make_banner(base: Image.Image, logo: Image.Image, *, version: str, summary: str,
                zh: bool, badges: list[str],
                showcase: list[Image.Image] | None = None) -> Image.Image:
    showcase = [im.convert("RGB") for im in (showcase or [])][:2]
    canvas = base.convert("RGBA").copy()

    # left readability scrim
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    op = ov.load()
    for x in range(min(SCRIM_W, W)):
        a = int(115 * (1 - x / SCRIM_W))
        if a > 0:
            for y in range(H):
                op[x, y] = (3, 7, 14, a)
    canvas = Image.alpha_composite(canvas, ov)
    draw = ImageDraw.Draw(canvas, "RGBA")

    if zh:
        pill = "更新日志 · 图文详记"
        title = f"LK-Forge v{version} 更新日志"
        f_title_kind, f_rest_kind = "zh-bold", "zh"
        default_badges = DEFAULT_BADGES_ZH
    else:
        pill = "RELEASE NOTES · ILLUSTRATED"
        title = f"LK-Forge v{version} Release Notes"
        f_title_kind, f_rest_kind = "latin-bold", "latin"
        default_badges = DEFAULT_BADGES_EN
    badge_list = badges or default_badges

    # ---- showcase geometry (computed first: it bounds the text column) ----
    phones = []  # (image, phone_h, bezel_w, bezel_h)
    if showcase:
        ph = SHOWCASE_H_SINGLE if len(showcase) == 1 else SHOWCASE_H_DUAL
        for im in showcase:
            pw_ = round(im.width * ph / im.height) + SHOWCASE_PAD * 2
            phones.append((im, ph, pw_, ph + SHOWCASE_PAD * 2))
    if phones:
        group_w = sum(p[2] for p in phones) + SHOWCASE_GAP * (len(phones) - 1)
        showcase_left = SHOWCASE_RIGHT - group_w
        title_max_w = showcase_left - 40 - TEXT_X
    else:
        title_max_w = TITLE_MAX_W

    # ---- title font (auto-fit to the available column width) ----
    f_title = fit_font(f_title_kind, title, title_max_w, TITLE_SIZE_MAX)

    # ---- logo: ink-center optical alignment with the title line ----
    bbox = f_title.getbbox(title)
    ink_cy = TITLE_Y + (bbox[1] + bbox[3]) / 2
    logo_y = int(ink_cy - LOGO_SIZE / 2)
    canvas.alpha_composite(logo.resize((LOGO_SIZE, LOGO_SIZE), Image.LANCZOS), (LOGO_X, logo_y))

    # ---- header band: pill ----
    f_pill = load_font(f_rest_kind, PILL_SIZE)
    pw = draw.textlength(pill, font=f_pill)
    draw.rounded_rectangle([TEXT_X, PILL_Y, TEXT_X + pw + 30, PILL_Y + PILL_H - 1], 15,
                           fill=PILL_BG, outline=PILL_BRD, width=1)
    draw.text((TEXT_X + 15, PILL_Y + (PILL_H - PILL_SIZE) // 2 - 1), pill,
              font=f_pill, fill=PILL_TXT)

    # ---- title band + summary band ----
    shadow_text(draw, (TEXT_X - 2, TITLE_Y), title, f_title, TITLE_FILL)
    f_sub = fit_font(f_rest_kind, summary, title_max_w, SUB_SIZE)
    shadow_text(draw, (TEXT_X, SUB_Y), summary, f_sub, SUB_FILL)

    # ---- bottom band: badges right-aligned, footer left-aligned ----
    f_badge = load_font(f_rest_kind, BADGE_SIZE)
    widths = [int(draw.textlength(t, font=f_badge)) + 38 for t in badge_list[:4]]
    total = sum(widths) + 12 * (len(widths) - 1)
    x = W - BADGE_RIGHT - total
    for i, (text, bw) in enumerate(zip(badge_list[:4], widths)):
        color = BADGE_COLORS[i % len(BADGE_COLORS)]
        draw.rounded_rectangle([x, BOTTOM_Y, x + bw, BOTTOM_Y + BOTTOM_H - 1], 17,
                               fill=BADGE_BG, outline=BADGE_BRD, width=1)
        draw.ellipse([x + 14, BOTTOM_Y + 14, x + 22, BOTTOM_Y + 22], fill=color + (255,))
        draw.text((x + 30, BOTTOM_Y + (BOTTOM_H - BADGE_SIZE) // 2), text,
                  font=f_badge, fill=BADGE_TXT)
        x += bw + 12

    f_foot = load_font("latin", FOOT_SIZE)
    draw.text((LOGO_X, BOTTOM_Y + (BOTTOM_H - FOOT_SIZE) // 2 - 1), FOOTER,
              font=f_foot, fill=FOOT_FILL)

    # ---- showcase zone (vertically centered between top margin and bottom band) ----
    if phones:
        zone_h = SHOWCASE_BOTTOM - SHOWCASE_TOP
        x = SHOWCASE_RIGHT - group_w
        for im, ph, pw_, bh in phones:
            y = SHOWCASE_TOP + (zone_h - bh) // 2
            draw_phone(canvas, draw, im, x, y, ph)
            x += pw_ + SHOWCASE_GAP

    return canvas.convert("RGB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", required=True, help="release version, e.g. 2.5.1")
    ap.add_argument("--summary", required=True, help="zh subtitle: keyword phrases joined by '·' (<=3)")
    ap.add_argument("--summary-en", required=True, help="en subtitle: keyword phrases joined by '·' (<=3)")
    ap.add_argument("--badge", action="append", default=[],
                    help="custom badge (repeatable); defaults to static info badges")
    ap.add_argument("--showcase", action="append", default=[], metavar="IMG",
                    help="optional showcase screenshot in a phone bezel, right side "
                         "(repeatable, max 2; e.g. ABL + Aurora theme UIs)")
    ap.add_argument("--base", type=Path, default=DEFAULT_BASE, help="text-free base image")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--logo-out", action="store_true",
                    help="also save the standalone logo as lk-forge-logo-512.png")
    args = ap.parse_args()

    if not args.base.is_file():
        print(f"error: base image not found: {args.base}", file=sys.stderr)
        return 1
    if len(args.summary) > 40 or len(args.summary_en) > 60:
        print("error: summary too long -- keep it to keyword phrases (<=3 groups)", file=sys.stderr)
        return 1

    base = Image.open(args.base)
    logo = render_logo()
    showcase = [Image.open(p) for p in args.showcase]
    if len(showcase) > 2:
        print("error: at most 2 showcase images", file=sys.stderr)
        return 1
    args.out_dir.mkdir(parents=True, exist_ok=True)

    for zh, name in ((False, f"v{args.version}-hero.png"),
                     (True, f"v{args.version}-hero-zh.png")):
        summary = args.summary if zh else args.summary_en
        img = make_banner(base, logo, version=args.version, summary=summary,
                          zh=zh, badges=args.badge, showcase=showcase)
        out = args.out_dir / name
        img.save(out, "PNG", optimize=True)
        print("saved", out)

    if args.logo_out:
        out = args.out_dir / "lk-forge-logo-512.png"
        logo.save(out, "PNG", optimize=True)
        print("saved", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
