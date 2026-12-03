"""Recursive media directory scanner for in-place ZSpace 极影视 libraries."""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path
from typing import Optional

from app.config import ScraperConfig
from app.database import Database
from app.nfo.writer import read_nfo_summary
from app.utils.code_parser import parse_jav_code
from app.utils.subtitle_utils import find_existing_subtitle

_SKIP_DIR_NAMES = {".actors", "extrafanart", "extrathumbs", "@eadir", "#recycle", ".git", "__pycache__"}


class MediaScanner:
    """Scans mounted media directories and syncs local file states to SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def scan(self, cfg: ScraperConfig, extra_ignore_dirs: Optional[list[str]] = None) -> dict[str, int]:
        exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in cfg.video_extensions}
        min_bytes = max(0, int(cfg.min_file_size_mb)) * 1024 * 1024
        ignore_words = [w.lower().strip() for w in cfg.ignore_keywords if w.strip()]
        ignore_dir_names = set(_SKIP_DIR_NAMES)
        for d in cfg.ignore_dirs:
            if d.strip():
                ignore_dir_names.add(d.strip().lower())
        ignore_abs_paths: set[Path] = set()
        for raw in extra_ignore_dirs or []:
            if raw and raw.strip():
                try:
                    ignore_abs_paths.add(Path(raw.strip()).resolve())
                except OSError:
                    pass

        discovered_by_dir: dict[Path, list[Path]] = defaultdict(list)

        for raw_dir in cfg.media_dirs:
            root = Path(raw_dir)
            if not root.exists() or not root.is_dir():
                self.db.add_log("WARN", "scanner", f"媒体目录不存在或不可访问: {root}")
                continue

            for dirpath, dirnames, filenames in os.walk(root):
                cur_dir = Path(dirpath)
                # Prune hidden/system/duplicate directories in place
                kept_dirs = []
                for d in dirnames:
                    if d.startswith(".") or d.lower() in ignore_dir_names:
                        continue
                    try:
                        if (cur_dir / d).resolve() in ignore_abs_paths:
                            continue
                    except OSError:
                        pass
                    kept_dirs.append(d)
                dirnames[:] = kept_dirs
                for fname in filenames:
                    fpath = cur_dir / fname
                    if fpath.suffix.lower() not in exts:
                        continue
                    fname_lower = fname.lower()
                    if any(w in fname_lower for w in ignore_words):
                        continue
                    try:
                        size = fpath.stat().st_size
                    except OSError:
                        continue
                    if size < min_bytes and fpath.suffix.lower() != ".strm":
                        continue
                    discovered_by_dir[cur_dir].append(fpath)

        seen_paths: set[str] = set()
        scanned_count = 0

        for folder, videos in discovered_by_dir.items():
            is_single = len(videos) == 1
            for video_path in videos:
                path_str = str(video_path)
                seen_paths.add(path_str)
                self.refresh_single_video(video_path, is_single_video_dir=is_single)
                scanned_count += 1

        removed_count = self.db.remove_missing_paths(seen_paths)
        self.db.add_log(
            "INFO",
            "scanner",
            f"目录扫描完成：共发现 {scanned_count} 个视频，清理已删除记录 {removed_count} 条",
        )
        return {"scanned": scanned_count, "removed": removed_count}

    def refresh_single_video(self, video_path: Path, *, is_single_video_dir: bool) -> int:
        parsed = parse_jav_code(video_path)
        folder = video_path.parent
        stem = video_path.stem

        nfo_file = self._find_nfo(folder, stem, is_single_video_dir)
        poster_file = self._find_artwork(folder, stem, "poster", is_single_video_dir)
        fanart_file = self._find_artwork(folder, stem, "fanart", is_single_video_dir)
        sub_file = find_existing_subtitle(video_path)

        nfo_meta = read_nfo_summary(nfo_file) if nfo_file else {}
        try:
            file_size = video_path.stat().st_size
        except OSError:
            file_size = 0

        return self.db.upsert_scanned_video(
            file_path=str(video_path),
            dir_path=str(folder),
            filename=video_path.name,
            file_size=file_size,
            code=parsed.code,
            is_uncensored_leak=parsed.is_uncensored_leak,
            has_chinese_sub_tag=parsed.has_chinese_sub_tag,
            part=parsed.part,
            has_nfo=nfo_file is not None,
            has_poster=poster_file is not None,
            has_fanart=fanart_file is not None,
            has_subtitle=sub_file is not None,
            poster_path=str(poster_file) if poster_file else "",
            fanart_path=str(fanart_file) if fanart_file else "",
            nfo_path=str(nfo_file) if nfo_file else "",
            subtitle_path=str(sub_file) if sub_file else "",
            title=nfo_meta.get("title", ""),
            release_date=nfo_meta.get("release_date", ""),
            studio=nfo_meta.get("studio", ""),
            actors=nfo_meta.get("actors") or None,
            genres=nfo_meta.get("genres") or None,
        )

    @staticmethod
    def is_single_video_folder(video_path: Path, cfg: ScraperConfig) -> bool:
        exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in cfg.video_extensions}
        min_bytes = max(0, int(cfg.min_file_size_mb)) * 1024 * 1024
        count = 0
        if not video_path.parent.exists():
            return True
        for p in video_path.parent.iterdir():
            if not p.is_file() or p.suffix.lower() not in exts:
                continue
            try:
                if p.stat().st_size >= min_bytes or p.suffix.lower() == ".strm":
                    count += 1
            except OSError:
                continue
        return count <= 1

    @staticmethod
    def _find_nfo(folder: Path, stem: str, is_single: bool) -> Optional[Path]:
        candidates = [folder / f"{stem}.nfo"]
        if is_single:
            candidates.append(folder / "movie.nfo")
        for c in candidates:
            if c.exists() and c.stat().st_size > 20:
                return c
        return None

    @staticmethod
    def _find_artwork(folder: Path, stem: str, kind: str, is_single: bool) -> Optional[Path]:
        candidates = [
            folder / f"{stem}-{kind}.jpg",
            folder / f"{stem}-{kind}.png",
        ]
        if is_single:
            candidates.extend([folder / f"{kind}.jpg", folder / f"{kind}.png"])
            if kind == "poster":
                candidates.extend([folder / "cover.jpg", folder / "folder.jpg"])
        for c in candidates:
            if c.exists() and c.stat().st_size > 500:
                return c
        return None
