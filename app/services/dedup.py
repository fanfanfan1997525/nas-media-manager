"""Duplicate JAV detection, best-copy ranking, and seed-safe relocation (hardlink + qBittorrent + Transmission)."""

from __future__ import annotations

import os
import re
import shutil
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import AppConfig, DedupConfig
from app.database import Database
from app.models import VideoRecord
from app.services.scanner import MediaScanner
from app.utils.qbittorrent import QBittorrentClient, TorrentMatch
from app.utils.transmission import TransmissionClient, TrTorrentMatch

_QUALITY_4K_RE = re.compile(r"(?:^|[\s._-])(4k|2160p|uhd)(?=$|[\s._-])", re.IGNORECASE)
_QUALITY_1080_RE = re.compile(r"(?:^|[\s._-])(1080p|fhd)(?=$|[\s._-])", re.IGNORECASE)


@dataclass
class DownloaderContext:
    qb_client: Optional[QBittorrentClient] = None
    qb_index: Optional[dict[str, TorrentMatch]] = None
    qb_connected: bool = False
    qb_message: str = "未启用"
    tr_client: Optional[TransmissionClient] = None
    tr_index: Optional[dict[str, TrTorrentMatch]] = None
    tr_connected: bool = False
    tr_message: str = "未启用"

    @property
    def any_connected(self) -> bool:
        return self.qb_connected or self.tr_connected

    def close(self) -> None:
        if self.qb_client is not None:
            self.qb_client.close()
        if self.tr_client is not None:
            self.tr_client.close()


def score_video_for_keep(record: VideoRecord, cfg: DedupConfig) -> tuple[float, list[str]]:
    """Compute a transparent keep-priority score for a video inside a duplicate group."""
    score = 0.0
    reasons: list[str] = []

    if record.is_favorite:
        score += 100.0
        reasons.append("已收藏 +100")

    if cfg.prefer_extended_edition and record.is_uncensored_leak:
        score += 40.0
        reasons.append("U版/扩展版 +40")

    has_any_sub = record.has_subtitle or record.has_chinese_sub_tag
    if cfg.prefer_chinese_sub and has_any_sub:
        score += 30.0
        reasons.append("有中字 +30")
        if record.has_chinese_sub_tag:
            score += 5.0
            reasons.append("内嵌/硬字幕 +5")

    if _QUALITY_4K_RE.search(record.filename):
        score += 15.0
        reasons.append("4K画质 +15")
    elif _QUALITY_1080_RE.search(record.filename):
        score += 6.0
        reasons.append("1080P +6")

    # Larger file size usually means higher bitrate/better encoding (capped at +25)
    size_gb = (record.file_size or 0) / (1024 ** 3)
    size_bonus = min(25.0, round(size_gb * 2.0, 2))
    if size_bonus > 0:
        score += size_bonus
        reasons.append(f"体积 {size_gb:.2f}GB +{size_bonus:.1f}")

    if record.has_nfo and record.has_poster:
        score += 4.0
        reasons.append("已完整刮削 +4")

    return round(score, 2), reasons


