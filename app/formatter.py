"""Multi-platform inline HTML layout engine (inspired by doocs/md & WXLayoutSkill).

Converts Markdown articles into:
- WeChat Official Account (wechat): 100% inline-styled, dark-mode-safe HTML (<section>)
  that pastes cleanly into WeChat MP editor or pushes directly via Official Account Draft API.
- Toutiao (toutiao): Clean semantic rich-text HTML tailored for Toutiao editor.
- Xiaohongshu (xiaohongshu): Clean styled reading preview HTML + plain text copy.
"""

import html
import re
from typing import Any, Dict, List

from app.config import AI_DISCLAIMER_TEXT, has_ai_disclaimer

LAYOUT_THEMES: Dict[str, Dict[str, str]] = {
    "ba_sky": {
        "id": "ba_sky",
        "name": "碧蓝科技风",
        "desc": "主蓝 #128AFA + 藏青正文 + 桃粉金句框（科技/AI/吃瓜百搭）",
        "primary": "#128AFA",
        "primary_soft": "#EBF6FF",
        "border": "#9FD8FF",
        "text": "#2B3B5E",
        "muted": "#687B9C",
        "accent": "#FF8FAB",
        "accent_soft": "#FFF2F6",
    },
    "minimal_ink": {
        "id": "minimal_ink",
        "name": "极简高级灰",
        "desc": "低饱和墨灰 + 留白细线（微信深色模式最稳）",
        "primary": "#2C3E50",
        "primary_soft": "#F4F6F8",
        "border": "#D5DCE2",
        "text": "#2F3640",
        "muted": "#718093",
        "accent": "#576574",
        "accent_soft": "#F7F8FA",
    },
    "magazine_red": {
        "id": "magazine_red",
        "name": "红白杂志风",
        "desc": "高级复古红 + 醒目标题条（深度锐评 / 吃瓜大号质感）",
        "primary": "#C83E37",
        "primary_soft": "#FDF2F2",
        "border": "#F2B8B5",
        "text": "#2C2C2C",
        "muted": "#6E6E6E",
        "accent": "#C83E37",
        "accent_soft": "#FFF5F5",
    },
    "emerald_tea": {
        "id": "emerald_tea",
        "name": "清新抹茶绿",
        "desc": "经典公众号摸鱼绿 / 橄榄手记安全色",
        "primary": "#159E6E",
        "primary_soft": "#ECFBF4",
        "border": "#9CE5C7",
        "text": "#2A3B34",
        "muted": "#607D71",
        "accent": "#159E6E",
        "accent_soft": "#F2FCF7",
    },
    "memo_note": {
        "id": "memo_note",
        "name": "📝 备忘录手记风",
        "desc": "暖黄苹果备忘录原生质感（小红书 / 小绿书超高点击率）",
        "primary": "#C97A10",
        "primary_soft": "#FFF8E7",
        "border": "#EED7A1",
        "text": "#2E2A25",
        "muted": "#8A7B66",
        "accent": "#E69A28",
        "accent_soft": "#FFF6DE",
    },
    "bold_poster": {
        "id": "bold_poster",
        "name": "⚡ 黑底黄字大字报",
        "desc": "暗夜黑金强视觉冲击（信息流一眼吸睛，适合重磅大瓜/AI硬核）",
        "primary": "#D49B00",
        "primary_soft": "#FFF9E0",
        "border": "#E8C547",
        "text": "#1E222D",
        "muted": "#666F85",
        "accent": "#1E222D",
        "accent_soft": "#FFF8D6",
    },
}

LAYOUT_THEME_LIST = [
    {"id": v["id"], "name": v["name"], "desc": v["desc"]}
    for v in LAYOUT_THEMES.values()
]


