"""Studio-grade social media PNG card renderer (Pillow, zero external API cost)
+ optional OpenAI-compatible AI illustration generator (/v1/images/generations).

Visual guarantees:
- Genuine Bold CJK font hierarchy (Noto Sans CJK SC Bold on Linux Docker / YaHei Bold on Windows)
  with automatic faux-bold stroke fallback if only single-weight font exists.
- CJK kinsoku line-breaking (no orphan leading punctuation, intact ASCII/number tokens).
- Uniform fixed pill height & baseline alignment across CJK and ASCII tags (#GTA6 == #今日热点).
- Magazine-grade structured numbered sub-cards (zero empty middle void) + high-contrast quote callout.
"""

import base64
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.config import DATA_DIR, DEFAULT_ACCOUNT_WATERMARK, sanitize_xhs_text
from app.db import get_all_app_settings

logger = logging.getLogger(__name__)

MEDIA_DIR = DATA_DIR / "media"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)

# (path, ttc_index) — For NotoSansCJK TTC, index 2 = Simplified Chinese (SC)
BOLD_FONT_CANDIDATES: List[Tuple[str, int]] = [
    (r"C:\Windows\Fonts\msyhbd.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc", 2),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", 0),
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
]

REGULAR_FONT_CANDIDATES: List[Tuple[str, int]] = [
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 2),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", 0),
]

# Strip emoji & pictograph ranges so Linux NotoSansCJK never renders tofu boxes (□□)
EMOJI_RE = re.compile(r"[\U00010000-\U0010FFFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
NO_LINE_START = set("、，。！？；：）】》”’.,!?;:%~—…")

CARD_THEMES: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    "ba_sky": {
        "bg_top": (232, 245, 255),
        "bg_bot": (253, 241, 246),
        "primary": (18, 138, 250),
        "bright": (79, 179, 255),
        "border": (159, 216, 255),
        "sub_bg": (244, 250, 255),
        "sub_border": (210, 234, 255),
        "watermark": (235, 245, 255),
        "text": (38, 52, 84),
        "muted": (98, 118, 152),
        "accent": (255, 130, 162),
        "accent_text": (196, 46, 86),
        "accent_soft": (255, 241, 245),
        "chip_bg": (236, 246, 255),
    },
    "minimal_ink": {
        "bg_top": (243, 245, 248),
        "bg_bot": (235, 239, 244),
        "primary": (38, 53, 70),
        "bright": (84, 99, 116),
        "border": (200, 210, 222),
        "sub_bg": (247, 249, 251),
        "sub_border": (222, 228, 236),
        "watermark": (238, 241, 246),
        "text": (34, 40, 48),
        "muted": (104, 116, 132),
        "accent": (72, 86, 104),
        "accent_text": (38, 53, 70),
        "accent_soft": (242, 245, 249),
        "chip_bg": (240, 243, 247),
    },
    "magazine_red": {
        "bg_top": (254, 243, 242),
        "bg_bot": (255, 249, 241),
        "primary": (200, 58, 51),
        "bright": (228, 98, 90),
        "border": (242, 182, 178),
        "sub_bg": (255, 249, 248),
        "sub_border": (247, 216, 214),
        "watermark": (253, 238, 237),
        "text": (42, 36, 36),
        "muted": (118, 102, 102),
        "accent": (200, 58, 51),
        "accent_text": (168, 36, 30),
        "accent_soft": (254, 240, 239),
        "chip_bg": (254, 242, 241),
    },
    "emerald_tea": {
        "bg_top": (234, 250, 243),
        "bg_bot": (244, 252, 248),
        "card_bg": (255, 255, 255),
        "primary": (19, 152, 105),
        "on_primary": (255, 255, 255),
        "bright": (58, 188, 142),
        "border": (152, 226, 196),
        "sub_bg": (243, 252, 248),
        "sub_border": (204, 238, 222),
        "watermark": (232, 248, 240),
        "text": (34, 56, 48),
        "muted": (92, 122, 110),
        "accent": (19, 152, 105),
        "accent_text": (13, 118, 80),
        "accent_soft": (235, 250, 244),
        "chip_bg": (235, 250, 244),
    },
    "memo_note": {
        "bg_top": (248, 241, 224),
        "bg_bot": (244, 234, 212),
        "card_bg": (255, 253, 247),
        "primary": (204, 126, 18),
        "on_primary": (255, 255, 255),
        "bright": (234, 168, 62),
        "border": (232, 206, 152),
        "sub_bg": (253, 248, 234),
        "sub_border": (238, 220, 178),
        "watermark": (245, 236, 214),
        "text": (46, 42, 36),
        "muted": (132, 116, 94),
        "accent": (222, 142, 28),
        "accent_text": (166, 94, 8),
        "accent_soft": (255, 246, 220),
        "chip_bg": (254, 247, 227),
    },
    "bold_poster": {
        "bg_top": (16, 19, 28),
        "bg_bot": (26, 31, 46),
        "card_bg": (24, 29, 42),
        "primary": (255, 212, 59),
        "on_primary": (20, 23, 34),
        "bright": (255, 176, 32),
        "border": (68, 78, 106),
        "sub_bg": (34, 41, 59),
        "sub_border": (62, 73, 102),
        "watermark": (36, 43, 62),
        "text": (244, 247, 255),
        "muted": (162, 174, 202),
        "accent": (255, 212, 59),
        "accent_text": (255, 212, 59),
        "accent_soft": (44, 42, 28),
        "chip_bg": (38, 46, 66),
    },
}


