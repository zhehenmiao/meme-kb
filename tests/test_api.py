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
    assert len(st["result"]["articles"]) == 3
    assert {a["platform"] for a in st["result"]["articles"]} == {"xiaohongshu", "wechat", "toutiao"}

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
    assert len(clamp_title(long_title, "toutiao")) == 30

    # Verify WeChat cover is exact 2.35:1 (1410x600) while Toutiao stays 16:9 (1280x720)
    wx_cover_resp = client.get(wx_art["images"][0])
    wx_im = Image.open(_io.BytesIO(wx_cover_resp.content))
    assert wx_im.size == (1410, 600)
    assert "AI 辅助生成" in wx_art["html_content"]

    tt_art = next(a for a in st["result"]["articles"] if a["platform"] == "toutiao")
    tt_im = Image.open(_io.BytesIO(client.get(tt_art["images"][0]).content))
    assert tt_im.size == (1280, 720)
    assert "AI 辅助生成" in tt_art["html_content"]


