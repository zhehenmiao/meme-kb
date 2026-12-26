"""FastAPI application:
Daily News + Internet Meme Library + Anti-AI-Flavor Article Studio + Publishing Agent API.
"""

import hashlib
import hmac
import io
import json
import threading
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.config import (
    GENRE_TAGS,
    NEWS_CATEGORIES,
    PLATFORM_CATALOG,
    PLATFORM_NEWS_RULES,
    SCENE_TAGS,
    TARGET_PLATFORMS,
    USAGE_TYPES,
    WRITING_STYLES,
    ensure_ai_disclaimer,
    has_ai_disclaimer,
    settings,
)
from app.db import (
    add_task_log,
    archive_expired_content,
    backup_database,
    cleanup_orphan_media,
    create_article,
    deduplicate_active_news,
    delete_article,
    delete_meme,
    delete_news,
    get_all_app_settings,
    get_archive_by_date,
    get_article,
    get_maintenance_status,
    get_meme,
    get_news_by_ids,
    get_recent_news_records,
    get_recent_seen_topics,
    get_stats,
    init_db,
    list_archive_dates,
    list_task_logs,
    mark_news_used,
    now_iso,
    query_articles,
    query_memes,
    query_news,
    reclassify_memes_by_rules,
    record_seen_topics,
    set_app_settings,
    update_article,
    update_meme_by_id,
    upsert_meme,
    upsert_news,
)
from app.dedup import filter_unseen_raw_topics, is_duplicate_news, shanghai_today
from app.extractor import (
    ai_reclassify_memes_batch,
    build_smart_meme_pool,
    evaluate_article_quality,
    generate_dialogue_for_term,
    generate_human_article,
    get_runtime_account_profile,
    get_runtime_llm_config,
    get_runtime_meme_cooldown_config,
    select_news_for_platform,
    test_llm_connection,
)
from app.formatter import LAYOUT_THEME_LIST, render_article_html
from app.notifier import get_runtime_webhook_url, send_webhook_notification
from app.importer import (
    import_ali_words_from_github,
    import_all_github_bases,
    import_bilibili_atlas_from_github,
    import_chime_from_github,
    import_cnmeme_wiki,
    import_custom_items,
)
from app.scheduler import (
    SHANGHAI_TZ,
    format_scrape_times,
    get_runtime_delay_minutes,
    get_runtime_scrape_runs,
    get_runtime_scrape_times,
    parse_scrape_times,
    reschedule_all_scrape_jobs,
    run_daily_scrape_pipeline,
    start_scheduler,
    stop_scheduler,
)
from app.scraper import PLATFORM_MAP, enrich_news_items_with_body, get_enabled_platforms
from app.seed_data import seed_initial_memes
from app.visualizer import MEDIA_DIR, get_runtime_image_config, render_article_images

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _make_admin_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"meme-kb-admin-v1", hashlib.sha256).hexdigest()


def _get_runtime_api_key() -> str:
    saved = get_all_app_settings()
    return (saved.get("api_key") or settings.API_KEY or "").strip()


def _mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "*" * len(val)
    return f"{val[:4]}****{val[-4:]}"


