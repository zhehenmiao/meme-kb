import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


class Settings:
    # Server
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8080"))

    # Database
    DB_PATH: str = os.getenv("DB_PATH", str(DATA_DIR / "meme_kb.db"))

    # Auth (set DISABLE_AUTH=true or leave ADMIN_PASSWORD empty in .env to disable auth)
    DISABLE_AUTH: bool = os.getenv("DISABLE_AUTH", "false").lower() == "true"
    ADMIN_PASSWORD: str = "" if DISABLE_AUTH else os.getenv("ADMIN_PASSWORD", "meme2026")
    API_KEY: str = os.getenv("API_KEY", "")  # Bearer key for external AI / publishing agents

    # DeepSeek / OpenAI-compatible LLM config
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
    LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
    LLM_MODEL: str = os.getenv("LLM_MODEL", "deepseek-chat")

    # Hot-list scraping
    DAILYHOT_API_URL: str = os.getenv("DAILYHOT_API_URL", "").rstrip("/")
    SCRAPE_CRON_HOUR: int = int(os.getenv("SCRAPE_CRON_HOUR", "9"))
    SCRAPE_CRON_MINUTE: int = int(os.getenv("SCRAPE_CRON_MINUTE", "30"))
    ENABLE_SCHEDULER: bool = os.getenv("ENABLE_SCHEDULER", "true").lower() == "true"

    # Trending decay
    TRENDING_DECAY_PER_DAY: int = int(os.getenv("TRENDING_DECAY_PER_DAY", "2"))
    TRENDING_MIN_HEAT: int = int(os.getenv("TRENDING_MIN_HEAT", "20"))


settings = Settings()

SCENE_TAGS = [
    "吐槽无语",
    "装逼打脸",
    "社畜发疯",
    "阴阳怪气",
    "震惊反转",
    "恋爱吃瓜",
    "大厂黑话",
    "中二热血",
    "摆烂自嘲",
    "谐音玩梗",
    "细思极恐",
    "弹幕刷屏",
]

GENRE_TAGS = [
    "全题材通用",
    "修仙玄幻",
    "都市职场",
    "末世爽剧",
    "校园二次元",
    "古风宫斗",
    "规则悬疑",
    "历史架空",
    "年代市井",
]

USAGE_TYPES: List[Dict[str, object]] = [
    {"id": "expression", "name": "✍️ 网文表达梗", "novel_usable": True, "desc": "短词/句式/口癖，可直接化进小说台词、弹幕与内心OS"},
    {"id": "news_event", "name": "📰 新闻/热搜事件", "novel_usable": False, "desc": "含现实人名/品牌/赛事/新闻标题体，仅供热榜与社媒，写小说自动屏蔽"},
    {"id": "niche_media", "name": "🎬 视频/图梗/强圈层", "novel_usable": False, "desc": "强依赖视频BGM/表情包/小众圈层，纯文字网文易出戏"},
]
VALID_USAGE_TYPES = {"expression", "news_event", "niche_media"}

