"""FastAPI application: REST API, auth, prompt export, and self-contained Web UI."""

import hashlib
import hmac
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app.config import GENRE_TAGS, SCENE_TAGS, settings
from app.db import (
    delete_meme,
    get_all_app_settings,
    get_meme,
    get_stats,
    init_db,
    list_task_logs,
    query_memes,
    set_app_settings,
    update_meme_by_id,
    upsert_meme,
)
from app.extractor import generate_dialogue_for_term, get_runtime_llm_config, test_llm_connection
from app.importer import (
    import_ali_words_from_github,
    import_all_github_bases,
    import_bilibili_atlas_from_github,
    import_chime_from_github,
    import_custom_items,
)
from app.scheduler import (
    get_runtime_cron_time,
    reschedule_daily_scrape,
    run_daily_scrape_pipeline,
    start_scheduler,
    stop_scheduler,
)
from app.seed_data import seed_initial_memes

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
    # Seed starter memes only if DB is completely empty
    if get_stats()["total"] == 0 and get_stats()["blocked"] == 0:
        seed_initial_memes()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(
    title="AI 漫剧热梗知识库 (Meme KB)",
    description="经典梗底库 + 每日全网热榜 DeepSeek 自动炼梗，专为 AI 漫剧剧本台词设计。",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Pydantic Schemas ----------


class LoginReq(BaseModel):
    password: str


class MemeCreateReq(BaseModel):
    term: str = Field(..., min_length=1, max_length=80)
    scene_tags: List[str] = Field(default_factory=lambda: ["吐槽无语"])
    genre_tags: List[str] = Field(default_factory=lambda: ["全题材通用"])
    meaning: str = ""
    example_dialogue: str = ""
    source_type: str = "classic"
    source_platform: str = "manual"
    heat_score: int = Field(default=85, ge=0, le=100)
    is_pinned: bool = False


class MemeUpdateReq(BaseModel):
    term: Optional[str] = None
    scene_tags: Optional[List[str]] = None
    genre_tags: Optional[List[str]] = None
    meaning: Optional[str] = None
    example_dialogue: Optional[str] = None
    source_type: Optional[str] = None
    source_platform: Optional[str] = None
    heat_score: Optional[int] = Field(default=None, ge=0, le=100)
    is_pinned: Optional[bool] = None
    is_blocked: Optional[bool] = None


class AiFillReq(BaseModel):
    term: str = Field(..., min_length=1, max_length=80)
    meaning: str = ""


class BulkImportReq(BaseModel):
    items: List[Dict[str, Any]]
    source_platform: str = "custom_json"


class SettingsUpdateReq(BaseModel):
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    api_key: Optional[str] = None
    public_domain: Optional[str] = None
    scrape_cron_hour: Optional[int] = Field(default=None, ge=0, le=23)
    scrape_cron_minute: Optional[int] = Field(default=None, ge=0, le=59)


# ---------- Routes ----------


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "meme-kb"}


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
    hour, minute = get_runtime_cron_time()
    return {
        "scene_tags": SCENE_TAGS,
        "genre_tags": GENRE_TAGS,
        "auth_required": bool(settings.ADMIN_PASSWORD),
        "llm_configured": bool(llm_cfg["api_key"]),
        "llm_model": llm_cfg["model"],
        "cron_schedule": f"{hour:02d}:{minute:02d} (Asia/Shanghai)",
    }