def _inline_md(text: str, theme: Dict[str, str], simple: bool = False) -> str:
    """Convert inline markdown (**bold**, `code`, [text](url)) safely to inline HTML."""
    escaped = html.escape(text)
    # Inline code
    if simple:
        escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    else:
        escaped = re.sub(
            r"`([^`]+)`",
            (
                f'<code style="background:{theme["primary_soft"]};color:{theme["primary"]};'
                'padding:2px 6px;border-radius:4px;font-size:13px;font-family:Menlo,Consolas,monospace;">\\1</code>'
            ),
            escaped,
        )
    # Bold **...**
    if simple:
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    else:
        escaped = re.sub(
            r"\*\*([^*]+)\*\*",
            f'<strong style="color:{theme["primary"]};font-weight:700;">\\1</strong>',
            escaped,
        )
    # Italic *...*
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


def _render_wechat_html(article: Dict[str, Any], theme: Dict[str, str]) -> str:
    """WeChat Official Account inline HTML (<section> root, zero <style> block) with inline slide images."""
    content = str(article.get("content") or "").strip()
    tags = article.get("tags") or []
    platform = article.get("platform") or "wechat"
    inline_imgs = list((article.get("images") or [])[1:]) if platform == "wechat" else []
    img_idx = 0
    lines = content.splitlines()
    blocks: List[str] = []
    list_buf: List[str] = []
    h2_idx = 0

    def maybe_insert_inline_img() -> None:
        nonlocal img_idx
        if img_idx < len(inline_imgs):
            src = html.escape(str(inline_imgs[img_idx]))
            blocks.append(
                f'<section style="margin:16px 0 20px;text-align:center;">'
                f'<img src="{src}" alt="精华信息图" style="max-width:100%;height:auto;border-radius:12px;'
                f'border:1px solid {theme["border"]};display:block;margin:0 auto;" />'
                f'</section>'
            )
            img_idx += 1

    def flush_list() -> None:
        nonlocal list_buf
        if not list_buf:
            return
        items_html = "".join(
            f'<li style="margin:6px 0;line-height:1.8;color:{theme["text"]};">{it}</li>'
            for it in list_buf
        )
        blocks.append(
            f'<ul style="margin:12px 0 16px;padding-left:20px;font-size:15px;">{items_html}</ul>'
        )
        list_buf = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            flush_list()
            continue

        # Divider ---
        if re.match(r"^[-*_]{3,}$", line):
            flush_list()
            blocks.append(
                f'<section style="margin:22px auto;width:45%;height:2px;background:{theme["border"]};border-radius:2px;"></section>'
            )
            continue

        # H2 heading: ## ... or 【...】 standalone section header
        m_h2 = re.match(r"^#{1,2}\s+(.+)$", line)
        m_bracket = re.match(r"^【([^】]{2,36})】$", line)
        if m_h2 or m_bracket:
            flush_list()
            # Insert an inline summary graphic before section 2 & 3 for natural visual rhythm
            if h2_idx in (1, 2):
                maybe_insert_inline_img()
            h2_idx += 1
            heading_txt = m_h2.group(1).strip() if m_h2 else m_bracket.group(1).strip()
            num_badge = f"{h2_idx:02d}"
            blocks.append(
                f'<section style="margin:26px 0 14px;display:flex;align-items:center;">'
                f'<span style="display:inline-block;background:{theme["primary"]};color:#ffffff;'
                f'font-size:12px;font-weight:700;padding:3px 9px;border-radius:6px;margin-right:10px;'
                f'letter-spacing:0.5px;">{num_badge}</span>'
                f'<span style="font-size:17px;font-weight:700;color:{theme["text"]};line-height:1.45;'
                f'border-bottom:2px solid {theme["border"]};padding-bottom:3px;">'
                f'{_inline_md(heading_txt, theme)}</span>'
                f'</section>'
            )
            continue

        # H3 heading: ### ...
        m_h3 = re.match(r"^###\s+(.+)$", line)
        if m_h3:
            flush_list()
            blocks.append(
                f'<p style="margin:18px 0 10px;font-size:16px;font-weight:700;color:{theme["primary"]};'
                f'border-left:4px solid {theme["primary"]};padding-left:10px;line-height:1.5;">'
                f'{_inline_md(m_h3.group(1).strip(), theme)}</p>'
            )
            continue

        # Blockquote > ... or 锐评：/吐槽：
        m_quote = re.match(r"^>\s*(.+)$", line)
        is_punch = line.startswith(("锐评：", "锐评:", "神评：", "热梗锐评：", "吐槽："))
        if m_quote or is_punch:
            flush_list()
            q_txt = m_quote.group(1).strip() if m_quote else line
            blocks.append(
                f'<blockquote style="margin:14px 0 18px;padding:12px 15px;'
                f'background:{theme["accent_soft"]};border-left:4px solid {theme["accent"]};'
                f'border-radius:0 10px 10px 0;font-size:14.5px;line-height:1.8;color:{theme["text"]};">'
                f'{_inline_md(q_txt, theme)}</blockquote>'
            )
            continue

        # Bullet list - ... / * ...
        m_li = re.match(r"^[-*•]\s+(.+)$", line)
        if m_li:
            list_buf.append(_inline_md(m_li.group(1).strip(), theme))
            continue

        # AI generated disclosure line styled as clean subtle footer note
        if line.startswith(("声明：", "声明:", "注：本文", "本文内容及配图由 AI")):
            flush_list()
            blocks.append(
                f'<p style="margin:20px 0 8px;padding-top:12px;border-top:1px solid {theme["border"]};'
                f'font-size:12px;line-height:1.6;color:{theme["muted"]};">{html.escape(line)}</p>'
            )
            continue

        # Normal paragraph
        flush_list()
        blocks.append(
            f'<p style="margin:0 0 14px;font-size:15px;line-height:1.85;letter-spacing:0.4px;'
            f'color:{theme["text"]};text-align:justify;">{_inline_md(line, theme)}</p>'
        )

    flush_list()

    # Ensure AI generated disclaimer is always present at the bottom
    if not has_ai_disclaimer(content):
        blocks.append(
            f'<p style="margin:20px 0 8px;padding-top:12px;border-top:1px solid {theme["border"]};'
            f'font-size:12px;line-height:1.6;color:{theme["muted"]};">{html.escape(AI_DISCLAIMER_TEXT)}</p>'
        )

    # Footer tags box
    if tags:
        tag_pills = " ".join(
            f'<span style="display:inline-block;margin:3px 6px 3px 0;padding:3px 10px;border-radius:999px;'
            f'font-size:12px;background:{theme["primary_soft"]};color:{theme["primary"]};'
            f'border:1px solid {theme["border"]};">#{html.escape(str(t).lstrip("#"))}</span>'
            for t in tags[:8]
        )
        blocks.append(
            f'<section style="margin-top:24px;padding-top:14px;border-top:1px dashed {theme["border"]};">'
            f'{tag_pills}</section>'
        )

    inner = "\n".join(blocks)
    return (
        f'<section style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Hiragino Sans GB\','
        f'\'Microsoft YaHei\',\'Noto Sans SC\',sans-serif;font-weight:400;padding:6px 4px;color:{theme["text"]};">\n'
        f'{inner}\n</section>'
    )


