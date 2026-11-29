"""DeepSeek (OpenAI-compatible) AI engine:
1. Extract daily internet memes from hot lists
2. Distill daily news cards from multi-platform hot topics
3. Combine daily news + meme library into human-sounding social media articles (anti-AI-flavor)
"""

import json
import random
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set
from openai import OpenAI

from app.config import (
    AI_DISCLAIMER_TEXT,
    GENRE_TAGS,
    NEWS_CATEGORIES,
    PLATFORM_NEWS_RULES,
    PLATFORM_TITLE_LIMITS,
    SCENE_TAGS,
    TARGET_PLATFORMS,
    VALID_USAGE_TYPES,
    WECHAT_PIC_MAX_CHARS,
    WRITING_STYLES,
    XHS_SENSITIVE_REPLACEMENTS,
    clamp_wechat_pic_content,
    classify_meme_usage,
    ensure_ai_disclaimer,
    has_ai_disclaimer,
    sanitize_xhs_text,
    settings,
)
from app.db import (
    get_all_app_settings,
    get_meme,
    get_recently_used_meme_terms,
    query_memes,
    query_random_memes,
)
from app.dedup import shanghai_today

MEME_SYSTEM_PROMPT = f"""你是一位极其懂中文互联网冲浪文化、且深谙番茄网文审美的爆款内容主理人。
你的任务是从每日各平台热榜词条中，**宁缺毋滥地提炼真正有趣味的网络热梗/口癖/流行句式**，并极其严苛地把「能写进小说的网文表达梗」和「新闻事件/消费吐槽/考试抱怨/生活提醒/纯报告」彻底切开！

极严苛铁律（违反任意一条都禁止标 `novel_usable = true`）：
1. **直接丢弃无梗枯燥报告**：纯政务公告、纯财报、消费维权（如「开机广告协助关闭」）、考试吐槽（如「国考图推难哭吧友」）、生活避坑提醒（如「千万不要用纸巾包贵重物品」）、纯问答标题，**不要强行包装成热梗**！如果硬要留作社媒热榜素材，也**必须**标 `usage_type = "news_event"` 且 `novel_usable = false`。
2. **`usage_type = "expression"` 且 `novel_usable = true` 必须同时满足 4 条红线（缺一不可）**：
   - ① **短小精悍（2~7 字）**：是真正的网络热词、口癖、反转短语或抽象比喻（如：硬控三秒、已老实求放过、水灵灵地、偷感很重、红温破防、那咋了、草台班子）；凡是 8 字以上完整陈述句/劝诫句，一律不是网文表达梗！
   - ② **自带笑点/情绪张力/反差感**：读者看一眼能会心一笑或共鸣，绝不是平淡的事实陈述、报告、科普或劝世提醒；
   - ③ **跨世界观可迁移**：抽离原事件后，放进修仙、都市、末世、悬疑、历史小说对话/内心 OS/弹幕里依然自然，不绑定现实明星、品牌、具体考试、具体产品功能、具体平台（吧友/评论区/热搜）；
   - ④ **宁缺毋滥**：每日热榜里真正配得上 `novel_usable = true` 的通常只有 0~3 条，拿不准的一律标 `news_event` + `novel_usable = false`！
3. **`usage_type = "niche_media"` 且 `novel_usable = false`**：强依赖 B 站画面/BGM/舞蹈/表情包/特定饭圈，纯文字网文易出戏。
4. **scene_tags** 必须从以下 12 个标准词中选 1~3 个：{json.dumps(SCENE_TAGS, ensure_ascii=False)}
5. **genre_tags** 必须从以下 9 个标准题材中选 1~3 个：{json.dumps(GENRE_TAGS, ensure_ascii=False)}
6. **example_dialogue** 必须写 1 句极具活人感、可直接放进网文/小红书/微博里的示范例句（50 字以内）。
7. 仅输出合法的 JSON 数组，不要多余解释。

输出 JSON 数组元素格式：
{{
  "term": "短小精悍的梗词（网文梗必须≤7字）",
  "usage_type": "expression 或 news_event 或 niche_media",
  "novel_usable": true,
  "scene_tags": ["吐槽无语"],
  "genre_tags": ["全题材通用"],
  "meaning": "一句话讲清楚这个梗的趣味点和用法",
  "example_dialogue": "一句有网感的活人示范例句",
  "source_platform": "来源平台",
  "heat_score": 85
}}
"""

