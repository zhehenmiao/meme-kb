import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import (
    DATA_DIR,
    VALID_USAGE_TYPES,
    clamp_wechat_pic_content,
    classify_meme_usage,
    compute_time_decayed_heat,
    ensure_ai_disclaimer,
    infer_meme_origin_year,
    settings,
)
from app.dedup import (
    is_duplicate_news,
    normalize_title,
    normalize_url,
    shanghai_date_offset,
    shanghai_now,
    shanghai_today,
)


def now_iso() -> str:
    """Return current Beijing time (Asia/Shanghai, UTC+8) formatted as YYYY-MM-DD HH:MM:SS."""
    return shanghai_now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def get_conn(db_path: Optional[str] = None):
    conn = sqlite3.connect(db_path or settings.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[str] = None) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                term TEXT NOT NULL UNIQUE,
                scene_tags TEXT NOT NULL DEFAULT '[]',
                genre_tags TEXT NOT NULL DEFAULT '["全题材通用"]',
                meaning TEXT NOT NULL DEFAULT '',
                example_dialogue TEXT NOT NULL DEFAULT '',
                study_note TEXT NOT NULL DEFAULT '',
                tone_flag TEXT NOT NULL DEFAULT 'clean',
                match_pattern TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'classic',
                source_platform TEXT NOT NULL DEFAULT 'manual',
                usage_type TEXT NOT NULL DEFAULT 'expression',
                novel_usable INTEGER NOT NULL DEFAULT 1,
                usage_locked INTEGER NOT NULL DEFAULT 0,
                origin_year INTEGER NOT NULL DEFAULT 0,
                heat_score INTEGER NOT NULL DEFAULT 80,
                is_pinned INTEGER NOT NULL DEFAULT 0,
                is_blocked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memes_fts USING fts5(
                term,
                scene_tags,
                genre_tags,
                meaning,
                example_dialogue,
                content='memes',
                content_rowid='id',
                tokenize='unicode61'
            );

            CREATE TRIGGER IF NOT EXISTS memes_ai AFTER INSERT ON memes BEGIN
                INSERT INTO memes_fts(rowid, term, scene_tags, genre_tags, meaning, example_dialogue)
                VALUES (new.id, new.term, new.scene_tags, new.genre_tags, new.meaning, new.example_dialogue);
            END;

            CREATE TRIGGER IF NOT EXISTS memes_ad AFTER DELETE ON memes BEGIN
                INSERT INTO memes_fts(memes_fts, rowid, term, scene_tags, genre_tags, meaning, example_dialogue)
                VALUES ('delete', old.id, old.term, old.scene_tags, old.genre_tags, old.meaning, old.example_dialogue);
            END;

            CREATE TRIGGER IF NOT EXISTS memes_au AFTER UPDATE ON memes BEGIN
                INSERT INTO memes_fts(memes_fts, rowid, term, scene_tags, genre_tags, meaning, example_dialogue)
                VALUES ('delete', old.id, old.term, old.scene_tags, old.genre_tags, old.meaning, old.example_dialogue);
                INSERT INTO memes_fts(rowid, term, scene_tags, genre_tags, meaning, example_dialogue)
                VALUES (new.id, new.term, new.scene_tags, new.genre_tags, new.meaning, new.example_dialogue);
            END;

            CREATE TABLE IF NOT EXISTS task_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_name TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                angle TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '社会热点',
                source_platform TEXT NOT NULL DEFAULT '热榜',
                source_url TEXT NOT NULL DEFAULT '',
                heat_score INTEGER NOT NULL DEFAULT 80,
                news_date TEXT NOT NULL,
                is_selected INTEGER NOT NULL DEFAULT 0,
                is_used INTEGER NOT NULL DEFAULT 0,
                is_archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(title, news_date)
            );

            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_date TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'xiaohongshu',
                style TEXT NOT NULL DEFAULT 'casual_roast',
                title TEXT NOT NULL,
                alt_titles TEXT NOT NULL DEFAULT '[]',
                content TEXT NOT NULL DEFAULT '',
                html_content TEXT NOT NULL DEFAULT '',
                theme TEXT NOT NULL DEFAULT 'ba_sky',
                tags TEXT NOT NULL DEFAULT '[]',
                cover_prompt TEXT NOT NULL DEFAULT '',
                images TEXT NOT NULL DEFAULT '[]',
                slides TEXT NOT NULL DEFAULT '[]',
                used_news_ids TEXT NOT NULL DEFAULT '[]',
                used_meme_terms TEXT NOT NULL DEFAULT '[]',
                pinned_comments TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'draft',
                published_at TEXT NOT NULL DEFAULT '',
                published_url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS seen_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                norm_title TEXT NOT NULL,
                raw_title TEXT NOT NULL DEFAULT '',
                norm_url TEXT NOT NULL DEFAULT '',
                platform_id TEXT NOT NULL DEFAULT '',
                seen_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_memes_source_type ON memes(source_type);
            CREATE INDEX IF NOT EXISTS idx_memes_heat ON memes(heat_score DESC);
            CREATE INDEX IF NOT EXISTS idx_memes_blocked ON memes(is_blocked);
            CREATE INDEX IF NOT EXISTS idx_news_date ON daily_news(news_date DESC, heat_score DESC);
            CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status, id DESC);
            CREATE INDEX IF NOT EXISTS idx_seen_topics_date ON seen_topics(seen_date DESC);
            CREATE INDEX IF NOT EXISTS idx_seen_topics_norm_title ON seen_topics(norm_title);
            """
        )
        # Safe online migration for existing DBs upgrading from v2.0 -> v2.2
        cols = {r[1] for r in conn.execute("PRAGMA table_info(articles)").fetchall()}
        if "images" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")
        if "slides" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN slides TEXT NOT NULL DEFAULT '[]'")
        if "html_content" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN html_content TEXT NOT NULL DEFAULT ''")
        if "theme" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN theme TEXT NOT NULL DEFAULT 'ba_sky'")
        if "pinned_comments" not in cols:
            conn.execute("ALTER TABLE articles ADD COLUMN pinned_comments TEXT NOT NULL DEFAULT '[]'")
        news_cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_news)").fetchall()}
        if "is_used" not in news_cols:
            conn.execute("ALTER TABLE daily_news ADD COLUMN is_used INTEGER NOT NULL DEFAULT 0")
        if "is_archived" not in news_cols:
            conn.execute("ALTER TABLE daily_news ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")
        meme_cols = {r[1] for r in conn.execute("PRAGMA table_info(memes)").fetchall()}
        migrated_usage = False
        if "usage_type" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN usage_type TEXT NOT NULL DEFAULT 'expression'")
            migrated_usage = True
        if "novel_usable" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN novel_usable INTEGER NOT NULL DEFAULT 1")
            migrated_usage = True
        if "usage_locked" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN usage_locked INTEGER NOT NULL DEFAULT 0")
        if "origin_year" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN origin_year INTEGER NOT NULL DEFAULT 0")
        if "study_note" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN study_note TEXT NOT NULL DEFAULT ''")
        if "tone_flag" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN tone_flag TEXT NOT NULL DEFAULT 'clean'")
        if "match_pattern" not in meme_cols:
            conn.execute("ALTER TABLE memes ADD COLUMN match_pattern TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memes_novel_usable ON memes(novel_usable, usage_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memes_origin_year ON memes(origin_year DESC, heat_score DESC)")
        strict_v2 = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'strict_usage_reclassify_v2'"
        ).fetchone()
        if migrated_usage or not strict_v2:
            _reclassify_memes_by_rules_in_conn(conn)
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES ('strict_usage_reclassify_v2', '1', ?) "
                "ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at",
                (now_iso(),),
            )
        decay_v1 = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'origin_year_heat_decay_v1'"
        ).fetchone()
        if not decay_v1:
            _refresh_origin_year_and_heat_in_conn(conn)
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES ('origin_year_heat_decay_v1', '1', ?) "
                "ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at",
                (now_iso(),),
            )
        # One-time migration: convert legacy UTC task_logs timestamps to Asia/Shanghai (+8h)
        tz_migrated = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'migrated_logs_tz_v1'"
        ).fetchone()
        if not tz_migrated:
            conn.execute("UPDATE task_logs SET created_at = datetime(created_at, '+8 hours')")
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES ('migrated_logs_tz_v1', '1', ?)",
                (now_iso(),),
            )


def _reclassify_memes_by_rules_in_conn(
    conn: sqlite3.Connection, only_trending: bool = False, include_locked: bool = False
) -> Dict[str, int]:
    sql = "SELECT id, term, meaning, source_type, usage_type, novel_usable, usage_locked FROM memes"
    params: List[Any] = []
    if only_trending:
        sql += " WHERE source_type = ?"
        params.append("trending")
    rows = conn.execute(sql, params).fetchall()
    counts = {
        "scanned": len(rows),
        "updated": 0,
        "skipped_locked": 0,
        "expression": 0,
        "news_event": 0,
        "niche_media": 0,
    }
    ts = now_iso()
    for r in rows:
        if not include_locked and int(r["usage_locked"] or 0) == 1:
            counts["skipped_locked"] += 1
            cur_ut = str(r["usage_type"] or "expression")
            counts[cur_ut] = counts.get(cur_ut, 0) + 1
            continue
        usage_type, novel_usable = classify_meme_usage(
            str(r["term"] or ""),
            str(r["meaning"] or ""),
            str(r["source_type"] or "classic"),
        )
        counts[usage_type] = counts.get(usage_type, 0) + 1
        usable_int = 1 if novel_usable else 0
        if r["usage_type"] != usage_type or int(r["novel_usable"]) != usable_int:
            conn.execute(
                "UPDATE memes SET usage_type = ?, novel_usable = ?, updated_at = ? WHERE id = ?",
                (usage_type, usable_int, ts, r["id"]),
            )
            counts["updated"] += 1
    return counts


def _refresh_origin_year_and_heat_in_conn(conn: sqlite3.Connection) -> int:
    """Backfill origin_year and apply progressive time decay to heat_score (older memes -> lower heat)."""
    cur_y = shanghai_now().year
    rows = conn.execute(
        "SELECT id, term, meaning, source_platform, created_at, origin_year, heat_score, is_pinned FROM memes"
    ).fetchall()
    updated = 0
    for r in rows:
        cur_origin = int(r["origin_year"] or 0)
        inferred_y = cur_origin if 2005 <= cur_origin <= cur_y else infer_meme_origin_year(
            str(r["term"] or ""),
            str(r["meaning"] or ""),
            str(r["source_platform"] or ""),
            created_at=str(r["created_at"] or ""),
            current_year=cur_y,
        )
        base_heat = int(r["heat_score"] or 80)
        if r["is_pinned"]:
            new_heat = base_heat
        else:
            sp = str(r["source_platform"] or "").lower()
            if cur_origin == 0 and any(k in sp for k in ("github:", "seed", "cnmeme.wiki")):
                base_heat = max(base_heat, 88)
            new_heat = compute_time_decayed_heat(base_heat, inferred_y, current_year=cur_y)
        if cur_origin != inferred_y or int(r["heat_score"] or 0) != new_heat:
            conn.execute(
                "UPDATE memes SET origin_year = ?, heat_score = ? WHERE id = ?",
                (inferred_y, new_heat, r["id"]),
            )
            updated += 1
    return updated


def reclassify_memes_by_rules(
    only_trending: bool = False, include_locked: bool = False, db_path: Optional[str] = None
) -> Dict[str, int]:
    """Re-classify existing memes into expression / news_event / niche_media using deterministic rules."""
    with get_conn(db_path) as conn:
        res = _reclassify_memes_by_rules_in_conn(
            conn, only_trending=only_trending, include_locked=include_locked
        )
        res["heat_decayed"] = _refresh_origin_year_and_heat_in_conn(conn)
        return res


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for key in ("scene_tags", "genre_tags"):
        try:
            d[key] = json.loads(d[key]) if isinstance(d[key], str) else d[key]
        except Exception:
            d[key] = []
    d["is_pinned"] = bool(d["is_pinned"])
    d["is_blocked"] = bool(d["is_blocked"])
    d["usage_type"] = d.get("usage_type") or "expression"
    d["novel_usable"] = bool(d.get("novel_usable", 1))
    d["usage_locked"] = bool(d.get("usage_locked", 0))
    d["origin_year"] = int(d.get("origin_year") or 0)
    d["study_note"] = str(d.get("study_note") or "")
    tf = str(d.get("tone_flag") or "clean").strip().lower()
    d["tone_flag"] = "caution" if tf == "caution" else "clean"
    d["match_pattern"] = str(d.get("match_pattern") or "")
    return d


def upsert_meme(data: Dict[str, Any], db_path: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    """Insert or update a meme by unique term. Returns (meme_dict, created_bool)."""
    term = data["term"].strip()
    scene_tags = json.dumps(data.get("scene_tags") or ["吐槽无语"], ensure_ascii=False)
    genre_tags = json.dumps(data.get("genre_tags") or ["全题材通用"], ensure_ascii=False)
    meaning = (data.get("meaning") or "").strip()
    example_dialogue = (data.get("example_dialogue") or "").strip()
    source_type = data.get("source_type") or "classic"
    source_platform = data.get("source_platform") or "manual"
    inferred_usage, inferred_usable = classify_meme_usage(term, meaning, source_type)
    raw_usage = str(data.get("usage_type") or "").strip()
    if raw_usage in VALID_USAGE_TYPES:
        usage_type = raw_usage
        if data.get("novel_usable") is not None:
            novel_usable = 1 if data.get("novel_usable") else 0
        else:
            novel_usable = 1 if usage_type == "expression" else 0
    else:
        usage_type = inferred_usage
        if data.get("novel_usable") is not None:
            novel_usable = 1 if data.get("novel_usable") else 0
        else:
            novel_usable = 1 if inferred_usable else 0
    cur_y = shanghai_now().year
    raw_origin_year = int(data.get("origin_year") or 0)
    origin_year = (
        raw_origin_year
        if 2005 <= raw_origin_year <= cur_y
        else infer_meme_origin_year(
            term,
            meaning,
            source_platform,
            era_hint=str(data.get("era") or ""),
            created_at=str(data.get("created_at") or ""),
            current_year=cur_y,
        )
    )
    raw_heat = int(data.get("heat_score", 86))
    is_pinned = 1 if data.get("is_pinned") else 0
    heat_score = raw_heat if is_pinned else compute_time_decayed_heat(raw_heat, origin_year, current_year=cur_y)
    is_blocked = 1 if data.get("is_blocked") else 0
    usage_locked_arg = data.get("usage_locked")
    usage_locked_val = 1 if usage_locked_arg else 0
    ts = now_iso()

    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT * FROM memes WHERE term = ?", (term,)).fetchone()
        if existing:
            keep_locked = bool(existing["usage_locked"]) and (usage_locked_arg is None)
            eff_usage_type = existing["usage_type"] if keep_locked else usage_type
            eff_novel_usable = existing["novel_usable"] if keep_locked else novel_usable
            eff_usage_locked = existing["usage_locked"] if usage_locked_arg is None else usage_locked_val
            eff_origin_year = origin_year if origin_year > 0 else int(existing["origin_year"] or cur_y)
            eff_heat = (
                max(int(existing["heat_score"] or 0), heat_score)
                if existing["is_pinned"]
                else compute_time_decayed_heat(max(raw_heat, 82), eff_origin_year, current_year=cur_y)
            )
            conn.execute(
                """
                UPDATE memes
                SET scene_tags = ?,
                    genre_tags = ?,
                    meaning = CASE WHEN ? != '' THEN ? ELSE meaning END,
                    example_dialogue = CASE WHEN ? != '' THEN ? ELSE example_dialogue END,
                    source_type = ?,
                    source_platform = ?,
                    usage_type = ?,
                    novel_usable = ?,
                    usage_locked = ?,
                    origin_year = ?,
                    heat_score = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    scene_tags,
                    genre_tags,
                    meaning,
                    meaning,
                    example_dialogue,
                    example_dialogue,
                    source_type,
                    source_platform,
                    eff_usage_type,
                    eff_novel_usable,
                    eff_usage_locked,
                    eff_origin_year,
                    eff_heat,
                    ts,
                    existing["id"],
                ),
            )
            row = conn.execute("SELECT * FROM memes WHERE id = ?", (existing["id"],)).fetchone()
            return _row_to_dict(row), False

        tone_flag_val = "caution" if str(data.get("tone_flag") or "clean").strip().lower() == "caution" else "clean"
        match_pattern_val = str(data.get("match_pattern") or "").strip()[:200]
        cur = conn.execute(
            """
            INSERT INTO memes (
                term, scene_tags, genre_tags, meaning, example_dialogue, study_note,
                tone_flag, match_pattern,
                source_type, source_platform, usage_type, novel_usable, usage_locked,
                origin_year, heat_score, is_pinned, is_blocked,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                term,
                scene_tags,
                genre_tags,
                meaning,
                example_dialogue,
                str(data.get("study_note") or "").strip()[:2000],
                tone_flag_val,
                match_pattern_val,
                source_type,
                source_platform,
                usage_type,
                novel_usable,
                usage_locked_val,
                origin_year,
                heat_score,
                is_pinned,
                is_blocked,
                ts,
                ts,
            ),
        )
        row = conn.execute("SELECT * FROM memes WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_dict(row), True


def update_meme_by_id(
    meme_id: int,
    patch: Dict[str, Any],
    db_path: Optional[str] = None,
    lock_on_usage_change: bool = False,
) -> Optional[Dict[str, Any]]:
    allowed = {
        "term",
        "scene_tags",
        "genre_tags",
        "meaning",
        "example_dialogue",
        "study_note",
        "tone_flag",
        "match_pattern",
        "source_type",
        "source_platform",
        "usage_type",
        "novel_usable",
        "usage_locked",
        "origin_year",
        "heat_score",
        "is_pinned",
        "is_blocked",
    }
    clean_patch = {k: v for k, v in patch.items() if k in allowed and v is not None}
    usage_changed = ("usage_type" in clean_patch) or ("novel_usable" in clean_patch)
    if "usage_type" in clean_patch:
        ut = str(clean_patch["usage_type"]).strip()
        if ut not in VALID_USAGE_TYPES:
            clean_patch.pop("usage_type", None)
        else:
            clean_patch["usage_type"] = ut
            if "novel_usable" not in clean_patch:
                clean_patch["novel_usable"] = ut == "expression"
    elif "novel_usable" in clean_patch:
        if bool(clean_patch["novel_usable"]):
            clean_patch["usage_type"] = "expression"

    if lock_on_usage_change and usage_changed and "usage_locked" not in clean_patch:
        clean_patch["usage_locked"] = True

    sets: List[str] = []
    vals: List[Any] = []
    for k, v in clean_patch.items():
        if k in ("scene_tags", "genre_tags"):
            v = json.dumps(v, ensure_ascii=False)
        elif k in ("is_pinned", "is_blocked", "novel_usable", "usage_locked"):
            v = 1 if v else 0
        elif k == "term":
            v = str(v).strip()
        elif k == "study_note":
            v = str(v).strip()[:2000]
        elif k == "tone_flag":
            v = "caution" if str(v).strip().lower() == "caution" else "clean"
        elif k == "match_pattern":
            v = str(v).strip()[:200]
        sets.append(f"{k} = ?")
        vals.append(v)

    if not sets:
        return get_meme(meme_id, db_path)

    sets.append("updated_at = ?")
    vals.append(now_iso())
    vals.append(meme_id)

    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE memes SET {', '.join(sets)} WHERE id = ?", vals)
        row = conn.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
        return _row_to_dict(row) if row else None


def get_meme(meme_id: int, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
        return _row_to_dict(row) if row else None


def delete_meme(meme_id: int, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM memes WHERE id = ?", (meme_id,))
        return cur.rowcount > 0


def query_memes(
    q: str = "",
    scene: str = "",
    genre: str = "",
    source_type: str = "",
    usage_type: str = "",
    novel_usable: Optional[bool] = None,
    exclude_locked: bool = False,
    pinned_only: bool = False,
    blocked_only: bool = False,
    include_blocked: bool = False,
    sort_by: str = "heat",
    limit: int = 50,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    where = []
    params: List[Any] = []

    if blocked_only:
        where.append("m.is_blocked = 1")
    elif not include_blocked:
        where.append("m.is_blocked = 0")
    if pinned_only:
        where.append("m.is_pinned = 1")
    if source_type:
        where.append("m.source_type = ?")
        params.append(source_type)
    if usage_type in VALID_USAGE_TYPES:
        where.append("m.usage_type = ?")
        params.append(usage_type)
    if novel_usable is not None:
        where.append("m.novel_usable = ?")
        params.append(1 if novel_usable else 0)
    if exclude_locked:
        where.append("m.usage_locked = 0")
    if scene:
        where.append("m.scene_tags LIKE ?")
        params.append(f'%"{scene}"%')
    if genre:
        where.append("(m.genre_tags LIKE ? OR m.genre_tags LIKE ?)")
        params.append(f'%"{genre}"%')
        params.append('%"全题材通用"%')

    q_clean = q.strip()
    if q_clean:
        # Combine FTS or LIKE fallback so short CJK substrings always match reliably
        like_pat = f"%{q_clean}%"
        where.append(
            "(m.term LIKE ? OR m.meaning LIKE ? OR m.example_dialogue LIKE ? OR m.scene_tags LIKE ?)"
        )
        params.extend([like_pat, like_pat, like_pat, like_pat])

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    order_sql = (
        "ORDER BY m.is_pinned DESC, m.origin_year DESC, m.heat_score DESC, m.updated_at DESC"
        if sort_by == "newest"
        else "ORDER BY m.is_pinned DESC, m.heat_score DESC, m.origin_year DESC, m.updated_at DESC"
    )

    with get_conn(db_path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM memes m {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT m.* FROM memes m
            {where_sql}
            {order_sql}
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

    return {
        "total": total,
        "items": [_row_to_dict(r) for r in rows],
    }


def query_random_memes(
    source_type: str = "",
    exclude_terms: Optional[set] = None,
    min_heat: int = 60,
    limit: int = 10,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Sample random unblocked memes (used to surface hidden gems from the 2,200+ classic library)."""
    excluded = set(exclude_terms or ())
    where = ["is_blocked = 0"]
    params: List[Any] = []
    if source_type:
        where.append("source_type = ?")
        params.append(source_type)
    if min_heat > 0:
        where.append("heat_score >= ?")
        params.append(min_heat)
    where_sql = "WHERE " + " AND ".join(where)
    fetch_limit = max(limit * 3, limit + len(excluded) + 10)
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM memes {where_sql} ORDER BY RANDOM() LIMIT ?",
            params + [min(fetch_limit, 200)],
        ).fetchall()
    out = []
    for r in rows:
        d = _row_to_dict(r)
        if d["term"] not in excluded:
            out.append(d)
            if len(out) >= limit:
                break
    return out


