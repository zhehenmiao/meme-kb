import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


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
                source_type TEXT NOT NULL DEFAULT 'classic',
                source_platform TEXT NOT NULL DEFAULT 'manual',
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

            CREATE INDEX IF NOT EXISTS idx_memes_source_type ON memes(source_type);
            CREATE INDEX IF NOT EXISTS idx_memes_heat ON memes(heat_score DESC);
            CREATE INDEX IF NOT EXISTS idx_memes_blocked ON memes(is_blocked);
            """
        )


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    for key in ("scene_tags", "genre_tags"):
        try:
            d[key] = json.loads(d[key]) if isinstance(d[key], str) else d[key]
        except Exception:
            d[key] = []
    d["is_pinned"] = bool(d["is_pinned"])
    d["is_blocked"] = bool(d["is_blocked"])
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
    heat_score = int(data.get("heat_score", 80))
    is_pinned = 1 if data.get("is_pinned") else 0
    is_blocked = 1 if data.get("is_blocked") else 0
    ts = now_iso()

    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT * FROM memes WHERE term = ?", (term,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE memes
                SET scene_tags = ?,
                    genre_tags = ?,
                    meaning = CASE WHEN ? != '' THEN ? ELSE meaning END,
                    example_dialogue = CASE WHEN ? != '' THEN ? ELSE example_dialogue END,
                    source_type = ?,
                    source_platform = ?,
                    heat_score = MAX(heat_score, ?),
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
                    heat_score,
                    ts,
                    existing["id"],
                ),
            )
            row = conn.execute("SELECT * FROM memes WHERE id = ?", (existing["id"],)).fetchone()
            return _row_to_dict(row), False

        cur = conn.execute(
            """
            INSERT INTO memes (
                term, scene_tags, genre_tags, meaning, example_dialogue,
                source_type, source_platform, heat_score, is_pinned, is_blocked,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                term,
                scene_tags,
                genre_tags,
                meaning,
                example_dialogue,
                source_type,
                source_platform,
                heat_score,
                is_pinned,
                is_blocked,
                ts,
                ts,
            ),
        )
        row = conn.execute("SELECT * FROM memes WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_dict(row), True


def update_meme_by_id(meme_id: int, patch: Dict[str, Any], db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    allowed = {
        "term",
        "scene_tags",
        "genre_tags",
        "meaning",
        "example_dialogue",
        "source_type",
        "source_platform",
        "heat_score",
        "is_pinned",
        "is_blocked",
    }
    sets: List[str] = []
    vals: List[Any] = []
    for k, v in patch.items():
        if k not in allowed or v is None:
            continue
        if k in ("scene_tags", "genre_tags"):
            v = json.dumps(v, ensure_ascii=False)
        elif k in ("is_pinned", "is_blocked"):
            v = 1 if v else 0
        elif k == "term":
            v = str(v).strip()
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
    pinned_only: bool = False,
    blocked_only: bool = False,
    include_blocked: bool = False,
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

    with get_conn(db_path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM memes m {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT m.* FROM memes m
            {where_sql}
            ORDER BY m.is_pinned DESC, m.heat_score DESC, m.updated_at DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

    return {
        "total": total,
        "items": [_row_to_dict(r) for r in rows],
    }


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
        blocked = conn.execute("SELECT COUNT(*) FROM memes WHERE is_blocked = 1").fetchone()[0]
        last_log = conn.execute(
            "SELECT created_at, status, summary FROM task_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "total": total,
            "classic": classic,
            "trending": trending,
            "pinned": pinned,
            "blocked": blocked,
            "last_task": dict(last_log) if last_log else None,
        }