_NEWS_EVENT_KEYWORDS = (
    "回应", "官宣", "通报", "致歉", "道歉", "声明", "辟谣", "被查", "被抓", "塌房",
    "发布会", "上市", "股价", "财报", "新政", "新规", "决赛", "夺冠", "爆冷", "热搜",
    "热榜", "事件", "风波", "曝光", "官方", "外交部", "警方", "法院", "宣布", "停售",
    "召回", "涨价", "降价", "跌破", "离婚", "恋情", "票房", "开庭", "判决", "下架",
    "封号", "违约", "裁员潮", "最新进展", "引发热议", "网友热议", "登上榜首", "正式发布",
    "全球首发", "暗访", "调查", "统计", "报告", "试点", "补贴", "市值", "营收",
)
# Dry report / exam / consumer / life-tip / forum-meta topics that carry zero fiction humor
_REPORT_TOPIC_KEYWORDS = (
    "国考", "省考", "考研", "高考", "中考", "四六级", "教资", "行测", "申论", "图推",
    "图形推理", "模拟题", "分数线", "录取", "调剂", "保研",
    "开机广告", "协助关闭", "弹窗广告", "自动续费", "客服", "售后", "维权", "退款", "退货",
    "物业", "社保", "医保", "公积金", "养老金", "利率", "汇率", "金价", "油价", "房价",
    "千万不要", "千万别", "建议大家", "尽量不要", "血泪教训", "劝世", "避雷", "避坑",
    "小妙招", "实用技巧", "攻略", "指南", "测评", "实测", "盘点", "汇总", "科普",
    "吧友", "网友", "评论区", "翻车现场", "微博", "知乎", "贴吧", "抖音", "小红书",
    "难哭", "看哭", "急哭", "气哭", "笑哭", "惊呆", "炸锅", "沸腾",
    "为什么", "为何", "如何看待", "怎么评价", "贵重物品", "纸巾包",
)
_TRENDING_MEANING_REPORT_MARKERS = (
    "评论区", "热搜", "热榜", "网友", "吧友", "国考", "考研", "高考", "开机广告",
    "客服", "维权", "血泪教训", "劝世", "提醒别人", "避坑", "避雷", "消费", "新闻",
    "热点事件", "官方通报", "发布会", "股价", "财报", "考试", "图形推理",
)
_NICHE_MEDIA_KEYWORDS = (
    "bgm", "配乐", "鬼畜视频", "舞蹈挑战", "手势舞", "卡点变装", "变装挑战", "转场视频",
    "表情包原图", "二创视频", "鬼畜区", "鬼畜调教", "直播切片", "剪辑模板",
)
_TRENDING_HEADLINE_PREFIXES = (
    "千万不要", "千万别", "为什么", "为何", "如何", "怎么", "男子", "女子",
    "老人", "夫妻", "高校", "多地", "全国", "建议", "警惕", "注意",
)


def classify_meme_usage(term: str, meaning: str = "", source_type: str = "classic") -> tuple[str, bool]:
    """Strict deterministic classifier separating genuine novel-usable slang from news, reports, life-tips and media memes."""
    t = str(term or "").strip()
    m = str(meaning or "").strip()
    low_t = t.lower()
    low_m = m.lower()
    low_both = f"{t} {m}".lower()

    # 1. Visual/audio-dependent media memes
    if any(kw in low_both for kw in _NICHE_MEDIA_KEYWORDS):
        return "niche_media", False

    # 2. Hard date / news / report / life-tip keywords in term (applies to ALL sources)
    if re.search(r"(?:20\d{2}年|\d{1,2}月\d{1,2}日|\d+%|第\d+届)", t):
        return "news_event", False
    if any(kw in low_t for kw in _NEWS_EVENT_KEYWORDS):
        return "news_event", False
    if any(kw in low_t for kw in _REPORT_TOPIC_KEYWORDS):
        return "news_event", False
    if any(t.startswith(p) for p in _TRENDING_HEADLINE_PREFIXES):
        return "news_event", False

    # 3. Strict gate for daily scraped trending topics:
    # Genuine reusable internet slang/idioms are concise (<=7 chars) & humor-driven;
    # 8+ char trending items are overwhelmingly report/hot-search/PSA headlines.
    if source_type == "trending":
        if len(t) >= 8:
            return "news_event", False
        if any(kw in low_m for kw in _TRENDING_MEANING_REPORT_MARKERS):
            return "news_event", False
        if sum(1 for kw in _NEWS_EVENT_KEYWORDS if kw in low_both) >= 1:
            return "news_event", False
        if sum(1 for kw in _REPORT_TOPIC_KEYWORDS if kw in low_both) >= 1:
            return "news_event", False
    else:
        # Classic curated library keeps longer idioms up to 13 chars unless news-like
        if len(t) >= 14:
            return "news_event", False

    return "expression", True


_ERA_YEAR_MAP = {
    "2009-2015": 2012,
    "2016-2020": 2018,
    "2021-2026": 2024,
}


