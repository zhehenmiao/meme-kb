"""Daily scheduled pipeline: scrape hot lists -> DeepSeek extract memes -> decay old trending heat."""

import logging
from typing import Any, Dict, Optional
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.db import add_task_log, decay_trending_heat, get_all_app_settings, upsert_meme
from app.extractor import extract_memes_from_topics
from app.scraper import fetch_all_hot_topics

logger = logging.getLogger(__name__)
_scheduler: Optional[BackgroundScheduler] = None


def run_daily_scrape_pipeline(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Execute one full cycle: fetch hot topics -> DeepSeek distill -> save to DB -> decay old heat."""
    topics, scrape_errors = fetch_all_hot_topics()
    if not topics:
        summary = "热榜抓取为空，请检查服务器网络或配置 DAILYHOT_API_URL。"
        details = "\n".join(scrape_errors)
        add_task_log("daily_scrape", "failed", summary, details, db_path=db_path)
        return {"ok": False, "summary": summary, "errors": scrape_errors, "created": 0, "updated": 0}

    try:
        memes = extract_memes_from_topics(topics)
    except Exception as e:
        summary = f"DeepSeek 炼梗失败：{e}"
        details = f"已抓取热榜 {len(topics)} 条。\n抓取告警：{'; '.join(scrape_errors)}"
        add_task_log("daily_scrape", "failed", summary, details, db_path=db_path)
        return {"ok": False, "summary": summary, "errors": scrape_errors + [str(e)], "created": 0, "updated": 0}

    created = 0
    updated = 0
    for m in memes:
        _, is_new = upsert_meme(m, db_path=db_path)
        if is_new:
            created += 1
        else:
            updated += 1

    decayed = decay_trending_heat(db_path=db_path)
    summary = (
        f"抓取热榜 {len(topics)} 条 → DeepSeek 提炼 {len(memes)} 条热梗"
        f"（新增 {created} / 更新 {updated}，旧热梗衰减 {decayed} 条）"
    )
    details = "\n".join(scrape_errors) if scrape_errors else "所有已启用平台抓取正常"
    add_task_log("daily_scrape", "success", summary, details, db_path=db_path)
    return {
        "ok": True,
        "summary": summary,
        "topics_count": len(topics),
        "extracted_count": len(memes),
        "created": created,
        "updated": updated,
        "decayed": decayed,
        "errors": scrape_errors,
    }


def get_runtime_cron_time() -> tuple[int, int]:
    saved = get_all_app_settings()
    try:
        hour = int(saved.get("scrape_cron_hour", settings.SCRAPE_CRON_HOUR))
    except Exception:
        hour = settings.SCRAPE_CRON_HOUR
    try:
        minute = int(saved.get("scrape_cron_minute", settings.SCRAPE_CRON_MINUTE))
    except Exception:
        minute = settings.SCRAPE_CRON_MINUTE
    return max(0, min(23, hour)), max(0, min(59, minute))


def start_scheduler() -> None:
    global _scheduler
    if not settings.ENABLE_SCHEDULER:
        logger.info("Scheduler disabled via ENABLE_SCHEDULER=false")
        return
    if _scheduler and _scheduler.running:
        return
    hour, minute = get_runtime_cron_time()
    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.add_job(
        run_daily_scrape_pipeline,
        trigger=CronTrigger(hour=hour, minute=minute),
        id="daily_meme_scrape",
        replace_existing=True,
    )
    _scheduler.start()
    logger.info("Scheduler started: daily scrape at %02d:%02d Asia/Shanghai", hour, minute)


def reschedule_daily_scrape(hour: int, minute: int) -> None:
    if _scheduler and _scheduler.running:
        _scheduler.reschedule_job(
            "daily_meme_scrape",
            trigger=CronTrigger(hour=hour, minute=minute),
        )
        logger.info("Rescheduled daily scrape to %02d:%02d Asia/Shanghai", hour, minute)


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