def verify_read_auth(
    x_admin_token: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> None:
    """Allows Admin OR external AI / Publishing Agent Bearer API_KEY."""
    if not settings.ADMIN_PASSWORD:
        return
    expected_token = _make_admin_token(settings.ADMIN_PASSWORD)
    if x_admin_token and hmac.compare_digest(x_admin_token, expected_token):
        return
    if authorization and authorization.startswith("Bearer "):
        bearer = authorization[7:].strip()
        if hmac.compare_digest(bearer, settings.ADMIN_PASSWORD) or hmac.compare_digest(bearer, expected_token):
            return
        runtime_api_key = _get_runtime_api_key()
        if runtime_api_key and hmac.compare_digest(bearer, runtime_api_key):
            return
    raise HTTPException(status_code=401, detail="未登录或 API 凭证无效")


def verify_admin_auth(
    x_admin_token: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> None:
    """Strictly requires Admin credentials."""
    if not settings.ADMIN_PASSWORD:
        return
    expected_token = _make_admin_token(settings.ADMIN_PASSWORD)
    if x_admin_token and hmac.compare_digest(x_admin_token, expected_token):
        return
    if authorization and authorization.startswith("Bearer "):
        bearer = authorization[7:].strip()
        if hmac.compare_digest(bearer, settings.ADMIN_PASSWORD) or hmac.compare_digest(bearer, expected_token):
            return
    raise HTTPException(status_code=401, detail="需要管理员权限，请先登录")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if get_stats()["total"] == 0 and get_stats()["blocked"] == 0:
        seed_initial_memes()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(
    title="每日热梗 & 新闻 · 社媒内容工作台",
    description="多平台每日新闻 + 网络热梗双采集，结合热梗库生成有人味的社媒文章，供外部发布 Agent 拉取发布。",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Background Job Runner (Prevents Cloudflare 524 Timeout) ----------

_jobs_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}
_active_job_by_kind: Dict[str, str] = {}


def _run_background_job(job_id: str, kind: str, fn: Callable[[], Dict[str, Any]]) -> None:
    try:
        res = fn()
        ok = bool(res.get("ok", True))
        with _jobs_lock:
            _jobs[job_id] = {
                "job_id": job_id,
                "kind": kind,
                "status": "success" if ok else "failed",
                "summary": res.get("summary") or ("执行完成" if ok else "执行失败"),
                "result": res,
            }
    except Exception as e:
        with _jobs_lock:
            _jobs[job_id] = {
                "job_id": job_id,
                "kind": kind,
                "status": "failed",
                "summary": f"任务执行异常：{e}",
                "result": {"ok": False, "error": str(e)},
            }
    finally:
        with _jobs_lock:
            if _active_job_by_kind.get(kind) == job_id:
                _active_job_by_kind.pop(kind, None)


def _enqueue_job(
    background_tasks: BackgroundTasks,
    kind: str,
    start_summary: str,
    fn: Callable[[], Dict[str, Any]],
) -> Dict[str, Any]:
    with _jobs_lock:
        existing_id = _active_job_by_kind.get(kind)
        if existing_id and _jobs.get(existing_id, {}).get("status") == "running":
            return {
                "ok": True,
                "accepted": True,
                "already_running": True,
                "job_id": existing_id,
                "status": "running",
                "summary": "同类任务正在后台执行中，请稍候...",
            }
        job_id = uuid.uuid4().hex[:12]
        _jobs[job_id] = {
            "job_id": job_id,
            "kind": kind,
            "status": "running",
            "summary": start_summary,
            "result": None,
        }
        _active_job_by_kind[kind] = job_id
        if len(_jobs) > 60:
            oldest = next(iter(_jobs))
            if oldest != job_id:
                _jobs.pop(oldest, None)

    background_tasks.add_task(_run_background_job, job_id, kind, fn)
    return {
        "ok": True,
        "accepted": True,
        "already_running": False,
        "job_id": job_id,
        "status": "running",
        "summary": start_summary,
    }


# ---------- Pydantic Schemas ----------


class LoginReq(BaseModel):
    password: str


class MemeCreateReq(BaseModel):
    term: str = Field(..., min_length=1, max_length=80)
    scene_tags: List[str] = Field(default_factory=lambda: ["吐槽无语"])
    genre_tags: List[str] = Field(default_factory=lambda: ["全题材通用"])
    meaning: str = ""
    example_dialogue: str = ""
    study_note: str = ""
    tone_flag: str = "clean"  # "clean" | "caution"
    match_pattern: str = ""
    source_type: str = "classic"
    source_platform: str = "manual"
    usage_type: Optional[str] = None
    novel_usable: Optional[bool] = None
    usage_locked: Optional[bool] = None
    origin_year: Optional[int] = Field(default=None, ge=2005, le=2035)
    heat_score: int = Field(default=85, ge=0, le=100)
    is_pinned: bool = False


class MemeUpdateReq(BaseModel):
    term: Optional[str] = None
    scene_tags: Optional[List[str]] = None
    genre_tags: Optional[List[str]] = None
    meaning: Optional[str] = None
    example_dialogue: Optional[str] = None
    study_note: Optional[str] = None
    tone_flag: Optional[str] = None
    match_pattern: Optional[str] = None
    source_type: Optional[str] = None
    source_platform: Optional[str] = None
    usage_type: Optional[str] = None
    novel_usable: Optional[bool] = None
    usage_locked: Optional[bool] = None
    origin_year: Optional[int] = Field(default=None, ge=2005, le=2035)
    heat_score: Optional[int] = Field(default=None, ge=0, le=100)
    is_pinned: Optional[bool] = None
    is_blocked: Optional[bool] = None


class MemeStudyNoteReq(BaseModel):
    study_note: str = Field(default="", max_length=2000)


class AiFillReq(BaseModel):
    term: str = Field(..., min_length=1, max_length=80)
    meaning: str = ""


class BulkImportReq(BaseModel):
    items: List[Dict[str, Any]]
    source_platform: str = "custom_json"


class NewsCreateReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    category: str = "社会热点"
    summary: str = ""
    angle: str = ""
    source_platform: str = "手动录入"
    source_url: str = ""
    heat_score: int = Field(default=85, ge=0, le=100)
    news_date: Optional[str] = None


class ArticleGenerateReq(BaseModel):
    news_ids: List[int] = Field(default_factory=list)
    meme_ids: List[int] = Field(default_factory=list)
    auto_mix_meme_kb: bool = True
    platform: str = "xiaohongshu"
    style: str = "casual_roast"
    extra_instruction: str = ""
    auto_ready: bool = False


class ArticleGenerateAllReq(BaseModel):
    platforms: List[str] = Field(default_factory=lambda: ["xiaohongshu", "wechat", "wechat_pic", "toutiao"])
    meme_ids: List[int] = Field(default_factory=list)
    auto_mix_meme_kb: bool = True
    style: str = "casual_roast"
    extra_instruction: str = ""
    auto_ready: bool = False


class ArticleUpdateReq(BaseModel):
    platform: Optional[str] = None
    style: Optional[str] = None
    theme: Optional[str] = None
    title: Optional[str] = None
    alt_titles: Optional[List[str]] = None
    content: Optional[str] = None
    tags: Optional[List[str]] = None
    cover_prompt: Optional[str] = None
    status: Optional[str] = None
    published_url: Optional[str] = None


class ArticleFormatReq(BaseModel):
    theme: str = "ba_sky"
    rerender_images: bool = False


class ArticleSelectTitleReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    rerender_images: bool = True


class MarkPublishedReq(BaseModel):
    published_url: str = ""


class IngestTopicItem(BaseModel):
    platform: str = "海外科技"
    platform_id: str = "overseas"
    kind: str = "news"
    title: str = Field(..., min_length=1, max_length=300)
    url: str = ""


class IngestTopicsReq(BaseModel):
    topics: List[IngestTopicItem] = Field(..., min_length=1)
    mode: str = "news"  # "news" | "meme" | "both"
    source_label: str = "海外采集节点"


class SettingsUpdateReq(BaseModel):
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    image_api_key: Optional[str] = None
    image_base_url: Optional[str] = None
    image_model: Optional[str] = None
    api_key: Optional[str] = None
    public_domain: Optional[str] = None
    scrape_cron_hour: Optional[int] = Field(default=None, ge=0, le=23)
    scrape_cron_minute: Optional[int] = Field(default=None, ge=0, le=59)
    scrape_times: Optional[str] = None
    scrape_runs_per_trigger: Optional[int] = Field(default=None, ge=1, le=5)
    auto_gen_delay_minutes: Optional[int] = Field(default=None, ge=0, le=120)
    auto_gen_only_last_slot: Optional[bool] = None
    meme_cooldown_classic_days: Optional[int] = Field(default=None, ge=0, le=30)
    meme_cooldown_trending_days: Optional[int] = Field(default=None, ge=0, le=14)
    account_watermark: Optional[str] = None
    account_persona: Optional[str] = None
    enabled_platforms: Optional[List[str]] = None
    auto_generate_daily: Optional[bool] = None
    auto_ready_daily: Optional[bool] = None
    webhook_url: Optional[str] = None


# ---------- Core & Meta Routes ----------


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/media/{filename}", include_in_schema=False)
def serve_media(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="非法文件名")
    path = MEDIA_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="配图不存在")
    return FileResponse(path, media_type="image/png")


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "meme-kb", "version": "2.0.0"}


@app.post("/api/auth/login")
def login(req: LoginReq):
    if not settings.ADMIN_PASSWORD:
        return {"ok": True, "token": "", "auth_required": False}
    if not hmac.compare_digest(req.password, settings.ADMIN_PASSWORD):
        raise HTTPException(status_code=401, detail="密码错误")
    return {"ok": True, "token": _make_admin_token(settings.ADMIN_PASSWORD), "auth_required": True}


