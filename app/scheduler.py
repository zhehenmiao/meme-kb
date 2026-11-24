"""Daily scheduled dual-channel + optional full-auto 3-platform pipeline:
1. Scrape enabled platforms -> DeepSeek extracts BOTH daily news AND daily trending memes -> decay old heat.
2. If auto_generate_daily is enabled -> auto-generate Xiaohongshu + WeChat + Toutiao articles, render PNGs & inline HTML, mark used news.
3. If webhook_url is configured -> push summary notification to user's phone!
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.db import (
    add_task_log,
    create_article,
    decay_trending_heat,
    get_all_app_settings,
    mark_news_used,
    query_memes,
    query_news,
    update_article,
    upsert_meme,
    upsert_news,
)
from app.extractor import (
    extract_memes_from_topics,
    extract_news_from_topics,
    generate_human_article,
    select_news_for_platform,
)
from app.formatter import render_article_html
from app.notifier import send_webhook_notification
from app.scraper import fetch_all_hot_topics, get_enabled_platforms
from app.visualizer import render_article_images

logger = logging.getLogger(__name__)
_scheduler: Optional[BackgroundScheduler] = None


def _auto_generate_three_platforms(auto_ready: bool = False, db_path: Optional[str] = None) -> Dict[str, Any]:
    all_recent = query_news(limit=40, db_path=db_path)["items"]
    meme_pool: List[Dict[str, Any]] = []
    seen_terms = set()
    for pool in (
        query_memes(source_type="trending", limit=10, db_path=db_path)["items"],
        query_memes(pinned_only=True, limit=10, db_path=db_path)["items"],
        query_memes(limit=10, db_path=db_path)["items"],
    ):
        for m in pool:
            if len(meme_pool) >= 24:
                break
            if m["term"] not in seen_terms:
                meme_pool.append(m)
                seen_terms.add(m["term"])

    style_map = {
        "xiaohongshu": "casual_roast",
        "wechat": "sharp_comment",
        "toutiao": "briefing_fun",
    }
    created: List[Dict[str, Any]] = []
    used_news_ids = set()
    errors: List[str] = []

    for plat in ("xiaohongshu", "wechat", "toutiao"):
        try:
            picked_news = select_news_for_platform(all_recent, platform=plat, limit=6, prefer_unused=True)
            art_data = generate_human_article(
                news_items=picked_news,
                meme_items=meme_pool,
                platform=plat,
                style=style_map[plat],
            )
            art_data["theme"] = "ba_sky"
            art_data["status"] = "ready" if auto_ready else "draft"
            saved_art = create_article(art_data, db_path=db_path)
            imgs = render_article_images(saved_art, theme_id="ba_sky")
            saved_art["images"] = imgs
            html_out = render_article_html(saved_art, theme_id="ba_sky")
            saved_art = update_article(
                saved_art["id"],
                {"images": imgs, "html_content": html_out},
                db_path=db_path,
            ) or saved_art
            created.append(saved_art)
            for n in picked_news:
                if n.get("id"):
                    used_news_ids.add(int(n["id"]))
        except Exception as e:
            errors.append(f"{plat}: {e}")

    if used_news_ids:
        mark_news_used(list(used_news_ids), db_path=db_path)

    return {"articles": created, "errors": errors}


def run_daily_scrape_pipeline(
    platform_ids: Optional[List[str]] = None,
    mode: str = "both",  # "both" | "news" | "meme"
    trigger_auto_gen: bool = False,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute one full cycle across enabled platforms."""
    selected_platforms = platform_ids or get_enabled_platforms(db_path=db_path)
    topics, scrape_errors = fetch_all_hot_topics(platform_ids=selected_platforms)
    if not topics:
        summary = "热榜抓取为空，请检查服务器网络、已勾选平台或 DAILYHOT_API_URL。"
        details = "\n".join(scrape_errors)
        add_task_log("daily_scrape", "failed", summary, details, db_path=db_path)
        return {
            "ok": False,
            "summary": summary,
            "errors": scrape_errors,
            "news_created": 0,
            "meme_created": 0,
        }

    today = datetime.now().strftime("%Y-%m-%d")
    news_created = news_updated = 0
    meme_created = meme_updated = 0
    decayed = 0
    stage_errors: List[str] = list(scrape_errors)

    if mode in ("both", "news"):
        try:
            news_items = extract_news_from_topics(topics, news_date=today)
            for n in news_items:
                _, is_new = upsert_news(n, db_path=db_path)
                if is_new:
                    news_created += 1
                else:
                    news_updated += 1
        except Exception as e:
            stage_errors.append(f"DeepSeek 提炼新闻失败: {e}")

    if mode in ("both", "meme"):
        try:
            memes = extract_memes_from_topics(topics)
            for m in memes:
                _, is_new = upsert_meme(m, db_path=db_path)
                if is_new:
                    meme_created += 1
                else:
                    meme_updated += 1
            decayed = decay_trending_heat(db_path=db_path)
        except Exception as e:
            stage_errors.append(f"DeepSeek 提炼热梗失败: {e}")

    ok = (news_created + news_updated + meme_created + meme_updated) > 0
    summary = (
        f"扫描 {len(selected_platforms)} 个平台共 {len(topics)} 条热榜 → "
        f"新闻 +{news_created}（更新 {news_updated}），"
        f"热梗 +{meme_created}（更新 {meme_updated}，衰减 {decayed}）"
    )
    if not ok and stage_errors:
        summary = f"采集完成但 AI 提炼失败：{stage_errors[-1]}"

    # Optional full-auto 3-platform article generation on scheduled daily runs
    generated_articles: List[Dict[str, Any]] = []
    saved_cfg = get_all_app_settings(db_path=db_path)
    if ok and trigger_auto_gen and saved_cfg.get("auto_generate_daily") == "true":
        auto_ready = saved_cfg.get("auto_ready_daily") == "true"
        gen_res = _auto_generate_three_platforms(auto_ready=auto_ready, db_path=db_path)
        generated_articles = gen_res["articles"]
        if generated_articles:
            summary += f"；已自动生成 {len(generated_articles)} 篇三平台文章"
        stage_errors.extend(gen_res["errors"])

    details = "\n".join(stage_errors) if stage_errors else "所有已启用平台抓取与提炼正常"
    add_task_log("daily_scrape", "success" if ok else "failed", summary, details, db_path=db_path)

    # Optional mobile Webhook notification
    if ok and trigger_auto_gen:
        domain = (saved_cfg.get("public_domain") or "meme.cgzhm.top").replace("https://", "").replace("http://", "").rstrip("/")
        lines = [summary]
        if generated_articles:
            lines.append("\n今日已生成成稿：")
            for a in generated_articles:
                lines.append(f"- [{a['platform']}] {a['title']}")
        lines.append(f"\n审核与发布后台：https://{domain}")
        send_webhook_notification("每日热梗 & 新闻自动出稿提醒", "\n".join(lines), db_path=db_path)

    return {
        "ok": ok,
        "summary": summary,
        "topics_count": len(topics),
        "news_created": news_created,
        "news_updated": news_updated,
        "meme_created": meme_created,
        "meme_updated": meme_updated,
        "decayed": decayed,
        "generated_count": len(generated_articles),
        "errors": stage_errors,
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
        lambda: run_daily_scrape_pipeline(trigger_auto_gen=True),
        trigger=CronTrigger(hour=hour, minute=minute),
        id="daily_meme_scrape",
        replace_existing=True,
    )
    _scheduler.start()
    logger.info("Scheduler started: daily news+meme pipeline at %02d:%02d Asia/Shanghai", hour, minute)


def reschedule_daily_scrape(hour: int, minute: int) -> None:
    if _scheduler and _scheduler.running:
        _scheduler.reschedule_job(
            "daily_meme_scrape",
            trigger=CronTrigger(hour=hour, minute=minute),
        )
        logger.info("Rescheduled daily pipeline to %02d:%02d Asia/Shanghai", hour, minute)


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
