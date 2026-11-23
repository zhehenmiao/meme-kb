import os
import tempfile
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
    assert "AI 漫剧热梗知识库" in ui.text


def test_auth_and_crud_and_export(client: TestClient):
    # Unauthenticated read should fail when ADMIN_PASSWORD is set
    assert client.get("/api/memes").status_code == 401

    # Login
    login = client.post("/api/auth/login", json={"password": "testpass"})
    assert login.status_code == 200
    token = login.json()["token"]
    headers = {"X-Admin-Token": token}

    # Stats & seed memes should be loaded
    stats = client.get("/api/stats", headers=headers).json()
    assert stats["total"] >= 20

    # Create meme
    create = client.post(
        "/api/memes",
        headers=headers,
        json={
            "term": "测试热梗X",
            "scene_tags": ["装逼打脸"],
            "genre_tags": ["修仙玄幻"],
            "meaning": "测试用热梗含义",
            "example_dialogue": "反派愣住：这怎么可能！",
            "source_type": "trending",
            "heat_score": 99,
        },
    )
    assert create.status_code == 200
    meme_id = create.json()["item"]["id"]

    # Search
    res = client.get("/api/memes?q=测试热梗X", headers=headers).json()
    assert res["total"] == 1
    assert res["items"][0]["term"] == "测试热梗X"

    # Pin & update
    upd = client.patch(f"/api/memes/{meme_id}", headers=headers, json={"is_pinned": True})
    assert upd.status_code == 200
    assert upd.json()["item"]["is_pinned"] is True

    # Export prompt via Bearer password
    exp = client.get(
        "/api/export/prompt?genre=修仙玄幻&limit=5",
        headers={"Authorization": "Bearer testpass"},
    )
    assert exp.status_code == 200
    assert "测试热梗X" in exp.text
    assert "漫剧示范台词" in exp.text

    # Delete
    d = client.delete(f"/api/memes/{meme_id}", headers=headers)
    assert d.status_code == 200


def test_async_task_enqueue_and_status(client: TestClient, monkeypatch):
    from app import main

    monkeypatch.setattr(
        main,
        "run_daily_scrape_pipeline",
        lambda: {"ok": True, "summary": "mock scrape ok", "created": 1, "updated": 0},
    )
    login = client.post("/api/auth/login", json={"password": "testpass"})
    headers = {"X-Admin-Token": login.json()["token"]}

    res = client.post("/api/tasks/scrape", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["accepted"] is True
    assert body["job_id"]

    st = client.get(f"/api/tasks/status/{body['job_id']}", headers=headers)
    assert st.status_code == 200
    assert st.json()["status"] == "success"
    assert st.json()["summary"] == "mock scrape ok"


def test_online_settings_and_runtime_api_key(client: TestClient):
    login = client.post("/api/auth/login", json={"password": "testpass"})
    headers = {"X-Admin-Token": login.json()["token"]}

    # Update DeepSeek key + read-only API key online
    upd = client.put(
        "/api/settings",
        headers=headers,
        json={
            "llm_api_key": "sk-test-1234567890",
            "llm_model": "deepseek-chat",
            "api_key": "mkb_readonly_secret_999",
            "public_domain": "meme.cgzhm.top",
            "scrape_cron_hour": 10,
            "scrape_cron_minute": 15,
        },
    )
    assert upd.status_code == 200
    cfg = upd.json()["settings"]
    assert cfg["llm_configured"] is True
    assert cfg["llm_api_key_masked"] == "sk-t****7890"
    assert cfg["public_domain"] == "meme.cgzhm.top"

    # Verify /api/meta reflects live configured state
    meta = client.get("/api/meta").json()
    assert meta["llm_configured"] is True
    assert meta["cron_schedule"].startswith("10:15")

    # Verify new read-only API_KEY works for /api/export/prompt (read) but NOT for admin write
    r_ok = client.get(
        "/api/export/prompt?limit=3",
        headers={"Authorization": "Bearer mkb_readonly_secret_999"},
    )
    assert r_ok.status_code == 200
    r_deny = client.post(
        "/api/tasks/scrape",
        headers={"Authorization": "Bearer mkb_readonly_secret_999"},
    )
    assert r_deny.status_code == 401