def _get_card_palette(theme_id: str) -> Dict[str, Tuple[int, int, int]]:
    pal = dict(CARD_THEMES.get(theme_id) or CARD_THEMES["ba_sky"])
    pal.setdefault("card_bg", (255, 255, 255))
    pal.setdefault("on_primary", (255, 255, 255))
    return pal


def _get_watermark_text(article: Optional[Dict[str, Any]] = None) -> str:
    if article and article.get("account_watermark"):
        return _clean_text(str(article["account_watermark"]))[:36]
    try:
        saved = get_all_app_settings()
        wm = _clean_text(saved.get("account_watermark") or "")
        if wm:
            return wm[:36]
    except Exception:
        pass
    return DEFAULT_ACCOUNT_WATERMARK


def _clean_text(text: str) -> str:
    return EMOJI_RE.sub("", str(text or "")).strip()


def _find_dynamic_noto(bold: bool) -> Optional[Tuple[str, int]]:
    roots = ["/usr/share/fonts", "/usr/local/share/fonts"]
    keyword = "bold" if bold else "regular"
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for fn in files:
                low = fn.lower()
                if ("noto" in low and "cjk" in low and "sans" in low) and (keyword in low):
                    full = os.path.join(dirpath, fn)
                    return (full, 2 if low.endswith(".ttc") else 0)
    return None


def _load_font(size: int, bold: bool = False) -> Tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int]:
    """Returns (font, extra_stroke_width). Uses stroke_width=1 if bold requested on a single-weight font."""
    candidates = list(BOLD_FONT_CANDIDATES if bold else REGULAR_FONT_CANDIDATES)
    dyn = _find_dynamic_noto(bold)
    if dyn:
        candidates.insert(0, dyn)

    for path, idx in candidates:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size=size, index=idx) if path.lower().endswith(".ttc") else ImageFont.truetype(path, size=size)
                is_true_bold = ("bold" in path.lower()) or ("bd." in path.lower()) or ("black" in path.lower()) or ("simhei" in path.lower())
                stroke = 1 if (bold and not is_true_bold and size >= 34) else 0
                return font, stroke
            except Exception:
                try:
                    font = ImageFont.truetype(path, size=size)
                    is_true_bold = ("bold" in path.lower()) or ("bd." in path.lower())
                    stroke = 1 if (bold and not is_true_bold and size >= 34) else 0
                    return font, stroke
                except Exception:
                    continue
    return ImageFont.load_default(), 0


def _draw_text(
    draw: ImageDraw.ImageDraw,
    pos: Tuple[int, int],
    text: str,
    font_pair: Tuple[Any, int],
    fill: Tuple[int, int, int],
) -> None:
    font, stroke = font_pair
    if stroke > 0:
        draw.text(pos, text, font=font, fill=fill, stroke_width=stroke, stroke_fill=fill)
    else:
        draw.text(pos, text, font=font, fill=fill)


def _tokenize_cjk(text: str) -> List[str]:
    """Split text into tokens keeping ASCII words/numbers intact and CJK chars separate."""
    return re.findall(r"[A-Za-z0-9]+(?:[.%+-][A-Za-z0-9]+)*|.", text)


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font_pair: Tuple[Any, int],
    max_width: int,
    max_lines: int = 4,
) -> List[str]:
    """Wrap text with CJK kinsoku rules (no orphan leading punctuation, no broken ASCII tokens)."""
    font, _ = font_pair
    text = _clean_text(text)
    if not text:
        return []

    tokens = _tokenize_cjk(text)
    lines: List[str] = []
    current = ""

    for tok in tokens:
        if tok == "\n":
            if current:
                lines.append(current)
                current = ""
            continue
        candidate = current + tok
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width or not current:
            current = candidate
        else:
            # CJK kinsoku: never start a new line with closing/pause punctuation
            if len(tok) == 1 and tok in NO_LINE_START:
                current += tok
                continue
            lines.append(current)
            current = tok
            if len(lines) >= max_lines:
                break

    if current and len(lines) < max_lines:
        lines.append(current)
    elif current and len(lines) == max_lines:
        lines[-1] = lines[-1].rstrip("、，。！？；：") + "…"

    # Prevent tiny 1-2 char widow on last line if previous line can donate 2 chars cleanly
    if len(lines) >= 2 and len(lines[-1]) <= 2 and len(lines[-2]) >= 8:
        moved = lines[-2][-2:]
        if moved[0] not in NO_LINE_START:
            lines[-2] = lines[-2][:-2]
            lines[-1] = moved + lines[-1]

    return lines