@app.get("/api/meta")
def meta():
    llm_cfg = get_runtime_llm_config()
    times = get_runtime_scrape_times()
    enabled = get_enabled_platforms()
    return {
        "scene_tags": SCENE_TAGS,
        "genre_tags": GENRE_TAGS,
        "usage_types": USAGE_TYPES,
        "news_categories": NEWS_CATEGORIES,
        "platform_catalog": PLATFORM_CATALOG,
        "enabled_platforms": enabled,
        "target_platforms": TARGET_PLATFORMS,
        "platform_news_rules": PLATFORM_NEWS_RULES,
        "writing_styles": WRITING_STYLES,
        "layout_themes": LAYOUT_THEME_LIST,
        "auth_required": bool(settings.ADMIN_PASSWORD),
        "llm_configured": bool(llm_cfg["api_key"]),
        "llm_model": llm_cfg["model"],
        "scrape_times": format_scrape_times(times),
        "scrape_runs_per_trigger": get_runtime_scrape_runs(),
        "cron_schedule": f"{format_scrape_times(times)} (Asia/Shanghai)",
    }


@app.get("/api/stats", dependencies=[Depends(verify_read_auth)])
def stats():
    return get_stats()


# ---------- Online Settings ----------


@app.get("/api/settings", dependencies=[Depends(verify_admin_auth)])
def read_settings():
    saved = get_all_app_settings()
    llm_cfg = get_runtime_llm_config()
    img_cfg = get_runtime_image_config()
    api_key = _get_runtime_api_key()
    times = get_runtime_scrape_times()
    cool_cfg = get_runtime_meme_cooldown_config()
    profile = get_runtime_account_profile()
    first_h, first_m = times[0]
    return {
        "llm_configured": bool(llm_cfg["api_key"]),
        "llm_api_key_masked": _mask_secret(llm_cfg["api_key"]),
        "llm_base_url": llm_cfg["base_url"],
        "llm_model": llm_cfg["model"],
        "image_configured": bool(img_cfg["api_key"]),
        "image_api_key_masked": _mask_secret(img_cfg["api_key"]),
        "image_base_url": img_cfg["base_url"],
        "image_model": img_cfg["model"],
        "api_key_configured": bool(api_key),
        "api_key_masked": _mask_secret(api_key),
        "public_domain": saved.get("public_domain") or "meme.cgzhm.top",
        "scrape_cron_hour": first_h,
        "scrape_cron_minute": first_m,
        "scrape_times": format_scrape_times(times),
        "scrape_runs_per_trigger": get_runtime_scrape_runs(),
        "auto_gen_delay_minutes": get_runtime_delay_minutes(),
        "auto_gen_only_last_slot": saved.get("auto_gen_only_last_slot", "true") != "false",
        "meme_cooldown_classic_days": cool_cfg["meme_cooldown_classic_days"],
        "meme_cooldown_trending_days": cool_cfg["meme_cooldown_trending_days"],
        "account_watermark": profile["account_watermark"],
        "account_persona": profile["account_persona"],
        "enabled_platforms": get_enabled_platforms(),
        "auto_generate_daily": saved.get("auto_generate_daily") == "true",
        "auto_ready_daily": saved.get("auto_ready_daily") == "true",
        "webhook_url": get_runtime_webhook_url(),
    }


@app.put("/api/settings", dependencies=[Depends(verify_admin_auth)])
def update_settings(req: SettingsUpdateReq):
    updates: Dict[str, str] = {}
    if req.llm_api_key is not None and req.llm_api_key.strip():
        updates["llm_api_key"] = req.llm_api_key.strip()
    if req.llm_base_url is not None and req.llm_base_url.strip():
        updates["llm_base_url"] = req.llm_base_url.strip().rstrip("/")
    if req.llm_model is not None and req.llm_model.strip():
        updates["llm_model"] = req.llm_model.strip()
    if req.image_api_key is not None and req.image_api_key.strip():
        updates["image_api_key"] = req.image_api_key.strip()
    if req.image_base_url is not None and req.image_base_url.strip():
        updates["image_base_url"] = req.image_base_url.strip().rstrip("/")
    if req.image_model is not None and req.image_model.strip():
        updates["image_model"] = req.image_model.strip()
    if req.api_key is not None and req.api_key.strip():
        updates["api_key"] = req.api_key.strip()
    if req.public_domain is not None and req.public_domain.strip():
        updates["public_domain"] = req.public_domain.strip()
    if req.scrape_times is not None and req.scrape_times.strip():
        parsed = parse_scrape_times(req.scrape_times)
        if not parsed:
            raise HTTPException(status_code=400, detail="定时采集时间格式无效，请使用如 08:30, 12:30, 18:30")
        updates["scrape_times"] = format_scrape_times(parsed)
    elif req.scrape_cron_hour is not None or req.scrape_cron_minute is not None:
        h = req.scrape_cron_hour if req.scrape_cron_hour is not None else settings.SCRAPE_CRON_HOUR
        m = req.scrape_cron_minute if req.scrape_cron_minute is not None else settings.SCRAPE_CRON_MINUTE
        updates["scrape_cron_hour"] = str(h)
        updates["scrape_cron_minute"] = str(m)
        updates["scrape_times"] = f"{h:02d}:{m:02d}"
    if req.scrape_runs_per_trigger is not None:
        updates["scrape_runs_per_trigger"] = str(req.scrape_runs_per_trigger)
    if req.auto_gen_delay_minutes is not None:
        updates["auto_gen_delay_minutes"] = str(req.auto_gen_delay_minutes)
    if req.auto_gen_only_last_slot is not None:
        updates["auto_gen_only_last_slot"] = "true" if req.auto_gen_only_last_slot else "false"
    if req.meme_cooldown_classic_days is not None:
        updates["meme_cooldown_classic_days"] = str(req.meme_cooldown_classic_days)
    if req.meme_cooldown_trending_days is not None:
        updates["meme_cooldown_trending_days"] = str(req.meme_cooldown_trending_days)
    if req.account_watermark is not None:
        updates["account_watermark"] = req.account_watermark.strip()[:40]
    if req.account_persona is not None:
        updates["account_persona"] = req.account_persona.strip()[:300]
    if req.enabled_platforms is not None:
        valid = [p for p in req.enabled_platforms if p in PLATFORM_MAP]
        if valid:
            updates["enabled_platforms"] = json.dumps(valid, ensure_ascii=False)
    if req.auto_generate_daily is not None:
        updates["auto_generate_daily"] = "true" if req.auto_generate_daily else "false"
    if req.auto_ready_daily is not None:
        updates["auto_ready_daily"] = "true" if req.auto_ready_daily else "false"
    if req.webhook_url is not None:
        updates["webhook_url"] = req.webhook_url.strip()

    if updates:
        set_app_settings(updates)
        if any(k in updates for k in ("scrape_times", "scrape_cron_hour", "scrape_cron_minute")):
            reschedule_all_scrape_jobs()

    return {"ok": True, "settings": read_settings()}