def inspect_seeding_safety(video_path: Path, ctx: DownloaderContext) -> dict:
    """Determine whether moving this file can be done without breaking qBittorrent/Transmission seeding."""
    nlink = 1
    try:
        nlink = os.stat(video_path).st_nlink
    except OSError:
        nlink = 1

    # 1. Hardlink check: if st_nlink > 1, another link (e.g. downloads/qb/ or tr/) keeps seeding intact!
    if nlink > 1:
        return {
            "seed_status": "hardlinked",
            "safe_to_move": True,
            "nlink": nlink,
            "label": f"已硬链接 (nlink={nlink}，移动不影响原做种)",
            "downloader": "",
            "torrent_name": "",
        }

    # 2. Check qBittorrent active torrents
    if ctx.qb_connected and ctx.qb_client is not None and ctx.qb_index is not None:
        qb_path = ctx.qb_client.local_to_qb_path(str(video_path)).lower()
        qb_match = ctx.qb_index.get(qb_path)
        if qb_match is not None:
            if qb_match.is_pack_torrent:
                return {
                    "seed_status": "pack_torrent",
                    "safe_to_move": False,
                    "nlink": nlink,
                    "label": f"qB 合集种子 ({qb_match.torrent_name})，为防断种自动跳过",
                    "downloader": "qbittorrent",
                    "torrent_name": qb_match.torrent_name,
                }
            return {
                "seed_status": "qb_torrent",
                "safe_to_move": True,
                "nlink": nlink,
                "label": "qB 做种中 (将通过 qB API 无损迁移，不断种)",
                "downloader": "qbittorrent",
                "torrent_name": qb_match.torrent_name,
            }

    # 3. Check Transmission active torrents
    if ctx.tr_connected and ctx.tr_client is not None and ctx.tr_index is not None:
        tr_path = ctx.tr_client.local_to_tr_path(str(video_path)).lower()
        tr_match = ctx.tr_index.get(tr_path)
        if tr_match is not None:
            if tr_match.is_pack_torrent:
                return {
                    "seed_status": "pack_torrent",
                    "safe_to_move": False,
                    "nlink": nlink,
                    "label": f"TR 合集种子 ({tr_match.torrent_name})，为防断种自动跳过",
                    "downloader": "transmission",
                    "torrent_name": tr_match.torrent_name,
                }
            return {
                "seed_status": "tr_torrent",
                "safe_to_move": True,
                "nlink": nlink,
                "label": "TR 做种中 (将通过 Transmission RPC 无损迁移，不断种)",
                "downloader": "transmission",
                "torrent_name": tr_match.torrent_name,
            }

    # 4. Connected to at least one downloader, and file is not in any active torrent
    if ctx.any_connected:
        return {
            "seed_status": "not_seeding",
            "safe_to_move": True,
            "nlink": nlink,
            "label": "下载器中未在做种 (可直接安全移动)",
            "downloader": "",
            "torrent_name": "",
        }

    # 5. Standalone file and neither qB nor TR is connected
    return {
        "seed_status": "unknown_standalone",
        "safe_to_move": False,
        "nlink": nlink,
        "label": "独立文件 (nlink=1，未连 qB/TR，直接移动可能断种)",
        "downloader": "",
        "torrent_name": "",
    }