def _render_toutiao_html(article: Dict[str, Any], theme: Dict[str, str]) -> str:
    """Clean semantic rich-text HTML tailored for Toutiao editor, with inline summary graphics."""
    content = str(article.get("content") or "").strip()
    tags = article.get("tags") or []
    inline_imgs = list((article.get("images") or [])[1:])
    img_idx = 0
    h_idx = 0
    lines = content.splitlines()
    blocks: List[str] = []
    list_buf: List[str] = []

    def flush_list() -> None:
        nonlocal list_buf
        if not list_buf:
            return
        blocks.append("<ul>" + "".join(f"<li>{it}</li>" for it in list_buf) + "</ul>")
        list_buf = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            flush_list()
            continue
        m_h = re.match(r"^#{1,3}\s+(.+)$", line)
        m_bracket = re.match(r"^【([^】]{2,36})】$", line)
        if m_h or m_bracket:
            flush_list()
            if h_idx in (1, 2) and img_idx < len(inline_imgs):
                src = html.escape(str(inline_imgs[img_idx]))
                blocks.append(f'<p><img src="{src}" alt="今日精华信息图" style="max-width:100%;border-radius:10px;" /></p>')
                img_idx += 1
            h_idx += 1
            txt = m_h.group(1).strip() if m_h else f"【{m_bracket.group(1).strip()}】"
            blocks.append(f"<h2>{_inline_md(txt, theme, simple=True)}</h2>")
            continue
        m_q = re.match(r"^>\s*(.+)$", line)
        if m_q or line.startswith(("锐评：", "锐评:", "神评：")):
            flush_list()
            txt = m_q.group(1).strip() if m_q else line
            blocks.append(f"<blockquote><p>{_inline_md(txt, theme, simple=True)}</p></blockquote>")
            continue
        m_li = re.match(r"^[-*•]\s+(.+)$", line)
        if m_li:
            list_buf.append(_inline_md(m_li.group(1).strip(), theme, simple=True))
            continue
        flush_list()
        blocks.append(f"<p>{_inline_md(line, theme, simple=True)}</p>")

    flush_list()
    if not has_ai_disclaimer(content):
        blocks.append(f"<p><em>{html.escape(AI_DISCLAIMER_TEXT)}</em></p>")
    if tags:
        tag_str = " ".join(f"#{html.escape(str(t).lstrip('#'))}" for t in tags[:8])
        blocks.append(f"<p><strong>{tag_str}</strong></p>")
    return "\n".join(blocks)


