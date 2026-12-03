"""Orchestration pipeline for custom metadata scraping, subtitle fetching, and batch execution."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.config import ConfigManager
from app.database import Database
from app.models import ConnectivityReport, SubtitleCandidate, TaskResult
from app.nfo.writer import write_nfo_files
from app.scrapers.html_source import HtmlMetadataScraper
from app.services.dedup import DedupService
from app.services.scanner import MediaScanner
from app.subtitles.manager import SubtitleManager
from app.utils.http_client import ProxyHttpClient
from app.utils.image_processor import ArtworkManager
from app.utils.subtitle_utils import (
    convert_traditional_to_simplified,
    decode_subtitle_bytes,
    extract_subtitle_from_payload,
    find_existing_subtitle,
    validate_subtitle_text,
)


class ScrapePipeline:
    """Coordinates scanning, metadata scraping, subtitle downloading, and background batch jobs."""

    def __init__(self, config_mgr: ConfigManager, db: Database) -> None:
        self.config_mgr = config_mgr
        self.db = db
        self.scanner = MediaScanner(db)
        self.dedup = DedupService(db)
        self._job_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._job_state: dict = {
            "running": False,
            "mode": "",
            "total": 0,
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "current": "",
            "started_at": "",
            "finished_at": "",
        }

    def get_job_state(self) -> dict:
        with self._job_lock:
            return dict(self._job_state)

    def cancel_batch(self) -> bool:
        with self._job_lock:
            if not self._job_state["running"]:
                return False
            self._cancel_event.set()
            self.db.add_log("WARN", "batch", "收到取消请求，将在当前条目完成后停止批量任务")
            return True

    def _build_http_client(self) -> ProxyHttpClient:
        cfg = self.config_mgr.config
        return ProxyHttpClient(
            proxy_config=cfg.proxy,
            user_agent=cfg.metadata_source.user_agent,
            timeout=cfg.metadata_source.timeout,
        )

    def scan_media(self) -> dict[str, int]:
        cfg = self.config_mgr.config
        extra_ignore = [cfg.dedup.duplicate_dir] if cfg.dedup.duplicate_dir.strip() else []
        res = self.scanner.scan(cfg.scraper, extra_ignore_dirs=extra_ignore)
        if cfg.dedup.auto_dedup_on_scan:
            try:
                dedup_res = self.dedup.resolve_duplicates(cfg, force_unsafe=False)
                res["dedup_moved"] = int(dedup_res.get("moved", 0))
            except Exception as exc:
                self.db.add_log("ERROR", "dedup", f"自动去重异常: {exc}")
        return res

    def detect_duplicates(self) -> dict:
        return self.dedup.detect_duplicates(self.config_mgr.config)

    def resolve_duplicates(
        self,
        *,
        keep_overrides: Optional[dict[str, int]] = None,
        group_keys: Optional[list[str]] = None,
        force_unsafe: bool = False,
    ) -> dict:
        return self.dedup.resolve_duplicates(
            self.config_mgr.config,
            keep_overrides=keep_overrides,
            target_group_keys=group_keys,
            force_unsafe=force_unsafe,
        )

    def test_downloaders(self) -> dict:
        return self.dedup.test_downloaders(self.config_mgr.config)

    def scrape_video(
        self,
        video_id: int,
        *,
        download_subtitle: bool = True,
        force: bool = False,
    ) -> TaskResult:
        cfg = self.config_mgr.config
        record = self.db.get_video(video_id)
        if not record:
            return TaskResult(success=False, message="未找到对应视频记录", video_id=video_id)

        video_path = Path(record.file_path)
        if not video_path.exists():
            return TaskResult(success=False, message=f"视频文件不存在: {video_path}", video_id=video_id)

        code = record.effective_code.strip().upper()
        if not code:
            msg = f"无法从文件名识别媒体编号，请手动设置编号: {record.filename}"
            self.db.update_scrape_result(video_id, status="failed", last_error=msg)
            self.db.add_log("WARN", "scrape", msg)
            return TaskResult(success=False, message=msg, video_id=video_id)

        http = self._build_http_client()
        scraper = HtmlMetadataScraper(cfg.metadata_source, cfg.proxy, http_client=http)
        artwork_mgr = ArtworkManager(http, cfg.metadata_source, cfg.scraper)
        is_single = self.scanner.is_single_video_folder(video_path, cfg.scraper)

        try:
            self.db.add_log("INFO", "scrape", f"开始从自定义元数据源刮削 [{code}] ({record.filename})")
            meta = scraper.scrape(code)
            art = artwork_mgr.process_artwork(
                meta,
                video_path,
                is_single_video_dir=is_single,
                force_overwrite=force,
            )

            # Subtitle step (optional)
            sub_msg = ""
            existing_sub = find_existing_subtitle(video_path)
            has_sub = existing_sub is not None
            sub_path_str = str(existing_sub) if existing_sub else ""

            if download_subtitle and cfg.subtitle.enabled:
                if force or not (cfg.subtitle.skip_if_exists and has_sub):
                    sub_res = self.download_subtitle_only(video_id, force=force)
                    sub_msg = sub_res.message
                    updated_sub = find_existing_subtitle(video_path)
                    has_sub = updated_sub is not None
                    sub_path_str = str(updated_sub) if updated_sub else ""

            # Prefer canonical poster.jpg / fanart.jpg in NFO for single-video folders (best 极影视 compatibility)
            if is_single and (video_path.parent / "poster.jpg").exists():
                poster_name = "poster.jpg"
            else:
                poster_name = Path(art["poster_path"]).name if art.get("poster_path") else "poster.jpg"

            if is_single and (video_path.parent / "fanart.jpg").exists():
                fanart_name = "fanart.jpg"
            else:
                fanart_name = Path(art["fanart_path"]).name if art.get("fanart_path") else "fanart.jpg"

            nfo_path = write_nfo_files(
                meta,
                video_path,
                cfg.scraper,
                is_single_video_dir=is_single,
                is_uncensored_leak=record.is_uncensored_leak,
                has_chinese_sub=record.has_chinese_sub_tag or has_sub,
                poster_filename=poster_name,
                fanart_filename=fanart_name,
                force_overwrite=force or not record.has_nfo,
            )

            actor_names = [a.name for a in meta.actors]
            self.db.update_scrape_result(
                video_id,
                status="scraped",
                title=f"{meta.code} {meta.title}".strip(),
                release_date=meta.release_date,
                studio=meta.studio,
                actors=actor_names,
                genres=meta.genres,
                has_nfo=True,
                has_poster=bool(art.get("poster_path")),
                has_fanart=bool(art.get("fanart_path")),
                nfo_path=nfo_path,
                poster_path=art.get("poster_path", ""),
                fanart_path=art.get("fanart_path", ""),
                last_error="",
            )

            summary = f"[{code}] 刮削成功" + (f"；{sub_msg}" if sub_msg else "")
            self.db.add_log("INFO", "scrape", summary)
            return TaskResult(
                success=True,
                message=summary,
                video_id=video_id,
                code=code,
                details={
                    "nfo_path": nfo_path,
                    "poster_path": art.get("poster_path", ""),
                    "fanart_path": art.get("fanart_path", ""),
                    "subtitle_path": sub_path_str,
                },
            )
        except Exception as exc:
            err = f"[{code}] 刮削失败: {exc}"
            self.db.update_scrape_result(video_id, status="failed", last_error=str(exc))
            self.db.add_log("ERROR", "scrape", err)
            return TaskResult(success=False, message=err, video_id=video_id, code=code)

    def download_subtitle_only(self, video_id: int, *, force: bool = False) -> TaskResult:
        cfg = self.config_mgr.config
        record = self.db.get_video(video_id)
        if not record:
            return TaskResult(success=False, message="未找到对应视频记录", video_id=video_id)

        video_path = Path(record.file_path)
        if not video_path.exists():
            return TaskResult(success=False, message=f"视频文件不存在: {video_path}", video_id=video_id)

        existing = find_existing_subtitle(video_path)
        if existing and cfg.subtitle.skip_if_exists and not force:
            self.db.update_subtitle_result(
                video_id,
                status="downloaded",
                has_subtitle=True,
                subtitle_path=str(existing),
            )
            return TaskResult(
                success=True,
                message=f"已存在本地字幕: {existing.name}",
                video_id=video_id,
                code=record.effective_code,
            )

        code = record.effective_code.strip().upper()
        if not code:
            msg = f"无法识别番号，无法检索字幕: {record.filename}"
            self.db.update_subtitle_result(video_id, status="failed", last_error=msg)
            return TaskResult(success=False, message=msg, video_id=video_id)

        sub_mgr = SubtitleManager(cfg.subtitle, cfg.proxy, http_client=self._build_http_client())
        try:
            self.db.add_log("INFO", "subtitle", f"正在搜索 [{code}] 的中文字幕...")
            saved_path, chosen, msg = sub_mgr.auto_download(code, video_path)
            if saved_path:
                self.db.update_subtitle_result(
                    video_id,
                    status="downloaded",
                    has_subtitle=True,
                    subtitle_path=str(saved_path),
                    last_error="",
                )
                self.db.add_log("INFO", "subtitle", f"[{code}] {msg}")
                return TaskResult(
                    success=True,
                    message=msg,
                    video_id=video_id,
                    code=code,
                    details={
                        "subtitle_path": str(saved_path),
                        "provider": chosen.provider if chosen else "",
                    },
                )

            self.db.update_subtitle_result(video_id, status="not_found", last_error=msg)
            self.db.add_log("WARN", "subtitle", f"[{code}] {msg}")
            return TaskResult(success=False, message=msg, video_id=video_id, code=code)
        except Exception as exc:
            err = f"[{code}] 字幕下载失败: {exc}"
            self.db.update_subtitle_result(video_id, status="failed", last_error=str(exc))
            self.db.add_log("ERROR", "subtitle", err)
            return TaskResult(success=False, message=err, video_id=video_id, code=code)

    def search_subtitles(self, video_id: int, query_override: str = "") -> list[SubtitleCandidate]:
        cfg = self.config_mgr.config
        record = self.db.get_video(video_id)
        if not record:
            return []
        query = (query_override or record.effective_code).strip().upper()
        if not query:
            return []
        sub_mgr = SubtitleManager(cfg.subtitle, cfg.proxy, http_client=self._build_http_client())
        return sub_mgr.search_all(query)

    def apply_subtitle_candidate(self, video_id: int, candidate: SubtitleCandidate) -> TaskResult:
        cfg = self.config_mgr.config
        record = self.db.get_video(video_id)
        if not record:
            return TaskResult(success=False, message="未找到视频记录", video_id=video_id)
        video_path = Path(record.file_path)
        if not video_path.exists():
            return TaskResult(success=False, message="视频文件不存在", video_id=video_id)

        sub_mgr = SubtitleManager(cfg.subtitle, cfg.proxy, http_client=self._build_http_client())
        try:
            saved = sub_mgr.download_candidate(candidate, video_path)
            self.db.update_subtitle_result(
                video_id,
                status="downloaded",
                has_subtitle=True,
                subtitle_path=str(saved),
                last_error="",
            )
            msg = f"[{record.effective_code}] 已手动应用字幕 ({candidate.provider}): {saved.name}"
            self.db.add_log("INFO", "subtitle", msg)
            return TaskResult(
                success=True,
                message=msg,
                video_id=video_id,
                code=record.effective_code,
                details={"subtitle_path": str(saved)},
            )
        except Exception as exc:
            err = f"应用字幕失败: {exc}"
            self.db.add_log("ERROR", "subtitle", err)
            return TaskResult(success=False, message=err, video_id=video_id)

    def save_uploaded_subtitle(self, video_id: int, raw_bytes: bytes, filename: str) -> TaskResult:
        cfg = self.config_mgr.config
        record = self.db.get_video(video_id)
        if not record:
            return TaskResult(success=False, message="未找到视频记录", video_id=video_id)
        video_path = Path(record.file_path)
        if not video_path.exists():
            return TaskResult(success=False, message="视频文件不存在", video_id=video_id)

        try:
            extracted, ext = extract_subtitle_from_payload(raw_bytes, filename)
            text = decode_subtitle_bytes(extracted)
            if not validate_subtitle_text(text):
                return TaskResult(success=False, message="上传的文件不是有效的 SRT/ASS/VTT 字幕", video_id=video_id)
            if cfg.subtitle.convert_t2s:
                text = convert_traditional_to_simplified(text)

            sub_mgr = SubtitleManager(cfg.subtitle, cfg.proxy, http_client=self._build_http_client())
            target = sub_mgr.resolve_output_path(video_path, ext)
            target.write_text(text, encoding="utf-8")

            self.db.update_subtitle_result(
                video_id,
                status="downloaded",
                has_subtitle=True,
                subtitle_path=str(target),
                last_error="",
            )
            msg = f"[{record.effective_code}] 已保存上传字幕: {target.name}"
            self.db.add_log("INFO", "subtitle", msg)
            return TaskResult(success=True, message=msg, video_id=video_id, details={"subtitle_path": str(target)})
        except Exception as exc:
            return TaskResult(success=False, message=f"保存上传字幕失败: {exc}", video_id=video_id)

    def start_batch(
        self,
        mode: str = "missing_scrape",
        force: bool = False,
        video_ids: Optional[list[int]] = None,
        download_subtitle: bool = True,
    ) -> tuple[bool, str]:
        with self._job_lock:
            if self._job_state["running"]:
                return False, "已有批量任务正在运行中"

            if mode in ("selected_scrape", "selected_subtitle"):
                if not video_ids:
                    return False, "请先勾选至少一个视频"
                items = []
                seen_ids: set[int] = set()
                for vid in video_ids:
                    if vid in seen_ids:
                        continue
                    seen_ids.add(vid)
                    rec = self.db.get_video(int(vid))
                    if rec:
                        items.append(rec)
            elif mode == "missing_scrape":
                items = self.db.list_videos(filter_by="missing_scrape")
            elif mode == "missing_subtitle":
                items = self.db.list_videos(filter_by="missing_subtitle")
            elif mode == "all_scrape":
                items = self.db.list_videos(filter_by="all")
            else:
                return False, f"不支持的批量模式: {mode}"

            if not items:
                return False, "当前没有需要处理的视频条目"

            self._cancel_event.clear()
            self._job_state = {
                "running": True,
                "mode": mode,
                "total": len(items),
                "completed": 0,
                "succeeded": 0,
                "failed": 0,
                "current": "",
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "finished_at": "",
            }

        thread = threading.Thread(
            target=self._run_batch_worker,
            args=(items, mode, force, download_subtitle),
            daemon=True,
        )
        thread.start()
        action_label = "强制重刮" if force and "scrape" in mode else "批量任务"
        return True, f"已启动后台{action_label}（共 {len(items)} 项）"

    def _run_batch_worker(self, items: list, mode: str, force: bool, download_subtitle: bool = True) -> None:
        self.db.add_log("INFO", "batch", f"开始批量任务 [{mode}] (force={force})，共 {len(items)} 个视频")
        try:
            for item in items:
                if self._cancel_event.is_set():
                    self.db.add_log("WARN", "batch", "批量任务已手动停止")
                    break

                with self._job_lock:
                    self._job_state["current"] = item.effective_code or item.filename

                if mode in ("missing_subtitle", "selected_subtitle"):
                    res = self.download_subtitle_only(item.id, force=force)
                else:
                    res = self.scrape_video(item.id, download_subtitle=download_subtitle, force=force)

                with self._job_lock:
                    self._job_state["completed"] += 1
                    if res.success:
                        self._job_state["succeeded"] += 1
                    else:
                        self._job_state["failed"] += 1
        finally:
            with self._job_lock:
                self._job_state["running"] = False
                self._job_state["current"] = ""
                self._job_state["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                done_msg = (
                    f"批量任务结束：完成 {self._job_state['completed']}/{self._job_state['total']}，"
                    f"成功 {self._job_state['succeeded']}，失败 {self._job_state['failed']}"
                )
            self.db.add_log("INFO", "batch", done_msg)

    def test_connectivity(self) -> ConnectivityReport:
        cfg = self.config_mgr.config
        http = self._build_http_client()

        proxy_ok, proxy_detail = http.test_proxy()
        scraper = HtmlMetadataScraper(cfg.metadata_source, cfg.proxy, http_client=http)
        meta_ok, meta_url, meta_detail = scraper.test_connectivity()
        sub_mgr = SubtitleManager(cfg.subtitle, cfg.proxy, http_client=http)
        sub_report = sub_mgr.test_all_providers()

        report = ConnectivityReport(
            proxy_enabled=cfg.proxy.enabled,
            proxy_url=cfg.proxy.https_proxy or cfg.proxy.http_proxy,
            proxy_ok=proxy_ok,
            proxy_detail=proxy_detail,
            metadata_ok=meta_ok,
            metadata_url=meta_url,
            metadata_detail=meta_detail,
            subtitle_providers=sub_report,
        )
        self.db.add_log(
            "INFO",
            "network",
            f"连通性检测: Proxy={'OK' if proxy_ok else 'FAIL'} ({proxy_detail}) | MetadataSource={'OK' if meta_ok else 'FAIL'}",
        )
        return report
