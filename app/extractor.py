"""DeepSeek (OpenAI-compatible) AI engine:
1. Extract daily internet memes from hot lists
2. Distill daily news cards from multi-platform hot topics
3. Combine daily news + meme library into human-sounding social media articles (anti-AI-flavor)
"""

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from openai import OpenAI

from app.config import (
    AI_DISCLAIMER_TEXT,
    GENRE_TAGS,
    NEWS_CATEGORIES,
    PLATFORM_NEWS_RULES,
    PLATFORM_TITLE_LIMITS,
    SCENE_TAGS,
    TARGET_PLATFORMS,
    WRITING_STYLES,
    settings,
)
from app.db import get_all_app_settings

MEME_SYSTEM_PROMPT = f"""你是一位极其懂中文互联网冲浪文化、网感拉满的爆款内容主理人。
你的任务是从每日各平台热榜词条中，**精准提炼适合日常发帖、吐槽、写文章的网络热梗、流行句式、抽象热点或评论区金句**。

严格要求：
1. **过滤无梗内容**：不要提炼纯枯燥的政务公告、纯财报数据、纯硬广。
2. **只留有网感的**：挑选真正好玩、有情绪张力、能自然说出口的梗或流行表达（每次提炼 5~12 条，宁缺毋滥）。
3. **scene_tags** 必须从以下列表中选 1~3 个：{json.dumps(SCENE_TAGS, ensure_ascii=False)}
4. **genre_tags** 必须从以下列表中选 1~3 个：{json.dumps(GENRE_TAGS, ensure_ascii=False)}
5. **example_dialogue** 必须写 1 句极具活人感、可直接放进小红书/微博/文章里的示范例句（50 字以内）。
6. 仅输出合法的 JSON 数组，不要多余解释。

输出 JSON 数组元素格式：
{{
  "term": "梗词或流行句式",
  "scene_tags": ["吐槽无语"],
  "genre_tags": ["全题材通用"],
  "meaning": "一句话讲清楚这个梗的语境和用法",
  "example_dialogue": "一句有网感的活人示范例句",
  "source_platform": "来源平台",
  "heat_score": 85
}}
"""

NEWS_SYSTEM_PROMPT = f"""你是一位眼光毒辣、懂传播规律的新媒体主编。
你的任务是从今天多平台抓回来的热榜词条中，**去重并筛选出 12~16 条最值得大众关注的新闻事件**，用来同时供给「小红书（吃瓜饭圈）」「公众号（AI科技+重磅热新闻）」「今日头条（全板块精华）」三个平台。

要求：
1. **跨平台合并去重**：同一件事在微博、抖音、头条都上榜时，只保留一条最清晰的表述。
2. **必须均衡覆盖三大方向**（每类都要挑出最具爆款潜力的条目）：
   - **科技AI 与重磅商业/大厂热新闻**（4~5 条）：遇到英文海外科技新闻（Hacker News/TechCrunch/The Verge/arXiv 等），**务必自动翻译成地道、有网感的中文标题和中文大白话摘要**！
   - **娱乐吃瓜 / 饭圈热点 / 明星网红大瓜**（4~5 条）：专门挑讨论度最高、最好吃瓜吐槽的热点（给小红书用）。
   - **社会热点 / 财经职场 / 国际时事 / 生活奇闻 / ACG游戏**（4~6 条）：挑最容易引发全民讨论的精华事件。
3. **category** 必须从以下列表中选 1 个：{json.dumps(NEWS_CATEGORIES, ensure_ascii=False)}
4. **summary**：用 1~2 句大白话说清楚到底发生了什么（拒绝官腔）。
5. **angle**：给写稿人一个**有活人感的切入点/吐槽角度**（比如网友都在笑什么、反转点在哪、和普通人有什么关系）。
6. 仅输出合法的 JSON 数组，不要多余解释。

输出 JSON 数组元素格式：
{{
  "title": "清晰有看点的新闻标题（28字以内）",
  "category": "科技AI",
  "summary": "大白话讲清发生了什么",
  "angle": "社媒切入点或吐槽视角",
  "source_platform": "来源平台",
  "source_url": "原链接（没有则留空字符串）",
  "heat_score": 88
}}
"""