@app.post("/api/settings/test-llm", dependencies=[Depends(verify_admin_auth)])
def test_llm():
    try:
        res = test_llm_connection()
        return {"ok": True, "message": f"连接成功！模型 {res['model']} 正常响应。"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"连接失败：{e}")


@app.post("/api/settings/test-webhook", dependencies=[Depends(verify_admin_auth)])
def test_webhook():
    res = send_webhook_notification(
        "Meme KB 通知测试",
        "如果你在手机上收到这条消息，说明每日自动出稿提醒 Webhook 已经配置成功啦！",
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message") or "通知发送失败")
    return res


# ---------- Daily News Routes ----------


@app.get("/api/news", dependencies=[Depends(verify_read_auth)])
def list_news(
    q: str = Query(default=""),
    category: str = Query(default=""),
    news_date: str = Query(default=""),
    source_platform: str = Query(default=""),
    limit: int = Query(default=40, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return query_news(
        q=q,
        category=category,
        news_date=news_date,
        source_platform=source_platform,
        limit=limit,
        offset=offset,
    )


def _get_today_or_recent_unarchived_news(limit: int = 50) -> List[Dict[str, Any]]:
    """Strict date isolation: prefer ONLY today's unarchived news; only fall back if today has none."""
    today = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    today_items = query_news(news_date=today, archived=False, limit=limit)["items"]
    if today_items:
        return today_items
    return query_news(archived=False, limit=limit)["items"]


@app.get("/api/news/smart-pick", dependencies=[Depends(verify_read_auth)])
def smart_pick_news(
    platform: str = Query(default="xiaohongshu", description="xiaohongshu / wechat / toutiao"),
    limit: int = Query(default=6, ge=1, le=15),
):
    candidates = _get_today_or_recent_unarchived_news(limit=50)
    picked = select_news_for_platform(candidates, platform=platform, limit=limit, prefer_unused=True)
    return {"platform": platform, "items": picked, "ids": [n["id"] for n in picked]}


@app.post("/api/news", dependencies=[Depends(verify_admin_auth)])
def add_news(req: NewsCreateReq):
    item, created = upsert_news(req.model_dump())
    return {"ok": True, "created": created, "item": item}


@app.delete("/api/news/{news_id}", dependencies=[Depends(verify_admin_auth)])
def remove_news(news_id: int):
    if not delete_news(news_id):
        raise HTTPException(status_code=404, detail="未找到该新闻")
    return {"ok": True}


@app.post("/api/ingest/topics", dependencies=[Depends(verify_read_auth)])
def ingest_remote_topics(req: IngestTopicsReq, background_tasks: BackgroundTasks):
    """Receive raw hot topics pushed from an overseas worker server (auth via API_KEY) and distill via DeepSeek."""
    raw_topics = [t.model_dump() for t in req.topics]

    def _job() -> Dict[str, Any]:
        today = shanghai_today()
        news_created = news_updated = news_skipped_dup = raw_skipped = 0
        meme_created = meme_updated = 0
        errors: List[str] = []
        news_stage_ran_ok = False

        if req.mode in ("news", "both"):
            try:
                from app.extractor import extract_news_from_topics

                recent_news = get_recent_news_records(days=4)
                seen_topics = get_recent_seen_topics(days=3)
                fresh_topics, raw_skipped = filter_unseen_raw_topics(raw_topics, seen_topics, recent_news)
                if fresh_topics:
                    recent_prompt_items = [
                        f"[{r.get('news_date', '')}] {r.get('title', '')}"
                        + (f"（{str(r.get('summary') or '')[:36]}）" if r.get("summary") else "")
                        for r in recent_news[:90]
                    ]
                    news_items = extract_news_from_topics(
                        fresh_topics,
                        news_date=today,
                        recent_titles=recent_prompt_items,
                    )
                    known_pool: List[Dict[str, Any]] = list(recent_news)
                    for n in news_items:
                        if is_duplicate_news(n, known_pool):
                            news_skipped_dup += 1
                            continue
                        saved_n, is_new = upsert_news(n)
                        known_pool.append(saved_n)
                        if is_new:
                            news_created += 1
                        else:
                            news_updated += 1
                    record_seen_topics(fresh_topics, seen_date=today)
                news_stage_ran_ok = True
            except Exception as e:
                errors.append(f"DeepSeek 翻译提炼海外新闻失败: {e}")

        if req.mode in ("meme", "both"):
            try:
                from app.extractor import extract_memes_from_topics

                memes = extract_memes_from_topics(raw_topics)
                for m in memes:
                    _, is_new = upsert_meme(m)
                    if is_new:
                        meme_created += 1
                    else:
                        meme_updated += 1
            except Exception as e:
                errors.append(f"DeepSeek 提炼热梗失败: {e}")

        ok = (news_created + news_updated + meme_created + meme_updated) > 0 or (
            news_stage_ran_ok and (raw_skipped > 0 or news_skipped_dup > 0)
        )
        dup_note = f"，拦截旧闻/重复 {raw_skipped + news_skipped_dup} 条" if (raw_skipped or news_skipped_dup) else ""
        summary = (
            f"接收 [{req.source_label}] 上报 {len(raw_topics)} 条海外线索 → "
            f"汉化入库新闻 +{news_created}（更新 {news_updated}）{dup_note}"
            + (f"，热梗 +{meme_created}" if req.mode in ("meme", "both") else "")
        )
        if not ok and errors:
            summary = f"[{req.source_label}] 上报处理失败：{errors[-1]}"
        add_task_log("remote_ingest", "success" if ok else "failed", summary, details="\n".join(errors))
        return {
            "ok": ok,
            "summary": summary,
            "news_created": news_created,
            "news_updated": news_updated,
            "news_skipped_dup": news_skipped_dup,
            "raw_skipped": raw_skipped,
            "meme_created": meme_created,
            "errors": errors,
        }

    return _enqueue_job(
        background_tasks,
        kind="remote_ingest",
        start_summary=f"已收到 [{req.source_label}] 上报的 {len(raw_topics)} 条海外科技线索，正在后台由 DeepSeek 翻译入库...",
        fn=_job,
    )


# ---------- Articles & Publishing Agent Queue Routes ----------


def _ensure_article_html(art: Dict[str, Any]) -> Dict[str, Any]:
    if not art or not art.get("content"):
        return art
    patch: Dict[str, Any] = {}
    if not has_ai_disclaimer(art["content"]):
        art["content"] = ensure_ai_disclaimer(art["content"])
        patch["content"] = art["content"]
    if not art.get("html_content") or "content" in patch or not has_ai_disclaimer(art.get("html_content") or ""):
        html_out = render_article_html(art, theme_id=art.get("theme") or "ba_sky")
        art["html_content"] = html_out
        patch["html_content"] = html_out
    if patch:
        art = update_article(art["id"], patch) or art
    art["quality_report"] = evaluate_article_quality(art)
    return art


@app.get("/api/articles", dependencies=[Depends(verify_read_auth)])
def list_articles(
    status: str = Query(default="", description="draft / ready / published / archived"),
    platform: str = Query(default="", description="xiaohongshu / wechat / toutiao"),
    article_date: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    res = query_articles(
        status=status,
        platform=platform,
        article_date=article_date,
        limit=limit,
        offset=offset,
    )
    res["items"] = [_ensure_article_html(a) for a in res["items"]]
    return res


@app.get("/api/articles/latest", dependencies=[Depends(verify_read_auth)])
def latest_article_for_agent(
    platform: str = Query(default="", description="可选：按目标平台筛选"),
    status: str = Query(default="ready", description="默认只取 ready 待发布文章"),
):
    """Convenient single-call endpoint for external publishing agents."""
    res = query_articles(status=status, platform=platform, limit=1, offset=0)
    if not res["items"]:
        return {"ok": True, "has_article": False, "item": None}
    return {"ok": True, "has_article": True, "item": _ensure_article_html(res["items"][0])}


@app.get("/api/articles/{article_id}", dependencies=[Depends(verify_read_auth)])
def retrieve_article(article_id: int):
    art = get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="未找到该文章")
    return _ensure_article_html(art)


@app.post("/api/articles/generate", dependencies=[Depends(verify_admin_auth)])
def generate_article_job(req: ArticleGenerateReq, background_tasks: BackgroundTasks):
    """Async DeepSeek article generation combining selected daily news + smart dynamic meme pool."""

    def _job() -> Dict[str, Any]:
        news_items = get_news_by_ids(req.news_ids) if req.news_ids else []
        if not news_items and not req.meme_ids:
            candidates = _get_today_or_recent_unarchived_news(limit=50)
            news_items = select_news_for_platform(candidates, platform=req.platform, limit=6, prefer_unused=True)

        news_items = enrich_news_items_with_body(news_items)
        selected_memes = build_smart_meme_pool(
            news_items=news_items,
            meme_ids=req.meme_ids,
            platform=req.platform,
            auto_mix_meme_kb=req.auto_mix_meme_kb,
        )

        article_data = generate_human_article(
            news_items=news_items,
            meme_items=selected_memes,
            platform=req.platform,
            style=req.style,
            extra_instruction=req.extra_instruction,
        )
        if req.auto_ready:
            article_data["status"] = "ready"
        article_data["theme"] = article_data.get("theme") or "ba_sky"
        saved_art = create_article(article_data)
        try:
            imgs = render_article_images(saved_art, theme_id=saved_art.get("theme") or "ba_sky")
            saved_art["images"] = imgs
        except Exception:
            imgs = []
        html_out = render_article_html(saved_art, theme_id=saved_art.get("theme") or "ba_sky")
        saved_art = update_article(saved_art["id"], {"images": imgs, "html_content": html_out}) or saved_art
        if news_items:
            mark_news_used([int(n["id"]) for n in news_items if n.get("id")])
        summary = f"已生成文章《{saved_art['title']}》（{len(saved_art['content'])}字 / 配图 {len(saved_art.get('images') or [])} 张）"
        add_task_log("generate_article", "success", summary, details=f"平台：{req.platform} | 风格：{req.style}")
        return {"ok": True, "summary": summary, "article": saved_art}

    return _enqueue_job(
        background_tasks,
        kind="generate_article",
        start_summary="DeepSeek 正在结合热梗库撰写有人味的文章，请稍候...",
        fn=_job,
    )


@app.post("/api/articles/generate-all", dependencies=[Depends(verify_admin_auth)])
def generate_all_platforms_job(req: ArticleGenerateAllReq, background_tasks: BackgroundTasks):
    """One-click batch generation for Xiaohongshu + WeChat + WeChat Pic + Toutiao with cross-platform meme rotation."""

    def _job() -> Dict[str, Any]:
        all_recent = _get_today_or_recent_unarchived_news(limit=50)
        created_articles: List[Dict[str, Any]] = []
        errors: List[str] = []

        style_defaults = {
            "xiaohongshu": req.style or "casual_roast",
            "wechat": "sharp_comment" if req.style == "casual_roast" else req.style,
            "wechat_pic": "briefing_fun" if req.style == "casual_roast" else req.style,
            "toutiao": "briefing_fun" if req.style == "casual_roast" else req.style,
        }

        used_news_ids = set()
        batch_used_memes = set()
        enriched_cache: Dict[int, Dict[str, Any]] = {}
        for plat in req.platforms:
            try:
                news_for_plat = select_news_for_platform(all_recent, platform=plat, limit=6, prefer_unused=True)
                to_enrich = [n for n in news_for_plat if int(n.get("id", 0)) not in enriched_cache]
                if to_enrich:
                    for en in enrich_news_items_with_body(to_enrich):
                        if en.get("id"):
                            enriched_cache[int(en["id"])] = en
                news_enriched = [enriched_cache.get(int(n["id"]), n) if n.get("id") else n for n in news_for_plat]
                selected_memes = build_smart_meme_pool(
                    news_items=news_enriched,
                    meme_ids=req.meme_ids,
                    platform=plat,
                    auto_mix_meme_kb=req.auto_mix_meme_kb,
                    extra_exclude_terms=batch_used_memes,
                )
                art_data = generate_human_article(
                    news_items=news_enriched,
                    meme_items=selected_memes,
                    platform=plat,
                    style=style_defaults.get(plat, req.style),
                    extra_instruction=req.extra_instruction,
                )
                if req.auto_ready:
                    art_data["status"] = "ready"
                art_data["theme"] = art_data.get("theme") or "ba_sky"
                saved_art = create_article(art_data)
                try:
                    imgs = render_article_images(saved_art, theme_id=saved_art.get("theme") or "ba_sky")
                    saved_art["images"] = imgs
                except Exception:
                    imgs = []
                html_out = render_article_html(saved_art, theme_id=saved_art.get("theme") or "ba_sky")
                saved_art = update_article(saved_art["id"], {"images": imgs, "html_content": html_out}) or saved_art
                created_articles.append(saved_art)
                for term in (saved_art.get("used_meme_terms") or []):
                    if term:
                        batch_used_memes.add(term)
                for n in news_for_plat:
                    if n.get("id"):
                        used_news_ids.add(int(n["id"]))
            except Exception as e:
                errors.append(f"{plat}: {e}")

        if used_news_ids:
            mark_news_used(list(used_news_ids))

        ok = len(created_articles) > 0
        titles = " / ".join(f"《{a['title']}》" for a in created_articles)
        summary = f"全平台一键生成完成（成功 {len(created_articles)}/{len(req.platforms)} 篇）：{titles}"
        if not ok and errors:
            summary = f"全平台批量生成失败：{errors[0]}"
        add_task_log("generate_all", "success" if ok else "failed", summary, details="\n".join(errors))
        return {"ok": ok, "summary": summary, "articles": created_articles, "errors": errors}

    return _enqueue_job(
        background_tasks,
        kind="generate_all",
        start_summary="DeepSeek 正在按各平台定位分别选题并生成小红书 / 公众号 / 公众号贴图版 / 今日头条文章...",
        fn=_job,
    )


@app.patch("/api/articles/{article_id}", dependencies=[Depends(verify_admin_auth)])
def patch_article(article_id: int, req: ArticleUpdateReq):
    patch = req.model_dump(exclude_unset=True)
    if patch.get("status") == "published":
        patch["published_at"] = now_iso()
    updated = update_article(article_id, patch)
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该文章")
    if any(k in patch for k in ("content", "tags", "theme", "platform")):
        html_out = render_article_html(updated, theme_id=updated.get("theme") or "ba_sky")
        updated = update_article(article_id, {"html_content": html_out}) or updated
    return {"ok": True, "item": updated}


@app.post("/api/articles/{article_id}/format", dependencies=[Depends(verify_admin_auth)])
def format_article_theme(article_id: int, req: ArticleFormatReq):
    """Switch layout theme -> re-renders PNG cards (if requested) and WeChat/Toutiao inline HTML."""
    art = get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="未找到该文章")
    art["theme"] = req.theme
    patch: Dict[str, Any] = {"theme": req.theme}
    if req.rerender_images:
        imgs = render_article_images(art, include_ai_image=False, theme_id=req.theme)
        art["images"] = imgs
        patch["images"] = imgs
    patch["html_content"] = render_article_html(art, theme_id=req.theme)
    updated = update_article(article_id, patch)
    return {"ok": True, "item": updated}


@app.post("/api/articles/{article_id}/select-title", dependencies=[Depends(verify_admin_auth)])
def select_alt_title(article_id: int, req: ArticleSelectTitleReq):
    """One-click swap main title from alt_titles and auto-rerender cover PNG."""
    art = get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="未找到该文章")
    old_title = art["title"]
    new_title = req.title.strip()
    alts = [t for t in (art.get("alt_titles") or []) if t != new_title]
    if old_title and old_title != new_title:
        alts.insert(0, old_title)
    art["title"] = new_title
    art["alt_titles"] = alts[:5]
    patch: Dict[str, Any] = {"title": new_title, "alt_titles": art["alt_titles"]}
    if req.rerender_images:
        imgs = render_article_images(art, include_ai_image=False, theme_id=art.get("theme") or "ba_sky")
        art["images"] = imgs
        patch["images"] = imgs
    patch["html_content"] = render_article_html(art, theme_id=art.get("theme") or "ba_sky")
    updated = update_article(article_id, patch)
    return {"ok": True, "item": updated}


@app.get("/api/articles/{article_id}/images.zip", dependencies=[Depends(verify_read_auth)])
def download_article_images_zip(article_id: int):
    """Bundle all PNG social cards for an article into one downloadable ZIP archive."""
    art = get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="未找到该文章")
    imgs = art.get("images") or []
    if not imgs:
        raise HTTPException(status_code=404, detail="该文章尚未生成配图")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, url in enumerate(imgs, 1):
            fname = url.split("/")[-1].split("?")[0]
            fpath = MEDIA_DIR / fname
            if fpath.is_file():
                zf.write(fpath, arcname=f"{idx:02d}_{fname}")
    buf.seek(0)
    filename = f"article_{article_id}_{art.get('platform', 'post')}_images.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/articles/{article_id}/mark-published", dependencies=[Depends(verify_read_auth)])