def infer_meme_origin_year(
    term: str,
    meaning: str = "",
    source_platform: str = "",
    era_hint: str = "",
    created_at: str = "",
    current_year: Optional[int] = None,
) -> int:
    """Infer approximate origin year (e.g. 2012..2026) so older memes naturally decay in heat."""
    cur_y = int(current_year or datetime.now().year)
    cur_y = max(2024, min(2035, cur_y))

    # 1. Explicit year mentioned in meaning / origin text (prefer earliest plausible origin year)
    text_years = [int(y) for y in re.findall(r"(200[5-9]|201\d|202[0-9])", f"{meaning} {term}") if int(y) <= cur_y]
    if text_years:
        return min(text_years)

    # 2. Explicit era hint (e.g. BilibiliMemeAtlas shards or date field)
    hint = str(era_hint or "").strip()
    if hint in _ERA_YEAR_MAP:
        return _ERA_YEAR_MAP[hint]
    hint_years = [int(y) for y in re.findall(r"(200[5-9]|201\d|202[0-9])", hint) if int(y) <= cur_y]
    if hint_years:
        return min(hint_years)

    # 3. Source-platform defaults
    sp = str(source_platform or "").lower()
    if "ali-words" in sp:
        return 2021
    if "chime" in sp:
        return 2023
    if "bilibilimemeatlas" in sp:
        return 2022
    if sp == "seed":
        return min(2025, cur_y)

    # 4. Fallback to created_at / updated_at year or current year
    ts_m = re.match(r"^(20\d{2})-", str(created_at or "").strip())
    if ts_m:
        y = int(ts_m.group(1))
        if 2005 <= y <= cur_y:
            return y
    return cur_y


def compute_time_decayed_heat(
    base_heat: int,
    origin_year: int,
    current_year: Optional[int] = None,
) -> int:
    """Apply progressive time decay: older memes receive strictly lower heat scores."""
    cur_y = int(current_year or datetime.now().year)
    y = int(origin_year or cur_y)
    age = max(0, cur_y - y)
    if age <= 1:
        penalty = 0
    elif age <= 3:
        penalty = 8
    elif age <= 5:
        penalty = 16
    elif age <= 8:
        penalty = 26
    elif age <= 12:
        penalty = 36
    else:
        penalty = 46
    return max(25, min(100, int(base_heat) - penalty))

NEWS_CATEGORIES = [
    "科技AI",
    "娱乐吃瓜",
    "饭圈热点",
    "社会热点",
    "财经职场",
    "国际时事",
    "ACG游戏",
    "生活奇闻",
]

# Full catalog of selectable scraping platforms (supported via DailyHotApi + direct fallbacks)
PLATFORM_CATALOG: List[Dict[str, str]] = [
    # 综合热搜 / 新闻
    {"id": "weibo", "name": "微博热搜", "group": "综合热搜", "kind": "both", "default": "true"},
    {"id": "douyin", "name": "抖音热点", "group": "综合热搜", "kind": "both", "default": "true"},
    {"id": "toutiao", "name": "今日头条", "group": "综合热搜", "kind": "news", "default": "true"},
    {"id": "baidu", "name": "百度热搜", "group": "综合热搜", "kind": "news", "default": "true"},
    {"id": "thepaper", "name": "澎湃新闻", "group": "综合热搜", "kind": "news", "default": "true"},
    {"id": "qq-news", "name": "腾讯新闻", "group": "综合热搜", "kind": "news", "default": "false"},
    {"id": "netease-news", "name": "网易新闻", "group": "综合热搜", "kind": "news", "default": "false"},
    # 年轻社区 / 梗源地
    {"id": "bilibili", "name": "B站热门/热搜", "group": "社区梗源", "kind": "both", "default": "true"},
    {"id": "zhihu", "name": "知乎热榜", "group": "社区梗源", "kind": "both", "default": "true"},
    {"id": "tieba", "name": "百度贴吧", "group": "社区梗源", "kind": "meme", "default": "true"},
    {"id": "hupu", "name": "虎扑步行街", "group": "社区梗源", "kind": "meme", "default": "false"},
    {"id": "douban-group", "name": "豆瓣讨论", "group": "社区梗源", "kind": "both", "default": "false"},
    # 科技 / AI / 商业
    {"id": "36kr", "name": "36氪快讯", "group": "科技财经", "kind": "news", "default": "true"},
    {"id": "ithome", "name": "IT之家", "group": "科技财经", "kind": "news", "default": "true"},
    {"id": "sspai", "name": "少数派", "group": "科技财经", "kind": "news", "default": "false"},
    {"id": "juejin", "name": "稀土掘金", "group": "科技财经", "kind": "news", "default": "false"},
    {"id": "github", "name": "GitHub Trending", "group": "科技财经", "kind": "news", "default": "false"},
    # 海外科技 / AI（官方 JSON API / RSS，DeepSeek 自动翻译提炼成中文）
    {"id": "hackernews", "name": "Hacker News", "group": "海外科技AI", "kind": "news", "default": "true"},
    {"id": "techcrunch", "name": "TechCrunch", "group": "海外科技AI", "kind": "news", "default": "true"},
    {"id": "theverge", "name": "The Verge", "group": "海外科技AI", "kind": "news", "default": "true"},
    {"id": "producthunt", "name": "Product Hunt", "group": "海外科技AI", "kind": "news", "default": "false"},
    {"id": "arstechnica", "name": "Ars Technica", "group": "海外科技AI", "kind": "news", "default": "false"},
    {"id": "hf-papers", "name": "Hugging Face AI论文", "group": "海外科技AI", "kind": "news", "default": "false"},
    {"id": "arxiv-ai", "name": "arXiv AI论文 (cs.AI)", "group": "海外科技AI", "kind": "news", "default": "false"},
]

