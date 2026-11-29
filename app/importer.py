"""Import classic open-source meme datasets from GitHub:
1. yuboxie/chime (Chinese internet meme dataset)
2. ranzevor/BilibiliMemeAtlas (Bilibili / ACG / Danmaku meme atlas)
3. justjavac/ali-words (Chinese tech / corporate jargon)
"""

import re
from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.db import add_task_log, upsert_meme

# 1. https://github.com/yuboxie/chime
CHIME_RAW_CANDIDATES = [
    "https://raw.githubusercontent.com/yuboxie/chime/main/data/chime_full.json",
    "https://raw.githubusercontent.com/yuboxie/chime/master/data/chime_full.json",
    "https://ghfast.top/https://raw.githubusercontent.com/yuboxie/chime/main/data/chime_full.json",
]

# 2. https://github.com/ranzevor/BilibiliMemeAtlas
BILI_RAW_TEMPLATES = [
    "https://raw.githubusercontent.com/ranzevor/BilibiliMemeAtlas/main/references/{era}.json",
    "https://ghfast.top/https://raw.githubusercontent.com/ranzevor/BilibiliMemeAtlas/main/references/{era}.json",
]

# 3. https://github.com/justjavac/ali-words
ALI_RAW_CANDIDATES = [
    "https://raw.githubusercontent.com/justjavac/ali-words/master/mod.ts",
    "https://raw.githubusercontent.com/justjavac/ali-words/main/mod.ts",
    "https://ghfast.top/https://raw.githubusercontent.com/justjavac/ali-words/master/mod.ts",
]

CHIME_TYPE_TO_SCENE = {
    "谐音": ["谐音玩梗", "吐槽无语"],
    "缩写": ["谐音玩梗", "吐槽无语"],
    "引用": ["中二热血", "吐槽无语"],
    "修辞": ["阴阳怪气", "吐槽无语"],
    "现象": ["社畜发疯", "吐槽无语"],
    "俗语": ["摆烂自嘲", "吐槽无语"],
}

BILI_CAT_TO_SCENE = {
    "acg": ["中二热血", "吐槽无语"],
    "danmu": ["吐槽无语", "震惊反转"],
    "guichu": ["谐音玩梗", "社畜发疯"],
    "game": ["装逼打脸", "吐槽无语"],
    "live": ["阴阳怪气", "吐槽无语"],
    "community": ["吐槽无语", "摆烂自嘲"],
    "cross": ["吐槽无语", "震惊反转"],
}


def _extract_example(raw: Dict[str, Any]) -> str:
    ex = raw.get("example_dialogue") or raw.get("example")
    if isinstance(ex, str) and ex.strip():
        return ex.strip()
    usage = raw.get("usage")
    if isinstance(usage, dict) and isinstance(usage.get("example"), str) and usage["example"].strip():
        return usage["example"].strip()
    examples = raw.get("examples")
    if isinstance(examples, list):
        for item in examples:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def import_custom_items(
    items: List[Dict[str, Any]],
    source_platform: str = "import",
    skip_offensive: bool = True,
    db_path: Optional[str] = None,
) -> Tuple[int, int]:
    """Import a list of meme dicts (supports CHIME, BilibiliMemeAtlas, and native schemas)."""
    created = 0
    updated = 0
    for raw in items:
        if not isinstance(raw, dict):
            continue
        if skip_offensive and (raw.get("profanity") is True or raw.get("offense") is True):
            continue
        term = str(raw.get("term") or raw.get("meme") or raw.get("title") or "").strip()
        if not term:
            continue

        meaning = str(raw.get("meaning") or raw.get("explanation") or raw.get("desc") or "").strip()
        origin_raw = raw.get("origin")
        if isinstance(origin_raw, dict):
            origin = str(origin_raw.get("summary") or "").strip()
        else:
            origin = str(origin_raw or "").strip()
        if origin and len(meaning) < 200:
            meaning = f"{meaning}（出处：{origin}）" if meaning else f"出处：{origin}"

        example = _extract_example(raw)
        type_cn = str(raw.get("type_cn") or "").strip()
        scene_tags = raw.get("scene_tags") or CHIME_TYPE_TO_SCENE.get(type_cn) or ["吐槽无语"]

        payload = {
            "term": term[:80],
            "scene_tags": scene_tags,
            "genre_tags": raw.get("genre_tags") or ["全题材通用"],
            "meaning": meaning[:300],
            "example_dialogue": example[:300],
            "source_type": raw.get("source_type") or "classic",
            "source_platform": raw.get("source_platform") or source_platform,
            "usage_type": raw.get("usage_type"),
            "novel_usable": raw.get("novel_usable"),
            "era": raw.get("era") or (origin_raw.get("date") if isinstance(origin_raw, dict) else ""),
            "origin_year": int(raw.get("origin_year") or 0),
            "created_at": str(raw.get("updated_at") or raw.get("created_at") or ""),
            "heat_score": int(raw.get("heat_score", 88)),
            "is_pinned": bool(raw.get("is_pinned", False)),
        }
        _, is_new = upsert_meme(payload, db_path=db_path)
        if is_new:
            created += 1
        else:
            updated += 1
    return created, updated