def mark_article_published(article_id: int, req: MarkPublishedReq):
    """Allowed for external Publishing Agents using API_KEY to close the publish loop."""
    updated = update_article(
        article_id,
        {
            "status": "published",
            "published_at": now_iso(),
            "published_url": req.published_url.strip(),
        },
    )
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该文章")
    return {"ok": True, "item": updated}


@app.post("/api/articles/{article_id}/render-images", dependencies=[Depends(verify_admin_auth)])
def rerender_article_images(article_id: int):
    """Generate or re-render PNG social cards (+ optional AI illustration) and refresh inline HTML."""
    art = get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="未找到该文章")
    imgs = render_article_images(art, theme_id=art.get("theme") or "ba_sky")
    art["images"] = imgs
    html_out = render_article_html(art, theme_id=art.get("theme") or "ba_sky")
    updated = update_article(article_id, {"images": imgs, "html_content": html_out})
    return {"ok": True, "images": imgs, "item": updated}


@app.delete("/api/articles/{article_id}", dependencies=[Depends(verify_admin_auth)])
def remove_article(article_id: int):
    if not delete_article(article_id):
        raise HTTPException(status_code=404, detail="未找到该文章")
    return {"ok": True}


# ---------- Date Archive Routes ----------


@app.get("/api/archive/dates", dependencies=[Depends(verify_read_auth)])
def get_archive_dates(limit: int = Query(default=60, ge=1, le=365)):
    return {"items": list_archive_dates(limit=limit)}