def _render_plain_text_preview(article: Dict[str, Any], theme: Dict[str, str]) -> str:
    """Clean plain-text preview HTML for WeChat Picture Mode (wechat_pic) — zero rich styling, pure text paragraphs."""
    content = str(article.get("content") or "").strip()
    tags = article.get("tags") or []
    blocks: List[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("声明：", "声明:", "注：本文", "本文内容及配图由 AI")):
            blocks.append(
                f'<p style="margin:18px 0 6px;padding-top:10px;border-top:1px solid {theme["border"]};'
                f'font-size:12px;line-height:1.6;color:{theme["muted"]};">{html.escape(line)}</p>'
            )
        else:
            blocks.append(
                f'<p style="margin:0 0 12px;font-size:15px;line-height:1.85;color:{theme["text"]};">'
                f'{html.escape(line)}</p>'
            )
    if not has_ai_disclaimer(content):
        blocks.append(
            f'<p style="margin:18px 0 6px;padding-top:10px;border-top:1px solid {theme["border"]};'
            f'font-size:12px;line-height:1.6;color:{theme["muted"]};">{html.escape(AI_DISCLAIMER_TEXT)}</p>'
        )
    if tags:
        tag_str = " ".join(f"#{html.escape(str(t).lstrip('#'))}" for t in tags[:8])
        blocks.append(f'<p style="margin-top:14px;font-size:13px;color:{theme["primary"]};">{tag_str}</p>')
    return (
        f'<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;'
        f'white-space:normal;color:{theme["text"]};">\n' + "\n".join(blocks) + "\n</div>"
    )


def render_article_html(article: Dict[str, Any], theme_id: str = "ba_sky") -> str:
    """Render platform-appropriate formatted HTML for preview, rich-text copy, and publishing agents."""
    theme = LAYOUT_THEMES.get(theme_id) or LAYOUT_THEMES["ba_sky"]
    platform = article.get("platform") or "wechat"
    if platform == "toutiao":
        return _render_toutiao_html(article, theme)
    if platform == "wechat_pic":
        return _render_plain_text_preview(article, theme)
    # Both WeChat and Xiaohongshu preview render cleanly with our inline theme
    return _render_wechat_html(article, theme)