DEFAULT_ENABLED_PLATFORMS = [p["id"] for p in PLATFORM_CATALOG if p["default"] == "true"]

TARGET_PLATFORMS = [
    {
        "id": "xiaohongshu",
        "name": "小红书",
        "max_title_len": 20,
        "desc": "吃瓜、饭圈、火热八卦与生活热事（标题≤20字，自动避敏脱敏）",
    },
    {
        "id": "wechat",
        "name": "公众号",
        "max_title_len": 30,
        "desc": "AI 科技前沿 + 重磅热新闻深度锐评（标题≤30字，封面 2.35:1）",
    },
    {
        "id": "wechat_pic",
        "name": "公众号·贴图版",
        "max_title_len": 20,
        "desc": "小绿书贴图版：3:4 竖图卡片 (1080×1440) + 纯文字正文（标题≤20字）",
    },
    {
        "id": "toutiao",
        "name": "今日头条",
        "max_title_len": 30,
        "desc": "全板块各取精华，一站看懂今日全网大事（标题≤30字）",
    },
]

PLATFORM_TITLE_LIMITS = {
    "xiaohongshu": 20,
    "wechat": 30,
    "wechat_pic": 20,
    "toutiao": 30,
}

WECHAT_PIC_MAX_CHARS = 1045  # Strictly <= 1050 chars including AI disclaimer
DEFAULT_ACCOUNT_WATERMARK = "@阿喵冲浪日记"

AI_DISCLAIMER_TEXT = "声明：本文内容及配图由 AI 辅助生成，仅供资讯参考与冲浪娱乐。"

_AI_DISCLAIMER_MARKERS = (
    "由 AI 辅助生成",
    "由AI辅助生成",
    "AI 辅助生成",
    "AI辅助生成",
    "由 AI 生成",
    "由AI生成",
    "AI 生成",
    "AI生成",
    "本文内容及配图由",
)


def has_ai_disclaimer(text: str) -> bool:
    """Accurately check whether text already ends with an AI-generated disclosure
    (avoids false positives when a tech article simply mentions 'AI' in its closing sentence).
    """
    tail = str(text or "").strip()[-120:]
    if not tail:
        return False
    return any(m in tail for m in _AI_DISCLAIMER_MARKERS)


def ensure_ai_disclaimer(text: str) -> str:
    """Guarantee every article body ends cleanly with AI_DISCLAIMER_TEXT without duplicating it."""
    body = str(text or "").strip()
    if not body:
        return body
    if has_ai_disclaimer(body):
        return body
    return f"{body}\n\n{AI_DISCLAIMER_TEXT}"


_HEADING_PREFIX_RE = re.compile(
    r"^(?:[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]+\s*)?"
    r"(?:(?:热点|看点|快讯|新闻|吃瓜|大瓜|消息|TOP|Top|第)[一二三四五六七八九十\d]+"
    r"|【[^】]{1,28}】"
    r"|\[[^\]]{1,28}\]"
    r"|[（(]?[一二三四五六七八九十\d]{1,2}[）)、\.．]\s*\S)"
)
_LEADING_EMOJI_RE = re.compile(r"^[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]")


def _is_section_heading_line(line: str) -> bool:
    """Detect standalone section headings such as '🔥 热点六：……', '【热点】', or short title lines."""
    s = str(line or "").strip()
    if not s or len(s) > 46:
        return False
    if _HEADING_PREFIX_RE.match(s):
        return True
    if s.endswith(("：", ":")):
        return True
    if _LEADING_EMOJI_RE.match(s) and len(s) <= 36 and not s.endswith(("。", "？", "?")):
        return True
    if len(s) <= 32 and not s.endswith(("。", "！", "？", "!", "?", "…", ".", '"', "”")):
        return True
    return False