PLATFORM_GUIDE = {
    "xiaohongshu": (
        "目标平台：小红书（娱乐吃瓜 / 饭圈热点 / 热门八卦图文，多图轮播笔记）。\n"
        "- 选题调性：专注吃瓜、饭圈大事件、网红明星与生活热议，**绝对不要写枯燥硬核科技/芯片/论文内容**。\n"
        "- **标题字数红线（极其重要）**：主标题和全部 3 个备选标题，每一条都必须**严格 ≤ 20 个字**（含标点与 Emoji，推荐 13~20 字；超过 20 字小红书无法发布！）。\n"
        "- **字数与充实度硬要求**：正文必须写足 **900~1250 字**！不要一两句草草带过，请挑 4~5 个最炸裂的瓜，每个瓜用【带Emoji小标题】展开 **160~220 字**：讲清前因后果 + 离谱细节 + 网友神评反应 + 你自己的活人吐槽 + 自然埋入热梗，最后一段写一段走心/搞笑总结并抛一个评论区必吵的站队问题。"
    ),
    "wechat": (
        "目标平台：微信公众号（AI 科技前沿 + 重磅热新闻深度速览）。\n"
        "- 选题调性：以 AI 科技大事为主轴，融合黄仁勋/大厂/全球重磅热新闻，有专业洞察但不端着。\n"
        "- **标题字数红线（极其重要）**：主标题和全部 3 个备选标题，每一条都必须**严格 ≤ 30 个字**（含标点，推荐 16~30 字）。\n"
        "- **排版与字数要求**：正文 **1200~1800 字**，使用标准 Markdown 排版方便自动转微信精排 HTML：\n"
        "  * 用 `## 小标题` 划分 3~4 个板块；\n"
        "  * 关键事实、数字或反转句用 `**加粗**` 标亮（每段最多 1~2 处，不过度）；\n"
        "  * 每块结尾用 `> 锐评：...` 引用块给一句带热梗的毒舌/幽默神总结。"
    ),
    "toutiao": (
        "目标平台：今日头条（全网全领域精华大盘点）。\n"
        "- 选题调性：科技、社会、财经、国际、娱乐吃瓜全部融进去，每个领域只取今天最炸裂的 1~2 条精华，让读者三分钟看透今天全网大事。\n"
        "- **标题字数红线（极其重要）**：主标题和全部 3 个备选标题，每一条都必须**严格 ≤ 30 个字**（符合今日头条 30 字上限，推荐 18~30 字），直给有冲击力，善用数字、对比和悬念。\n"
        "- **排版与字数要求**：正文 **1000~1500 字**，用 `## 【1】板块标题` 串联各领域精华，核心亮点用 `**加粗**`，每条最后用 `> 神总结：...` 带一句热梗点评，结尾抛出开放话题引导头条评论区盖楼。"
    ),
}


def clamp_title(title: str, platform: str) -> str:
    """Enforce strict platform title length limit (xiaohongshu<=20, wechat<=20, toutiao<=30)."""
    max_len = PLATFORM_TITLE_LIMITS.get(platform, 30)
    t = str(title or "").strip()
    if len(t) <= max_len:
        return t
    return t[:max_len].rstrip("、，。：；—- ")