def get_recently_used_meme_terms(
    days: int = 5,
    platform: str = "",
    db_path: Optional[str] = None,
) -> set:
    """Return set of meme terms already used in articles within the past N days (optionally per platform)."""
    if days <= 0:
        return set()
    cutoff = shanghai_date_offset(max(0, days - 1))
    where = ["article_date >= ?"]
    params: List[Any] = [cutoff]
    if platform:
        where.append("platform = ?")
        params.append(platform)
    where_sql = "WHERE " + " AND ".join(where)
    used: set = set()
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT used_meme_terms FROM articles {where_sql} ORDER BY id DESC LIMIT 120",
            params,
        ).fetchall()
    for r in rows:
        try:
            terms = json.loads(r[0]) if isinstance(r[0], str) else (r[0] or [])
            for t in terms:
                ts = str(t or "").strip()
                if ts:
                    used.add(ts)
        except Exception:
            continue
    return used


def decay_trending_heat(db_path: Optional[str] = None) -> int:
    """Gradually decay heat_score of non-pinned trending memes so stale memes sink."""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE memes
            SET heat_score = MAX(?, heat_score - ?),
                updated_at = ?
            WHERE source_type = 'trending'
              AND is_pinned = 0
              AND is_blocked = 0
              AND heat_score > ?
            """,
            (
                settings.TRENDING_MIN_HEAT,
                settings.TRENDING_DECAY_PER_DAY,
                now_iso(),
                settings.TRENDING_MIN_HEAT,
            ),
        )
        return cur.rowcount


def add_task_log(
    task_name: str,
    status: str,
    summary: str,
    details: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    ts = now_iso()
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO task_logs (task_name, status, summary, details, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (task_name, status, summary, details, ts),
        )
        row = conn.execute("SELECT * FROM task_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def list_task_logs(limit: int = 30, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM task_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_all_app_settings(db_path: Optional[str] = None) -> Dict[str, str]:
    try:
        with get_conn(db_path) as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
            return {r["key"]: r["value"] for r in rows}
    except sqlite3.OperationalError:
        return {}


def set_app_settings(updates: Dict[str, str], db_path: Optional[str] = None) -> None:
    ts = now_iso()
    with get_conn(db_path) as conn:
        for k, v in updates.items():
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (k, str(v), ts),
            )


def get_stats(db_path: Optional[str] = None) -> Dict[str, Any]:
    today = shanghai_today()
    with get_conn(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM memes WHERE is_blocked = 0").fetchone()[0]
        classic = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND source_type = 'classic'"
        ).fetchone()[0]
        trending = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND source_type = 'trending'"
        ).fetchone()[0]
        pinned = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND is_pinned = 1"
        ).fetchone()[0]
        novel_usable_cnt = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND novel_usable = 1"
        ).fetchone()[0]
        news_event_cnt = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND usage_type = 'news_event'"
        ).fetchone()[0]
        niche_media_cnt = conn.execute(
            "SELECT COUNT(*) FROM memes WHERE is_blocked = 0 AND usage_type = 'niche_media'"
        ).fetchone()[0]
        blocked = conn.execute("SELECT COUNT(*) FROM memes WHERE is_blocked = 1").fetchone()[0]
        news_total = conn.execute("SELECT COUNT(*) FROM daily_news WHERE is_archived = 0").fetchone()[0]
        news_today = conn.execute(
            "SELECT COUNT(*) FROM daily_news WHERE news_date = ? AND is_archived = 0", (today,)
        ).fetchone()[0]
        news_archived = conn.execute("SELECT COUNT(*) FROM daily_news WHERE is_archived = 1").fetchone()[0]
        articles_total = conn.execute("SELECT COUNT(*) FROM articles WHERE status != 'archived'").fetchone()[0]
        articles_ready = conn.execute("SELECT COUNT(*) FROM articles WHERE status = 'ready'").fetchone()[0]
        articles_archived = conn.execute("SELECT COUNT(*) FROM articles WHERE status = 'archived'").fetchone()[0]
        last_log = conn.execute(
            "SELECT created_at, status, summary FROM task_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "total": total,
            "classic": classic,
            "trending": trending,
            "pinned": pinned,
            "novel_usable": novel_usable_cnt,
            "news_event_memes": news_event_cnt,
            "niche_media_memes": niche_media_cnt,
            "blocked": blocked,
            "news_total": news_total,
            "news_today": news_today,
            "news_archived": news_archived,
            "articles_total": articles_total,
            "articles_ready": articles_ready,
            "articles_archived": articles_archived,
            "today": today,
            "last_task": dict(last_log) if last_log else None,
        }


# ---------- Daily News CRUD ----------


def upsert_news(data: Dict[str, Any], db_path: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    title = str(data.get("title") or "").strip()[:160]
    news_date = str(data.get("news_date") or shanghai_today()).strip()
    summary = str(data.get("summary") or "").strip()[:500]
    angle = str(data.get("angle") or "").strip()[:300]
    category = str(data.get("category") or "社会热点").strip()[:30]
    source_platform = str(data.get("source_platform") or "热榜").strip()[:40]
    source_url = str(data.get("source_url") or "").strip()[:500]
    heat_score = max(0, min(100, int(data.get("heat_score", 80))))
    ts = now_iso()

    with get_conn(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM daily_news WHERE title = ? AND news_date = ?",
            (title, news_date),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE daily_news
                SET summary = CASE WHEN ? != '' THEN ? ELSE summary END,
                    angle = CASE WHEN ? != '' THEN ? ELSE angle END,
                    category = ?,
                    source_platform = ?,
                    source_url = CASE WHEN ? != '' THEN ? ELSE source_url END,
                    heat_score = MAX(heat_score, ?),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    summary, summary,
                    angle, angle,
                    category,
                    source_platform,
                    source_url, source_url,
                    heat_score,
                    ts,
                    existing["id"],
                ),
            )
            row = conn.execute("SELECT * FROM daily_news WHERE id = ?", (existing["id"],)).fetchone()
            return dict(row), False

        cur = conn.execute(
            """
            INSERT INTO daily_news (
                title, summary, angle, category, source_platform, source_url,
                heat_score, news_date, is_selected, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (title, summary, angle, category, source_platform, source_url, heat_score, news_date, ts, ts),
        )
        row = conn.execute("SELECT * FROM daily_news WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row), True


def query_news(
    q: str = "",
    category: str = "",
    news_date: str = "",
    source_platform: str = "",
    archived: Optional[bool] = False,
    limit: int = 50,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    where: List[str] = []
    params: List[Any] = []
    if archived is False:
        where.append("is_archived = 0")
    elif archived is True:
        where.append("is_archived = 1")
    if category:
        where.append("category = ?")
        params.append(category)
    if news_date:
        where.append("news_date = ?")
        params.append(news_date)
    if source_platform:
        where.append("source_platform LIKE ?")
        params.append(f"%{source_platform}%")
    if q.strip():
        pat = f"%{q.strip()}%"
        where.append("(title LIKE ? OR summary LIKE ? OR angle LIKE ?)")
        params.extend([pat, pat, pat])
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    with get_conn(db_path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM daily_news {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM daily_news
            {where_sql}
            ORDER BY news_date DESC, heat_score DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()
        dates = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT news_date FROM daily_news WHERE is_archived = 0 ORDER BY news_date DESC LIMIT 30"
            ).fetchall()
        ]
    return {"total": total, "items": [dict(r) for r in rows], "dates": dates}


def get_recent_news_records(days: int = 4, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return recent news records from the past N days (including archived & used) for multi-layer dedup."""
    cutoff = shanghai_date_offset(max(1, days))
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, title, summary, source_url, news_date, is_archived, is_used, heat_score
            FROM daily_news
            WHERE news_date >= ?
            ORDER BY news_date DESC, id DESC
            LIMIT 250
            """,
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_recent_news_titles(days: int = 4, db_path: Optional[str] = None) -> List[str]:
    """Return recent news titles from the past N days (including archived & used) for AI semantic dedup."""
    records = get_recent_news_records(days=days, db_path=db_path)
    seen = set()
    out: List[str] = []
    for r in records:
        t = r.get("title") or ""
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:120]


def get_recent_seen_topics(days: int = 3, db_path: Optional[str] = None) -> List[Dict[str, str]]:
    """Return raw topic fingerprints seen in the past N days so persistent hot-board items aren't re-processed."""
    cutoff = shanghai_date_offset(max(1, days))
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT norm_title, raw_title, norm_url, platform_id, seen_date
            FROM seen_topics
            WHERE seen_date >= ?
            ORDER BY id DESC
            LIMIT 1500
            """,
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]


def record_seen_topics(
    topics: List[Dict[str, str]],
    seen_date: Optional[str] = None,
    db_path: Optional[str] = None,
) -> int:
    """Persist processed raw hot-board topics into seen_topics and prune records older than 14 days."""
    if not topics:
        return 0
    day = seen_date or shanghai_today()
    prune_before = shanghai_date_offset(14)
    ts = now_iso()
    inserted = 0
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM seen_topics WHERE seen_date < ?", (prune_before,))
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT norm_title FROM seen_topics WHERE seen_date = ?", (day,)
            ).fetchall()
        }
        for it in topics:
            raw_title = str(it.get("title") or "").strip()[:240]
            nt = normalize_title(raw_title)
            if not nt or nt in existing:
                continue
            nu = normalize_url(it.get("url") or "")[:500]
            pid = str(it.get("platform_id") or it.get("platform") or "").strip()[:40]
            conn.execute(
                """
                INSERT INTO seen_topics (norm_title, raw_title, norm_url, platform_id, seen_date, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (nt, raw_title, nu, pid, day, ts),
            )
            existing.add(nt)
            inserted += 1
    return inserted


def deduplicate_active_news(days: int = 4, db_path: Optional[str] = None) -> int:
    """Remove duplicate unarchived news items (both same-day paraphrases & repeats of recent archived news).
    Always keeps used items first, then higher heat_score, then earlier id.
    """
    cutoff = shanghai_date_offset(max(1, days))
    with get_conn(db_path) as conn:
        archived_recent = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, title, summary, source_url, news_date
                FROM daily_news
                WHERE is_archived = 1 AND news_date >= ?
                ORDER BY news_date DESC, id DESC
                LIMIT 200
                """,
                (cutoff,),
            ).fetchall()
        ]
        active_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, title, summary, source_url, news_date, is_used, heat_score
                FROM daily_news
                WHERE is_archived = 0
                ORDER BY is_used DESC, heat_score DESC, id ASC
                """
            ).fetchall()
        ]
        kept: List[Dict[str, Any]] = list(archived_recent)
        dup_ids: List[int] = []
        for row in active_rows:
            if row.get("is_used"):
                # Never delete a news item that has already been used to generate an article
                kept.append(row)
                continue
            if is_duplicate_news(row, kept):
                dup_ids.append(int(row["id"]))
            else:
                kept.append(row)

        if dup_ids:
            placeholders = ",".join("?" for _ in dup_ids)
            conn.execute(f"DELETE FROM daily_news WHERE id IN ({placeholders})", dup_ids)
        return len(dup_ids)


