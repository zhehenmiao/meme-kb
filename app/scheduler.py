"""Multi-slot daily scheduler + auto-archive + 3-day semantic dedup + delayed auto-article generation.

Workflow:
1. Supports multiple daily scrape times (e.g. "08:30, 12:30, 18:30" Asia/Shanghai) so news & memes
   accumulate across morning/noon/evening without missing breaking events.
2. Before scraping, archives expired news (news_date < today) and published articles into Date Archive.
3. Passes the past 3 days' news titles to DeepSeek for semantic dedup so multi-day hot topics aren't repeated.
4. When auto_generate_daily is enabled, schedules a delayed one-shot job (now + N minutes) to write
   Xiaohongshu + WeChat + Toutiao articles strictly from TODAY's accumulated news, then sends Webhook alert.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from app.config import settings
from app.db import (
    add_task_log,
    archive_expired_content,
    create_article,
    decay_trending_heat,
    get_all_app_settings,
    get_recent_news_titles,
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
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_scheduler: Optional[BackgroundScheduler] = None


def parse_scrape_times(raw: str) -> List[Tuple[int, int]]:
    """Parse '08:30, 12:30, 18:30' into sorted unique [(8, 30), (12, 30), (18, 30)]."""
    matches = re.findall(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", str(raw or ""))
    seen = set()
    out: List[Tuple[int, int]] = []
    for h_s, m_s in matches:
        h, m = int(h_s), int(m_s)
        if 0 <= h <= 23 and 0 <= m <= 59 and (h, m) not in seen:
            seen.add((h, m))
            out.append((h, m))
    out.sort()
    return out


def get_runtime_scrape_times(db_path: Optional[str] = None) -> List[Tuple[int, int]]:
    saved = get_all_app_settings(db_path=db_path)
    raw = saved.get("scrape_times", "").strip()
    if raw:
        parsed = parse_scrape_times(raw)
        if parsed:
            return parsed
    # Backward compatibility with legacy single-slot hour/minute
    if "scrape_cron_hour" in saved or "scrape_cron_minute" in saved:
        try:
            h = max(0, min(23, int(saved.get("scrape_cron_hour", settings.SCRAPE_CRON_HOUR))))
            m = max(0, min(59, int(saved.get("scrape_cron_minute", settings.SCRAPE_CRON_MINUTE))))
            return [(h, m)]
        except Exception:
            pass
    return [(8, 30), (12, 30), (18, 30)]


def format_scrape_times(times: List[Tuple[int, int]]) -> str:
    return ", ".join(f"{h:02d}:{m:02d}" for h, m in times)


def get_runtime_delay_minutes(db_path: Optional[str] = None) -> int:
    saved = get_all_app_settings(db_path=db_path)
    try:
        return max(0, min(120, int(saved.get("auto_gen_delay_minutes", "5"))))
    except Exception:
        return 5


def run_auto_generate_three_platforms(
    auto_ready: Optional[bool] = None,
    notify: bool = True,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate Xiaohongshu + WeChat + Toutiao articles strictly from TODAY's unarchived news."""
    saved_cfg = get_all_app_settings(db_path=db_path)
    if auto_ready is None:
        auto_ready = saved_cfg.get("auto_ready_daily") == "true"

    today = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    today_news = query_news(news_date=today, archived=False, limit=50, db_path=db_path)["items"]
    if not today_news:
        summary = f"今日 ({today}) 暂无未归档新闻，已跳过自动出稿。"
        add_task_log("auto_generate", "failed", summary, db_path=db_path)
        return {"ok": False, "summary": summary, "articles": [], "errors": [summary]}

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
            picked_news = select_news_for_platform(today_news, platform=plat, limit=6, prefer_unused=True)
            if not picked_news:
                continue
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

    ok = len(created) > 0
    titles = " / ".join(f"《{a['title']}》" for a in created)
    summary = f"自动出稿完成（{today}，共 {len(created)} 篇）：{titles}" if ok else f"自动出稿失败：{'; '.join(errors)}"
    add_task_log("auto_generate", "success" if ok else "failed", summary, details="\n".join(errors), db_path=db_path)

    if ok and notify:
        domain = (saved_cfg.get("public_domain") or "meme.cgzhm.top").replace("https://", "").replace("http://", "").rstrip("/")
        lines = [f"今日（{today}）三平台文章已自动生成完毕："]
        for a in created:
            lines.append(f"- [{a['platform']}] {a['title']}（{len(a.get('images') or [])}张配图）")
        lines.append(f"\n前往审核或放行：https://{domain}")
        send_webhook_notification("每日三平台自动出稿完成", "\n".join(lines), db_path=db_path)

    return {"ok": ok, "summary": summary, "articles": created, "errors": errors}