@app.get("/api/archive/{target_date}", dependencies=[Depends(verify_read_auth)])
def get_archive_for_date(target_date: str):
    data = get_archive_by_date(target_date)
    data["articles"] = [_ensure_article_html(a) for a in data["articles"]]
    return data


@app.post("/api/archive/run", dependencies=[Depends(verify_admin_auth)])
def trigger_archive_now():
    """Manually archive expired news (before today) and published articles, deduplicate active news, and run backup/media cleanup."""
    today = shanghai_today()
    res = archive_expired_content(keep_date=today)
    removed_dups = deduplicate_active_news(days=4)
    bk = backup_database(keep_last=7)
    mc = cleanup_orphan_media(max_age_days=30)
    res["removed_duplicates"] = removed_dups
    res["backup"] = bk
    res["media_cleanup"] = mc
    dup_note = f"、清理重复新闻 {removed_dups} 条" if removed_dups else ""
    media_note = f"、清理过期孤立图 {mc['removed_files']} 张" if mc["removed_files"] else ""
    summary = f"归档与维护完成：归档旧闻 {res['archived_news']} 条、已发文章 {res['archived_articles']} 篇{dup_note}{media_note}，已备份 {bk['backup_file']}"
    add_task_log("archive_run", "success", summary)
    return {"ok": True, "summary": summary, **res}