def archive_expired_content(keep_date: Optional[str] = None, db_path: Optional[str] = None) -> Dict[str, int]:
    """Archive expired news (news_date < today) and published articles (status='published') into date archive."""
    cutoff = keep_date or shanghai_today()
    ts = now_iso()
    with get_conn(db_path) as conn:
        c_news = conn.execute(
            """
            UPDATE daily_news
            SET is_archived = 1, updated_at = ?
            WHERE is_archived = 0 AND news_date < ?
            """,
            (ts, cutoff),
        ).rowcount
        c_art = conn.execute(
            """
            UPDATE articles
            SET status = 'archived', updated_at = ?
            WHERE status = 'published'
            """,
            (ts,),
        ).rowcount
    return {"archived_news": c_news, "archived_articles": c_art, "cutoff_date": cutoff}


def list_archive_dates(limit: int = 60, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return date buckets that contain archived news or archived/published articles."""
    with get_conn(db_path) as conn:
        news_counts = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT news_date, COUNT(*) FROM daily_news WHERE is_archived = 1 GROUP BY news_date"
            ).fetchall()
        }
        art_counts = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT article_date, COUNT(*) FROM articles WHERE status IN ('archived', 'published') GROUP BY article_date"
            ).fetchall()
        }
    all_dates = sorted(set(news_counts.keys()) | set(art_counts.keys()), reverse=True)[:limit]
    return [
        {
            "date": d,
            "news_count": news_counts.get(d, 0),
            "articles_count": art_counts.get(d, 0),
        }
        for d in all_dates
    ]


def get_archive_by_date(target_date: str, db_path: Optional[str] = None) -> Dict[str, Any]:
    with get_conn(db_path) as conn:
        news_rows = conn.execute(
            "SELECT * FROM daily_news WHERE news_date = ? AND is_archived = 1 ORDER BY heat_score DESC, id DESC",
            (target_date,),
        ).fetchall()
        art_rows = conn.execute(
            "SELECT * FROM articles WHERE article_date = ? AND status IN ('archived', 'published') ORDER BY id DESC",
            (target_date,),
        ).fetchall()
    return {
        "date": target_date,
        "news": [dict(r) for r in news_rows],
        "articles": [_article_row_to_dict(r) for r in art_rows],
    }


def get_news_by_ids(ids: List[int], db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with get_conn(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM daily_news WHERE id IN ({placeholders})", ids).fetchall()
        return [dict(r) for r in rows]


def mark_news_used(ids: List[int], db_path: Optional[str] = None) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with get_conn(db_path) as conn:
        cur = conn.execute(
            f"UPDATE daily_news SET is_used = 1, updated_at = ? WHERE id IN ({placeholders})",
            [now_iso()] + [int(i) for i in ids],
        )
        return cur.rowcount


def delete_news(news_id: int, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        return conn.execute("DELETE FROM daily_news WHERE id = ?", (news_id,)).rowcount > 0


# ---------- Articles CRUD (for Social Media Publishing Agents) ----------


def _article_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for key in ("alt_titles", "tags", "used_news_ids", "used_meme_terms", "images", "slides", "pinned_comments"):
        try:
            d[key] = json.loads(d[key]) if isinstance(d[key], str) else (d[key] or [])
        except Exception:
            d[key] = []
    return d


def create_article(data: Dict[str, Any], db_path: Optional[str] = None) -> Dict[str, Any]:
    ts = now_iso()
    article_date = str(data.get("article_date") or shanghai_today())
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO articles (
                article_date, platform, style, title, alt_titles, content, html_content, theme,
                tags, cover_prompt, images, slides, used_news_ids, used_meme_terms, pinned_comments,
                status, published_at, published_url, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
            """,
            (
                article_date,
                str(data.get("platform") or "xiaohongshu"),
                str(data.get("style") or "casual_roast"),
                str(data.get("title") or "未命名文章").strip(),
                json.dumps(data.get("alt_titles") or [], ensure_ascii=False),
                (
                    clamp_wechat_pic_content(str(data.get("content") or "").strip())
                    if str(data.get("platform") or "") == "wechat_pic"
                    else ensure_ai_disclaimer(str(data.get("content") or "").strip())
                ),
                str(data.get("html_content") or "").strip(),
                str(data.get("theme") or "ba_sky").strip(),
                json.dumps(data.get("tags") or [], ensure_ascii=False),
                str(data.get("cover_prompt") or "").strip(),
                json.dumps(data.get("images") or [], ensure_ascii=False),
                json.dumps(data.get("slides") or [], ensure_ascii=False),
                json.dumps(data.get("used_news_ids") or [], ensure_ascii=False),
                json.dumps(data.get("used_meme_terms") or [], ensure_ascii=False),
                json.dumps(data.get("pinned_comments") or [], ensure_ascii=False),
                str(data.get("status") or "draft"),
                ts,
                ts,
            ),
        )
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _article_row_to_dict(row)


