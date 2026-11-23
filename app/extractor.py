"""DeepSeek (OpenAI-compatible) meme distiller and comic-drama dialogue generator."""

import json
import re
from typing import Any, Dict, List
from openai import OpenAI

from app.config import GENRE_TAGS, SCENE_TAGS, settings
from app.db import get_all_app_settings

SYSTEM_PROMPT = f"""你是一位极其懂中文互联网热梗、擅长写爆款 AI 漫剧（沙雕动画、修仙爽剧、都市发疯、末世反转、二次元日常）的金牌编剧。
你的任务是从每日各平台热榜标题中，**精准提炼适合放进漫剧台词里的网络热梗、流行句式、吐槽点或抽象热点**。

严格要求：
1. **坚决过滤**：时政新闻、社会悲剧、财经财报、纯明星无梗通告、纯硬广。
2. **只留好玩的**：挑选真正有网感、有情绪张力、有反差感、能自然说出口的梗或句式（每次提炼 5~12 条，宁缺毋滥；如果热榜里实在没好梗，少提炼几条也行）。
3. **scene_tags** 必须从以下列表中选 1~3 个：{json.dumps(SCENE_TAGS, ensure_ascii=False)}
4. **genre_tags** 必须从以下列表中选 1~3 个：{json.dumps(GENRE_TAGS, ensure_ascii=False)}
5. **example_dialogue** 必须写 1 句极具网感、有画面感、可直接放进漫剧剧本里的示范台词（控制在 50 字以内）。
6. 仅输出合法的 JSON 数组，不要任何多余解释或 Markdown 之外的废话。

输出 JSON 数组元素格式：
{{
  "term": "梗词或流行句式（简短好记）",
  "scene_tags": ["吐槽无语"],
  "genre_tags": ["全题材通用"],
  "meaning": "一句话讲清楚这个梗的语境和用法",
  "example_dialogue": "一句可以直接放进漫剧里的示范台词",
  "source_platform": "来源平台（如 B站/抖音/微博/知乎）",
  "heat_score": 85
}}
"""


def get_runtime_llm_config() -> Dict[str, str]:
    saved = get_all_app_settings()
    return {
        "api_key": (saved.get("llm_api_key") or settings.LLM_API_KEY or "").strip(),
        "base_url": (saved.get("llm_base_url") or settings.LLM_BASE_URL or "https://api.deepseek.com").strip(),
        "model": (saved.get("llm_model") or settings.LLM_MODEL or "deepseek-chat").strip(),
    }


def _get_client() -> tuple[OpenAI, str]:
    cfg = get_runtime_llm_config()
    if not cfg["api_key"]:
        raise ValueError("未配置 DeepSeek API Key，请点击右上角「⚙️ 设置」填入或在 .env 中配置 LLM_API_KEY。")
    client = OpenAI(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
    )
    return client, cfg["model"]


def test_llm_connection() -> Dict[str, Any]:
    client, model = _get_client()
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "回复OK"}],
        max_tokens=8,
        temperature=0,
    )
    reply = (resp.choices[0].message.content or "").strip()
    return {"ok": True, "model": model, "reply": reply}


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    text = text.strip()
    # Strip markdown code fences if present
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    data = json.loads(text)
    if isinstance(data, dict):
        for key in ("items", "memes", "data"):
            if isinstance(data.get(key), list):
                return data[key]
        return []
    return data if isinstance(data, list) else []


def _sanitize_meme(raw: Dict[str, Any]) -> Dict[str, Any]:
    term = str(raw.get("term") or "").strip()
    if not term:
        return {}
    scene_tags = [t for t in (raw.get("scene_tags") or []) if t in SCENE_TAGS] or ["吐槽无语"]
    genre_tags = [t for t in (raw.get("genre_tags") or []) if t in GENRE_TAGS] or ["全题材通用"]
    try:
        heat = max(50, min(100, int(raw.get("heat_score", 85))))
    except Exception:
        heat = 85
    return {
        "term": term[:80],
        "scene_tags": scene_tags[:3],
        "genre_tags": genre_tags[:3],
        "meaning": str(raw.get("meaning") or "").strip()[:300],
        "example_dialogue": str(raw.get("example_dialogue") or "").strip()[:300],
        "source_type": "trending",
        "source_platform": str(raw.get("source_platform") or "热榜").strip()[:30],
        "heat_score": heat,
    }


def extract_memes_from_topics(topics: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    if not topics:
        return []

    lines = [f"- [{t['platform']}] {t['title']}" for t in topics[:90]]
    user_prompt = "以下是今天抓取到的各平台热榜词条，请从中提炼适合 AI 漫剧台词的网络热梗：\n\n" + "\n".join(lines)

    client, model = _get_client()
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.6,
    )
    content = resp.choices[0].message.content or "[]"
    raw_items = _extract_json_array(content)

    results: List[Dict[str, Any]] = []
    for item in raw_items:
        cleaned = _sanitize_meme(item)
        if cleaned:
            results.append(cleaned)
    return results


def generate_dialogue_for_term(term: str, meaning: str = "") -> Dict[str, Any]:
    """Use DeepSeek to auto-fill scene tags, genre tags, meaning, and example dialogue for a single term."""
    client, model = _get_client()
    prompt = (
        f"请为网络热梗「{term}」补全漫剧编剧卡片信息。"
        + (f"已知含义：{meaning}" if meaning else "")
        + "\n返回单个 JSON 对象（不要数组），字段包括：term, scene_tags, genre_tags, meaning, example_dialogue。"
    )
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.7,
    )
    content = (resp.choices[0].message.content or "{}").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", content)
    if fence:
        content = fence.group(1).strip()
    obj = json.loads(content)
    if isinstance(obj, list) and obj:
        obj = obj[0]
    cleaned = _sanitize_meme(obj)
    cleaned["source_type"] = "classic"
    cleaned["source_platform"] = "manual"
    return cleaned