@app.get("/api/maintenance/status", dependencies=[Depends(verify_admin_auth)])
def maintenance_status():
    """Return DB size, media disk usage, and rolling backup list."""
    return get_maintenance_status()


@app.post("/api/maintenance/run", dependencies=[Depends(verify_admin_auth)])
def run_maintenance_now(max_age_days: int = Query(default=30, ge=1, le=365)):
    """Trigger immediate online SQLite backup (rolling 7 snapshots) and orphan media cleanup."""
    bk = backup_database(keep_last=7)
    mc = cleanup_orphan_media(max_age_days=max_age_days)
    summary = (
        f"运维维护完成：已备份 {bk['backup_file']}（{bk['backup_size_kb']} KB，保留 {bk['kept_count']} 份），"
        f"清理超过 {max_age_days} 天的孤立配图 {mc['removed_files']} 张（释放 {mc['freed_kb']} KB）"
    )
    add_task_log("maintenance", "success", summary)
    return {"ok": True, "summary": summary, "backup": bk, "media_cleanup": mc, "status": get_maintenance_status()}


# ---------- Meme Library Routes ----------


@app.get("/api/memes", dependencies=[Depends(verify_read_auth)])
def list_memes(
    q: str = Query(default="", description="关键词搜索"),
    scene: str = Query(default="", description="情绪/场景标签"),
    genre: str = Query(default="", description="题材标签"),
    source_type: str = Query(default="", description="classic 或 trending"),
    usage_type: str = Query(default="", description="expression / news_event / niche_media"),
    novel_usable: Optional[bool] = Query(default=None, description="仅看网文可用(1/true)或不可用(0/false)"),
    pinned_only: bool = Query(default=False),
    blocked_only: bool = Query(default=False),
    include_blocked: bool = Query(default=False),
    sort_by: str = Query(default="heat", description="heat（按时效衰减热度）或 newest（按年代从新到旧）"),
    limit: int = Query(default=48, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return query_memes(
        q=q,
        scene=scene,
        genre=genre,
        source_type=source_type,
        usage_type=usage_type,
        novel_usable=novel_usable,
        pinned_only=pinned_only,
        blocked_only=blocked_only,
        include_blocked=include_blocked,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@app.post("/api/memes/reclassify", dependencies=[Depends(verify_admin_auth)])
def reclassify_memes_endpoint(
    background_tasks: BackgroundTasks,
    mode: str = Query(default="rule", description="rule（毫秒级规则重标）或 ai（DeepSeek 批量复核）"),
    only_trending: bool = Query(default=False, description="是否仅扫描热榜来源"),
    include_locked: bool = Query(default=False, description="是否强制覆盖人工锁定的条目（默认跳过保护）"),
    limit: int = Query(default=150, ge=10, le=500, description="AI 复核最大条数"),
):
    if mode != "ai":
        res = reclassify_memes_by_rules(only_trending=only_trending, include_locked=include_locked)
        lock_note = f"，跳过人工锁定 {res['skipped_locked']} 条" if res.get("skipped_locked") else ""
        summary = (
            f"存量热梗规则重标完成：扫描 {res['scanned']} 条，更新 {res['updated']} 条{lock_note}"
            f"（网文表达 {res['expression']} / 新闻事件 {res['news_event']} / 视频图梗 {res['niche_media']}）"
        )
        add_task_log("reclassify_memes", "success", summary)
        return {"ok": True, "mode": "rule", "summary": summary, **res}

    def _run_ai_reclassify() -> Dict[str, Any]:
        rule_res = reclassify_memes_by_rules(only_trending=only_trending, include_locked=include_locked)
        src_filter = "trending" if only_trending else ""
        # Focus AI audit on UNLOCKED items currently marked novel_usable=True so manual picks are never overwritten
        pool = query_memes(
            source_type=src_filter,
            novel_usable=True,
            exclude_locked=not include_locked,
            limit=limit,
            offset=0,
        )["items"]
        ai_updated = 0
        demoted = 0
        batch_size = 25
        for i in range(0, len(pool), batch_size):
            chunk = pool[i : i + batch_size]
            judgements = ai_reclassify_memes_batch(chunk)
            for item_id, patch in judgements.items():
                if update_meme_by_id(item_id, patch):
                    ai_updated += 1
                    if patch.get("novel_usable") is False:
                        demoted += 1
        lock_note = f"，保护跳过人工锁定 {rule_res['skipped_locked']} 条" if rule_res.get("skipped_locked") else ""
        summary = (
            f"AI 严审完成：规则清洗 {rule_res['updated']} 条，DeepSeek 复核 {len(pool)} 条并剔出网文池 {demoted} 条{lock_note}"
        )
        add_task_log("reclassify_memes_ai", "success", summary)
        return {
            "ok": True,
            "mode": "ai",
            "summary": summary,
            "rule": rule_res,
            "ai_updated": ai_updated,
            "ai_demoted": demoted,
            "ai_scanned": len(pool),
        }

    return _enqueue_job(
        background_tasks,
        kind="reclassify_ai",
        start_summary=f"已启动 DeepSeek 严审网文热梗池（最多 {limit} 条，自动保护人工锁定项），完成后自动刷新...",
        fn=_run_ai_reclassify,
    )


@app.get("/api/memes/{meme_id}", dependencies=[Depends(verify_read_auth)])
def retrieve_meme(meme_id: int):
    m = get_meme(meme_id)
    if not m:
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return m


@app.post("/api/memes", dependencies=[Depends(verify_admin_auth)])
def create_meme(req: MemeCreateReq):
    data = req.model_dump()
    if data.get("usage_locked") is None and (data.get("usage_type") is not None or data.get("novel_usable") is not None):
        data["usage_locked"] = True
    meme, created = upsert_meme(data)
    return {"ok": True, "created": created, "item": meme}


@app.patch("/api/memes/{meme_id}", dependencies=[Depends(verify_admin_auth)])
def patch_meme(meme_id: int, req: MemeUpdateReq):
    updated = update_meme_by_id(
        meme_id,
        req.model_dump(exclude_unset=True),
        lock_on_usage_change=True,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return {"ok": True, "item": updated}


@app.patch("/api/memes/{meme_id}/study-note", dependencies=[Depends(verify_read_auth)])
@app.patch("/api/agent/memes/{meme_id}/study-note", dependencies=[Depends(verify_read_auth)])
def patch_meme_study_note(meme_id: int, req: MemeStudyNoteReq):
    """Lightweight study_note writeback endpoint for Writing Agents & Admin UI (clear to empty to re-learn)."""
    updated = update_meme_by_id(
        meme_id,
        {"study_note": req.study_note},
        lock_on_usage_change=False,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return {"ok": True, "item": updated}


@app.delete("/api/memes/{meme_id}", dependencies=[Depends(verify_admin_auth)])
def remove_meme(meme_id: int):
    if not delete_meme(meme_id):
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return {"ok": True}


@app.post("/api/memes/ai-fill", dependencies=[Depends(verify_admin_auth)])
def ai_fill_meme(req: AiFillReq):
    try:
        data = generate_dialogue_for_term(req.term, req.meaning)
        return {"ok": True, "item": data}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/export/prompt", dependencies=[Depends(verify_read_auth)], response_class=PlainTextResponse)
def export_prompt(
    scene: str = Query(default=""),
    genre: str = Query(default=""),
    source_type: str = Query(default=""),
    usage_type: str = Query(default=""),
    novel_usable: Optional[bool] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=60),
):
    """Export memes formatted as a ready-to-use Markdown prompt block."""
    res = query_memes(
        scene=scene,
        genre=genre,
        source_type=source_type,
        usage_type=usage_type,
        novel_usable=novel_usable,
        limit=limit,
    )
    items = res["items"]
    lines = [
        "【网络热梗素材库】",
        "使用规则：自然融入正文与吐槽，克制玩梗，切忌生硬堆砌。",
        "",
    ]
    for idx, m in enumerate(items, 1):
        tag_str = "、".join(m["scene_tags"])
        badge = "🔥热榜" if m["source_type"] == "trending" else "⭐经典"
        lines.append(f"{idx}. **{m['term']}**（{badge}｜{tag_str}）")
        if m["meaning"]:
            lines.append(f"   - 含义：{m['meaning']}")
        if m["example_dialogue"]:
            lines.append(f"   - 示范用法：{m['example_dialogue']}")
    return "\n".join(lines)


# ---------- Async Task Triggers ----------


@app.post("/api/tasks/scrape", dependencies=[Depends(verify_admin_auth)])
def trigger_scrape(
    background_tasks: BackgroundTasks,
    mode: str = Query(default="both", description="both / news / meme"),
    rounds: Optional[int] = Query(default=None, ge=1, le=5, description="可选：本次连续抓取轮数（默认读系统配置）"),
):
    label_map = {"both": "每日新闻 + 热梗双通道", "news": "每日新闻", "meme": "每日热梗"}
    eff_rounds = rounds if rounds is not None else get_runtime_scrape_runs()
    run_fn = (
        (lambda: run_daily_scrape_pipeline(mode=mode, rounds=rounds))
        if rounds is not None
        else (lambda: run_daily_scrape_pipeline(mode=mode))
    )
    return _enqueue_job(
        background_tasks,
        kind="scrape",
        start_summary=f"已启动后台采集（{label_map.get(mode, '双通道')}，连续 {eff_rounds} 轮），完成后自动刷新...",
        fn=run_fn,
    )


@app.post("/api/tasks/import-all", dependencies=[Depends(verify_admin_auth)])
def trigger_import_all(
    background_tasks: BackgroundTasks,
    include_archived: bool = Query(default=False, description="是否一并拉取已归档的 CHIME / ali-words 旧库"),
):
    tip = (
        "正在后台全量导入四大底库（梗维基 + B站 + CHIME + 大厂黑话）..."
        if include_archived
        else "正在后台同步两大活水经典底库（cnmeme.wiki 梗维基 + BilibiliMemeAtlas）..."
    )
    return _enqueue_job(
        background_tasks,
        kind="import_all",
        start_summary=tip,
        fn=lambda: import_all_github_bases(include_archived=include_archived),
    )


@app.post("/api/tasks/import-chime", dependencies=[Depends(verify_admin_auth)])
def trigger_import_chime(
    background_tasks: BackgroundTasks,
    limit: int = Query(default=0, ge=0, le=5000),
):
    return _enqueue_job(
        background_tasks,
        kind="import_chime",
        start_summary="正在后台导入 GitHub CHIME 经典热梗库...",
        fn=lambda: import_chime_from_github(limit=limit),
    )


@app.post("/api/tasks/import-bilibili", dependencies=[Depends(verify_admin_auth)])
def trigger_import_bilibili(
    background_tasks: BackgroundTasks,
    limit: int = Query(default=0, ge=0, le=2000),
):
    return _enqueue_job(
        background_tasks,
        kind="import_bilibili",
        start_summary="正在后台导入 BilibiliMemeAtlas（B站/二次元热梗）...",
        fn=lambda: import_bilibili_atlas_from_github(limit=limit),
    )


@app.post("/api/tasks/import-cnmeme", dependencies=[Depends(verify_admin_auth)])
def trigger_import_cnmeme(
    background_tasks: BackgroundTasks,
    pages: int = Query(default=10, ge=1, le=40),
    limit: int = Query(default=0, ge=0, le=2000),
):
    return _enqueue_job(
        background_tasks,
        kind="import_cnmeme",
        start_summary=f"正在后台同步 cnmeme.wiki 梗维基最新 {pages * 30} 条词库（自动按年代折算热度）...",
        fn=lambda: import_cnmeme_wiki(pages=pages, limit=limit),
    )


@app.post("/api/tasks/import-ali-words", dependencies=[Depends(verify_admin_auth)])
def trigger_import_ali_words(
    background_tasks: BackgroundTasks,
    limit: int = Query(default=0, ge=0, le=2000),
):
    return _enqueue_job(
        background_tasks,
        kind="import_ali_words",
        start_summary="正在后台导入 justjavac/ali-words（大厂黑话）...",
        fn=lambda: import_ali_words_from_github(limit=limit),
    )


@app.post("/api/tasks/import-json", dependencies=[Depends(verify_admin_auth)])
def trigger_import_json(req: BulkImportReq):
    created, updated = import_custom_items(req.items, source_platform=req.source_platform)
    return {"ok": True, "created": created, "updated": updated}


@app.get("/api/tasks/status/{job_id}", dependencies=[Depends(verify_read_auth)])
def get_job_status(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务记录不存在或已过期")
    return job


@app.get("/api/tasks/logs", dependencies=[Depends(verify_read_auth)])
def get_task_logs(limit: int = Query(default=30, ge=1, le=100)):
    return {"items": list_task_logs(limit=limit)}