def _strip_trailing_orphan_headings(text: str) -> str:
    """Remove any dangling standalone heading lines left at the end of trimmed text."""
    lines = str(text or "").rstrip().splitlines()
    while lines:
        last = lines[-1].strip()
        if not last or _is_section_heading_line(last):
            lines.pop()
        else:
            break
    return "\n".join(lines).strip()


def clamp_wechat_pic_content(text: str, max_total_chars: int = WECHAT_PIC_MAX_CHARS) -> str:
    """Strictly enforce WeChat Picture Mode (小绿书) total length <= 1050 chars (including AI disclaimer).
    Binds each section heading with its body paragraph(s) as an atomic block so an overflowing
    last topic is dropped as a whole — NEVER leaving an orphan heading behind.
    """
    full = ensure_ai_disclaimer(text)
    if len(full) <= max_total_chars:
        return full

    # Strip trailing disclaimer before trimming body, then re-attach intact
    body = full
    if AI_DISCLAIMER_TEXT in body:
        body = body.replace(AI_DISCLAIMER_TEXT, "").strip()

    budget = max(200, max_total_chars - len(AI_DISCLAIMER_TEXT) - 2)
    if len(body) <= budget:
        return f"{body}\n\n{AI_DISCLAIMER_TEXT}"

    # Split into paragraphs and bind each heading paragraph with its immediately following body paragraphs
    raw_paras = [p.strip() for p in re.split(r"\n+", body) if p.strip()]
    blocks: List[Dict[str, object]] = []
    idx = 0
    while idx < len(raw_paras):
        p = raw_paras[idx]
        if _is_section_heading_line(p):
            group = [p]
            idx += 1
            while idx < len(raw_paras) and not _is_section_heading_line(raw_paras[idx]):
                group.append(raw_paras[idx])
                idx += 1
            blocks.append({"is_section": True, "text": "\n".join(group)})
        else:
            blocks.append({"is_section": False, "text": p})
            idx += 1

    # Detect if the final block is a short closing outro/question (not a numbered section)
    closing_text = ""
    if len(blocks) >= 3 and not blocks[-1]["is_section"] and len(str(blocks[-1]["text"])) <= 120:
        closing_text = str(blocks.pop()["text"])

    # Keep whole atomic blocks from the start as long as they fit
    kept: List[str] = []
    cur_len = 0
    for blk in blocks:
        btxt = str(blk["text"])
        add_len = len(btxt) + (2 if kept else 0)
        if cur_len + add_len <= budget:
            kept.append(btxt)
            cur_len += add_len
        else:
            # Drop the overflowing whole section block rather than leaving an orphan heading
            break

    # Re-attach closing interaction question if it fits comfortably within budget
    if closing_text and kept:
        if cur_len + 2 + len(closing_text) <= budget:
            kept.append(closing_text)

    if kept and len("\n\n".join(kept)) >= int(budget * 0.45):
        trimmed = _strip_trailing_orphan_headings("\n\n".join(kept))
    else:
        # Fallback for single long unsegmented block: cut at last sentence boundary, then strip any orphan heading
        sliced = body[:budget]
        best_cut = -1
        for sep in ("。", "！", "？", "!", "?", "\n"):
            pos = sliced.rfind(sep)
            if pos >= int(budget * 0.68) and pos > best_cut:
                best_cut = pos
        if best_cut > 0:
            trimmed = _strip_trailing_orphan_headings(sliced[: best_cut + 1].strip())
        else:
            trimmed = _strip_trailing_orphan_headings(sliced.rstrip("、，,：:；;—- ") + "…")

    return f"{trimmed}\n\n{AI_DISCLAIMER_TEXT}"