def import_chime_from_github(limit: int = 0, db_path: Optional[str] = None) -> Dict[str, Any]:
    """Fetch yuboxie/chime (data/chime_full.json) from GitHub and import into classic base. limit=0 means full."""
    last_err = ""
    raw_data = None
    used_url = ""
    with httpx.Client(timeout=35.0, follow_redirects=True) as client:
        for url in CHIME_RAW_CANDIDATES:
            try:
                r = client.get(url)
                if r.status_code == 200:
                    raw_data = r.json()
                    used_url = url
                    break
                last_err = f"HTTP {r.status_code} ({url})"
            except Exception as e:
                last_err = f"{url}: {e}"

    if raw_data is None:
        summary = f"拉取 yuboxie/chime 失败（可能服务器无法直连 GitHub）：{last_err}"
        add_task_log("import_chime", "failed", summary, db_path=db_path)
        return {"ok": False, "summary": summary, "created": 0, "updated": 0}

    records = raw_data if isinstance(raw_data, list) else list(raw_data.values())
    target_records = records[:limit] if limit > 0 else records
    created, updated = import_custom_items(
        target_records,
        source_platform="github:yuboxie/chime",
        skip_offensive=True,
        db_path=db_path,
    )
    summary = f"成功导入 GitHub yuboxie/chime 经典热梗：新增 {created} 条，更新 {updated} 条"
    add_task_log("import_chime", "success", summary, details=f"数据源：{used_url}", db_path=db_path)
    return {"ok": True, "summary": summary, "created": created, "updated": updated}