NEWS_SYSTEM_PROMPT = f"""你是一位眼光毒辣、懂传播规律的新媒体主编。
你的任务是从今天多平台抓回来的新热榜词条中，**严格去重并筛选出最多 14 条真正全新、值得大众关注的今日新闻事件**，用来同时供给「小红书（吃瓜饭圈）」「公众号（AI科技+重磅热新闻）」「今日头条（全板块精华）」三个平台。

要求：
1. **严格去重 & 宁缺毋滥（极其重要）**：
   - 同一件事在微博、抖音、头条、百度都上榜时，只保留一条最清晰的表述。
   - 凡是**近 4 天已收录旧闻清单**里已经出现过的事件，就算今天还挂在热榜上、换了媒体或改了标题说法，**一律跳过**（只有发生实质性重大新进展如“官方通报/宣判/重大反转”才算新事件）。
   - **绝不凑数**：如果本轮新事件不多，输出 1~6 条甚至空数组 `[]` 都完全正常，千万不要为了凑数量而把昨天/上个时段的旧闻改写一遍！
2. **均衡覆盖三大方向**（按实际新事件自然分配，有则选、无则不硬凑）：
   - **科技AI 与重磅商业/大厂热新闻**：遇到英文海外科技新闻（Hacker News/TechCrunch/The Verge/arXiv 等），**务必自动翻译成地道、有网感的中文标题和中文大白话摘要**！
   - **娱乐吃瓜 / 饭圈热点 / 明星网红大瓜**：专门挑讨论度最高、最好吃瓜吐槽的新热点（给小红书用）。
   - **社会热点 / 财经职场 / 国际时事 / 生活奇闻 / ACG游戏**：挑最容易引发全民讨论的新事件。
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
        "- **小红书合规避审铁律（极其重要）**：主标题、备选标题、封面大字以及全部 `slides` 卡片文案中，**严禁直接出现「家暴、暴力、杀人、杀人犯、杀妻、抛尸、藏尸、杀害、凶杀、命案、惨案、血腥、死亡、自杀、性侵、吸毒、出轨、殴打、虐待、霸凌、投毒、诈骗、撞死、犯罪」等敏感/暴力词**！遇到敏感瓜必须用委婉、吃瓜化表达替代（如「又爆大瓜了！」「十年悬案反转」「彻底翻车」「离谱风波」「婚内风波」「细思极恐」「塌房实锤」等），绝不直白写出敏感词！\n"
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
    "wechat_pic": (
        "目标平台：微信公众号·贴图版（小绿书 / 微信图片消息：3:4 竖版轮播卡片 1080×1440 + 纯文字正文）。\n"
        "- 选题调性：以 AI 科技前沿 + 重磅热新闻为主（同公众号定位），节奏轻快、适合滑图阅读。\n"
        "- **标题字数红线（极其重要）**：主标题和全部 3 个备选标题，每一条都必须**严格 ≤ 20 个字**（含标点与 Emoji，推荐 12~20 字；超过 20 字会被截断！）。\n"
        "- **纯文字与字数红线（极其重要）**：挑 **5 个**核心热点来写（信息量刚刚好、节奏紧凑），每条精炼控制在 **155~175 字**（讲清核心事实 + 一句带热梗的活人锐评），加上简短开场白和结尾互动提问，正文主体严格控制在 **880~960 字**（加上结尾 AI 声明总字数落在 **950~1020 字**，绝不超过 1050 字！）。必须是 **100% 纯文字**！**严禁使用任何 Markdown 标记**（禁止 `##`、`**`、`>`、`- `、`---` 或 HTML 标签），请直接用自然空行分段，每条热点可用「🔥 热点一：……」或【简短小标题】开头，方便直接复制进公众号「图片消息」发布框！\n"
        "- **配图卡片要求**：slides 必须生成 **3~4 张**精华卡片（系统将自动渲染为 3:4 比例 1080×1440 竖图轮播卡片），每张卡片给足 3 条精炼看点 + 1 句热梗锐评。"
    ),
    "toutiao": (
        "目标平台：今日头条（全网全领域精华大盘点）。\n"
        "- 选题调性：科技、社会、财经、国际、娱乐吃瓜全部融进去，每个领域只取今天最炸裂的 1~2 条精华，让读者三分钟看透今天全网大事。\n"
        "- **标题字数红线（极其重要）**：主标题和全部 3 个备选标题，每一条都必须**严格 ≤ 30 个字**（符合今日头条 30 字上限，推荐 18~30 字），直给有冲击力，善用数字、对比和悬念。\n"
        "- **排版与字数要求**：正文 **1000~1500 字**，用 `## 【1】板块标题` 串联各领域精华，核心亮点用 `**加粗**`，每条最后用 `> 神总结：...` 带一句热梗点评，结尾抛出开放话题引导头条评论区盖楼。"
    ),
}


def _strip_markdown_to_plain_text(text: str) -> str:
    """Convert any stray Markdown markers into clean pure plain text for WeChat picture posts."""
    lines = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if re.match(r"^[-*_]{3,}$", line):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^>\s*", "", line)
        line = re.sub(r"^[-*•]\s+", "", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
        line = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", line)
        line = re.sub(r"`([^`]+)`", r"\1", line)
        lines.append(line)
    # Collapse 3+ consecutive blank lines into double newline
    cleaned = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def _sanitize_xhs_slides(slides: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for s in slides:
        if not isinstance(s, dict):
            continue
        out.append(
            {
                **s,
                "tag": sanitize_xhs_text(s.get("tag") or ""),
                "headline": sanitize_xhs_text(s.get("headline") or ""),
                "points": [sanitize_xhs_text(p) for p in (s.get("points") or [])],
                "punchline": sanitize_xhs_text(s.get("punchline") or ""),
            }
        )
    return out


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

# Category -> matching meme scene_tags for context-aware meme retrieval
CATEGORY_SCENE_MAP: Dict[str, List[str]] = {
    "科技AI": ["大厂黑话", "震惊反转", "吐槽无语"],
    "财经职场": ["社畜发疯", "大厂黑话", "摆烂自嘲"],
    "娱乐吃瓜": ["恋爱吃瓜", "震惊反转", "阴阳怪气", "吐槽无语"],
    "饭圈热点": ["恋爱吃瓜", "阴阳怪气", "震惊反转"],
    "社会热点": ["吐槽无语", "装逼打脸", "阴阳怪气"],
    "国际时事": ["阴阳怪气", "震惊反转", "装逼打脸"],
    "ACG游戏": ["中二热血", "谐音玩梗", "吐槽无语"],
    "生活奇闻": ["吐槽无语", "摆烂自嘲", "谐音玩梗"],
}

# High-signal topic keywords to match specific memes from the 2,200+ library
NEWS_MEME_KEYWORDS = [
    "加班", "周报", "大厂", "裁员", "老板", "打工", "职场", "AI", "模型", "芯片",
    "恋爱", "分手", "结婚", "塌房", "翻车", "网红", "明星", "粉丝", "游戏", "二次元",
    "涨价", "降价", "割韭菜", "画饼", "离谱", "反转", "破防", "社死", "熬夜", "养生",
]


def get_runtime_meme_cooldown_config(db_path: Optional[str] = None) -> Dict[str, int]:
    """Return configurable cooldown days: classic (default 5d) & trending same-platform (default 2d)."""
    saved = get_all_app_settings(db_path=db_path)
    try:
        classic_days = max(0, min(30, int(saved.get("meme_cooldown_classic_days", "5"))))
    except Exception:
        classic_days = 5
    try:
        trending_days = max(0, min(14, int(saved.get("meme_cooldown_trending_days", "2"))))
    except Exception:
        trending_days = 2
    return {
        "meme_cooldown_classic_days": classic_days,
        "meme_cooldown_trending_days": trending_days,
    }


def build_smart_meme_pool(
    news_items: Optional[List[Dict[str, Any]]] = None,
    meme_ids: Optional[List[int]] = None,
    platform: str = "xiaohongshu",
    auto_mix_meme_kb: bool = True,
    extra_exclude_terms: Optional[Set[str]] = None,
    target_size: int = 25,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build a fresh, context-aware meme pool combining:
    1. Manually selected memes (always included, bypass cooldown)
    2. News-context matched memes (by news category -> scene_tags & title keywords)
    3. Fresh trending memes (same-platform cooldown only, so hot memes can run across platforms on day 1)
    4. Uncooled pinned memes
    5. Random classic gems from the 2,200+ library (global classic cooldown to prevent repetition)
    """
    selected: List[Dict[str, Any]] = []
    seen_terms: Set[str] = set()

    # 1. Manual user-picked memes always go first without cooldown restriction
    for mid in (meme_ids or []):
        m = get_meme(mid, db_path=db_path)
        if m and m["term"] not in seen_terms:
            selected.append(m)
            seen_terms.add(m["term"])

    if not auto_mix_meme_kb:
        return selected

    cool_cfg = get_runtime_meme_cooldown_config(db_path=db_path)
    classic_days = cool_cfg["meme_cooldown_classic_days"]
    trending_days = cool_cfg["meme_cooldown_trending_days"]

    cooled_classic = get_recently_used_meme_terms(days=classic_days, platform="", db_path=db_path)
    cooled_trending = get_recently_used_meme_terms(days=trending_days, platform=platform, db_path=db_path)
    extra_excl = set(extra_exclude_terms or ())

    def _is_cooled(m: Dict[str, Any]) -> bool:
        term = m.get("term") or ""
        if not term or term in seen_terms:
            return True
        if m.get("source_type") == "trending":
            return term in cooled_trending
        return (term in cooled_classic) or (term in extra_excl)

    def _add_from(candidates: List[Dict[str, Any]], cap: int, shuffle: bool = False) -> int:
        pool = [m for m in candidates if not _is_cooled(m)]
        if shuffle and len(pool) > 1:
            random.shuffle(pool)
        added = 0
        for m in pool:
            if len(selected) >= target_size or added >= cap:
                break
            if m["term"] not in seen_terms:
                selected.append(m)
                seen_terms.add(m["term"])
                added += 1
        return added

    # 2. Context-aware retrieval based on today's selected news categories & keywords (up to 8)
    news_list = news_items or []
    scene_candidates: List[str] = []
    news_blob = " ".join(
        f"{n.get('title', '')} {n.get('summary', '')} {n.get('angle', '')}" for n in news_list
    )
    for n in news_list:
        for sc in CATEGORY_SCENE_MAP.get(n.get("category") or "", []):
            if sc not in scene_candidates:
                scene_candidates.append(sc)

    context_pool: List[Dict[str, Any]] = []
    # Keyword hits from the 2,200+ meme DB
    matched_kws = [kw for kw in NEWS_MEME_KEYWORDS if kw.lower() in news_blob.lower()]
    for kw in matched_kws[:4]:
        context_pool.extend(query_memes(q=kw, limit=8, db_path=db_path)["items"])
    # Scene tag hits
    for sc in scene_candidates[:3]:
        context_pool.extend(query_memes(scene=sc, limit=12, db_path=db_path)["items"])
    _add_from(context_pool, cap=8, shuffle=True)

    # 3. Fresh trending memes (up to 7, same-platform cooldown only)
    trending_pool = query_memes(source_type="trending", limit=24, db_path=db_path)["items"]
    _add_from(trending_pool, cap=7, shuffle=False)

    # 4. Uncooled pinned favorites (up to 4)
    pinned_pool = query_memes(pinned_only=True, limit=20, db_path=db_path)["items"]
    _add_from(pinned_pool, cap=4, shuffle=True)

    # 5. Random classic gems from the 2,200+ library to fill remaining slots (prevents staleness!)
    remaining = target_size - len(selected)
    if remaining > 0:
        rand_classic = query_random_memes(
            source_type="classic",
            exclude_terms=seen_terms | cooled_classic | extra_excl,
            min_heat=60,
            limit=remaining + 4,
            db_path=db_path,
        )
        _add_from(rand_classic, cap=remaining, shuffle=False)

    # 6. Safety fallback for very small DBs where everything may be in cooldown
    if len(selected) < min(10, target_size):
        fallback = query_memes(limit=24, db_path=db_path)["items"]
        for m in fallback:
            if len(selected) >= min(12, target_size):
                break
            if m["term"] not in seen_terms:
                selected.append(m)
                seen_terms.add(m["term"])

    return selected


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
    meaning = str(raw.get("meaning") or "").strip()[:300]
    try:
        heat = max(50, min(100, int(raw.get("heat_score", 85))))
    except Exception:
        heat = 85

    rule_ut, rule_usable = classify_meme_usage(term, meaning, "trending")
    raw_ut = str(raw.get("usage_type") or "").strip().lower()
    # Hard rule guardrail: obvious news headlines / visual-only tags cannot be promoted to novel expression
    if rule_ut in ("news_event", "niche_media"):
        usage_type, novel_usable = rule_ut, False
    elif raw_ut in VALID_USAGE_TYPES:
        usage_type = raw_ut
        novel_usable = bool(raw.get("novel_usable", usage_type == "expression")) and (usage_type == "expression")
    else:
        usage_type, novel_usable = rule_ut, rule_usable

    return {
        "term": term[:80],
        "scene_tags": scene_tags[:3],
        "genre_tags": genre_tags[:3],
        "meaning": meaning,
        "example_dialogue": str(raw.get("example_dialogue") or "").strip()[:300],
        "source_type": "trending",
        "source_platform": str(raw.get("source_platform") or "热榜").strip()[:30],
        "usage_type": usage_type,
        "novel_usable": novel_usable,
        "heat_score": heat,
    }