@app.get("/api/settings", dependencies=[Depends(verify_admin_auth)])
def read_settings():
    saved = get_all_app_settings()
    llm_cfg = get_runtime_llm_config()
    api_key = _get_runtime_api_key()
    hour, minute = get_runtime_cron_time()
    return {
        "llm_configured": bool(llm_cfg["api_key"]),
        "llm_api_key_masked": _mask_secret(llm_cfg["api_key"]),
        "llm_base_url": llm_cfg["base_url"],
        "llm_model": llm_cfg["model"],
        "api_key_configured": bool(api_key),
        "api_key_masked": _mask_secret(api_key),
        "public_domain": saved.get("public_domain") or "meme.cgzhm.top",
        "scrape_cron_hour": hour,
        "scrape_cron_minute": minute,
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
    if req.api_key is not None and req.api_key.strip():
        updates["api_key"] = req.api_key.strip()
    if req.public_domain is not None and req.public_domain.strip():
        updates["public_domain"] = req.public_domain.strip()
    if req.scrape_cron_hour is not None:
        updates["scrape_cron_hour"] = str(req.scrape_cron_hour)
    if req.scrape_cron_minute is not None:
        updates["scrape_cron_minute"] = str(req.scrape_cron_minute)

    if updates:
        set_app_settings(updates)
        if "scrape_cron_hour" in updates or "scrape_cron_minute" in updates:
            hour, minute = get_runtime_cron_time()
            reschedule_daily_scrape(hour, minute)

    return {"ok": True, "settings": read_settings()}


@app.post("/api/settings/test-llm", dependencies=[Depends(verify_admin_auth)])
def test_llm():
    try:
        res = test_llm_connection()
        return {"ok": True, "message": f"连接成功！模型 {res['model']} 正常响应。"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"连接失败：{e}")


@app.get("/api/stats", dependencies=[Depends(verify_read_auth)])
def stats():
    return get_stats()


@app.get("/api/memes", dependencies=[Depends(verify_read_auth)])
def list_memes(
    q: str = Query(default="", description="关键词搜索"),
    scene: str = Query(default="", description="情绪/场景标签"),
    genre: str = Query(default="", description="漫剧题材标签"),
    source_type: str = Query(default="", description="classic 或 trending"),
    pinned_only: bool = Query(default=False),
    blocked_only: bool = Query(default=False),
    include_blocked: bool = Query(default=False),
    limit: int = Query(default=48, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return query_memes(
        q=q,
        scene=scene,
        genre=genre,
        source_type=source_type,
        pinned_only=pinned_only,
        blocked_only=blocked_only,
        include_blocked=include_blocked,
        limit=limit,
        offset=offset,
    )


@app.get("/api/memes/{meme_id}", dependencies=[Depends(verify_read_auth)])
def retrieve_meme(meme_id: int):
    m = get_meme(meme_id)
    if not m:
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return m


@app.post("/api/memes", dependencies=[Depends(verify_admin_auth)])
def create_meme(req: MemeCreateReq):
    meme, created = upsert_meme(req.model_dump())
    return {"ok": True, "created": created, "item": meme}


@app.patch("/api/memes/{meme_id}", dependencies=[Depends(verify_admin_auth)])
def patch_meme(meme_id: int, req: MemeUpdateReq):
    updated = update_meme_by_id(meme_id, req.model_dump(exclude_unset=True))
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该热梗")
    return {"ok": True, "item": updated}


@app.delete("/api/memes/{meme_id}", dependencies=[Depends(verify_admin_auth)])
def remove_meme(meme_id: int):
    ok = delete_meme(meme_id)
    if not ok:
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
    limit: int = Query(default=20, ge=1, le=60),
):
    """Export memes formatted as a ready-to-use Markdown prompt block for AI comic-drama scriptwriting."""
    res = query_memes(scene=scene, genre=genre, source_type=source_type, limit=limit)
    items = res["items"]
    header_parts = ["【AI 漫剧台词热梗素材库】"]
    if genre:
        header_parts.append(f"题材：{genre}")
    if scene:
        header_parts.append(f"情绪场景：{scene}")
    lines = [
        " | ".join(header_parts),
        "使用规则：写台词时请结合角色人设反差自然埋梗，每集 1~2 分钟精准使用 2~3 个即可，切忌强行堆砌。",
        "",
    ]
    for idx, m in enumerate(items, 1):
        tag_str = "、".join(m["scene_tags"])
        badge = "🔥热榜" if m["source_type"] == "trending" else "⭐经典"
        lines.append(f"{idx}. **{m['term']}**（{badge}｜{tag_str}）")
        if m["meaning"]:
            lines.append(f"   - 含义：{m['meaning']}")
        if m["example_dialogue"]:
            lines.append(f"   - 漫剧示范台词：{m['example_dialogue']}")
    return "\n".join(lines)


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
        # Keep recent 50 jobs in memory
        if len(_jobs) > 50:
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


@app.post("/api/tasks/scrape", dependencies=[Depends(verify_admin_auth)])
def trigger_scrape(background_tasks: BackgroundTasks):
    return _enqueue_job(
        background_tasks,
        kind="scrape",
        start_summary="已启动后台热榜抓取与 DeepSeek 炼梗，完成后自动刷新...",
        fn=run_daily_scrape_pipeline,
    )


@app.post("/api/tasks/import-all", dependencies=[Depends(verify_admin_auth)])
def trigger_import_all(background_tasks: BackgroundTasks):
    return _enqueue_job(
        background_tasks,
        kind="import_all",
        start_summary="正在后台全量导入 B站 + CHIME + 大厂黑话三大 GitHub 底库...",
        fn=import_all_github_bases,
    )


@app.post("/api/tasks/import-chime", dependencies=[Depends(verify_admin_auth)])
def trigger_import_chime(
    background_tasks: BackgroundTasks,
    limit: int = Query(default=0, ge=0, le=5000, description="0 表示全量导入"),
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
    limit: int = Query(default=0, ge=0, le=2000, description="0 表示全量导入"),
):
    return _enqueue_job(
        background_tasks,
        kind="import_bilibili",
        start_summary="正在后台导入 BilibiliMemeAtlas（B站/二次元热梗）...",
        fn=lambda: import_bilibili_atlas_from_github(limit=limit),
    )


@app.post("/api/tasks/import-ali-words", dependencies=[Depends(verify_admin_auth)])
def trigger_import_ali_words(
    background_tasks: BackgroundTasks,
    limit: int = Query(default=0, ge=0, le=2000, description="0 表示全量导入"),
):
    return _enqueue_job(
        background_tasks,
        kind="import_ali_words",
        start_summary="正在后台导入 justjavac/ali-words（大厂黑话）...",
        fn=lambda: import_ali_words_from_github(limit=limit),
    )


@app.get("/api/tasks/status/{job_id}", dependencies=[Depends(verify_read_auth)])
def get_job_status(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务记录不存在或已过期")
    return job


@app.post("/api/tasks/import-json", dependencies=[Depends(verify_admin_auth)])
def trigger_import_json(req: BulkImportReq):
    created, updated = import_custom_items(req.items, source_platform=req.source_platform)
    return {"ok": True, "created": created, "updated": updated}


@app.get("/api/tasks/logs", dependencies=[Depends(verify_read_auth)])
def get_task_logs(limit: int = Query(default=30, ge=1, le=100)):
    return {"items": list_task_logs(limit=limit)}