def select_news_for_platform(
    all_news: List[Dict[str, Any]],
    platform: str,
    limit: int = 6,
    prefer_unused: bool = True,
) -> List[Dict[str, Any]]:
    """Smart editorial routing: pick the best matching news items for xiaohongshu / wechat / toutiao.
    When prefer_unused=True, prioritizes news that haven't been written into articles yet to prevent
    repeating multi-day trending topics.
    """
    if not all_news:
        return []
    rule = PLATFORM_NEWS_RULES.get(platform)
    if not rule:
        return all_news[:limit]

    exclude = set(rule.get("exclude") or [])
    prefer = list(rule.get("prefer") or [])
    mode = rule.get("mode", "prefer")

    eligible = [n for n in all_news if n.get("category") not in exclude]
    if not eligible:
        eligible = list(all_news)

    if prefer_unused:
        unused = [n for n in eligible if not n.get("is_used")]
        if len(unused) >= max(2, limit // 2):
            eligible = unused
        else:
            # Put unused items ahead of used items
            eligible = sorted(eligible, key=lambda n: (0 if not n.get("is_used") else 1, -int(n.get("heat_score", 0))))

    if mode == "balanced_all":
        # Toutiao: round-robin pick top essence from EVERY category so all domains are represented
        by_cat: Dict[str, List[Dict[str, Any]]] = {}
        for n in eligible:
            cat = n.get("category") or "社会热点"
            by_cat.setdefault(cat, []).append(n)
        picked: List[Dict[str, Any]] = []
        picked_ids = set()
        # First pass: 1 top item per category in heat order
        cat_order = sorted(by_cat.keys(), key=lambda c: by_cat[c][0].get("heat_score", 0), reverse=True)
        round_idx = 0
        while len(picked) < limit:
            added_any = False
            for c in cat_order:
                bucket = by_cat[c]
                if round_idx < len(bucket):
                    item = bucket[round_idx]
                    if item["id"] not in picked_ids:
                        picked.append(item)
                        picked_ids.add(item["id"])
                        added_any = True
                        if len(picked) >= limit:
                            break
            if not added_any:
                break
            round_idx += 1
        return picked

    if mode == "tech_plus_hot":
        # WeChat: prioritize 科技AI (up to 4 items), then fill remaining with highest-heat non-fandom hot news
        tech = [n for n in eligible if n.get("category") == "科技AI"]
        others = [n for n in eligible if n.get("category") != "科技AI"]
        picked = tech[: max(3, limit - 2)]
        picked_ids = {n["id"] for n in picked}
        # Prefer 财经职场 / 国际时事 first, then any hot news
        others_sorted = sorted(
            others,
            key=lambda n: (1 if n.get("category") in prefer else 0, n.get("heat_score", 0)),
            reverse=True,
        )
        for n in others_sorted:
            if len(picked) >= limit:
                break
            if n["id"] not in picked_ids:
                picked.append(n)
                picked_ids.add(n["id"])
        return picked[:limit]

    # Xiaohongshu: prefer 娱乐吃瓜 / 饭圈热点 / 生活奇闻 / ACG游戏 / 社会热点 (excluding 科技AI)
    priority_rank = {c: len(prefer) - idx for idx, c in enumerate(prefer)}
    ranked = sorted(
        eligible,
        key=lambda n: (priority_rank.get(n.get("category"), 0), n.get("heat_score", 0)),
        reverse=True,
    )
    return ranked[:limit]

STYLE_GUIDE = {
    "casual_roast": "文风：轻松吃瓜吐槽风——像下班后跟朋友一边嗦粉一边聊今天网上发生的乐子，自然带梗、嘴贫但讨喜。",
    "sharp_comment": "文风：犀利毒舌锐评风——一针见血拆穿表面现象，善用反讽和对比，金句频出但不低俗。",
    "briefing_fun": "文风：早报速览+穿插玩梗——信息条理清晰、三分钟看完今天大事，每条新闻顺手抖一个小包袱，有干货又有梗。",
    "story_chat": "文风：真人碎碎念分享风——极强活人感，像一个真实有脾气、爱冲浪的博主在发日常观察笔记。",
}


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


def _strip_json_fences(text: str) -> str:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        return fence.group(1).strip()
    return text


def _extract_json_array(text: str) -> List[Dict[str, Any]]:
    data = json.loads(_strip_json_fences(text))
    if isinstance(data, dict):
        for key in ("items", "memes", "news", "data"):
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


def _sanitize_news(raw: Dict[str, Any], news_date: str) -> Dict[str, Any]:
    title = str(raw.get("title") or "").strip()
    if not title:
        return {}
    cat = str(raw.get("category") or "社会热点").strip()
    if cat not in NEWS_CATEGORIES:
        cat = "社会热点"
    try:
        heat = max(50, min(100, int(raw.get("heat_score", 82))))
    except Exception:
        heat = 82
    return {
        "title": title[:160],
        "category": cat,
        "summary": str(raw.get("summary") or "").strip()[:500],
        "angle": str(raw.get("angle") or "").strip()[:300],
        "source_platform": str(raw.get("source_platform") or "热榜").strip()[:40],
        "source_url": str(raw.get("source_url") or "").strip()[:500],
        "heat_score": heat,
        "news_date": news_date,
    }


def extract_memes_from_topics(topics: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    if not topics:
        return []
    meme_topics = [t for t in topics if t.get("kind") in ("both", "meme")] or topics
    lines = [f"- [{t['platform']}] {t['title']}" for t in meme_topics[:95]]
    user_prompt = "以下是今天抓取到的各平台热榜词条，请从中提炼有网感、适合社媒发帖和吐槽的网络热梗：\n\n" + "\n".join(lines)

    client, model = _get_client()
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": MEME_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.6,
    )
    raw_items = _extract_json_array(resp.choices[0].message.content or "[]")
    return [c for item in raw_items if (c := _sanitize_meme(item))]


def extract_news_from_topics(
    topics: List[Dict[str, str]],
    news_date: str = "",
    recent_titles: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    if not topics:
        return []
    today = news_date or datetime.now().strftime("%Y-%m-%d")
    news_topics = [t for t in topics if t.get("kind") in ("both", "news")] or topics
    lines = []
    for t in news_topics[:110]:
        url_part = f" ({t['url']})" if t.get("url") else ""
        lines.append(f"- [{t['platform']}] {t['title']}{url_part}")

    dedup_block = ""
    if recent_titles:
        shown = "\n".join(f"  * {title}" for title in recent_titles[:60])
        dedup_block = (
            "\n\n【近 3 天已经报道/入库过的旧闻清单（严格避重）】\n"
            "以下事件最近 3 天已经收录过。就算今天还在热榜上换了标题说法，除非今天发生了重大新反转/新进展，"
            "否则一律跳过不要重复入选：\n"
            f"{shown}\n"
        )

    user_prompt = (
        f"今天是 {today}。请从以下多平台热榜中去重并整理出 10~16 条今日精选新事件：{dedup_block}\n"
        "【今日抓取的多平台热榜】\n" + "\n".join(lines)
    )

    client, model = _get_client()
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": NEWS_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.5,
    )
    raw_items = _extract_json_array(resp.choices[0].message.content or "[]")
    return [c for item in raw_items if (c := _sanitize_news(item, today))]


def generate_dialogue_for_term(term: str, meaning: str = "") -> Dict[str, Any]:
    """Use DeepSeek to auto-fill scene tags, genre tags, meaning, and example sentence for a single term."""
    client, model = _get_client()
    prompt = (
        f"请为网络热梗「{term}」补全热梗卡片信息。"
        + (f"已知含义：{meaning}" if meaning else "")
        + "\n返回单个 JSON 对象（不要数组），字段包括：term, scene_tags, genre_tags, meaning, example_dialogue。"
    )
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": MEME_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.7,
    )
    obj = json.loads(_strip_json_fences(resp.choices[0].message.content or "{}"))
    if isinstance(obj, list) and obj:
        obj = obj[0]
    cleaned = _sanitize_meme(obj)
    cleaned["source_type"] = "classic"
    cleaned["source_platform"] = "manual"
    return cleaned