def import_bilibili_atlas_from_github(
    eras: Optional[List[str]] = None,
    limit: int = 0,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch ranzevor/BilibiliMemeAtlas JSON shards and import verified B站/二次元 memes. limit=0 means full."""
    target_eras = eras or ["2021-2026", "2016-2020", "2009-2015"]
    collected: List[Dict[str, Any]] = []
    errors: List[str] = []
    used_urls: List[str] = []

    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        for era in target_eras:
            loaded = False
            for tpl in BILI_RAW_TEMPLATES:
                url = tpl.format(era=era)
                try:
                    r = client.get(url)
                    if r.status_code == 200:
                        data = r.json()
                        if isinstance(data, list):
                            for entry in data:
                                if not isinstance(entry, dict):
                                    continue
                                if entry.get("evidence_status") == "candidate":
                                    continue
                                cat = str(entry.get("category") or "community").lower()
                                entry_copy = dict(entry)
                                entry_copy["scene_tags"] = BILI_CAT_TO_SCENE.get(cat, ["吐槽无语"])
                                entry_copy["genre_tags"] = ["全题材通用", "校园二次元"]
                                entry_copy["era"] = era
                                # Uniform base heat (88) so time-decay cleanly ranks 2021-2026 > 2016-2020 > 2009-2015
                                entry_copy["heat_score"] = 88
                                collected.append(entry_copy)
                            used_urls.append(url)
                            loaded = True
                            break
                except Exception as e:
                    errors.append(f"{url}: {e}")
            if not loaded:
                errors.append(f"未能加载分片 {era}")

    if not collected:
        summary = f"拉取 BilibiliMemeAtlas 失败：{'; '.join(errors[:2])}"
        add_task_log("import_bilibili", "failed", summary, details="\n".join(errors), db_path=db_path)
        return {"ok": False, "summary": summary, "created": 0, "updated": 0}

    target_records = collected[:limit] if limit > 0 else collected
    created, updated = import_custom_items(
        target_records,
        source_platform="github:BilibiliMemeAtlas",
        skip_offensive=True,
        db_path=db_path,
    )
    summary = f"成功导入 BilibiliMemeAtlas（B站/二次元热梗）：新增 {created} 条，更新 {updated} 条"
    add_task_log("import_bilibili", "success", summary, details="\n".join(used_urls), db_path=db_path)
    return {"ok": True, "summary": summary, "created": created, "updated": updated}


def import_ali_words_from_github(limit: int = 0, db_path: Optional[str] = None) -> Dict[str, Any]:
    """Fetch justjavac/ali-words (mod.ts) and import classic tech/corporate jargon. limit=0 means full."""
    last_err = ""
    raw_text = None
    used_url = ""
    with httpx.Client(timeout=25.0, follow_redirects=True) as client:
        for url in ALI_RAW_CANDIDATES:
            try:
                r = client.get(url)
                if r.status_code == 200 and "words" in r.text:
                    raw_text = r.text
                    used_url = url
                    break
                last_err = f"HTTP {r.status_code} ({url})"
            except Exception as e:
                last_err = f"{url}: {e}"

    if not raw_text:
        summary = f"拉取 justjavac/ali-words 失败：{last_err}"
        add_task_log("import_ali_words", "failed", summary, db_path=db_path)
        return {"ok": False, "summary": summary, "created": 0, "updated": 0}

    raw_words = re.findall(r'"([^"\n]{2,16})"', raw_text)
    seen = set()
    records: List[Dict[str, Any]] = []
    for w in raw_words:
        w = w.strip()
        if not w or w in seen or re.match(r"^[A-Za-z0-9_./-]+$", w):
            continue
        seen.add(w)
        records.append(
            {
                "term": w,
                "scene_tags": ["大厂黑话", "阴阳怪气"],
                "genre_tags": ["都市职场", "修仙玄幻", "全题材通用"],
                "meaning": f"互联网大厂高频黑话「{w}」：放进都市职场可讽刺汇报画饼，放进修仙/末世/古风可制造强烈反差笑点。",
                "example_dialogue": f"别光画饼了，先把这事儿的「{w}」路径给我对齐一下，今晚必须看到结果！",
                "source_type": "classic",
                "source_platform": "github:justjavac/ali-words",
                "origin_year": 2021,
                "heat_score": 86,
            }
        )

    target_records = records[:limit] if limit > 0 else records
    created, updated = import_custom_items(
        target_records,
        source_platform="github:justjavac/ali-words",
        skip_offensive=False,
        db_path=db_path,
    )
    summary = f"成功导入 justjavac/ali-words（大厂黑话）：新增 {created} 条，更新 {updated} 条"
    add_task_log("import_ali_words", "success", summary, details=f"数据源：{used_url}", db_path=db_path)
    return {"ok": True, "summary": summary, "created": created, "updated": updated}


CNMEME_PUBLIC_API = "https://cnmeme.wiki/api/v1/public/memes"
_CNMEME_TEXT_TAGS = {"文字梗", "谐音梗", "口头禅", "网络用语", "弹幕文化", "成语新解", "流行语", "俗语"}
_CNMEME_MEDIA_ONLY_TAGS = {"短视频梗", "鬼畜", "表情包", "舞蹈梗", "BGM梗", "音乐梗", "视频梗"}
_CNMEME_TAG_TO_SCENE = {
    "谐音梗": "谐音玩梗",
    "弹幕文化": "弹幕刷屏",
    "嘲讽": "阴阳怪气",
    "反讽": "阴阳怪气",
    "职场": "社畜发疯",
    "打工人": "社畜发疯",
    "摆烂": "摆烂自嘲",
    "自嘲": "摆烂自嘲",
    "恐怖": "细思极恐",
    "怪谈": "细思极恐",
    "恋爱": "恋爱吃瓜",
    "吃瓜": "恋爱吃瓜",
    "热血": "中二热血",
    "反转": "震惊反转",
}


def import_cnmeme_wiki(pages: int = 10, limit: int = 0, db_path: Optional[str] = None) -> Dict[str, Any]:
    """Fetch latest community-curated memes from cnmeme.wiki (public API powering thawline/dsh-memewiki)."""
    max_pages = max(1, min(40, int(pages or 10)))
    collected: List[Dict[str, Any]] = []
    errors: List[str] = []

    with httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": "MemeKB/1.0"}) as client:
        for page in range(1, max_pages + 1):
            try:
                r = client.get(CNMEME_PUBLIC_API, params={"page": page, "limit": 30})
                if r.status_code != 200:
                    errors.append(f"page {page}: HTTP {r.status_code}")
                    break
                data = r.json()
                items = data.get("items") or []
                if not items:
                    break
                for it in items:
                    title = str(it.get("title") or "").strip()
                    if not title or len(title) > 14:
                        continue
                    summary_txt = re.sub(r"\s+", " ", str(it.get("summary") or "")).strip()
                    tags = [str(t).strip() for t in (it.get("tags") or []) if str(t).strip()]
                    tags_set = set(tags)
                    scenes: List[str] = []
                    for tg in tags:
                        mapped = _CNMEME_TAG_TO_SCENE.get(tg)
                        if mapped and mapped not in scenes:
                            scenes.append(mapped)
                    if not scenes:
                        scenes = ["吐槽无语"]
                    # Pure video/BGM/meme-image entries without text-meme tags are flagged niche_media
                    is_media_only = bool(tags_set & _CNMEME_MEDIA_ONLY_TAGS) and not bool(tags_set & _CNMEME_TEXT_TAGS)
                    collected.append(
                        {
                            "term": title,
                            "meaning": summary_txt[:300],
                            "scene_tags": scenes[:3],
                            "genre_tags": ["全题材通用"],
                            "source_type": "classic",
                            "source_platform": "cnmeme.wiki",
                            "usage_type": "niche_media" if is_media_only else None,
                            "novel_usable": False if is_media_only else None,
                            "updated_at": str(it.get("updated_at") or ""),
                            "heat_score": 90,
                        }
                    )
            except Exception as e:
                errors.append(f"page {page}: {e}")
                break

    if not collected:
        summary = f"拉取 cnmeme.wiki 梗维基失败：{'; '.join(errors[:2]) or '无数据'}"
        add_task_log("import_cnmeme", "failed", summary, details="\n".join(errors), db_path=db_path)
        return {"ok": False, "summary": summary, "created": 0, "updated": 0}

    target_records = collected[:limit] if limit > 0 else collected
    created, updated = import_custom_items(
        target_records,
        source_platform="cnmeme.wiki",
        skip_offensive=True,
        db_path=db_path,
    )
    summary = f"成功同步 cnmeme.wiki 梗维基最新词库：新增 {created} 条，更新 {updated} 条（已按年代自动折算热度）"
    add_task_log("import_cnmeme", "success", summary, details=f"拉取 {len(target_records)} 条", db_path=db_path)
    return {"ok": True, "summary": summary, "created": created, "updated": updated}


def import_all_github_bases(
    include_archived: bool = False,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Sync the 2 actively updated classic meme sources (cnmeme.wiki + BilibiliMemeAtlas) by default.
    Pass include_archived=True to also pull archived CHIME + ali-words snapshots."""
    r_cn = import_cnmeme_wiki(pages=10, limit=0, db_path=db_path)
    r_bili = import_bilibili_atlas_from_github(limit=0, db_path=db_path)
    parts: Dict[str, Any] = {"cnmeme": r_cn, "bilibili": r_bili}
    runs = [r_cn, r_bili]
    if include_archived:
        r_chime = import_chime_from_github(limit=0, db_path=db_path)
        r_ali = import_ali_words_from_github(limit=0, db_path=db_path)
        parts["chime"] = r_chime
        parts["ali_words"] = r_ali
        runs.extend([r_chime, r_ali])

    total_created = sum(r.get("created", 0) for r in runs)
    total_updated = sum(r.get("updated", 0) for r in runs)
    any_ok = any(r.get("ok") for r in runs)
    scope_label = "全量四大底库" if include_archived else "两大活水底库（梗维基 + B站图鉴）"
    summary = f"一键同步{scope_label}完成：共新增 {total_created} 条，更新 {total_updated} 条"
    details = "\n".join([r.get("summary", "") for r in runs])
    add_task_log("import_all", "success" if any_ok else "failed", summary, details=details, db_path=db_path)
    return {
        "ok": any_ok,
        "summary": summary,
        "created": total_created,
        "updated": total_updated,
        "parts": parts,
    }
