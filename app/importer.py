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
            "heat_score": int(raw.get("heat_score", 75)),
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
                                entry_copy["heat_score"] = 84 if era == "2021-2026" else (78 if era == "2016-2020" else 74)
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
                "heat_score": 74,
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


def import_all_github_bases(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Full import from all three classic GitHub repositories in one shot."""
    r1 = import_bilibili_atlas_from_github(limit=0, db_path=db_path)
    r2 = import_chime_from_github(limit=0, db_path=db_path)
    r3 = import_ali_words_from_github(limit=0, db_path=db_path)
    total_created = r1.get("created", 0) + r2.get("created", 0) + r3.get("created", 0)
    total_updated = r1.get("updated", 0) + r2.get("updated", 0) + r3.get("updated", 0)
    any_ok = any(r.get("ok") for r in (r1, r2, r3))
    summary = f"一键全量导入完成：共新增 {total_created} 条，更新 {total_updated} 条"
    details = "\n".join([r1.get("summary", ""), r2.get("summary", ""), r3.get("summary", "")])
    add_task_log("import_all", "success" if any_ok else "failed", summary, details=details, db_path=db_path)
    return {
        "ok": any_ok,
        "summary": summary,
        "created": total_created,
        "updated": total_updated,
        "parts": {"bilibili": r1, "chime": r2, "ali_words": r3},
    }