def generate_human_article(
    news_items: List[Dict[str, Any]],
    meme_items: List[Dict[str, Any]],
    platform: str = "xiaohongshu",
    style: str = "casual_roast",
    extra_instruction: str = "",
) -> Dict[str, Any]:
    """Combine selected daily news + meme library into a human-sounding, anti-AI-flavor social post."""
    if not news_items and not meme_items:
        raise ValueError("请至少勾选 1 条新闻或 1 条热梗，再让 AI 整合写稿。")

    p_guide = PLATFORM_GUIDE.get(platform, PLATFORM_GUIDE["xiaohongshu"])
    s_guide = STYLE_GUIDE.get(style, STYLE_GUIDE["casual_roast"])

    system_prompt = f"""你是一个粉丝百万、活人感极强的中文互联网冲浪博主。你的核心本事是：把当天的热点新闻和网络热梗自然揉在一起，写出**完全看不出 AI 痕迹、让人忍不住点赞转发**的爆款社媒内容。

【去 AI 味铁律（必须严格遵守）】
1. **禁用 AI 八股词**：严禁出现“总而言之、综上所述、值得注意的是、不可否认、让我们拭目以待、引发网友热议、掀起轩然大波、双刃剑、无疑、赋能（除非拿来反讽）、是一场视觉盛宴”等一眼 AI 的书面套话。
2. **拒绝机械排比**：不要每段都用“首先/其次/最后”或千篇一律的“不仅是……更是……”句式；句子长短交错，像真人在聊天或发帖。
3. **克制精准玩梗**：我会给你一批热梗库素材（含今日新梗与经典神梗），请你**只挑 3~6 个最贴合新闻语境的梗**，无缝嵌进吐槽和转折里，做到“会心一笑”，绝不生硬堆砌。
4. **有态度、有画面**：每个热点先一句讲清核心事实，紧接着给一句带情绪的真人吐槽或神联想。

{p_guide}
{s_guide}

请只输出一个合法 JSON 对象（不要任何 Markdown 外多余解释），格式如下：
{{
  "title": "最推荐的爆款主标题",
  "alt_titles": ["备选标题1", "备选标题2", "备选标题3"],
  "content": "可直接发布的完整正文（保留合适换行，务必满足上面要求的字数！）",
  "tags": ["话题标签1", "话题标签2", "话题标签3", "话题标签4", "话题标签5"],
  "cover_prompt": "给 AI 文生图用的英文或中文画面描述（若启用AI生图将用此提示词生成配图）",
  "used_meme_terms": ["实际自然融进正文的热梗词1", "热梗词2"],
  "slides": [
    {{
      "tag": "今日热瓜 01",
      "headline": "卡片醒目大标题（14字以内）",
      "points": [
        "核心看点1：交代发生了什么（20~34字）",
        "核心看点2：最离谱或最反转的细节（20~34字）",
        "核心看点3：网友热议或后续影响（20~34字）"
      ],
      "punchline": "一句带热梗的神吐槽金句（28字以内）"
    }}
  ]
}}
说明：slides 请务必生成 **3~4 张**精华配图卡片内容，每张卡片给足 **3 条**具体看点，系统将用它们自动渲染成高颜值社媒配图（小红书 3:4 轮播图 / 公众号与头条 16:9 封面信息图）。
"""

    today = datetime.now().strftime("%Y-%m-%d")
    blocks: List[str] = [f"日期：{today}"]
    if news_items:
        blocks.append("【今日精选新闻素材】")
        for idx, n in enumerate(news_items, 1):
            blocks.append(
                f"{idx}. [{n.get('category', '热点')}] {n.get('title', '')}\n"
                f"   - 发生了啥：{n.get('summary', '')}\n"
                f"   - 切入角度：{n.get('angle', '')}"
            )
    if meme_items:
        blocks.append("\n【可用网络热梗库（请按语境自然挑选 3~6 个融入，不必全用）】")
        for idx, m in enumerate(meme_items[:30], 1):
            badge = "今日热榜梗" if m.get("source_type") == "trending" else "经典梗库"
            ex = f"｜例句：{m.get('example_dialogue', '')}" if m.get("example_dialogue") else ""
            blocks.append(f"{idx}. 「{m.get('term', '')}」（{badge}）：{m.get('meaning', '')}{ex}")

    if extra_instruction.strip():
        blocks.append(f"\n【博主补充要求】\n{extra_instruction.strip()}")

    client, model = _get_client()
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n".join(blocks)},
        ],
        temperature=0.82,
    )
    obj = json.loads(_strip_json_fences(resp.choices[0].message.content or "{}"))

    tags = [str(t).lstrip("#").strip() for t in (obj.get("tags") or []) if str(t).strip()]
    alt_titles = [clamp_title(str(t).strip(), platform) for t in (obj.get("alt_titles") or []) if str(t).strip()]
    used_memes = [str(t).strip() for t in (obj.get("used_meme_terms") or []) if str(t).strip()]
    slides = [s for s in (obj.get("slides") or []) if isinstance(s, dict) and s.get("headline")][:5]
    raw_title = str(obj.get("title") or f"{today} 今日热点速览").strip()
    body_content = str(obj.get("content") or "").strip()
    if body_content and "AI" not in body_content[-45:] and "由 AI" not in body_content[-45:]:
        body_content = f"{body_content}\n\n{AI_DISCLAIMER_TEXT}"

    return {
        "article_date": today,
        "platform": platform,
        "style": style,
        "title": clamp_title(raw_title, platform),
        "alt_titles": alt_titles[:5],
        "content": body_content,
        "tags": tags[:10],
        "cover_prompt": str(obj.get("cover_prompt") or "").strip(),
        "slides": slides,
        "images": [],
        "used_news_ids": [int(n["id"]) for n in news_items if n.get("id")],
        "used_meme_terms": used_memes[:12],
        "status": "draft",
    }