class DedupService:
    """Detects duplicate JAV movies and relocates redundant copies into a '重复' directory."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _connect_downloaders(self, cfg: AppConfig) -> DownloaderContext:
        ctx = DownloaderContext()
        exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in cfg.scraper.video_extensions}

        if cfg.dedup.qb_enabled and cfg.dedup.qb_url.strip():
            qb = QBittorrentClient(cfg.dedup)
            try:
                idx = qb.build_path_index(exts)
                ctx.qb_client = qb
                ctx.qb_index = idx
                ctx.qb_connected = True
                ctx.qb_message = f"已连接，索引 {len(idx)} 个做种文件"
            except Exception as exc:
                qb.close()
                ctx.qb_message = f"连接失败: {exc}"

        if cfg.dedup.tr_enabled and cfg.dedup.tr_url.strip():
            tr = TransmissionClient(cfg.dedup)
            try:
                idx = tr.build_path_index(exts)
                ctx.tr_client = tr
                ctx.tr_index = idx
                ctx.tr_connected = True
                ctx.tr_message = f"已连接，索引 {len(idx)} 个做种文件"
            except Exception as exc:
                tr.close()
                ctx.tr_message = f"连接失败: {exc}"

        return ctx

    def test_downloaders(self, cfg: AppConfig) -> dict:
        result: dict = {
            "qbittorrent": {"enabled": cfg.dedup.qb_enabled, "ok": False, "detail": "未启用"},
            "transmission": {"enabled": cfg.dedup.tr_enabled, "ok": False, "detail": "未启用"},
        }
        if cfg.dedup.qb_enabled and cfg.dedup.qb_url.strip():
            qb = QBittorrentClient(cfg.dedup)
            try:
                ok, detail = qb.test_connection()
                result["qbittorrent"] = {"enabled": True, "ok": ok, "detail": detail}
            finally:
                qb.close()
        elif cfg.dedup.qb_enabled:
            result["qbittorrent"]["detail"] = "已启用但未填写 WebUI 地址"

        if cfg.dedup.tr_enabled and cfg.dedup.tr_url.strip():
            tr = TransmissionClient(cfg.dedup)
            try:
                ok, detail = tr.test_connection()
                result["transmission"] = {"enabled": True, "ok": ok, "detail": detail}
            finally:
                tr.close()
        elif cfg.dedup.tr_enabled:
            result["transmission"]["detail"] = "已启用但未填写 RPC 地址"

        return result

    def detect_duplicates(self, cfg: AppConfig) -> dict:
        """Scan SQLite library and return all duplicate groups with keep recommendations and seed safety."""
        records = self.db.list_videos(filter_by="all", sort_by="code")
        buckets: dict[tuple[str, str], list[VideoRecord]] = defaultdict(list)

        dup_root: Optional[Path] = None
        if cfg.dedup.duplicate_dir.strip():
            try:
                dup_root = Path(cfg.dedup.duplicate_dir.strip()).resolve()
            except OSError:
                dup_root = None

        for rec in records:
            code = rec.effective_code.strip().upper()
            if not code:
                continue
            p = Path(rec.file_path)
            if not p.exists():
                continue
            if dup_root is not None:
                try:
                    if dup_root in p.resolve().parents:
                        continue
                except OSError:
                    pass
            key = (code, (rec.part or "").strip().upper())
            buckets[key].append(rec)

        ctx = self._connect_downloaders(cfg)
        try:
            groups = []
            total_dup_files = 0
            reclaimable_bytes = 0

            for (code, part), items in sorted(buckets.items(), key=lambda x: (x[0][0], x[0][1])):
                if len(items) < 2:
                    continue

                scored_items = []
                for rec in items:
                    score, reasons = score_video_for_keep(rec, cfg.dedup)
                    safety = inspect_seeding_safety(Path(rec.file_path), ctx)
                    scored_items.append(
                        {
                            "video": rec.model_dump(),
                            "score": score,
                            "reasons": reasons,
                            **safety,
                        }
                    )

                scored_items.sort(
                    key=lambda x: (x["score"], x["video"]["file_size"], -x["video"]["id"]),
                    reverse=True,
                )
                keep_id = scored_items[0]["video"]["id"]
                for entry in scored_items:
                    entry["recommended_keep"] = entry["video"]["id"] == keep_id

                total_dup_files += len(scored_items) - 1
                reclaimable_bytes += sum(x["video"]["file_size"] for x in scored_items[1:])

                groups.append(
                    {
                        "group_key": f"{code}:{part}" if part else code,
                        "code": code,
                        "part": part,
                        "count": len(scored_items),
                        "recommended_keep_id": keep_id,
                        "items": scored_items,
                    }
                )

            return {
                "groups": groups,
                "group_count": len(groups),
                "duplicate_file_count": total_dup_files,
                "reclaimable_bytes": reclaimable_bytes,
                "duplicate_dir": cfg.dedup.duplicate_dir,
                "protect_seeding": cfg.dedup.protect_seeding,
                "qb_connected": ctx.qb_connected,
                "qb_message": ctx.qb_message,
                "tr_connected": ctx.tr_connected,
                "tr_message": ctx.tr_message,
            }
        finally:
            ctx.close()

    def resolve_duplicates(
        self,
        cfg: AppConfig,
        *,
        keep_overrides: Optional[dict[str, int]] = None,
        target_group_keys: Optional[list[str]] = None,
        force_unsafe: bool = False,
    ) -> dict:
        """Move all non-kept copies in target duplicate groups into cfg.dedup.duplicate_dir."""
        report = self.detect_duplicates(cfg)
        groups = report["groups"]
        if target_group_keys:
            allowed = set(target_group_keys)
            groups = [g for g in groups if g["group_key"] in allowed]

        if not groups:
            return {
                "success": True,
                "moved": 0,
                "skipped": 0,
                "failed": 0,
                "details": [],
                "message": "没有需要处理的重复影片",
            }

        dup_dir = Path(cfg.dedup.duplicate_dir.strip() or "/media/重复")
        dup_dir.mkdir(parents=True, exist_ok=True)

        ctx = self._connect_downloaders(cfg)
        moved = 0
        skipped = 0
        failed = 0
        details: list[dict] = []

        try:
            for group in groups:
                gkey = group["group_key"]
                keep_id = (keep_overrides or {}).get(gkey, group["recommended_keep_id"])
                valid_ids = {entry["video"]["id"] for entry in group["items"]}
                if keep_id not in valid_ids:
                    keep_id = group["recommended_keep_id"]

                for entry in group["items"]:
                    vid = entry["video"]["id"]
                    if vid == keep_id:
                        continue

                    record = self.db.get_video(vid)
                    if not record:
                        continue
                    res = self._move_single_duplicate(
                        record,
                        cfg,
                        dup_dir=dup_dir,
                        ctx=ctx,
                        force_unsafe=force_unsafe,
                    )
                    details.append(res)
                    if res["status"] == "moved":
                        moved += 1
                    elif res["status"] == "skipped":
                        skipped += 1
                    else:
                        failed += 1
        finally:
            ctx.close()

        summary = f"重复清理完成：已移动 {moved} 份到「{dup_dir}」，保护跳过 {skipped} 份，失败 {failed} 份"
        self.db.add_log("INFO", "dedup", summary)
        return {
            "success": failed == 0,
            "moved": moved,
            "skipped": skipped,
            "failed": failed,
            "details": details,
            "message": summary,
        }

    def _move_single_duplicate(
        self,
        record: VideoRecord,
        cfg: AppConfig,
        *,
        dup_dir: Path,
        ctx: DownloaderContext,
        force_unsafe: bool,
    ) -> dict:
        video_path = Path(record.file_path)
        if not video_path.exists():
            self.db.delete_video(record.id)
            return {
                "video_id": record.id,
                "code": record.effective_code,
                "filename": record.filename,
                "status": "skipped",
                "reason": "源文件已不存在，已同步清理索引",
            }

        safety = inspect_seeding_safety(video_path, ctx)
        seed_status = safety["seed_status"]

        if seed_status == "pack_torrent":
            msg = f"[{record.effective_code}] {record.filename}: {safety['label']}"
            self.db.add_log("WARN", "dedup", msg)
            return {
                "video_id": record.id,
                "code": record.effective_code,
                "filename": record.filename,
                "status": "skipped",
                "reason": safety["label"],
            }

        if seed_status == "unknown_standalone" and cfg.dedup.protect_seeding and not force_unsafe:
            reason = "为保护做种已跳过（非硬链接且未连接 qB/TR）；请在设置中对接 qBittorrent / Transmission 实现无损迁移，或关闭保护后手动移动"
            self.db.add_log("WARN", "dedup", f"[{record.effective_code}] {record.filename}: {reason}")
            return {
                "video_id": record.id,
                "code": record.effective_code,
                "filename": record.filename,
                "status": "skipped",
                "reason": reason,
            }

        is_single = MediaScanner.is_single_video_folder(video_path, cfg.scraper)
        dest_folder = self._choose_destination_folder(video_path, record.effective_code, cfg, dup_dir)

        try:
            # Strategy 1: Seed-safe move via qBittorrent setLocation API
            if seed_status == "qb_torrent" and ctx.qb_client is not None and ctx.qb_index is not None:
                qb_path = ctx.qb_client.local_to_qb_path(str(video_path)).lower()
                match = ctx.qb_index.get(qb_path)
                if match is None:
                    raise RuntimeError("qBittorrent 种子记录已失效")

                torrent_has_subfolder = match.content_path.rstrip("/") != f"{match.save_path.rstrip('/')}/{video_path.name}"
                target_parent = dest_folder.parent if torrent_has_subfolder else dest_folder
                target_parent.mkdir(parents=True, exist_ok=True)
                qb_dest_str = ctx.qb_client.local_to_qb_path(str(target_parent))
                ctx.qb_client.set_location(match.torrent_hash, qb_dest_str)

                for _ in range(12):
                    if not video_path.exists():
                        break
                    time.sleep(0.3)

                actual_dest = target_parent / video_path.parent.name if torrent_has_subfolder else dest_folder
                actual_dest.mkdir(parents=True, exist_ok=True)
                self._move_remaining_sidecars(video_path, actual_dest, is_single=is_single)
                self._cleanup_empty_dir(video_path.parent)
                self.db.delete_video(record.id)
                msg = f"[{record.effective_code}] 已通过 qBittorrent 无损迁移做种路径: {record.filename} -> {actual_dest}"
                self.db.add_log("INFO", "dedup", msg)
                return {
                    "video_id": record.id,
                    "code": record.effective_code,
                    "filename": record.filename,
                    "status": "moved",
                    "mode": "qb_setLocation",
                    "destination": str(actual_dest),
                    "reason": "已通过 qBittorrent 无损迁移（做种不断）",
                }

            # Strategy 2: Seed-safe move via Transmission RPC torrent-set-location (move=true)
            if seed_status == "tr_torrent" and ctx.tr_client is not None and ctx.tr_index is not None:
                tr_path = ctx.tr_client.local_to_tr_path(str(video_path)).lower()
                tr_match = ctx.tr_index.get(tr_path)
                if tr_match is None:
                    raise RuntimeError("Transmission 种子记录已失效")

                target_parent = dest_folder.parent if tr_match.has_subfolder else dest_folder
                target_parent.mkdir(parents=True, exist_ok=True)
                tr_dest_str = ctx.tr_client.local_to_tr_path(str(target_parent))
                ctx.tr_client.set_location(tr_match.torrent_id, tr_dest_str)

                for _ in range(12):
                    if not video_path.exists():
                        break
                    time.sleep(0.3)

                actual_dest = target_parent / video_path.parent.name if tr_match.has_subfolder else dest_folder
                actual_dest.mkdir(parents=True, exist_ok=True)
                self._move_remaining_sidecars(video_path, actual_dest, is_single=is_single)
                self._cleanup_empty_dir(video_path.parent)
                self.db.delete_video(record.id)
                msg = f"[{record.effective_code}] 已通过 Transmission 无损迁移做种路径: {record.filename} -> {actual_dest}"
                self.db.add_log("INFO", "dedup", msg)
                return {
                    "video_id": record.id,
                    "code": record.effective_code,
                    "filename": record.filename,
                    "status": "moved",
                    "mode": "tr_setLocation",
                    "destination": str(actual_dest),
                    "reason": "已通过 Transmission 无损迁移（做种不断）",
                }

            # Strategy 3: Direct filesystem move (hardlinked / not seeding / user-confirmed)
            if is_single:
                dest_folder.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(video_path.parent), str(dest_folder))
                final_dest = dest_folder
            else:
                dest_folder.mkdir(parents=True, exist_ok=True)
                shutil.move(str(video_path), str(dest_folder / video_path.name))
                self._move_remaining_sidecars(video_path, dest_folder, is_single=False)
                final_dest = dest_folder / video_path.name

            self.db.delete_video(record.id)
            mode_note = "已硬链接，原做种不受影响" if seed_status == "hardlinked" else "直接移动归档"
            msg = f"[{record.effective_code}] 已移动重复影片 ({mode_note}): {record.filename} -> {final_dest}"
            self.db.add_log("INFO", "dedup", msg)
            return {
                "video_id": record.id,
                "code": record.effective_code,
                "filename": record.filename,
                "status": "moved",
                "mode": seed_status,
                "destination": str(final_dest),
                "reason": mode_note,
            }
        except Exception as exc:
            err = f"[{record.effective_code}] 移动失败: {exc}"
            self.db.add_log("ERROR", "dedup", err)
            return {
                "video_id": record.id,
                "code": record.effective_code,
                "filename": record.filename,
                "status": "failed",
                "reason": str(exc),
            }

    @staticmethod
    def _choose_destination_folder(
        video_path: Path, code: str, cfg: AppConfig, dup_dir: Path
    ) -> Path:
        """Build a collision-free destination folder inside dup_dir preserving relative structure."""
        folder = video_path.parent
        rel_dir: Optional[Path] = None
        for raw_root in cfg.scraper.media_dirs:
            try:
                rel_dir = folder.resolve().relative_to(Path(raw_root).resolve())
                break
            except Exception:
                continue

        if rel_dir and str(rel_dir) not in (".", ""):
            base_dest = dup_dir / rel_dir
        else:
            base_dest = dup_dir / (code or folder.name or video_path.stem)

        candidate = base_dest
        idx = 2
        while candidate.exists():
            candidate = base_dest.parent / f"{base_dest.name}_{idx}"
            idx += 1
        return candidate

    @staticmethod
    def _move_remaining_sidecars(video_path: Path, dest_folder: Path, *, is_single: bool) -> None:
        src_folder = video_path.parent
        if not src_folder.exists():
            return
        stem_lower = video_path.stem.lower()
        sidecar_exts = {".nfo", ".jpg", ".jpeg", ".png", ".webp", ".srt", ".ass", ".ssa", ".vtt", ".sub"}
        for item in list(src_folder.iterdir()):
            if item == video_path:
                continue
            if item.is_dir():
                if is_single and item.name.lower() in (".actors", "extrafanart"):
                    target = dest_folder / item.name
                    if not target.exists():
                        shutil.move(str(item), str(target))
                continue
            if item.suffix.lower() not in sidecar_exts:
                continue
            if is_single or item.stem.lower().startswith(stem_lower):
                target = dest_folder / item.name
                if not target.exists():
                    shutil.move(str(item), str(target))

    @staticmethod
    def _cleanup_empty_dir(folder: Path) -> None:
        try:
            if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