def get_article(article_id: int, db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        return _article_row_to_dict(row) if row else None


def update_article(article_id: int, patch: Dict[str, Any], db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    allowed = {
        "platform", "style", "title", "alt_titles", "content", "html_content", "theme",
        "tags", "cover_prompt", "images", "slides", "pinned_comments", "status", "published_at", "published_url",
    }
    sets: List[str] = []
    vals: List[Any] = []
    for k, v in patch.items():
        if k not in allowed or v is None:
            continue
        if k in ("alt_titles", "tags", "images", "slides", "pinned_comments"):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        return get_article(article_id, db_path)
    sets.append("updated_at = ?")
    vals.append(now_iso())
    vals.append(article_id)
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE articles SET {', '.join(sets)} WHERE id = ?", vals)
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        return _article_row_to_dict(row) if row else None


def query_articles(
    status: str = "",
    platform: str = "",
    article_date: str = "",
    include_archived: bool = False,
    limit: int = 30,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    where: List[str] = []
    params: List[Any] = []
    if status:
        where.append("status = ?")
        params.append(status)
    elif not include_archived:
        where.append("status != 'archived'")
    if platform:
        where.append("platform = ?")
        params.append(platform)
    if article_date:
        where.append("article_date = ?")
        params.append(article_date)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    with get_conn(db_path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM articles {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM articles
            {where_sql}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()
    return {"total": total, "items": [_article_row_to_dict(r) for r in rows]}


def delete_article(article_id: int, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        return conn.execute("DELETE FROM articles WHERE id = ?", (article_id,)).rowcount > 0


# ---------- Ops Maintenance: Rolling Online SQLite Backup & Orphan Media Cleanup ----------


def backup_database(
    keep_last: int = 7,
    backup_dir: Optional[Path] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Perform a WAL-safe online SQLite backup into data/backups/ and keep the latest N daily snapshots."""
    src_path = Path(db_path or settings.DB_PATH)
    bdir = Path(backup_dir) if backup_dir is not None else (src_path.parent / "backups")
    bdir.mkdir(parents=True, exist_ok=True)
    today = shanghai_today()
    dst_path = bdir / f"meme_kb_{today}.db"

    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(dst_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    # Rolling retention: keep latest `keep_last` backups sorted by filename descending
    backups = sorted(bdir.glob("meme_kb_*.db"), key=lambda p: p.name, reverse=True)
    pruned = 0
    for old_file in backups[max(1, keep_last) :]:
        try:
            old_file.unlink()
            pruned += 1
        except Exception:
            continue

    kept = backups[: max(1, keep_last)]
    return {
        "backup_file": dst_path.name,
        "backup_size_kb": round(dst_path.stat().st_size / 1024, 1) if dst_path.exists() else 0.0,
        "kept_count": len(kept),
        "pruned_count": pruned,
    }


def cleanup_orphan_media(
    max_age_days: int = 30,
    media_dir: Optional[Path] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Delete unreferenced PNG files older than max_age_days from data/media (never deletes images referenced by any article)."""
    mdir = Path(media_dir) if media_dir is not None else (DATA_DIR / "media")
    if not mdir.is_dir():
        return {"removed_files": 0, "freed_kb": 0.0}

    referenced: set = set()
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT images FROM articles").fetchall()
    for r in rows:
        try:
            imgs = json.loads(r[0]) if isinstance(r[0], str) else (r[0] or [])
            for url in imgs:
                fname = str(url).split("/")[-1].split("?")[0].strip()
                if fname:
                    referenced.add(fname)
        except Exception:
            continue

    cutoff_ts = time.time() - max(0, max_age_days) * 86400
    removed = 0
    freed_bytes = 0
    for fpath in mdir.glob("*.png"):
        if fpath.name in referenced:
            continue
        try:
            st = fpath.stat()
            if st.st_mtime <= cutoff_ts:
                freed_bytes += st.st_size
                fpath.unlink()
                removed += 1
        except Exception:
            continue
    return {"removed_files": removed, "freed_kb": round(freed_bytes / 1024, 1)}


def get_maintenance_status(
    db_path: Optional[str] = None,
    media_dir: Optional[Path] = None,
    backup_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    src_path = Path(db_path or settings.DB_PATH)
    mdir = Path(media_dir) if media_dir is not None else (DATA_DIR / "media")
    bdir = Path(backup_dir) if backup_dir is not None else (src_path.parent / "backups")

    db_size_mb = round(src_path.stat().st_size / (1024 * 1024), 2) if src_path.exists() else 0.0
    media_files = list(mdir.glob("*.png")) if mdir.is_dir() else []
    media_size_mb = round(sum(f.stat().st_size for f in media_files) / (1024 * 1024), 2) if media_files else 0.0
    backup_files = sorted(bdir.glob("meme_kb_*.db"), key=lambda p: p.name, reverse=True) if bdir.is_dir() else []

    return {
        "db_size_mb": db_size_mb,
        "media_count": len(media_files),
        "media_size_mb": media_size_mb,
        "backup_count": len(backup_files),
        "latest_backups": [
            {"name": f.name, "size_kb": round(f.stat().st_size / 1024, 1)}
            for f in backup_files[:7]
        ],
    }
