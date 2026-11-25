from pathlib import Path
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    db_file = str(tmp_path / "test_meme_kb.db")
    monkeypatch.setenv("DB_PATH", db_file)
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass")
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")

    from app import config
    config.settings.DB_PATH = db_file
    config.settings.ADMIN_PASSWORD = "testpass"
    config.settings.ENABLE_SCHEDULER = False

    from app.main import app
    with TestClient(app) as c:
        yield c


def test_health_and_ui(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    ui = client.get("/")
    assert ui.status_code == 200
    assert "每日热梗 & 新闻" in ui.text


def test_auth_and_crud_and_export(client: TestClient):
    assert client.get("/api/memes").status_code == 401

    login = client.post("/api/auth/login", json={"password": "testpass"})
    assert login.status_code == 200
    headers = {"X-Admin-Token": login.json()["token"]}

    stats = client.get("/api/stats", headers=headers).json()
    assert stats["total"] >= 20

    create = client.post(
        "/api/memes",
        headers=headers,
        json={
            "term": "测试热梗X",
            "scene_tags": ["装逼打脸"],
            "genre_tags": ["全题材通用"],
            "meaning": "测试用热梗含义",
            "example_dialogue": "这波操作直接把我看呆了！",
            "source_type": "trending",
            "heat_score": 99,
        },
    )
    assert create.status_code == 200
    meme_id = create.json()["item"]["id"]

    res = client.get("/api/memes?q=测试热梗X", headers=headers).json()
    assert res["total"] == 1

    upd = client.patch(f"/api/memes/{meme_id}", headers=headers, json={"is_pinned": True})
    assert upd.status_code == 200
    assert upd.json()["item"]["is_pinned"] is True

    exp = client.get(
        "/api/export/prompt?limit=5",
        headers={"Authorization": "Bearer testpass"},
    )
    assert exp.status_code == 200
    assert "测试热梗X" in exp.text

    assert client.delete(f"/api/memes/{meme_id}", headers=headers).status_code == 200


def test_async_task_enqueue_and_status(client: TestClient, monkeypatch):
    from app import main

    monkeypatch.setattr(
        main,
        "run_daily_scrape_pipeline",
        lambda mode="both": {"ok": True, "summary": f"mock scrape {mode} ok", "news_created": 3, "meme_created": 2},
    )
    login = client.post("/api/auth/login", json={"password": "testpass"})
    headers = {"X-Admin-Token": login.json()["token"]}

    res = client.post("/api/tasks/scrape?mode=both", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["accepted"] is True

    st = client.get(f"/api/tasks/status/{body['job_id']}", headers=headers)
    assert st.status_code == 200
    assert st.json()["status"] == "success"


def test_news_articles_platforms_and_publisher_agent_flow(client: TestClient, monkeypatch):
    from app import main

    login = client.post("/api/auth/login", json={"password": "testpass"})
    admin_headers = {"X-Admin-Token": login.json()["token"]}

    # 1. Configure enabled platforms + publisher API key online
    upd = client.put(
        "/api/settings",
        headers=admin_headers,
        json={
            "llm_api_key": "sk-test-1234567890",
            "api_key": "mkb_pub_agent_token_001",
            "public_domain": "meme.cgzhm.top",
            "enabled_platforms": ["weibo", "bilibili", "36kr", "ithome"],
            "scrape_cron_hour": 8,
            "scrape_cron_minute": 45,
        },
    )
    assert upd.status_code == 200
    cfg = upd.json()["settings"]
    assert cfg["llm_configured"] is True
    assert cfg["enabled_platforms"] == ["weibo", "bilibili", "36kr", "ithome"]

    # 2. Add daily news item
    n_res = client.post(
        "/api/news",
        headers=admin_headers,
        json={
            "title": "某大厂试点取消周报制度",
            "category": "财经职场",
            "summary": "员工不再需要每周五晚熬夜凑字数写周报。",
            "angle": "表面取消周报，结果周一早会多开两小时？",
            "source_platform": "36氪快讯",
        },
    )
    assert n_res.status_code == 200
    news_id = n_res.json()["item"]["id"]

    # 3. Generate human-like article combining news + meme library (mock LLM)
    monkeypatch.setattr(
        main,
        "generate_human_article",
        lambda news_items, meme_items, platform, style, extra_instruction="": {
            "article_date": "2026-11-24",
            "platform": platform,
            "style": style,
            "title": "笑死，大厂终于取消周报了？打工人先别急着开香槟",
            "alt_titles": ["备选标题A", "备选标题B"],
            "content": "说白了，今天刷到这条新闻我直接精神状态遥遥领先……",
            "tags": ["打工人日常", "今日吃瓜", "网络热梗"],
            "cover_prompt": "碧蓝清新风格卡片，大字：取消周报了？",
            "used_news_ids": [n["id"] for n in news_items],
            "used_meme_terms": ["精神状态遥遥领先", "草台班子"],
            "status": "draft",
        },
    )
    gen = client.post(
        "/api/articles/generate",
        headers=admin_headers,
        json={
            "news_ids": [news_id],
            "auto_mix_meme_kb": True,
            "platform": "xiaohongshu",
            "style": "casual_roast",
            "auto_ready": True,
        },
    )
    assert gen.status_code == 200
    job = client.get(f"/api/tasks/status/{gen.json()['job_id']}", headers=admin_headers).json()
    assert job["status"] == "success"
    art_id = job["result"]["article"]["id"]

    # 4. External Publishing Agent uses API_KEY to pull latest ready article & mark published
    pub_headers = {"Authorization": "Bearer mkb_pub_agent_token_001"}
    latest = client.get("/api/articles/latest?platform=xiaohongshu&status=ready", headers=pub_headers)
    assert latest.status_code == 200
    assert latest.json()["has_article"] is True
    assert latest.json()["item"]["id"] == art_id

    # Publishing Agent cannot alter system settings (admin-only)
    assert client.put("/api/settings", headers=pub_headers, json={"llm_model": "hack"}).status_code == 401

    # Publishing Agent marks article as published
    mark = client.post(
        f"/api/articles/{art_id}/mark-published",
        headers=pub_headers,
        json={"published_url": "https://www.xiaohongshu.com/explore/demo123"},
    )
    assert mark.status_code == 200
    assert mark.json()["item"]["status"] == "published"
    assert mark.json()["item"]["published_url"] == "https://www.xiaohongshu.com/explore/demo123"

    # Queue should now have no ready articles left
    latest_after = client.get("/api/articles/latest?platform=xiaohongshu&status=ready", headers=pub_headers)
    assert latest_after.json()["has_article"] is False

    # 5. Overseas worker pushes raw English headlines via /api/ingest/topics using API_KEY
    from app import extractor

    monkeypatch.setattr(
        extractor,
        "extract_news_from_topics",
        lambda topics, news_date="", recent_titles=None: [
            {
                "title": "英伟达发布新一代 AI 推理芯片",
                "category": "科技AI",
                "summary": "推理速度提升三倍，开源模型成本大降。",
                "angle": "显卡又要涨价了，钱包先破防。",
                "source_platform": "Hacker News",
                "source_url": "https://news.ycombinator.com/item?id=1",
                "heat_score": 92,
                "news_date": news_date or "2026-11-24",
            }
        ],
    )
    ingest = client.post(
        "/api/ingest/topics",
        headers=pub_headers,
        json={
            "source_label": "东京VPS",
            "mode": "news",
            "topics": [
                {"platform": "Hacker News", "title": "Nvidia announces next-gen AI chip", "url": "https://news.ycombinator.com/item?id=1"}
            ],
        },
    )
    assert ingest.status_code == 200
    ingest_st = client.get(f"/api/tasks/status/{ingest.json()['job_id']}", headers=pub_headers).json()
    assert ingest_st["status"] == "success"
    assert ingest_st["result"]["news_created"] == 1


def test_smart_platform_routing_and_batch_generate_all(client: TestClient, monkeypatch):
    from app import main

    login = client.post("/api/auth/login", json={"password": "testpass"})
    headers = {"X-Admin-Token": login.json()["token"]}

    samples = [
        {"title": "黄仁勋复职英伟达暴涨", "category": "科技AI", "heat_score": 98},
        {"title": "OpenAI发布新推理模型", "category": "科技AI", "heat_score": 95},
        {"title": "顶流男星恋情大瓜曝光", "category": "饭圈热点", "heat_score": 96},
        {"title": "某综艺嘉宾现场翻车名场面", "category": "娱乐吃瓜", "heat_score": 92},
        {"title": "某地景区神操作笑翻全网", "category": "生活奇闻", "heat_score": 89},
        {"title": "大厂取消周报引发热议", "category": "财经职场", "heat_score": 90},
        {"title": "全球芯片关税新变动", "category": "国际时事", "heat_score": 88},
    ]
    for s in samples:
        assert client.post("/api/news", headers=headers, json=s).status_code == 200

    # 1. Xiaohongshu excludes 科技AI and prefers 娱乐吃瓜/饭圈热点
    xhs = client.get("/api/news/smart-pick?platform=xiaohongshu&limit=4", headers=headers).json()["items"]
    xhs_cats = [i["category"] for i in xhs]
    assert "科技AI" not in xhs_cats
    assert "娱乐吃瓜" in xhs_cats and "饭圈热点" in xhs_cats

    # 2. WeChat prioritizes 科技AI + hot news and excludes 饭圈热点
    wx = client.get("/api/news/smart-pick?platform=wechat&limit=4", headers=headers).json()["items"]
    wx_cats = [i["category"] for i in wx]
    assert "科技AI" in wx_cats
    assert "饭圈热点" not in wx_cats

    # 3. Toutiao balances across diverse categories
    tt = client.get("/api/news/smart-pick?platform=toutiao&limit=6", headers=headers).json()["items"]
    tt_cats = {i["category"] for i in tt}
    assert len(tt_cats) >= 5

    # 4. One-click batch generate-all creates 3 platform articles
    monkeypatch.setattr(
        main,
        "generate_human_article",
        lambda news_items, meme_items, platform, style, extra_instruction="": {
            "article_date": "2026-11-24",
            "platform": platform,
            "style": style,
            "title": f"[{platform}] 实测文章",
            "alt_titles": [],
            "content": f"选入 {len(news_items)} 条新闻",
            "tags": [platform],
            "cover_prompt": "",
            "used_news_ids": [n["id"] for n in news_items],
            "used_meme_terms": ["草台班子"],
            "status": "draft",
        },
    )
    batch = client.post("/api/articles/generate-all", headers=headers, json={"auto_ready": True})
    assert batch.status_code == 200
    st = client.get(f"/api/tasks/status/{batch.json()['job_id']}", headers=headers).json()
    assert st["status"] == "success"
    assert len(st["result"]["articles"]) == 4
    assert {a["platform"] for a in st["result"]["articles"]} == {"xiaohongshu", "wechat", "wechat_pic", "toutiao"}

    # 5. Verify PNG social cards were auto-rendered and served via /api/media/
    xhs_art = next(a for a in st["result"]["articles"] if a["platform"] == "xiaohongshu")
    assert len(xhs_art["images"]) >= 1
    img_resp = client.get(xhs_art["images"][0])
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.content[:4] == b"\x89PNG"

    # 6. Verify WeChat inline HTML layout & theme switching (Plan B)
    wx_art = next(a for a in st["result"]["articles"] if a["platform"] == "wechat")
    assert "<section" in wx_art["html_content"]
    fmt = client.post(
        f"/api/articles/{wx_art['id']}/format",
        headers=headers,
        json={"theme": "magazine_red", "rerender_images": True},
    )
    assert fmt.status_code == 200
    fmt_item = fmt.json()["item"]
    assert fmt_item["theme"] == "magazine_red"
    assert "#C83E37" in fmt_item["html_content"] or "#2C2C2C" in fmt_item["html_content"]
    assert len(fmt_item["images"]) >= 1

    # 7. Verify news were marked is_used=1 after batch generation
    news_list = client.get("/api/news?limit=20", headers=headers).json()["items"]
    assert any(n["is_used"] == 1 for n in news_list)

    # 8. Verify alt-title 1-click swap + cover re-render + ZIP download
    swap = client.post(
        f"/api/articles/{xhs_art['id']}/select-title",
        headers=headers,
        json={"title": "爆款备选标题测试", "rerender_images": True},
    )
    assert swap.status_code == 200
    assert swap.json()["item"]["title"] == "爆款备选标题测试"

    zip_resp = client.get(f"/api/articles/{xhs_art['id']}/images.zip", headers=headers)
    assert zip_resp.status_code == 200
    assert zip_resp.headers["content-type"] == "application/zip"
    assert zip_resp.content[:2] == b"PK"

    # 9. Verify auto-pipeline + multi-slot scrape_times + delay + webhook settings persistence
    s_upd = client.put(
        "/api/settings",
        headers=headers,
        json={
            "scrape_times": "08:30, 12:30, 18:30",
            "auto_gen_delay_minutes": 10,
            "auto_gen_only_last_slot": True,
            "auto_generate_daily": True,
            "auto_ready_daily": False,
            "webhook_url": "https://example.com/hook/demo",
        },
    )
    assert s_upd.status_code == 200
    s_data = s_upd.json()["settings"]
    assert s_data["scrape_times"] == "08:30, 12:30, 18:30"
    assert s_data["auto_gen_delay_minutes"] == 10
    assert s_data["auto_gen_only_last_slot"] is True
    assert s_data["auto_generate_daily"] is True
    assert s_data["webhook_url"] == "https://example.com/hook/demo"

    # 10. Verify strict date isolation + expired news & published article Date Archive
    assert client.post(
        "/api/news",
        headers=headers,
        json={
            "title": "昨天的过期旧闻（不该混进今天）",
            "category": "娱乐吃瓜",
            "heat_score": 100,
            "news_date": "2020-01-01",
        },
    ).status_code == 200

    # smart-pick must ignore 2020-01-01 old news since today's news exist
    today_pick = client.get("/api/news/smart-pick?platform=xiaohongshu&limit=6", headers=headers).json()["items"]
    assert all(n["news_date"] != "2020-01-01" for n in today_pick)

    # Mark one article published and run archive
    assert client.post(
        f"/api/articles/{xhs_art['id']}/mark-published",
        headers=headers,
        json={"published_url": "https://xhs.demo/1"},
    ).status_code == 200

    arch_run = client.post("/api/archive/run", headers=headers)
    assert arch_run.status_code == 200
    assert arch_run.json()["archived_news"] >= 1
    assert arch_run.json()["archived_articles"] >= 1

    dates = client.get("/api/archive/dates", headers=headers).json()["items"]
    assert any(d["date"] == "2020-01-01" and d["news_count"] >= 1 for d in dates)
    old_bucket = client.get("/api/archive/2020-01-01", headers=headers).json()
    assert len(old_bucket["news"]) >= 1

    # 11. Verify strict platform title length clamp (xiaohongshu<=20, wechat<=30, toutiao<=30)
    #     + WeChat cover 2.35:1 aspect ratio + AI disclosure footer
    from app.extractor import clamp_title
    from PIL import Image
    import io as _io
    long_title = "这是一个超过三十个字的超级无敌长测试标题用来验证三大平台字数截断是否严格生效"
    assert len(clamp_title(long_title, "xiaohongshu")) <= 20
    assert len(clamp_title(long_title, "wechat")) == 30
    assert len(clamp_title(long_title, "wechat_pic")) == 20
    assert len(clamp_title(long_title, "toutiao")) == 30

    # Verify task_logs timestamp uses Asia/Shanghai (UTC+8) rather than UTC
    from app.db import now_iso
    from app.dedup import shanghai_now
    assert now_iso()[:13] == shanghai_now().strftime("%Y-%m-%d %H")

    # Verify WeChat cover is exact 2.35:1 (1410x600) while Toutiao stays 16:9 (1280x720)
    wx_cover_resp = client.get(wx_art["images"][0])
    wx_im = Image.open(_io.BytesIO(wx_cover_resp.content))
    assert wx_im.size == (1410, 600)
    assert "AI 辅助生成" in wx_art["html_content"]

    tt_art = next(a for a in st["result"]["articles"] if a["platform"] == "toutiao")
    tt_im = Image.open(_io.BytesIO(client.get(tt_art["images"][0]).content))
    assert tt_im.size == (1280, 720)
    assert "AI 辅助生成" in tt_art["html_content"]

    # 12. Verify WeChat Picture Mode (wechat_pic): 3:4 (1080x1440) cards + pure plain text
    wxp_art = next(a for a in st["result"]["articles"] if a["platform"] == "wechat_pic")
    assert len(wxp_art["images"]) >= 1
    wxp_im = Image.open(_io.BytesIO(client.get(wxp_art["images"][0]).content))
    assert wxp_im.size == (1080, 1440)
    assert "AI 辅助生成" in wxp_art["html_content"]
    assert "<section" not in wxp_art["html_content"]  # pure plain-text preview, no complex WeChat sections

    # 13. Verify Xiaohongshu sensitive-word sanitizer & wechat_pic markdown stripper
    from app.config import sanitize_xhs_text
    from app.extractor import _strip_markdown_to_plain_text

    san = sanitize_xhs_text("震惊！某网红疑似家暴与暴力冲突，男子杀妻抛尸伪装好女婿、杀人犯惨案细节曝光")
    for bad in ("家暴", "暴力", "杀妻", "抛尸", "杀人犯", "惨案"):
        assert bad not in san
    assert "婚内风波" in san and "十年悬案大反转" in san and "悬案主角" in san

    plain = _strip_markdown_to_plain_text("## 【1】大厂发布新模型\n**重点**：推理提速\n> 锐评：太猛了")
    assert "##" not in plain and "**" not in plain and ">" not in plain
    assert "大厂发布新模型" in plain and "重点：推理提速" in plain


def test_news_freshness_and_multi_layer_dedup(client: TestClient, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import scheduler
    from app.dedup import is_duplicate_news, is_timestamp_fresh, shanghai_date_offset, shanghai_today
    from app.db import archive_expired_content, upsert_news

    # 1. Timestamp freshness guard: >30h rejected, recent accepted
    now_utc = datetime.now(timezone.utc)
    fresh_iso = (now_utc - timedelta(hours=6)).isoformat()
    stale_iso = (now_utc - timedelta(hours=48)).isoformat()
    assert is_timestamp_fresh(fresh_iso, max_age_hours=30, now_utc=now_utc) is True
    assert is_timestamp_fresh(stale_iso, max_age_hours=30, now_utc=now_utc) is False
    assert is_timestamp_fresh(int((now_utc - timedelta(hours=50)).timestamp() * 1000), max_age_hours=30, now_utc=now_utc) is False
    assert is_timestamp_fresh("", max_age_hours=30, now_utc=now_utc) is True

    # 2. Chinese paraphrase duplicate detection vs unrelated stories
    yesterday = shanghai_date_offset(1)
    today = shanghai_today()
    existing_item = {
        "title": "潜逃杀人犯演了10年好女婿终落网",
        "summary": "一名潜逃十年的犯罪嫌疑人在外地结婚装成好女婿，最终被警方抓获。",
        "source_url": "https://example.com/news/1001?utm_source=weibo",
        "news_date": yesterday,
    }
    # Same story reworded today -> MUST be detected as duplicate
    assert is_duplicate_news(
        {"title": "杀人犯演了10年好女婿被抓", "summary": "潜逃十年装好女婿被警方逮捕", "source_url": ""},
        [existing_item],
    ) is not None
    # Same URL with different tracking params -> MUST be detected as duplicate
    assert is_duplicate_news(
        {"title": "完全不同的标题测试", "summary": "", "source_url": "https://example.com/news/1001?spm=123"},
        [existing_item],
    ) is not None
    # Truly unrelated story -> MUST NOT be falsely flagged
    assert is_duplicate_news(
        {"title": "华为发布新款智能手表续航两周", "summary": "华为推出全新穿戴设备", "source_url": ""},
        [{"title": "小米发布新款折叠屏手机轻薄升级", "summary": "小米推出新一代折叠手机", "source_url": ""}],
    ) is None

    # 3. Full pipeline test: yesterday's archived news + seen raw topics block repeats on today's 2 scrapes
    upsert_news({**existing_item, "category": "社会热点", "heat_score": 95})
    archive_expired_content(keep_date=today)

    raw_batch = [
        {"platform_id": "weibo", "platform": "微博热搜", "kind": "news", "title": "潜逃杀人犯演了10年好女婿终落网", "url": ""},
        {"platform_id": "36kr", "platform": "36氪快讯", "kind": "news", "title": "字节跳动开源全新视频生成大模型", "url": "https://36kr.com/p/999"},
    ]
    monkeypatch.setattr(scheduler, "fetch_all_hot_topics", lambda platform_ids=None: (list(raw_batch), []))

    llm_calls = []

    def fake_extract(topics, news_date="", recent_titles=None):
        llm_calls.append([t["title"] for t in topics])
        # Pretend LLM stubbornly tries to output BOTH a paraphrased yesterday story AND the truly new story
        return [
            {
                "title": "杀人犯当10年好女婿被警方抓获",
                "category": "社会热点",
                "summary": "潜逃十年的嫌疑人假装好女婿终落网。",
                "angle": "现实比剧本离谱",
                "source_platform": "微博热搜",
                "source_url": "",
                "heat_score": 90,
                "news_date": news_date,
            },
            {
                "title": "字节开源全新视频生成大模型",
                "category": "科技AI",
                "summary": "推理速度大幅提升，免费商用。",
                "angle": "短剧赛道又要卷疯了",
                "source_platform": "36氪快讯",
                "source_url": "https://36kr.com/p/999",
                "heat_score": 92,
                "news_date": news_date,
            },
        ]

    monkeypatch.setattr(scheduler, "extract_news_from_topics", fake_extract)

    # First scrape today (1 round): raw filter drops yesterday's Weibo topic BEFORE LLM; post-LLM hard gate drops paraphrased repeat!
    res1 = scheduler.run_daily_scrape_pipeline(mode="news", rounds=1, round_interval_seconds=0)
    assert res1["ok"] is True
    assert res1["rounds_executed"] == 1
    assert res1["raw_skipped"] == 1
    assert res1["news_skipped_dup"] == 1
    assert res1["news_created"] == 1
    assert llm_calls[0] == ["字节跳动开源全新视频生成大模型"]

    # Second scrape today with same hot board: 100% filtered by seen_topics, LLM isn't even called!
    res2 = scheduler.run_daily_scrape_pipeline(mode="news", rounds=1, round_interval_seconds=0)
    assert res2["ok"] is True
    assert res2["news_created"] == 0
    assert res2["raw_skipped"] == 2
    assert len(llm_calls) == 1

    # 4. Verify /api/archive/run also cleans up pre-existing same-day duplicate news
    login = client.post("/api/auth/login", json={"password": "testpass"})
    headers = {"X-Admin-Token": login.json()["token"]}
    assert client.post(
        "/api/news",
        headers=headers,
        json={"title": "字节跳动正式开源新视频生成大模型", "category": "科技AI", "heat_score": 80, "news_date": today},
    ).status_code == 200
    arch = client.post("/api/archive/run", headers=headers)
    assert arch.status_code == 200
    assert arch.json()["removed_duplicates"] >= 1

    # 5. Verify configurable multi-round scrape per trigger (default=2, persists via /api/settings)
    cfg0 = client.get("/api/settings", headers=headers).json()
    assert cfg0["scrape_runs_per_trigger"] == 2
    cfg_upd = client.put("/api/settings", headers=headers, json={"scrape_runs_per_trigger": 2}).json()["settings"]
    assert cfg_upd["scrape_runs_per_trigger"] == 2

    round_counter = {"n": 0}

    def multi_round_fetch(platform_ids=None):
        round_counter["n"] += 1
        if round_counter["n"] == 1:
            return ([{"platform_id": "36kr", "platform": "36氪快讯", "kind": "news", "title": "苹果发布新一代桌面芯片M5 Ultra", "url": "https://36kr.com/p/m5"}], [])
        return (
            [
                {"platform_id": "36kr", "platform": "36氪快讯", "kind": "news", "title": "苹果发布新一代桌面芯片M5 Ultra", "url": "https://36kr.com/p/m5"},
                {"platform_id": "ithome", "platform": "IT之家", "kind": "news", "title": "特斯拉Robotaxi开启欧洲路测", "url": "https://ithome.com/p/rt"},
            ],
            [],
        )

    def multi_round_extract(topics, news_date="", recent_titles=None):
        return [
            {
                "title": t["title"],
                "category": "科技AI",
                "summary": f"{t['title']} 详细进展",
                "angle": "科技圈又卷起来了",
                "source_platform": t["platform"],
                "source_url": t["url"],
                "heat_score": 90,
                "news_date": news_date,
            }
            for t in topics
        ]

    monkeypatch.setattr(scheduler, "fetch_all_hot_topics", multi_round_fetch)
    monkeypatch.setattr(scheduler, "extract_news_from_topics", multi_round_extract)

    multi_res = scheduler.run_daily_scrape_pipeline(mode="news", round_interval_seconds=0)
    assert multi_res["ok"] is True
    assert multi_res["rounds_executed"] == 2
    assert multi_res["news_created"] == 2
    assert "连续执行 2 轮采集" in multi_res["summary"]



