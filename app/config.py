import os
from pathlib import Path
from typing import Dict, List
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
]

GENRE_TAGS = [
    "全题材通用",
    "修仙玄幻",
    "都市职场",
    "末世爽剧",
    "校园二次元",
    "古风宫斗",
]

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
        "desc": "吃瓜、饭圈、火热八卦与生活热事（标题≤20字，自动避开硬核科技）",
    },
    {
        "id": "wechat",
        "name": "公众号",
        "max_title_len": 30,
        "desc": "AI 科技前沿 + 重磅热新闻深度锐评（标题≤30字，封面 2.35:1）",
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
    "toutiao": 30,
}

AI_DISCLAIMER_TEXT = "声明：本文内容及配图由 AI 辅助生成，仅供资讯参考与冲浪娱乐。"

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