# Xiaohongshu cover/title compliance replacements (longest phrases first to avoid partial match issues)
XHS_SENSITIVE_REPLACEMENTS = [
    ("家庭暴力", "婚内风波"),
    ("校园暴力", "校园风波"),
    ("家暴男", "婚内失控男"),
    ("家暴", "婚内风波"),
    ("暴力冲突", "激烈风波"),
    ("暴力事件", "冲突风波"),
    ("暴力", "冲突风波"),
    ("杀妻抛尸", "十年悬案大反转"),
    ("杀妻藏尸", "十年悬案大反转"),
    ("连环杀人", "离奇大案"),
    ("杀人犯", "悬案主角"),
    ("杀妻", "婚内离奇大案"),
    ("弑母", "家庭离奇大案"),
    ("弑父", "家庭离奇大案"),
    ("灭门", "特大悬案"),
    ("杀害", "酿成大祸"),
    ("杀人", "恶性大案"),
    ("凶杀", "离奇大案"),
    ("谋杀", "离奇大案"),
    ("抛尸", "隐匿真相"),
    ("藏尸", "隐匿真相"),
    ("分尸", "极端隐匿"),
    ("碎尸", "极端隐匿"),
    ("尸体", "关键线索"),
    ("惨案", "震惊大案"),
    ("命案", "离奇悬案"),
    ("凶手", "幕后真凶"),
    ("嫌犯", "涉事当事人"),
    ("投毒", "暗中使坏大案"),
    ("纵火", "极端风波"),
    ("绑架", "离奇失踪案"),
    ("拐卖", "人口大案"),
    ("霸凌", "恶劣欺压风波"),
    ("持刀", "危险冲突"),
    ("捅伤", "严重冲突"),
    ("砍伤", "严重冲突"),
    ("砍人", "恶性风波"),
    ("性侵", "严重越界风波"),
    ("强奸", "严重越界风波"),
    ("强暴", "严重越界风波"),
    ("猥亵", "越界风波"),
    ("性骚扰", "越界争议"),
    ("吸毒", "彻底塌房"),
    ("涉毒", "彻底塌房"),
    ("毒品", "违禁翻车"),
    ("自杀", "极端风波"),
    ("跳楼", "极端风波"),
    ("轻生", "极端风波"),
    ("撞死", "严重事故"),
    ("致死", "严重事故"),
    ("死刑", "顶格严判"),
    ("身亡", "突发噩耗"),
    ("死亡", "突发噩耗"),
    ("殴打", "动手风波"),
    ("打人", "动手风波"),
    ("虐待", "离谱对待"),
    ("施暴", "过激行为"),
    ("血腥", "高能争议"),
    ("血案", "离奇大案"),
    ("枪击", "突发险情"),
    ("出轨", "感情翻车"),
    ("嫖娼", "彻底塌房"),
    ("小三", "感情大瓜"),
    ("诈骗", "套路翻车"),
    ("赌博", "违规塌房"),
    ("犯罪", "踩红线"),
    ("坐牢", "进去踩缝纫机"),
]


def sanitize_xhs_text(text: str) -> str:
    """Replace sensitive/violent terms with softer Xiaohongshu-safe euphemisms."""
    out = str(text or "")
    if not out:
        return out
    for bad, safe in XHS_SENSITIVE_REPLACEMENTS:
        if bad in out:
            out = out.replace(bad, safe)
    return out


# Smart editorial routing rules per platform
PLATFORM_NEWS_RULES = {
    "xiaohongshu": {
        "prefer": ["娱乐吃瓜", "饭圈热点", "生活奇闻", "ACG游戏", "社会热点"],
        "exclude": ["科技AI"],
        "mode": "prefer",
    },
    "wechat": {
        "prefer": ["科技AI", "财经职场", "国际时事"],
        "exclude": ["饭圈热点"],
        "mode": "tech_plus_hot",
    },
    "wechat_pic": {
        "prefer": ["科技AI", "财经职场", "国际时事"],
        "exclude": ["饭圈热点"],
        "mode": "tech_plus_hot",
    },
    "toutiao": {
        "prefer": NEWS_CATEGORIES,
        "exclude": [],
        "mode": "balanced_all",
    },
}

WRITING_STYLES = [
    {"id": "casual_roast", "name": "轻松吃瓜吐槽风", "desc": "像跟朋友唠嗑一样，自然带梗、轻松好读"},
    {"id": "sharp_comment", "name": "犀利毒舌锐评风", "desc": "一针见血、反讽拉满，适合热点点评"},
    {"id": "briefing_fun", "name": "早报速览+穿插玩梗", "desc": "条理清晰、快速看懂今天大事，顺带抖几个包袱"},
    {"id": "story_chat", "name": "真人碎碎念分享风", "desc": "极强活人感、像真人发朋友圈/小红书笔记"},
]
