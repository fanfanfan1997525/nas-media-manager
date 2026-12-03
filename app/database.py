"""SQLite persistence layer for scanned video items and task logs."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Iterator, Optional

from app.models import LogEntry, VideoRecord


class Database:
    """Lightweight thread-safe SQLite store."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        env_path = os.environ.get("DB_PATH")
        if db_path:
            resolved = Path(db_path)
        elif env_path:
            resolved = Path(env_path)
        elif Path("/config").exists():
            legacy = Path("/config/zspace_jav.db")
            resolved = legacy if legacy.exists() else Path("/config/nas_media.db")
        else:
            resolved = Path("data/config/nas_media.db")
        self.db_path = resolved
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT NOT NULL UNIQUE,
                    dir_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_size INTEGER DEFAULT 0,
                    code TEXT DEFAULT '',
                    custom_code TEXT DEFAULT '',
                    is_uncensored_leak INTEGER DEFAULT 0,
                    has_chinese_sub_tag INTEGER DEFAULT 0,
                    part TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    release_date TEXT DEFAULT '',
                    studio TEXT DEFAULT '',
                    actors_json TEXT DEFAULT '[]',
                    genres_json TEXT DEFAULT '[]',
                    has_nfo INTEGER DEFAULT 0,
                    has_poster INTEGER DEFAULT 0,
                    has_fanart INTEGER DEFAULT 0,
                    has_subtitle INTEGER DEFAULT 0,
                    poster_path TEXT DEFAULT '',
                    fanart_path TEXT DEFAULT '',
                    nfo_path TEXT DEFAULT '',
                    subtitle_path TEXT DEFAULT '',
                    scrape_status TEXT DEFAULT 'pending',
                    subtitle_status TEXT DEFAULT 'pending',
                    last_error TEXT DEFAULT '',
                    updated_at TEXT DEFAULT '',
                    created_at TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_code ON videos(code)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_logs_id ON logs(id DESC)")
            # Backwards-compatible column migrations for cinema mode
            existing_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(videos)").fetchall()
            }
            migrations = [
                ("is_favorite", "INTEGER DEFAULT 0"),
                ("play_count", "INTEGER DEFAULT 0"),
                ("resume_seconds", "REAL DEFAULT 0"),
                ("last_played_at", "TEXT DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE videos ADD COLUMN {col_name} {col_def}")

    def add_log(self, level: str, category: str, message: str) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO logs (timestamp, level, category, message) VALUES (?, ?, ?, ?)",
                (now, level.upper(), category, message),
            )
            # Keep last 2000 log lines to keep DB tiny
            conn.execute(
                """
                DELETE FROM logs WHERE id NOT IN (
                    SELECT id FROM logs ORDER BY id DESC LIMIT 2000
                )
                """
            )

    def get_logs(self, limit: int = 150) -> list[LogEntry]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, timestamp, level, category, message FROM logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [LogEntry(**dict(r)) for r in rows]

    def clear_logs(self) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM logs")

    def upsert_scanned_video(
        self,
        file_path: str,
        dir_path: str,
        filename: str,
        file_size: int,
        code: str,
        is_uncensored_leak: bool,
        has_chinese_sub_tag: bool,
        part: str,
        has_nfo: bool,
        has_poster: bool,
        has_fanart: bool,
        has_subtitle: bool,
        poster_path: str,
        fanart_path: str,
        nfo_path: str,
        subtitle_path: str,
        title: str = "",
        release_date: str = "",
        studio: str = "",
        actors: Optional[list[str]] = None,
        genres: Optional[list[str]] = None,
    ) -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT * FROM videos WHERE file_path = ?",
                (file_path,),
            ).fetchone()

            if existing:
                scrape_status = existing["scrape_status"]
                if has_nfo and has_poster and scrape_status == "pending":
                    scrape_status = "scraped"
                elif not has_nfo and scrape_status == "scraped":
                    scrape_status = "pending"

                subtitle_status = existing["subtitle_status"]
                if has_subtitle:
                    subtitle_status = "downloaded"
                elif subtitle_status == "downloaded" and not has_subtitle:
                    subtitle_status = "pending"

                merged_title = title or existing["title"]
                merged_date = release_date or existing["release_date"]
                merged_studio = studio or existing["studio"]
                merged_actors = json.dumps(actors, ensure_ascii=False) if actors else existing["actors_json"]
                merged_genres = json.dumps(genres, ensure_ascii=False) if genres else existing["genres_json"]

                conn.execute(
                    """
                    UPDATE videos SET
                        dir_path = ?,
                        filename = ?,
                        file_size = ?,
                        code = ?,
                        is_uncensored_leak = ?,
                        has_chinese_sub_tag = ?,
                        part = ?,
                        title = ?,
                        release_date = ?,
                        studio = ?,
                        actors_json = ?,
                        genres_json = ?,
                        has_nfo = ?,
                        has_poster = ?,
                        has_fanart = ?,
                        has_subtitle = ?,
                        poster_path = ?,
                        fanart_path = ?,
                        nfo_path = ?,
                        subtitle_path = ?,
                        scrape_status = ?,
                        subtitle_status = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        dir_path,
                        filename,
                        file_size,
                        code,
                        int(is_uncensored_leak),
                        int(has_chinese_sub_tag),
                        part,
                        merged_title,
                        merged_date,
                        merged_studio,
                        merged_actors,
                        merged_genres,
                        int(has_nfo),
                        int(has_poster),
                        int(has_fanart),
                        int(has_subtitle),
                        poster_path,
                        fanart_path,
                        nfo_path,
                        subtitle_path,
                        scrape_status,
                        subtitle_status,
                        now,
                        existing["id"],
                    ),
                )
                return int(existing["id"])

            scrape_status = "scraped" if (has_nfo and has_poster) else "pending"
            subtitle_status = "downloaded" if has_subtitle else "pending"
            cur = conn.execute(
                """
                INSERT INTO videos (
                    file_path, dir_path, filename, file_size, code, custom_code,
                    is_uncensored_leak, has_chinese_sub_tag, part,
                    title, release_date, studio, actors_json, genres_json,
                    has_nfo, has_poster, has_fanart, has_subtitle,
                    poster_path, fanart_path, nfo_path, subtitle_path,
                    scrape_status, subtitle_status, last_error, updated_at, created_at
                ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                """,
                (
                    file_path,
                    dir_path,
                    filename,
                    file_size,
                    code,
                    int(is_uncensored_leak),
                    int(has_chinese_sub_tag),
                    part,
                    title,
                    release_date,
                    studio,
                    json.dumps(actors or [], ensure_ascii=False),
                    json.dumps(genres or [], ensure_ascii=False),
                    int(has_nfo),
                    int(has_poster),
                    int(has_fanart),
                    int(has_subtitle),
                    poster_path,
                    fanart_path,
                    nfo_path,
                    subtitle_path,
                    scrape_status,
                    subtitle_status,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def delete_video(self, video_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
            return cur.rowcount > 0

    def remove_missing_paths(self, existing_paths: set[str]) -> int:
        with self._conn() as conn:
            rows = conn.execute("SELECT id, file_path FROM videos").fetchall()
            to_delete = [r["id"] for r in rows if r["file_path"] not in existing_paths]
            if to_delete:
                placeholders = ",".join("?" for _ in to_delete)
                conn.execute(f"DELETE FROM videos WHERE id IN ({placeholders})", to_delete)
            return len(to_delete)

    def update_custom_code(self, video_id: int, custom_code: str) -> Optional[VideoRecord]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            conn.execute(
                "UPDATE videos SET custom_code = ?, updated_at = ? WHERE id = ?",
                (custom_code.strip().upper(), now, video_id),
            )
        return self.get_video(video_id)

    def update_scrape_result(
        self,
        video_id: int,
        *,
        status: str,
        title: Optional[str] = None,
        release_date: Optional[str] = None,
        studio: Optional[str] = None,
        actors: Optional[list[str]] = None,
        genres: Optional[list[str]] = None,
        has_nfo: Optional[bool] = None,
        has_poster: Optional[bool] = None,
        has_fanart: Optional[bool] = None,
        nfo_path: Optional[str] = None,
        poster_path: Optional[str] = None,
        fanart_path: Optional[str] = None,
        last_error: str = "",
    ) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fields = ["scrape_status = ?", "last_error = ?", "updated_at = ?"]
        values: list = [status, last_error, now]
        if title is not None:
            fields.append("title = ?")
            values.append(title)
        if release_date is not None:
            fields.append("release_date = ?")
            values.append(release_date)
        if studio is not None:
            fields.append("studio = ?")
            values.append(studio)
        if actors is not None:
            fields.append("actors_json = ?")
            values.append(json.dumps(actors, ensure_ascii=False))
        if genres is not None:
            fields.append("genres_json = ?")
            values.append(json.dumps(genres, ensure_ascii=False))
        if has_nfo is not None:
            fields.append("has_nfo = ?")
            values.append(int(has_nfo))
        if has_poster is not None:
            fields.append("has_poster = ?")
            values.append(int(has_poster))
        if has_fanart is not None:
            fields.append("has_fanart = ?")
            values.append(int(has_fanart))
        if nfo_path is not None:
            fields.append("nfo_path = ?")
            values.append(nfo_path)
        if poster_path is not None:
            fields.append("poster_path = ?")
            values.append(poster_path)
        if fanart_path is not None:
            fields.append("fanart_path = ?")
            values.append(fanart_path)

        values.append(video_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE videos SET {', '.join(fields)} WHERE id = ?", values)

    def update_subtitle_result(
        self,
        video_id: int,
        *,
        status: str,
        has_subtitle: Optional[bool] = None,
        subtitle_path: Optional[str] = None,
        last_error: Optional[str] = None,
    ) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fields = ["subtitle_status = ?", "updated_at = ?"]
        values: list = [status, now]
        if has_subtitle is not None:
            fields.append("has_subtitle = ?")
            values.append(int(has_subtitle))
        if subtitle_path is not None:
            fields.append("subtitle_path = ?")
            values.append(subtitle_path)
        if last_error is not None:
            fields.append("last_error = ?")
            values.append(last_error)
        values.append(video_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE videos SET {', '.join(fields)} WHERE id = ?", values)

    def get_video(self, video_id: int) -> Optional[VideoRecord]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
            return self._row_to_record(row) if row else None

    def toggle_favorite(self, video_id: int) -> Optional[VideoRecord]:
        with self._conn() as conn:
            row = conn.execute("SELECT is_favorite FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not row:
                return None
            new_val = 0 if row["is_favorite"] else 1
            conn.execute("UPDATE videos SET is_favorite = ? WHERE id = ?", (new_val, video_id))
        return self.get_video(video_id)

    def update_playback_progress(self, video_id: int, seconds: float, increment_play: bool = False) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        safe_sec = max(0.0, float(seconds))
        with self._conn() as conn:
            if increment_play:
                conn.execute(
                    "UPDATE videos SET resume_seconds = ?, play_count = COALESCE(play_count, 0) + 1, last_played_at = ? WHERE id = ?",
                    (safe_sec, now, video_id),
                )
            else:
                conn.execute(
                    "UPDATE videos SET resume_seconds = ?, last_played_at = ? WHERE id = ?",
                    (safe_sec, now, video_id),
                )

    def get_facets(self) -> dict[str, list[dict]]:
        """Return actor, studio, and genre counts for fast theater filtering."""
        from collections import Counter

        actor_counts: Counter[str] = Counter()
        studio_counts: Counter[str] = Counter()
        genre_counts: Counter[str] = Counter()

        with self._conn() as conn:
            rows = conn.execute("SELECT studio, actors_json, genres_json FROM videos").fetchall()
            for r in rows:
                studio = (r["studio"] or "").strip()
                if studio:
                    studio_counts[studio] += 1
                try:
                    for a in json.loads(r["actors_json"] or "[]"):
                        if a and a.strip():
                            actor_counts[a.strip()] += 1
                except json.JSONDecodeError:
                    pass
                try:
                    for g in json.loads(r["genres_json"] or "[]"):
                        if g and g.strip():
                            genre_counts[g.strip()] += 1
                except json.JSONDecodeError:
                    pass

        return {
            "actors": [{"name": k, "count": v} for k, v in actor_counts.most_common(120)],
            "studios": [{"name": k, "count": v} for k, v in studio_counts.most_common(80)],
            "genres": [{"name": k, "count": v} for k, v in genre_counts.most_common(80)],
        }

    def list_videos(
        self,
        *,
        filter_by: str = "all",
        search: str = "",
        actor: str = "",
        genre: str = "",
        studio: str = "",
        favorite_only: bool = False,
        sort_by: str = "updated",
    ) -> list[VideoRecord]:
        clauses: list[str] = []
        params: list = []

        if filter_by == "missing_scrape":
            clauses.append("(has_nfo = 0 OR has_poster = 0)")
        elif filter_by == "missing_subtitle":
            clauses.append("has_subtitle = 0")
        elif filter_by == "complete":
            clauses.append("(has_nfo = 1 AND has_poster = 1 AND has_subtitle = 1)")
        elif filter_by == "failed":
            clauses.append("(scrape_status = 'failed' OR subtitle_status = 'failed' OR (code = '' AND custom_code = ''))")
        elif filter_by == "scraped":
            clauses.append("(has_nfo = 1 OR has_poster = 1)")

        if favorite_only:
            clauses.append("is_favorite = 1")
        if actor.strip():
            clauses.append("actors_json LIKE ?")
            params.append(f'%"{actor.strip()}"%')
        if genre.strip():
            clauses.append("genres_json LIKE ?")
            params.append(f'%"{genre.strip()}"%')
        if studio.strip():
            clauses.append("studio = ?")
            params.append(studio.strip())

        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(code LIKE ? OR custom_code LIKE ? OR filename LIKE ? OR title LIKE ? OR actors_json LIKE ? OR studio LIKE ? OR genres_json LIKE ?)"
            )
            params.extend([like, like, like, like, like, like, like])

        order_map = {
            "updated": "updated_at DESC, id DESC",
            "release_date": "release_date DESC, id DESC",
            "code": "COALESCE(NULLIF(custom_code, ''), code, filename) ASC",
            "size": "file_size DESC",
            "recent_played": "last_played_at DESC, id DESC",
        }
        order_sql = order_map.get(sort_by, order_map["updated"])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM videos {where} ORDER BY {order_sql}"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    def get_stats(self) -> dict[str, int]:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN has_nfo = 1 AND has_poster = 1 THEN 1 ELSE 0 END) AS scraped,
                    SUM(CASE WHEN has_nfo = 0 OR has_poster = 0 THEN 1 ELSE 0 END) AS missing_scrape,
                    SUM(CASE WHEN has_subtitle = 1 THEN 1 ELSE 0 END) AS with_subtitle,
                    SUM(CASE WHEN has_subtitle = 0 THEN 1 ELSE 0 END) AS missing_subtitle,
                    SUM(CASE WHEN has_nfo = 1 AND has_poster = 1 AND has_subtitle = 1 THEN 1 ELSE 0 END) AS complete,
                    SUM(CASE WHEN code = '' AND custom_code = '' THEN 1 ELSE 0 END) AS unknown_code
                FROM videos
                """
            ).fetchone()
            dup_row = conn.execute(
                """
                SELECT COUNT(*) AS dup_groups FROM (
                    SELECT UPPER(COALESCE(NULLIF(custom_code, ''), code)) AS eff, UPPER(COALESCE(part, '')) AS p
                    FROM videos
                    WHERE COALESCE(NULLIF(custom_code, ''), code) != ''
                    GROUP BY eff, p
                    HAVING COUNT(*) > 1
                )
                """
            ).fetchone()
            stats = {k: int(row[k] or 0) for k in row.keys()}
            stats["duplicate_groups"] = int(dup_row["dup_groups"] or 0) if dup_row else 0
            return stats

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> VideoRecord:
        effective = row["custom_code"] or row["code"] or ""
        try:
            actors = json.loads(row["actors_json"] or "[]")
        except json.JSONDecodeError:
            actors = []
        try:
            genres = json.loads(row["genres_json"] or "[]")
        except json.JSONDecodeError:
            genres = []
        return VideoRecord(
            id=row["id"],
            file_path=row["file_path"],
            dir_path=row["dir_path"],
            filename=row["filename"],
            file_size=row["file_size"],
            code=row["code"],
            custom_code=row["custom_code"],
            effective_code=effective,
            is_uncensored_leak=bool(row["is_uncensored_leak"]),
            has_chinese_sub_tag=bool(row["has_chinese_sub_tag"]),
            part=row["part"],
            title=row["title"],
            release_date=row["release_date"],
            studio=row["studio"],
            actors=actors,
            genres=genres,
            has_nfo=bool(row["has_nfo"]),
            has_poster=bool(row["has_poster"]),
            has_fanart=bool(row["has_fanart"]),
            has_subtitle=bool(row["has_subtitle"]),
            poster_path=row["poster_path"],
            fanart_path=row["fanart_path"],
            nfo_path=row["nfo_path"],
            subtitle_path=row["subtitle_path"],
            scrape_status=row["scrape_status"],
            subtitle_status=row["subtitle_status"],
            last_error=row["last_error"],
            updated_at=row["updated_at"],
            is_favorite=bool(row["is_favorite"]) if "is_favorite" in row.keys() else False,
            play_count=int(row["play_count"] or 0) if "play_count" in row.keys() else 0,
            resume_seconds=float(row["resume_seconds"] or 0.0) if "resume_seconds" in row.keys() else 0.0,
            last_played_at=(row["last_played_at"] or "") if "last_played_at" in row.keys() else "",
        )