def run_daily_scrape_pipeline(
    platform_ids: Optional[List[str]] = None,
    mode: str = "both",  # "both" | "news" | "meme"
    trigger_auto_gen: bool = False,
    is_last_slot: bool = True,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute one scrape cycle: auto-archive old items -> scrape -> 3-day semantic dedup -> optional delayed write."""
    today = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")

    # 1. Auto-archive expired news (news_date < today) & published articles into Date Archive
    arch = archive_expired_content(keep_date=today, db_path=db_path)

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

    news_created = news_updated = 0
    meme_created = meme_updated = 0
    decayed = 0
    stage_errors: List[str] = list(scrape_errors)

    if mode in ("both", "news"):
        try:
            recent_titles = get_recent_news_titles(days=3, db_path=db_path)
            news_items = extract_news_from_topics(topics, news_date=today, recent_titles=recent_titles)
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
    arch_note = ""
    if arch["archived_news"] or arch["archived_articles"]:
        arch_note = f"；归档旧闻 {arch['archived_news']} 条/已发文章 {arch['archived_articles']} 篇"

    summary = (
        f"扫描 {len(selected_platforms)} 个平台共 {len(topics)} 条热榜 → "
        f"新闻 +{news_created}（更新 {news_updated}），"
        f"热梗 +{meme_created}（更新 {meme_updated}，衰减 {decayed}）{arch_note}"
    )
    if not ok and stage_errors:
        summary = f"采集完成但 AI 提炼失败：{stage_errors[-1]}"

    # Schedule delayed auto-generation if triggered by cron and enabled in settings
    saved_cfg = get_all_app_settings(db_path=db_path)
    only_last = saved_cfg.get("auto_gen_only_last_slot", "true") != "false"
    should_auto_gen = ok and trigger_auto_gen and saved_cfg.get("auto_generate_daily") == "true" and (is_last_slot or not only_last)

    if should_auto_gen:
        delay_min = get_runtime_delay_minutes(db_path=db_path)
        if delay_min > 0 and _scheduler and _scheduler.running:
            run_at = datetime.now(SHANGHAI_TZ) + timedelta(minutes=delay_min)
            _scheduler.add_job(
                lambda: run_auto_generate_three_platforms(notify=True, db_path=db_path),
                trigger=DateTrigger(run_date=run_at),
                id="delayed_auto_generate",
                replace_existing=True,
            )
            summary += f"；已预约 {delay_min} 分钟后（{run_at.strftime('%H:%M')}）自动生成三平台文章"
        else:
            gen_res = run_auto_generate_three_platforms(notify=True, db_path=db_path)
            if gen_res.get("articles"):
                summary += f"；已自动生成 {len(gen_res['articles'])} 篇三平台文章"

    details = "\n".join(stage_errors) if stage_errors else "所有已启用平台抓取与提炼正常"
    add_task_log("daily_scrape", "success" if ok else "failed", summary, details, db_path=db_path)

    return {
        "ok": ok,
        "summary": summary,
        "topics_count": len(topics),
        "news_created": news_created,
        "news_updated": news_updated,
        "meme_created": meme_created,
        "meme_updated": meme_updated,
        "decayed": decayed,
        "archived": arch,
        "errors": stage_errors,
    }


def _register_scrape_jobs() -> None:
    if not _scheduler:
        return
    # Remove old scrape slot jobs before re-adding
    for job in list(_scheduler.get_jobs()):
        if job.id.startswith("daily_meme_scrape"):
            job.remove()

    times = get_runtime_scrape_times()
    last_idx = len(times) - 1
    for idx, (hour, minute) in enumerate(times):
        is_last = idx == last_idx
        _scheduler.add_job(
            lambda _last=is_last: run_daily_scrape_pipeline(trigger_auto_gen=True, is_last_slot=_last),
            trigger=CronTrigger(hour=hour, minute=minute),
            id=f"daily_meme_scrape_{idx}",
            replace_existing=True,
        )
    logger.info("Scheduled %d daily scrape slots (Asia/Shanghai): %s", len(times), format_scrape_times(times))


def start_scheduler() -> None:
    global _scheduler
    if not settings.ENABLE_SCHEDULER:
        logger.info("Scheduler disabled via ENABLE_SCHEDULER=false")
        return
    if _scheduler and _scheduler.running:
        return
    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _register_scrape_jobs()
    _scheduler.start()


def reschedule_all_scrape_jobs() -> None:
    if _scheduler and _scheduler.running:
        _register_scrape_jobs()


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
