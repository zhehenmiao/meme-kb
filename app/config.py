import os
from pathlib import Path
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
    API_KEY: str = os.getenv("API_KEY", "")  # Optional bearer key for external script/AI read access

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