def _draw_gradient_bg(img: Image.Image, top_rgb: Tuple[int, int, int], bottom_rgb: Tuple[int, int, int]) -> None:
    w, h = img.size
    draw = ImageDraw.Draw(img)
    for y in range(h):
        ratio = y / max(1, h - 1)
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b))


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font_pair: Tuple[Any, int],
    bg_color: Tuple[int, int, int],
    text_color: Tuple[int, int, int],
    border_color: Optional[Tuple[int, int, int]] = None,
    pad_x: int = 24,
    pad_y: int = 12,
) -> Tuple[int, int]:
    """Draws a uniform-height rounded pill (identical height for ASCII and CJK) and returns (w, h)."""
    font, _ = font_pair
    txt = _clean_text(text)
    ref_box = draw.textbbox((0, 0), "中文Ag", font=font)
    ref_h = ref_box[3] - ref_box[1]
    txt_box = draw.textbbox((0, 0), txt, font=font)
    tw = txt_box[2] - txt_box[0]
    w = tw + pad_x * 2
    h = ref_h + pad_y * 2
    draw.rounded_rectangle(
        [x, y, x + w, y + h],
        radius=h // 2,
        fill=bg_color,
        outline=border_color,
        width=2 if border_color else 0,
    )
    # Vertically center using uniform reference baseline so #GTA6 aligns cleanly with #吃瓜
    ty = y + pad_y - ref_box[1]
    _draw_text(draw, (x + pad_x - txt_box[0], ty), txt, font_pair, text_color)
    return w, h


