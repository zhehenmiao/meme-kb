"""Social media visual card renderer (Pillow PNG, zero external API cost)
+ optional OpenAI-compatible AI illustration generator (/v1/images/generations).

Generates:
- Xiaohongshu (xiaohongshu): 1080x1440 (3:4) swipeable cover + content cards
- WeChat / Toutiao (wechat / toutiao): 1280x720 (16:9) cover banner + inline summary cards
"""

import base64
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.config import DATA_DIR
from app.db import get_all_app_settings

logger = logging.getLogger(__name__)

MEDIA_DIR = DATA_DIR / "media"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)

# Cross-platform Chinese font discovery (Windows / Linux Docker / macOS)
BOLD_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]

REGULAR_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]

# Remove supplementary-plane emoji that standard CJK TTF fonts render as tofu boxes
EMOJI_RE = re.compile(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]")


def _clean_text(text: str) -> str:
    return EMOJI_RE.sub("", str(text or "")).strip()


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = BOLD_FONT_CANDIDATES if bold else REGULAR_FONT_CANDIDATES
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int = 4) -> List[str]:
    text = _clean_text(text)
    if not text:
        return []
    lines: List[str] = []
    current = ""
    for ch in text:
        if ch == "\n":
            if current:
                lines.append(current)
                current = ""
            continue
        candidate = current + ch
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = ch
            if len(lines) >= max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    elif current and len(lines) == max_lines:
        lines[-1] = lines[-1][:-1] + "…"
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
    font,
    bg_color: Tuple[int, int, int],
    text_color: Tuple[int, int, int],
    border_color: Optional[Tuple[int, int, int]] = None,
    pad_x: int = 24,
    pad_y: int = 12,
) -> int:
    """Draws a rounded pill and returns its total width."""
    txt = _clean_text(text)
    bbox = draw.textbbox((0, 0), txt, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    w = tw + pad_x * 2
    h = th + pad_y * 2
    draw.rounded_rectangle(
        [x, y, x + w, y + h],
        radius=h // 2,
        fill=bg_color,
        outline=border_color,
        width=2 if border_color else 0,
    )
    draw.text((x + pad_x, y + pad_y - bbox[1]), txt, font=font, fill=text_color)
    return w


def _fallback_slides_from_content(article: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build slides automatically from article content when slides JSON is missing."""
    raw = str(article.get("content") or "")
    paras = [p.strip() for p in raw.split("\n") if len(p.strip()) >= 12]
    slides: List[Dict[str, Any]] = []
    chunk_size = max(2, len(paras) // 3) if len(paras) >= 3 else 1
    for i in range(0, min(len(paras), chunk_size * 3), chunk_size):
        chunk = paras[i : i + chunk_size]
        if not chunk:
            continue
        headline = _clean_text(chunk[0])[:22]
        points = [_clean_text(p)[:48] for p in chunk[:2]]
        punchline = _clean_text(chunk[-1])[:42] if len(chunk) > 1 else ""
        slides.append(
            {
                "tag": f"看点 0{len(slides) + 1}",
                "headline": headline,
                "points": points,
                "punchline": punchline,
            }
        )
    return slides[:3]


CARD_THEMES: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    "ba_sky": {
        "bg_top": (234, 246, 255),
        "bg_bot": (255, 240, 245),
        "primary": (18, 138, 250),
        "bright": (79, 179, 255),
        "border": (159, 216, 255),
        "text": (43, 59, 94),
        "muted": (104, 123, 156),
        "accent": (255, 143, 171),
        "accent_soft": (255, 240, 244),
        "chip_bg": (235, 246, 255),
    },
    "minimal_ink": {
        "bg_top": (244, 246, 248),
        "bg_bot": (236, 240, 244),
        "primary": (44, 62, 80),
        "bright": (87, 101, 116),
        "border": (205, 214, 224),
        "text": (38, 44, 52),
        "muted": (110, 122, 138),
        "accent": (87, 101, 116),
        "accent_soft": (245, 247, 250),
        "chip_bg": (240, 243, 247),
    },
    "magazine_red": {
        "bg_top": (254, 244, 243),
        "bg_bot": (255, 249, 242),
        "primary": (200, 62, 55),
        "bright": (228, 102, 95),
        "border": (242, 184, 181),
        "text": (44, 40, 40),
        "muted": (118, 104, 104),
        "accent": (200, 62, 55),
        "accent_soft": (253, 242, 242),
        "chip_bg": (253, 242, 242),
    },
    "emerald_tea": {
        "bg_top": (236, 251, 244),
        "bg_bot": (244, 252, 248),
        "primary": (21, 158, 110),
        "bright": (64, 192, 146),
        "border": (156, 229, 199),
        "text": (38, 59, 51),
        "muted": (96, 125, 113),
        "accent": (21, 158, 110),
        "accent_soft": (238, 252, 246),
        "chip_bg": (236, 251, 244),
    },
}


def _get_card_palette(theme_id: str) -> Dict[str, Tuple[int, int, int]]:
    return CARD_THEMES.get(theme_id) or CARD_THEMES["ba_sky"]


def _render_xhs_cover(article: Dict[str, Any], out_path: Path, theme_id: str = "ba_sky") -> None:
    """1080x1440 Xiaohongshu 3:4 high-CTR cover card with selectable theme palette."""
    W, H = 1080, 1440
    pal = _get_card_palette(theme_id)
    img = Image.new("RGB", (W, H), pal["bg_top"])
    _draw_gradient_bg(img, pal["bg_top"], pal["bg_bot"])
    draw = ImageDraw.Draw(img)

    # Geometric decorative accents
    draw.polygon([(680, 0), (1080, 0), (1080, 420), (840, 420)], fill=pal["primary"])
    draw.polygon([(760, 0), (1080, 0), (1080, 300)], fill=pal["bright"])
    draw.ellipse([780, 1140, 1180, 1540], fill=pal["border"])

    # Main crisp white rounded frame
    draw.rounded_rectangle([64, 96, W - 64, H - 96], radius=44, fill=(255, 255, 255), outline=pal["border"], width=4)

    # Top primary strip inside card
    draw.rounded_rectangle([110, 148, W - 110, 232], radius=24, fill=pal["primary"])
    f_top = _load_font(34, bold=True)
    date_str = article.get("article_date") or "TODAY"
    draw.text((146, 170), f"今日热瓜 & 冲浪速报  ·  {date_str}", font=f_top, fill=(255, 255, 255))

    # Yellow highlight badge
    f_badge = _load_font(32, bold=True)
    _draw_pill(draw, 110, 278, "小红书热梗吃瓜特辑", f_badge, (255, 249, 230), (166, 115, 0), border_color=(255, 201, 63), pad_x=28, pad_y=14)

    # Giant Title
    f_title = _load_font(78, bold=True)
    title_lines = _wrap_text(draw, article.get("title") or "今日全网热瓜大汇总", f_title, W - 220, max_lines=4)
    y = 395
    for line in title_lines:
        draw.text((110, y), line, font=f_title, fill=pal["text"])
        y += 108

    # Accent highlight bar
    draw.rounded_rectangle([110, y + 20, 290, y + 34], radius=7, fill=pal["accent"])

    # News keyword tags showcase
    keywords = article.get("tags") or [s.get("headline", "")[:10] for s in (article.get("slides") or []) if s.get("headline")]
    if keywords:
        f_sec = _load_font(30, bold=True)
        y_m = max(y + 72, 870)
        draw.text((110, y_m), "本期看点关键词：", font=f_sec, fill=pal["muted"])
        f_chip = _load_font(30, bold=True)
        cx, cy = 110, y_m + 58
        for term in keywords[:6]:
            t = f"# {_clean_text(term)}"
            if len(t) <= 2:
                continue
            bbox = draw.textbbox((0, 0), t, font=f_chip)
            est_w = (bbox[2] - bbox[0]) + 48
            if cx + est_w > W - 110:
                cx = 110
                cy += 72
            if cy > 1150:
                break
            w_used = _draw_pill(draw, cx, cy, t, f_chip, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=24, pad_y=12)
            cx += w_used + 16

    # Bottom swipe cue
    draw.rounded_rectangle([110, H - 226, W - 110, H - 144], radius=24, fill=pal["chip_bg"], outline=pal["border"], width=2)
    f_foot = _load_font(32, bold=True)
    draw.text((150, H - 204), "向左滑动看今日吃瓜精华卡片  >>>", font=f_foot, fill=pal["primary"])

    img.save(out_path, format="PNG", optimize=True)


def _render_xhs_slide(slide: Dict[str, Any], idx: int, total: int, out_path: Path, theme_id: str = "ba_sky") -> None:
    """1080x1440 Xiaohongshu swipeable content slide card."""
    W, H = 1080, 1440
    pal = _get_card_palette(theme_id)
    img = Image.new("RGB", (W, H), pal["bg_top"])
    _draw_gradient_bg(img, pal["bg_top"], (250, 252, 255))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([58, 72, W - 58, H - 72], radius=40, fill=(255, 255, 255), outline=pal["border"], width=4)

    f_tag = _load_font(32, bold=True)
    tag_text = slide.get("tag") or f"今日热瓜 0{idx}"
    _draw_pill(draw, 104, 128, tag_text, f_tag, pal["primary"], (255, 255, 255), pad_x=28, pad_y=13)
    draw.text((W - 210, 140), f"{idx + 1} / {total + 1}", font=_load_font(32, bold=True), fill=pal["muted"])

    f_head = _load_font(62, bold=True)
    head_lines = _wrap_text(draw, slide.get("headline") or "", f_head, W - 208, max_lines=3)
    y = 240
    for line in head_lines:
        draw.text((104, y), line, font=f_head, fill=pal["text"])
        y += 84

    draw.line([(104, y + 20), (W - 104, y + 20)], fill=pal["border"], width=3)
    y += 58

    f_body = _load_font(40, bold=False)
    for pt in (slide.get("points") or [])[:4]:
        pt_lines = _wrap_text(draw, pt, f_body, W - 255, max_lines=3)
        if not pt_lines:
            continue
        draw.ellipse([108, y + 14, 132, y + 38], fill=pal["bright"])
        for pl in pt_lines:
            draw.text((154, y), pl, font=f_body, fill=pal["text"])
            y += 60
        y += 28

    punch = _clean_text(slide.get("punchline") or "")
    if punch:
        box_top = max(y + 24, H - 390)
        box_bot = H - 135
        draw.rounded_rectangle([104, box_top, W - 104, box_bot], radius=28, fill=pal["accent_soft"], outline=pal["accent"], width=3)
        draw.rounded_rectangle([104, box_top, 122, box_bot], radius=8, fill=pal["accent"])
        draw.text((150, box_top + 26), "热梗神吐槽", font=_load_font(30, bold=True), fill=pal["accent"])
        f_punch = _load_font(38, bold=True)
        p_lines = _wrap_text(draw, punch, f_punch, W - 290, max_lines=3)
        py = box_top + 78
        for pl in p_lines:
            draw.text((150, py), pl, font=f_punch, fill=pal["text"])
            py += 54

    img.save(out_path, format="PNG", optimize=True)


def _render_landscape_cover(article: Dict[str, Any], out_path: Path, theme_id: str = "ba_sky") -> None:
    """1280x720 (16:9) cover banner for WeChat Official Account & Toutiao."""
    W, H = 1280, 720
    pal = _get_card_palette(theme_id)
    img = Image.new("RGB", (W, H), pal["primary"])
    _draw_gradient_bg(img, pal["primary"], pal["bright"])
    draw = ImageDraw.Draw(img)

    draw.polygon([(820, 0), (1280, 0), (1280, 720), (1040, 720)], fill=pal["bright"])
    draw.rounded_rectangle([54, 54, W - 54, H - 54], radius=34, fill=(255, 255, 255), outline=pal["border"], width=3)

    plat = article.get("platform") or "wechat"
    badge_txt = "AI 科技前沿 · 深度锐评" if plat == "wechat" else "今日全网精华 · 一站看懂"
    date_str = article.get("article_date") or ""
    f_badge = _load_font(28, bold=True)
    bw = _draw_pill(draw, 98, 96, badge_txt, f_badge, pal["primary"], (255, 255, 255), pad_x=24, pad_y=11)
    _draw_pill(draw, 98 + bw + 16, 96, date_str, f_badge, (255, 249, 230), (166, 115, 0), border_color=(255, 201, 63), pad_x=22, pad_y=11)

    f_title = _load_font(62, bold=True)
    lines = _wrap_text(draw, article.get("title") or "今日热点精华速览", f_title, W - 200, max_lines=3)
    y = 205
    for line in lines:
        draw.text((98, y), line, font=f_title, fill=pal["text"])
        y += 88

    draw.rounded_rectangle([98, H - 190, 240, H - 178], radius=6, fill=pal["accent"])
    keywords = article.get("tags") or [s.get("headline", "")[:10] for s in (article.get("slides") or []) if s.get("headline")]
    f_chip = _load_font(26, bold=True)
    cx = 98
    for term in keywords[:5]:
        t = f"#{_clean_text(term)}"
        if len(t) <= 1:
            continue
        bbox = draw.textbbox((0, 0), t, font=f_chip)
        est_w = (bbox[2] - bbox[0]) + 40
        if cx + est_w > W - 98:
            break
        w_used = _draw_pill(draw, cx, H - 154, t, f_chip, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=20, pad_y=10)
        cx += w_used + 14

    img.save(out_path, format="PNG", optimize=True)


def _render_landscape_slide(slide: Dict[str, Any], idx: int, out_path: Path, theme_id: str = "ba_sky") -> None:
    """1280x720 (16:9) inline summary graphic card for WeChat / Toutiao articles."""
    W, H = 1280, 720
    pal = _get_card_palette(theme_id)
    img = Image.new("RGB", (W, H), pal["bg_top"])
    _draw_gradient_bg(img, pal["bg_top"], (250, 252, 255))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([46, 42, W - 46, H - 42], radius=30, fill=(255, 255, 255), outline=pal["border"], width=3)
    f_tag = _load_font(26, bold=True)
    _draw_pill(draw, 86, 78, slide.get("tag") or f"精华要点 0{idx}", f_tag, pal["chip_bg"], pal["primary"], border_color=pal["border"], pad_x=22, pad_y=9)

    f_head = _load_font(48, bold=True)
    h_lines = _wrap_text(draw, slide.get("headline") or "", f_head, W - 180, max_lines=2)
    y = 152
    for hl in h_lines:
        draw.text((86, y), hl, font=f_head, fill=pal["text"])
        y += 66

    y += 18
    f_body = _load_font(32, bold=False)
    for pt in (slide.get("points") or [])[:3]:
        p_lines = _wrap_text(draw, pt, f_body, W - 220, max_lines=2)
        if not p_lines:
            continue
        draw.ellipse([90, y + 11, 110, y + 31], fill=pal["bright"])
        for pl in p_lines:
            draw.text((128, y), pl, font=f_body, fill=pal["text"])
            y += 48
        y += 14

    punch = _clean_text(slide.get("punchline") or "")
    if punch:
        draw.rounded_rectangle([86, H - 178, W - 86, H - 78], radius=20, fill=pal["accent_soft"], outline=pal["accent"], width=2)
        draw.text((114, H - 150), f"热梗锐评：{punch[:34]}", font=_load_font(30, bold=True), fill=pal["accent"])

    img.save(out_path, format="PNG", optimize=True)


def get_runtime_image_config() -> Dict[str, str]:
    saved = get_all_app_settings()
    return {
        "api_key": (saved.get("image_api_key") or os.getenv("IMAGE_API_KEY", "")).strip(),
        "base_url": (saved.get("image_base_url") or os.getenv("IMAGE_BASE_URL", "https://api.siliconflow.cn/v1")).strip().rstrip("/"),
        "model": (saved.get("image_model") or os.getenv("IMAGE_MODEL", "Kwai-Kolors/Kolors")).strip(),
    }


def generate_ai_illustration(prompt: str, article_id: int, platform: str = "xiaohongshu") -> Optional[str]:
    """Optional AI text-to-image via OpenAI-compatible /images/generations (e.g. SiliconFlow Kolors/Flux, DALL-E)."""
    cfg = get_runtime_image_config()
    if not cfg["api_key"] or not prompt.strip():
        return None
    size = "768x1024" if platform == "xiaohongshu" else "1024x576"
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
    """Render full set of PNG social cards for an article and return list of /api/media/... URLs."""
    art_id = int(article["id"])
    platform = article.get("platform") or "xiaohongshu"
    theme = theme_id or article.get("theme") or "ba_sky"
    slides = article.get("slides") or _fallback_slides_from_content(article)
    urls: List[str] = []

    if platform == "xiaohongshu":
        cover_name = f"art_{art_id}_0_cover.png"
        _render_xhs_cover(article, MEDIA_DIR / cover_name, theme_id=theme)
        urls.append(f"/api/media/{cover_name}")
        for idx, sl in enumerate(slides[:4], 1):
            sname = f"art_{art_id}_{idx}_slide.png"
            _render_xhs_slide(sl, idx, len(slides[:4]), MEDIA_DIR / sname, theme_id=theme)
            urls.append(f"/api/media/{sname}")
    else:
        cover_name = f"art_{art_id}_0_cover.png"
        _render_landscape_cover(article, MEDIA_DIR / cover_name, theme_id=theme)
        urls.append(f"/api/media/{cover_name}")
        for idx, sl in enumerate(slides[:2], 1):
            sname = f"art_{art_id}_{idx}_slide.png"
            _render_landscape_slide(sl, idx, MEDIA_DIR / sname, theme_id=theme)
            urls.append(f"/api/media/{sname}")

    if include_ai_image and article.get("cover_prompt"):
        ai_url = generate_ai_illustration(article["cover_prompt"], art_id, platform=platform)
        if ai_url:
            urls.append(ai_url)

    return urls