def ai_reclassify_memes_batch(memes: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Strict batch audit with DeepSeek: purges dry reports/life-tips/hot-search headlines from novel_usable pool."""
    if not memes:
        return {}
    client, model = _get_client()
    by_id = {int(m["id"]): m for m in memes[:30] if m.get("id")}
    compact = [
        {
            "id": int(m["id"]),
            "term": m["term"],
            "meaning": str(m.get("meaning") or "")[:90],
            "source_type": m.get("source_type", "classic"),
        }
        for m in memes[:30]
        if m.get("id")
    ]
    sys_p = (
        "你是极其严苛的番茄网文热梗库审核总编。请逐条审核以下词条，把所有无趣报告、新闻热搜、消费吐槽、考试抱怨、生活防坑提醒彻底踢出网文池！返回 JSON 数组：\n"
        '[{"id": 1, "usage_type": "expression|news_event|niche_media", "novel_usable": true, '
        f'"scene_tags": {json.dumps(SCENE_TAGS[:2], ensure_ascii=False)}, "genre_tags": {json.dumps(GENRE_TAGS[:2], ensure_ascii=False)}}}]\n'
        f"可选 scene_tags：{json.dumps(SCENE_TAGS, ensure_ascii=False)}\n"
        f"可选 genre_tags：{json.dumps(GENRE_TAGS, ensure_ascii=False)}\n"
        "极严苛审核铁律（宁杀错不放过）：\n"
        "1. 只有真正短小有趣、有情绪张力/笑点、能无缝放进修仙/都市/悬疑/历史小说对话或内心OS的流行梗词（如：硬控三秒、水灵灵地、红温破防、草台班子、已老实求放过、那咋了），才允许标 expression + novel_usable=true。\n"
        "2. 凡是以下类型一律标 news_event + novel_usable=false：\n"
        "   - 新闻事件/热搜话题/明星品牌赛事/财报政策；\n"
        "   - 考试抱怨（如「国考图推难哭吧友」）、消费产品吐槽（如「开机广告协助关闭」）、生活提醒劝世（如「千万不要用纸巾包贵重物品」）；\n"
        "   - 无幽默感的平淡陈述句/报告体/问答体，或热榜来源且超过 7 个字的词条。\n"
        "3. 强依赖视频/BGM/表情包/饭圈的标 niche_media + novel_usable=false。"
    )
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": sys_p},
            {"role": "user", "content": json.dumps(compact, ensure_ascii=False)},
        ],
        temperature=0.15,
    )
    arr = _extract_json_array(resp.choices[0].message.content or "[]")
    out: Dict[int, Dict[str, Any]] = {}
    for item in arr:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = int(item["id"])
        orig = by_id.get(mid)
        if not orig:
            continue
        rule_ut, _rule_usable = classify_meme_usage(
            str(orig.get("term") or ""),
            str(orig.get("meaning") or ""),
            str(orig.get("source_type") or "classic"),
        )
        ut = str(item.get("usage_type") or "expression").strip().lower()
        if ut not in VALID_USAGE_TYPES:
            ut = "expression"
        # Hard rule veto: AI cannot promote rule-flagged news/report/media items into novel_usable
        if rule_ut in ("news_event", "niche_media"):
            ut = rule_ut
            usable = False
        else:
            usable = bool(item.get("novel_usable", ut == "expression")) and (ut == "expression")
        st = [t for t in (item.get("scene_tags") or []) if t in SCENE_TAGS][:3]
        gt = [t for t in (item.get("genre_tags") or []) if t in GENRE_TAGS][:3]
        patch: Dict[str, Any] = {"usage_type": ut, "novel_usable": usable}
        if st:
            patch["scene_tags"] = st
        if gt:
            patch["genre_tags"] = gt
        out[mid] = patch
    return out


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
    today = news_date or shanghai_today()
    news_topics = [t for t in topics if t.get("kind") in ("both", "news")] or topics
    lines = []
    for t in news_topics[:110]:
        url_part = f" ({t['url']})" if t.get("url") else ""
        lines.append(f"- [{t['platform']}] {t['title']}{url_part}")

    dedup_block = ""
    if recent_titles:
        shown = "\n".join(f"  * {title}" for title in recent_titles[:90])
        dedup_block = (
            "\n\n【近 4 天已入库旧闻清单（严格避重，禁止换标题重复输出）】\n"
            "以下事件最近 4 天（含今日早些时段和昨天）已经收录过。就算今天还在热榜上挂着、换了媒体或改了措辞，"
            "只要不是实质性的重大新进展/官方通报/反转，一律直接跳过！宁可少选或返回 [] 也绝不凑数：\n"
            f"{shown}\n"
        )

    user_prompt = (
        f"今天是 {today}。请从以下已初筛的新热榜中去重并挑选最多 14 条真正的今日全新事件（宁缺毋滥，不要重复旧闻）：{dedup_block}\n"
        "【本轮新抓取的多平台热榜】\n" + "\n".join(lines)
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


def get_runtime_account_profile(db_path: Optional[str] = None) -> Dict[str, str]:
    """Return custom account watermark & persona prompt configured by the user."""
    saved = get_all_app_settings(db_path=db_path)
    return {
        "account_watermark": (saved.get("account_watermark") or "").strip(),
        "account_persona": (saved.get("account_persona") or "").strip(),
    }


_AI_CLICHE_WORDS = (
    "总而言之", "综上所述", "值得注意的是", "不可否认", "让我们拭目以待",
    "引发网友热议", "掀起轩然大波", "双刃剑", "视觉盛宴",
)
_XHS_EXTREME_WORDS = ("全网第一", "世界第一", "绝对有效", "100%有效", "顶级神效", "国家级")


def evaluate_article_quality(article: Dict[str, Any]) -> Dict[str, Any]:
    """Fast deterministic pre-publish quality & compliance check (green / yellow light)."""
    title = str(article.get("title") or "").strip()
    content = str(article.get("content") or "").strip()
    platform = str(article.get("platform") or "xiaohongshu")
    max_title = PLATFORM_TITLE_LIMITS.get(platform, 30)
    issues: List[str] = []
    score = 100

    if len(title) > max_title:
        issues.append(f"标题超长（{len(title)}/{max_title}字）")
        score -= 18

    cliches = [w for w in _AI_CLICHE_WORDS if w in content]
    if cliches:
        issues.append(f"含 AI 套话：{'、'.join(cliches[:3])}")
        score -= min(25, len(cliches) * 10)

    if not has_ai_disclaimer(content):
        issues.append("末尾缺少 AI 辅助生成声明")
        score -= 15

    if platform == "xiaohongshu":
        bad_terms = [bad for bad, _ in XHS_SENSITIVE_REPLACEMENTS if bad in title]
        if bad_terms:
            issues.append(f"标题含小红书敏感词：{'、'.join(bad_terms[:3])}")
            score -= 25
        extremes = [w for w in _XHS_EXTREME_WORDS if w in content or w in title]
        if extremes:
            issues.append(f"含极限词风险：{'、'.join(extremes[:2])}")
            score -= 12
    elif platform == "wechat_pic":
        if re.search(r"(^|\n)#{1,3}\s|\*\*[^*]+\*\*", content):
            issues.append("贴图版正文混入了 Markdown 符号")
            score -= 15
        if len(content) > 1050:
            issues.append(f"贴图版正文超长（{len(content)}/1050字）")
            score -= 20

    score = max(0, score)
    level = "green" if (score >= 88 and not issues) else "yellow"
    return {"level": level, "score": score, "issues": issues}


def generate_human_article(
    news_items: List[Dict[str, Any]],
    meme_items: List[Dict[str, Any]],
    platform: str = "xiaohongshu",
    style: str = "casual_roast",
    extra_instruction: str = "",
) -> Dict[str, Any]:
    """Combine selected daily news (with optional body excerpts) + meme library into a human-sounding social post."""
    if not news_items and not meme_items:
        raise ValueError("请至少勾选 1 条新闻或 1 条热梗，再让 AI 整合写稿。")

    p_guide = PLATFORM_GUIDE.get(platform, PLATFORM_GUIDE["xiaohongshu"])
    s_guide = STYLE_GUIDE.get(style, STYLE_GUIDE["casual_roast"])
    profile = get_runtime_account_profile()
    persona_block = (
        f"\n【博主专属人设与风格口头禅（务必自然贴合）】\n{profile['account_persona']}\n"
        if profile["account_persona"]
        else ""
    )

    system_prompt = f"""你是一个粉丝百万、活人感极强的中文互联网冲浪博主。你的核心本事是：把当天的热点新闻和网络热梗自然揉在一起，写出**完全看不出 AI 痕迹、让人忍不住点赞转发**的爆款社媒内容。

【去 AI 味铁律（必须严格遵守）】
1. **禁用 AI 八股词**：严禁出现“总而言之、综上所述、值得注意的是、不可否认、让我们拭目以待、引发网友热议、掀起轩然大波、双刃剑、无疑、赋能（除非拿来反讽）、是一场视觉盛宴”等一眼 AI 的书面套话。
2. **拒绝机械排比**：不要每段都用“首先/其次/最后”或千篇一律的“不仅是……更是……”句式；句子长短交错，像真人在聊天或发帖。
3. **克制精准玩梗**：我会给你一批热梗库素材（含今日新梗与经典神梗），请你**只挑 3~6 个最贴合新闻语境的梗**，无缝嵌进吐槽和转折里，做到“会心一笑”，绝不生硬堆砌。
4. **有态度、有事实**：优先依据素材中的「原文核心细节」写具体事实与反转点，**严禁凭空编造未提及的数据或人物**；每个热点讲清核心事实后，紧接着给一句带情绪的真人吐槽或神联想。

{p_guide}
{s_guide}{persona_block}

请只输出一个合法 JSON 对象（不要任何 Markdown 外多余解释），格式如下：
{{
  "title": "最推荐的爆款主标题",
  "alt_titles": ["备选标题1", "备选标题2", "备选标题3"],
  "content": "可直接发布的完整正文（保留合适换行，务必满足上面要求的字数！）",
  "tags": ["话题标签1", "话题标签2", "话题标签3", "话题标签4", "话题标签5"],
  "cover_prompt": "给 AI 文生图用的英文或中文画面描述（若启用AI生图将用此提示词生成配图）",
  "used_meme_terms": ["实际自然融进正文的热梗词1", "热梗词2"],
  "pinned_comments": [
    "作者置顶首评1（二选一站队投票型，低门槛引路人扣1/扣2盖楼，40~75字）",
    "作者置顶首评2（补刀共鸣/轻吐槽提问型，像博主发完贴自己抢沙发聊一句，40~75字）",
    "作者置顶首评3（轻玩梗接话型，顺手抖一个包袱引评论区接梗，35~65字）"
  ],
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
说明：slides 请务必生成 **3~4 张**精华配图卡片内容，每张卡片给足 **3 条**具体看点，系统将用它们自动渲染成高颜值社媒配图；pinned_comments 请务必生成 **3 条**可直接发在评论区置顶的作者首评。
"""

    today = shanghai_today()
    blocks: List[str] = [f"日期：{today}"]
    if news_items:
        blocks.append("【今日精选新闻素材】")
        for idx, n in enumerate(news_items, 1):
            body_line = f"\n   - 原文核心细节：{n['body_excerpt']}" if n.get("body_excerpt") else ""
            blocks.append(
                f"{idx}. [{n.get('category', '热点')}] {n.get('title', '')}\n"
                f"   - 发生了啥：{n.get('summary', '')}\n"
                f"   - 切入角度：{n.get('angle', '')}{body_line}"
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
    raw_alt_titles = [str(t).strip() for t in (obj.get("alt_titles") or []) if str(t).strip()]
    used_memes = [str(t).strip() for t in (obj.get("used_meme_terms") or []) if str(t).strip()]
    pinned_comments = [str(c).strip() for c in (obj.get("pinned_comments") or []) if str(c).strip()][:3]
    slides = [s for s in (obj.get("slides") or []) if isinstance(s, dict) and s.get("headline")][:5]
    raw_title = str(obj.get("title") or f"{today} 今日热点速览").strip()
    body_content = str(obj.get("content") or "").strip()

    if platform == "xiaohongshu":
        # Strictly sanitize sensitive/violent wording on title, alt_titles, tags, comments & cover/slide cards
        raw_title = sanitize_xhs_text(raw_title)
        raw_alt_titles = [sanitize_xhs_text(t) for t in raw_alt_titles]
        tags = [sanitize_xhs_text(t) for t in tags]
        pinned_comments = [sanitize_xhs_text(c) for c in pinned_comments]
        slides = _sanitize_xhs_slides(slides)
    elif platform == "wechat_pic":
        # Enforce 100% clean plain text for WeChat picture / XiaoLvShu posts
        body_content = _strip_markdown_to_plain_text(body_content)

    alt_titles = [clamp_title(t, platform) for t in raw_alt_titles]
    if platform == "wechat_pic":
        body_content = clamp_wechat_pic_content(body_content, max_total_chars=WECHAT_PIC_MAX_CHARS)
    else:
        body_content = ensure_ai_disclaimer(body_content)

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
        "pinned_comments": pinned_comments,
        "status": "draft",
    }