def _fallback_slides_from_content(article: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = str(article.get("content") or "")
    paras = [p.strip() for p in raw.split("\n") if len(p.strip()) >= 12 and not p.strip().startswith("#")]
    slides: List[Dict[str, Any]] = []
    chunk_size = max(2, len(paras) // 3) if len(paras) >= 3 else 1
    for i in range(0, min(len(paras), chunk_size * 3), chunk_size):
        chunk = paras[i : i + chunk_size]
        if not chunk:
            continue
        headline = _clean_text(chunk[0])[:18]
        points = [_clean_text(p)[:40] for p in chunk[:3]]
        punchline = _clean_text(chunk[-1])[:36] if len(chunk) > 1 else ""
        slides.append(
            {
                "tag": f"看点 0{len(slides) + 1}",
                "headline": headline,
                "points": points,
                "punchline": punchline,
            }
        )
    return slides[:3]


def _render_xhs_cover(
    article: Dict[str, Any],
    slides: List[Dict[str, Any]],
    out_path: Path,
    theme_id: str = "ba_sky",
    platform: str = "xiaohongshu",
) -> None:
    """1080x1440 (3:4) portrait magazine cover for Xiaohongshu & WeChat Picture Mode (小绿书)."""
    W, H = 1080, 1440
    pal = _get_card_palette(theme_id)
    is_xhs = platform == "xiaohongshu"
    safe = sanitize_xhs_text if is_xhs else (lambda s: str(s or ""))

    img = Image.new("RGB", (W, H), pal["bg_top"])
    _draw_gradient_bg(img, pal["bg_top"], pal["bg_bot"])
    draw = ImageDraw.Draw(img)

    # Subtle geometric sky accents
    draw.polygon([(700, 0), (1080, 0), (1080, 400), (860, 400)], fill=pal["primary"])
    draw.polygon([(780, 0), (1080, 0), (1080, 280)], fill=pal["bright"])
    draw.ellipse([790, 1160, 1190, 1560], fill=pal["border"])

    # Main crisp card frame (adapts to light paper, warm memo, or bold dark poster)
    draw.rounded_rectangle([60, 82, W - 60, H - 82], radius=44, fill=pal["card_bg"], outline=pal["border"], width=4)

    # Top primary header strip
    draw.rounded_rectangle([104, 130, W - 104, 214], radius=24, fill=pal["primary"])
    f_top = _load_font(33, bold=True)
    date_str = article.get("article_date") or "TODAY"
    top_label = f"今日热瓜 & 冲浪速报  ·  {date_str}" if is_xhs else f"AI 科技 & 热点速报  ·  {date_str}"
    _draw_text(draw, (140, 152), top_label, f_top, pal["on_primary"])

    # Highlight yellow badge
    f_badge = _load_font(30, bold=True)
    badge_label = "小红书热梗吃瓜特辑" if is_xhs else "公众号小绿书 · 贴图精华"
    badge_bg = (48, 44, 26) if theme_id == "bold_poster" else (255, 249, 230)
    badge_fg = (255, 212, 59) if theme_id == "bold_poster" else (166, 115, 0)
    _draw_pill(draw, 104, 252, badge_label, f_badge, badge_bg, badge_fg, border_color=(255, 201, 63), pad_x=26, pad_y=12)

    # Giant bold title (sanitized for Xiaohongshu compliance)
    f_title = _load_font(70 if not is_xhs else 72, bold=True)
    raw_cover_title = safe(article.get("title") or ("今日全网热瓜大汇总" if is_xhs else "今日 AI 科技与热点速览"))
    title_lines = _wrap_text(draw, raw_cover_title, f_title, W - 216, max_lines=3)
    y = 352
    title_color = pal["primary"] if theme_id == "bold_poster" else pal["text"]
    for line in title_lines:
        _draw_text(draw, (104, y), line, f_title, title_color)
        y += 96

    # Accent underline bar
    draw.rounded_rectangle([104, y + 10, 270, y + 24], radius=7, fill=pal["accent"])
    y += 56

    # Middle "本期看点速览" Preview Box (fills middle cleanly and boosts swipe-through!)
    preview_heads = [safe(s.get("headline")) for s in slides[:3] if s.get("headline")]
    if preview_heads:
        box_h = 74 + len(preview_heads) * 76 + 18
        draw.rounded_rectangle([104, y, W - 104, y + box_h], radius=26, fill=pal["sub_bg"], outline=pal["sub_border"], width=2)
        _draw_text(draw, (136, y + 24), "本期高能看点速览", _load_font(28, bold=True), pal["primary"])
        py = y + 78
        f_prev = _load_font(34, bold=True)
        f_num = _load_font(24, bold=True)
        for idx, htxt in enumerate(preview_heads, 1):
            draw.ellipse([136, py + 4, 178, py + 46], fill=pal["primary"])
            _draw_text(draw, (150, py + 9), str(idx), f_num, pal["on_primary"])
            hl = _wrap_text(draw, htxt, f_prev, W - 320, max_lines=1)
            if hl:
                _draw_text(draw, (196, py + 3), hl[0], f_prev, pal["text"])
            py += 74
        y += box_h + 38

    # News keyword tags (uniform pill height!)
    keywords = [safe(k) for k in (article.get("tags") or [s.get("headline", "")[:8] for s in slides if s.get("headline")])]
    if keywords:
        y_m = max(y, H - 420)
        _draw_text(draw, (104, y_m), "本期看点关键词：", _load_font(28, bold=True), pal["muted"])
        f_chip = _load_font(28, bold=True)
        cx, cy = 104, y_m + 50
        for term in keywords[:6]:
            t = f"# {_clean_text(term)}"
            if len(t) <= 2:
                continue
            tb = draw.textbbox((0, 0), t, font=f_chip[0])
            est_w = (tb[2] - tb[0]) + 44
            if cx + est_w > W - 104:
                cx = 104
                cy += 68
            if cy > H - 270:
                break
            w_used, _ = _draw_pill(draw, cx, cy, t, f_chip, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=22, pad_y=11)
            cx += w_used + 14

    # Bottom swipe cue + custom account watermark
    draw.rounded_rectangle([104, H - 232, W - 104, H - 156], radius=22, fill=pal["chip_bg"], outline=pal["border"], width=2)
    cue_txt = "向左滑动看今日吃瓜精华卡片  >>>" if is_xhs else "左滑翻看今日科技与热点卡片  >>>"
    _draw_text(draw, (148, H - 211), cue_txt, _load_font(30, bold=True), pal["primary"])
    _draw_text(draw, (108, H - 134), _get_watermark_text(article), _load_font(24, bold=False), pal["muted"])

    img.save(out_path, format="PNG", optimize=True)


def _render_xhs_slide(
    slide: Dict[str, Any],
    idx: int,
    total: int,
    out_path: Path,
    theme_id: str = "ba_sky",
    platform: str = "xiaohongshu",
    watermark_text: str = "",
) -> None:
    """1080x1440 (3:4) swipeable portrait slide for Xiaohongshu & WeChat Picture Mode."""
    W, H = 1080, 1440
    pal = _get_card_palette(theme_id)
    is_xhs = platform == "xiaohongshu"
    safe = sanitize_xhs_text if is_xhs else (lambda s: str(s or ""))

    img = Image.new("RGB", (W, H), pal["bg_top"])
    slide_bot = pal["bg_bot"] if theme_id in ("bold_poster", "memo_note") else (250, 252, 255)
    _draw_gradient_bg(img, pal["bg_top"], slide_bot)
    draw = ImageDraw.Draw(img)

    # Main card
    draw.rounded_rectangle([54, 66, W - 54, H - 66], radius=40, fill=pal["card_bg"], outline=pal["border"], width=4)

    # Subtle oversized watermark number in top right (clear below page counter)
    _draw_text(draw, (W - 285, 175), f"{idx:02d}", _load_font(150, bold=True), pal["watermark"])

    # Header tag pill + page indicator
    f_tag = _load_font(30, bold=True)
    default_tag = f"今日热瓜 0{idx}" if is_xhs else f"今日看点 0{idx}"
    tag_text = safe(slide.get("tag") or default_tag)
    _draw_pill(draw, 100, 120, tag_text, f_tag, pal["primary"], pal["on_primary"], pad_x=26, pad_y=12)
    _draw_text(draw, (W - 200, 132), f"{idx + 1} / {total + 1}", _load_font(30, bold=True), pal["muted"])

    # Headline
    f_head = _load_font(58, bold=True)
    head_lines = _wrap_text(draw, safe(slide.get("headline") or ""), f_head, W - 220, max_lines=3)
    y = 228
    head_color = pal["primary"] if theme_id == "bold_poster" else pal["text"]
    for line in head_lines:
        _draw_text(draw, (100, y), line, f_head, head_color)
        y += 80

    draw.rounded_rectangle([100, y + 12, 240, y + 22], radius=5, fill=pal["bright"])
    y += 58

    # Numbered structured sub-cards (eliminates empty middle void!)
    f_body = _load_font(37, bold=False)
    f_num = _load_font(26, bold=True)
    points = [safe(p) for p in (slide.get("points") or []) if _clean_text(p)][:4]
    max_sub_bottom = H - 430

    for p_idx, pt in enumerate(points, 1):
        pt_lines = _wrap_text(draw, pt, f_body, W - 300, max_lines=3)
        if not pt_lines:
            continue
        card_h = max(112, len(pt_lines) * 56 + 48)
        if y + card_h > max_sub_bottom:
            break
        draw.rounded_rectangle([100, y, W - 100, y + card_h], radius=22, fill=pal["sub_bg"], outline=pal["sub_border"], width=2)
        # Number circle badge
        cy_badge = y + 32
        draw.ellipse([128, cy_badge, 174, cy_badge + 46], fill=pal["primary"])
        _draw_text(draw, (143, cy_badge + 6), str(p_idx), f_num, pal["on_primary"])
        ty = y + 28
        for pl in pt_lines:
            _draw_text(draw, (196, ty), pl, f_body, pal["text"])
            ty += 56
        y += card_h + 24

    # High-contrast MomoTalk Punchline Callout Box (inset rounded accent bar, crisp text)
    punch = _clean_text(safe(slide.get("punchline") or ""))
    if punch:
        box_top = H - 396
        box_bot = H - 154
        draw.rounded_rectangle([100, box_top, W - 100, box_bot], radius=28, fill=pal["accent_soft"], outline=pal["accent"], width=3)
        # Inset rounded vertical bar (strictly inside rounded corners!)
        draw.rounded_rectangle([126, box_top + 28, 138, box_bot - 28], radius=6, fill=pal["accent_text"])
        punch_label = "热梗神吐槽" if is_xhs else "热梗锐评"
        _draw_text(draw, (162, box_top + 28), punch_label, _load_font(31, bold=True), pal["accent_text"])
        f_punch = _load_font(38, bold=True)
        p_lines = _wrap_text(draw, punch, f_punch, W - 304, max_lines=3)
        py = box_top + 84
        for pl in p_lines:
            _draw_text(draw, (162, py), pl, f_punch, pal["text"])
            py += 54

    # Crisp magazine footer line with custom account watermark
    _draw_text(draw, (104, H - 118), watermark_text or _get_watermark_text(), _load_font(24, bold=False), pal["muted"])
    img.save(out_path, format="PNG", optimize=True)


def _render_wechat_cover_235(article: Dict[str, Any], out_path: Path, theme_id: str = "ba_sky") -> None:
    """1410x600 (exact 2.35:1) official WeChat Official Account primary cover banner."""
    W, H = 1410, 600
    pal = _get_card_palette(theme_id)
    bg_a = pal["bg_top"] if theme_id == "bold_poster" else pal["primary"]
    bg_b = pal["bg_bot"] if theme_id == "bold_poster" else pal["bright"]
    img = Image.new("RGB", (W, H), bg_a)
    _draw_gradient_bg(img, bg_a, bg_b)
    draw = ImageDraw.Draw(img)

    if theme_id != "bold_poster":
        draw.polygon([(940, 0), (1410, 0), (1410, 600), (1140, 600)], fill=pal["bright"])
    draw.rounded_rectangle([42, 38, W - 42, H - 38], radius=30, fill=pal["card_bg"], outline=pal["border"], width=3)

    date_str = article.get("article_date") or ""
    f_badge = _load_font(26, bold=True)
    bw, _ = _draw_pill(draw, 86, 72, "AI 科技前沿 · 深度锐评", f_badge, pal["primary"], pal["on_primary"], pad_x=24, pad_y=10)
    date_bg = (48, 44, 26) if theme_id == "bold_poster" else (255, 249, 230)
    date_fg = (255, 212, 59) if theme_id == "bold_poster" else (166, 115, 0)
    _draw_pill(draw, 86 + bw + 14, 72, date_str, f_badge, date_bg, date_fg, border_color=(255, 201, 63), pad_x=22, pad_y=10)

    # Bold Title (fits up to 30 chars cleanly in 2 balanced lines)
    f_title = _load_font(62, bold=True)
    lines = _wrap_text(draw, article.get("title") or "今日 AI 科技与热点速览", f_title, W - 180, max_lines=2)
    y = 178 if len(lines) == 2 else 218
    t_color = pal["primary"] if theme_id == "bold_poster" else pal["text"]
    for line in lines:
        _draw_text(draw, (86, y), line, f_title, t_color)
        y += 88

    # Accent bar + uniform-height keyword tags
    draw.rounded_rectangle([86, H - 172, 236, H - 160], radius=6, fill=pal["accent"])
    keywords = article.get("tags") or [s.get("headline", "")[:10] for s in (article.get("slides") or []) if s.get("headline")]
    f_chip = _load_font(25, bold=True)
    cx = 86
    for term in keywords[:5]:
        t = f"# {_clean_text(term)}"
        if len(t) <= 2:
            continue
        tb = draw.textbbox((0, 0), t, font=f_chip[0])
        est_w = (tb[2] - tb[0]) + 40
        if cx + est_w > W - 360:
            break
        w_used, _ = _draw_pill(draw, cx, H - 136, t, f_chip, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=20, pad_y=9)
        cx += w_used + 14

    wm = _get_watermark_text(article)
    f_wm = _load_font(22, bold=False)
    wb = draw.textbbox((0, 0), wm, font=f_wm[0])
    _draw_text(draw, (W - 86 - (wb[2] - wb[0]), H - 108), wm, f_wm, pal["muted"])

    img.save(out_path, format="PNG", optimize=True)


def _render_landscape_cover(article: Dict[str, Any], out_path: Path, theme_id: str = "ba_sky") -> None:
    """1280x720 (16:9) crisp bold cover banner for Toutiao."""
    W, H = 1280, 720
    pal = _get_card_palette(theme_id)
    bg_a = pal["bg_top"] if theme_id == "bold_poster" else pal["primary"]
    bg_b = pal["bg_bot"] if theme_id == "bold_poster" else pal["bright"]
    img = Image.new("RGB", (W, H), bg_a)
    _draw_gradient_bg(img, bg_a, bg_b)
    draw = ImageDraw.Draw(img)

    if theme_id != "bold_poster":
        draw.polygon([(830, 0), (1280, 0), (1280, 720), (1050, 720)], fill=pal["bright"])
    draw.rounded_rectangle([48, 48, W - 48, H - 48], radius=34, fill=pal["card_bg"], outline=pal["border"], width=3)

    plat = article.get("platform") or "wechat"
    badge_txt = "AI 科技前沿 · 深度锐评" if plat == "wechat" else "今日全网精华 · 一站看懂"
    date_str = article.get("article_date") or ""
    f_badge = _load_font(27, bold=True)
    bw, _ = _draw_pill(draw, 94, 90, badge_txt, f_badge, pal["primary"], pal["on_primary"], pad_x=24, pad_y=11)
    date_bg = (48, 44, 26) if theme_id == "bold_poster" else (255, 249, 230)
    date_fg = (255, 212, 59) if theme_id == "bold_poster" else (166, 115, 0)
    _draw_pill(draw, 94 + bw + 14, 90, date_str, f_badge, date_bg, date_fg, border_color=(255, 201, 63), pad_x=22, pad_y=11)

    # Bold Title
    f_title = _load_font(60, bold=True)
    lines = _wrap_text(draw, article.get("title") or "今日热点精华速览", f_title, W - 196, max_lines=3)
    y = 196
    t_color = pal["primary"] if theme_id == "bold_poster" else pal["text"]
    for line in lines:
        _draw_text(draw, (94, y), line, f_title, t_color)
        y += 84

    # Accent bar + uniform-height keyword tags
    draw.rounded_rectangle([94, H - 202, 240, H - 190], radius=6, fill=pal["accent"])
    keywords = article.get("tags") or [s.get("headline", "")[:10] for s in (article.get("slides") or []) if s.get("headline")]
    f_chip = _load_font(26, bold=True)
    cx = 94
    for term in keywords[:5]:
        t = f"# {_clean_text(term)}"
        if len(t) <= 2:
            continue
        tb = draw.textbbox((0, 0), t, font=f_chip[0])
        est_w = (tb[2] - tb[0]) + 40
        if cx + est_w > W - 94:
            break
        w_used, _ = _draw_pill(draw, cx, H - 162, t, f_chip, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=20, pad_y=10)
        cx += w_used + 14

    wm = _get_watermark_text(article)
    f_wm = _load_font(22, bold=False)
    wb = draw.textbbox((0, 0), wm, font=f_wm[0])
    _draw_text(draw, (W - 94 - (wb[2] - wb[0]), H - 94), wm, f_wm, pal["muted"])

    img.save(out_path, format="PNG", optimize=True)


def _render_landscape_slide(
    slide: Dict[str, Any],
    idx: int,
    out_path: Path,
    theme_id: str = "ba_sky",
    watermark_text: str = "",
) -> None:
    """1280x720 (16:9) structured summary graphic card for WeChat / Toutiao articles."""
    W, H = 1280, 720
    pal = _get_card_palette(theme_id)
    img = Image.new("RGB", (W, H), pal["bg_top"])
    slide_bot = pal["bg_bot"] if theme_id in ("bold_poster", "memo_note") else (250, 252, 255)
    _draw_gradient_bg(img, pal["bg_top"], slide_bot)
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([42, 38, W - 42, H - 38], radius=30, fill=pal["card_bg"], outline=pal["border"], width=3)
    _draw_text(draw, (W - 220, 62), f"{idx:02d}", _load_font(120, bold=True), pal["watermark"])

    f_tag = _load_font(25, bold=True)
    _draw_pill(draw, 82, 72, slide.get("tag") or f"精华要点 0{idx}", f_tag, pal["primary"], pal["on_primary"], pad_x=22, pad_y=9)

    f_head = _load_font(46, bold=True)
    h_lines = _wrap_text(draw, slide.get("headline") or "", f_head, W - 240, max_lines=2)
    y = 142
    h_color = pal["primary"] if theme_id == "bold_poster" else pal["text"]
    for hl in h_lines:
        _draw_text(draw, (82, y), hl, f_head, h_color)
        y += 62

    y += 14
    f_body = _load_font(30, bold=False)
    f_num = _load_font(20, bold=True)
    for p_idx, pt in enumerate((slide.get("points") or [])[:3], 1):
        p_lines = _wrap_text(draw, pt, f_body, W - 260, max_lines=2)
        if not p_lines:
            continue
        box_h = max(68, len(p_lines) * 42 + 24)
        if y + box_h > H - 208:
            break
        draw.rounded_rectangle([82, y, W - 82, y + box_h], radius=16, fill=pal["sub_bg"], outline=pal["sub_border"], width=2)
        draw.ellipse([104, y + 18, 138, y + 52], fill=pal["primary"])
        _draw_text(draw, (115, y + 22), str(p_idx), f_num, pal["on_primary"])
        ty = y + 14
        for pl in p_lines:
            _draw_text(draw, (156, ty), pl, f_body, pal["text"])
            ty += 42
        y += box_h + 14

    punch = _clean_text(slide.get("punchline") or "")
    if punch:
        draw.rounded_rectangle([82, H - 188, W - 82, H - 90], radius=20, fill=pal["accent_soft"], outline=pal["accent"], width=2)
        draw.rounded_rectangle([102, H - 168, 112, H - 110], radius=5, fill=pal["accent_text"])
        f_punch = _load_font(29, bold=True)
        pl = _wrap_text(draw, f"热梗锐评：{punch}", f_punch, W - 240, max_lines=2)
        py = H - 170 if len(pl) > 1 else H - 158
        for line in pl:
            _draw_text(draw, (130, py), line, f_punch, pal["accent_text"])
            py += 38

    if watermark_text:
        f_wm = _load_font(20, bold=False)
        wb = draw.textbbox((0, 0), watermark_text, font=f_wm[0])
        wm_h = wb[3] - wb[1]
        # Vertically centered cleanly between punchline bottom (H-90) and card border (H-38)
        wm_y = (H - 90) + ((52 - wm_h) // 2) - wb[1]
        _draw_text(draw, (W - 86 - (wb[2] - wb[0]), wm_y), watermark_text, f_wm, pal["muted"])

    img.save(out_path, format="PNG", optimize=True)


def get_runtime_image_config() -> Dict[str, str]:
    saved = get_all_app_settings()
    return {
        "api_key": (saved.get("image_api_key") or os.getenv("IMAGE_API_KEY", "")).strip(),
        "base_url": (saved.get("image_base_url") or os.getenv("IMAGE_BASE_URL", "https://api.siliconflow.cn/v1")).strip().rstrip("/"),
        "model": (saved.get("image_model") or os.getenv("IMAGE_MODEL", "Kwai-Kolors/Kolors")).strip(),
    }


def generate_ai_illustration(prompt: str, article_id: int, platform: str = "xiaohongshu") -> Optional[str]:
    cfg = get_runtime_image_config()
    if not cfg["api_key"] or not prompt.strip():
        return None
    size = "768x1024" if platform in ("xiaohongshu", "wechat_pic") else "1024x576"
    endpoint = f"{cfg['base_url']}/images/generations"
    headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
    payload = {
        "model": cfg["model"],
        "prompt": f"Clean anime-inspired editorial illustration, bright sky blue and pastel aesthetic, no text, {prompt}",
        "image_size": size,
        "size": size,
        "n": 1,
    }
    try:
        with httpx.Client(timeout=45.0, follow_redirects=True) as client:
            r = client.post(endpoint, headers=headers, json=payload)
            r.raise_for_status()
            data = r.json()
            item = (data.get("data") or data.get("images") or [None])[0]
            if not item:
                return None
            fname = f"art_{article_id}_ai_cover.png"
            out_path = MEDIA_DIR / fname
            if item.get("b64_json"):
                out_path.write_bytes(base64.b64decode(item["b64_json"]))
                return f"/api/media/{fname}"
            if item.get("url"):
                img_r = client.get(item["url"])
                img_r.raise_for_status()
                out_path.write_bytes(img_r.content)
                return f"/api/media/{fname}"
    except Exception as e:
        logger.warning("Optional AI illustration generation failed: %s", e)
    return None


def render_article_images(article: Dict[str, Any], include_ai_image: bool = True, theme_id: Optional[str] = None) -> List[str]:
    """Render full set of studio-grade PNG social cards for an article."""
    art_id = int(article["id"])
    platform = article.get("platform") or "xiaohongshu"
    theme = theme_id or article.get("theme") or "ba_sky"
    slides = article.get("slides") or _fallback_slides_from_content(article)
    urls: List[str] = []

    wm_text = _get_watermark_text(article)

    if platform in ("xiaohongshu", "wechat_pic"):
        cover_name = f"art_{art_id}_0_cover.png"
        _render_xhs_cover(article, slides, MEDIA_DIR / cover_name, theme_id=theme, platform=platform)
        urls.append(f"/api/media/{cover_name}")
        for idx, sl in enumerate(slides[:4], 1):
            sname = f"art_{art_id}_{idx}_slide.png"
            _render_xhs_slide(sl, idx, len(slides[:4]), MEDIA_DIR / sname, theme_id=theme, platform=platform, watermark_text=wm_text)
            urls.append(f"/api/media/{sname}")
    else:
        cover_name = f"art_{art_id}_0_cover.png"
        if platform == "wechat":
            _render_wechat_cover_235(article, MEDIA_DIR / cover_name, theme_id=theme)
        else:
            _render_landscape_cover(article, MEDIA_DIR / cover_name, theme_id=theme)
        urls.append(f"/api/media/{cover_name}")
        for idx, sl in enumerate(slides[:2], 1):
            sname = f"art_{art_id}_{idx}_slide.png"
            _render_landscape_slide(sl, idx, MEDIA_DIR / sname, theme_id=theme, watermark_text=wm_text)
            urls.append(f"/api/media/{sname}")

    if include_ai_image and article.get("cover_prompt"):
        ai_url = generate_ai_illustration(article["cover_prompt"], art_id, platform=platform)
        if ai_url:
            urls.append(ai_url)

    return urls
