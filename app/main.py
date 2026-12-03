"""FastAPI entry point, REST API routes, and background periodic scanner."""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Iterator, Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import __version__
from app.config import ConfigManager
from app.database import Database
from app.models import SubtitleCandidate
from app.nfo.writer import read_nfo_summary
from app.services.pipeline import ScrapePipeline
from app.utils.image_processor import sanitize_filename
from app.utils.subtitle_utils import decode_subtitle_bytes, subtitle_text_to_webvtt

STATIC_DIR = Path(__file__).parent / "static"
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_STREAM_CHUNK_SIZE = 1024 * 1024  # 1 MiB chunk for smooth LAN streaming

_VIDEO_MIME_MAP = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".mov": "video/quicktime",
    ".wmv": "video/x-ms-wmv",
    ".ts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".flv": "video/x-flv",
}


class ProgressUpdateRequest(BaseModel):
    seconds: float = 0.0
    increment_play: bool = False


class CodeUpdateRequest(BaseModel):
    custom_code: str


class ScrapeRequest(BaseModel):
    download_subtitle: bool = True
    force: bool = False


class SubtitleAutoRequest(BaseModel):
    force: bool = False


class BatchRequest(BaseModel):
    mode: str = "missing_scrape"  # missing_scrape | missing_subtitle | all_scrape | selected_scrape | selected_subtitle
    force: bool = False
    video_ids: list[int] = []
    download_subtitle: bool = True


class DedupResolveRequest(BaseModel):
    keep_overrides: dict[str, int] = {}
    group_keys: list[str] = []
    force_unsafe: bool = False


class LoginRequest(BaseModel):
    password: str = ""


_SESSION_COOKIE = "nmm_session"


def _make_session_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"nas-media-manager-session-v1", hashlib.sha256).hexdigest()


def create_app(
    config_path: Optional[str | Path] = None,
    db_path: Optional[str | Path] = None,
    enable_scheduler: bool = True,
) -> FastAPI:
    config_mgr = ConfigManager(config_path)
    db = Database(db_path)
    pipeline = ScrapePipeline(config_mgr, db)
    stop_event = threading.Event()

    def _scheduler_loop() -> None:
        # Run initial scan shortly after boot
        time.sleep(2)
        while not stop_event.is_set():
            cfg = config_mgr.config
            if cfg.scraper.auto_scan_enabled:
                try:
                    pipeline.scan_media()
                    if cfg.scraper.auto_scrape_on_scan:
                        pipeline.start_batch(mode="missing_scrape", force=False)
                    elif cfg.scraper.auto_subtitle_on_scan:
                        pipeline.start_batch(mode="missing_subtitle", force=False)
                except Exception as exc:
                    db.add_log("ERROR", "scheduler", f"定时扫描异常: {exc}")

            wait_seconds = max(60, int(cfg.scraper.auto_scan_interval_minutes) * 60)
            stop_event.wait(wait_seconds)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db.add_log("INFO", "system", f"NAS Media Manager v{__version__} 启动完成")
        if enable_scheduler:
            t = threading.Thread(target=_scheduler_loop, daemon=True)
            t.start()
        yield
        stop_event.set()

    app = FastAPI(title="NAS Media Manager", version=__version__, lifespan=lifespan)
    app.state.config_mgr = config_mgr
    app.state.db = db
    app.state.pipeline = pipeline

    @app.middleware("http")
    async def optional_password_auth(request: Request, call_next):
        pw = config_mgr.config.security.web_password.strip()
        path = request.url.path
        if pw and path.startswith("/api/") and path not in ("/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"):
            cookie_val = request.cookies.get(_SESSION_COOKIE, "")
            expected = _make_session_token(pw)
            if not cookie_val or not hmac.compare_digest(cookie_val, expected):
                return JSONResponse(status_code=401, content={"detail": "请先输入访问密码登录"})
        return await call_next(request)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>NAS Media Manager</h1><p>UI file missing.</p>")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/auth/status")
    def auth_status(request: Request):
        pw = config_mgr.config.security.web_password.strip()
        if not pw:
            return {"auth_required": False, "authenticated": True}
        cookie_val = request.cookies.get(_SESSION_COOKIE, "")
        ok = bool(cookie_val and hmac.compare_digest(cookie_val, _make_session_token(pw)))
        return {"auth_required": True, "authenticated": ok}

    @app.post("/api/auth/login")
    def auth_login(body: LoginRequest, response: Response):
        pw = config_mgr.config.security.web_password.strip()
        if not pw:
            return {"success": True}
        if not hmac.compare_digest(body.password.strip(), pw):
            raise HTTPException(status_code=401, detail="访问密码错误")
        response.set_cookie(
            key=_SESSION_COOKIE,
            value=_make_session_token(pw),
            httponly=True,
            samesite="lax",
            max_age=30 * 24 * 3600,
        )
        return {"success": True}

    @app.post("/api/auth/logout")
    def auth_logout(response: Response):
        response.delete_cookie(_SESSION_COOKIE)
        return {"success": True}

    @app.get("/api/stats")
    def get_stats():
        return {
            "stats": db.get_stats(),
            "job": pipeline.get_job_state(),
            "version": __version__,
        }

    @app.get("/api/facets")
    def get_facets():
        return db.get_facets()

    @app.get("/api/videos")
    def list_videos(
        filter: str = Query("all"),
        search: str = Query(""),
        actor: str = Query(""),
        genre: str = Query(""),
        studio: str = Query(""),
        favorite: bool = Query(False),
        sort: str = Query("updated"),
    ):
        items = db.list_videos(
            filter_by=filter,
            search=search,
            actor=actor,
            genre=genre,
            studio=studio,
            favorite_only=favorite,
            sort_by=sort,
        )
        return {"items": [v.model_dump() for v in items], "total": len(items)}

    @app.get("/api/videos/{video_id}")
    def get_video_detail(video_id: int):
        record = db.get_video(video_id)
        if not record:
            raise HTTPException(status_code=404, detail="Video not found")
        nfo_detail = read_nfo_summary(Path(record.nfo_path)) if record.nfo_path else {}
        actors_dir = Path(record.dir_path) / ".actors"
        actor_cards = []
        for name in record.actors:
            safe = sanitize_filename(name)
            has_avatar = bool(safe and (actors_dir / f"{safe}.jpg").exists())
            actor_cards.append({"name": name, "has_avatar": has_avatar})
        return {
            "item": record.model_dump(),
            "plot": nfo_detail.get("plot", ""),
            "runtime": nfo_detail.get("runtime", ""),
            "director": nfo_detail.get("director", ""),
            "label": nfo_detail.get("label", ""),
            "series": nfo_detail.get("series", ""),
            "actor_cards": actor_cards,
            "subtitle_filename": Path(record.subtitle_path).name if record.subtitle_path else "",
        }

    @app.post("/api/videos/{video_id}/favorite")
    def toggle_favorite(video_id: int):
        updated = db.toggle_favorite(video_id)
        if not updated:
            raise HTTPException(status_code=404, detail="Video not found")
        return {"item": updated.model_dump()}

    @app.post("/api/videos/{video_id}/progress")
    def save_progress(video_id: int, body: ProgressUpdateRequest):
        record = db.get_video(video_id)
        if not record:
            raise HTTPException(status_code=404, detail="Video not found")
        db.update_playback_progress(video_id, body.seconds, increment_play=body.increment_play)
        return {"success": True}

    @app.get("/api/videos/{video_id}/artwork")
    def get_artwork(video_id: int, kind: str = Query("poster")):
        record = db.get_video(video_id)
        if not record:
            raise HTTPException(status_code=404, detail="Video not found")
        target = record.poster_path if kind == "poster" else record.fanart_path
        if not target:
            raise HTTPException(status_code=404, detail="Artwork not found")
        p = Path(target)
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=404, detail="Artwork file missing")
        return FileResponse(
            str(p),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/api/videos/{video_id}/actor-avatar")
    def get_actor_avatar(video_id: int, name: str = Query(...)):
        record = db.get_video(video_id)
        if not record:
            raise HTTPException(status_code=404, detail="Video not found")
        safe = sanitize_filename(name)
        if not safe:
            raise HTTPException(status_code=404, detail="Invalid actor name")
        avatar = Path(record.dir_path) / ".actors" / f"{safe}.jpg"
        if not avatar.exists() or not avatar.is_file():
            raise HTTPException(status_code=404, detail="Avatar not found")
        return FileResponse(
            str(avatar),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.api_route("/api/videos/{video_id}/stream", methods=["GET", "HEAD"])
    def stream_video(video_id: int, request: Request):
        record = db.get_video(video_id)
        if not record:
            raise HTTPException(status_code=404, detail="Video not found")
        video_path = Path(record.file_path)
        if not video_path.exists() or not video_path.is_file():
            raise HTTPException(status_code=404, detail="Video file missing")

        file_size = video_path.stat().st_size
        ext = video_path.suffix.lower()
        media_type = _VIDEO_MIME_MAP.get(ext) or mimetypes.guess_type(str(video_path))[0] or "application/octet-stream"

        range_header = request.headers.get("range")
        start = 0
        end = file_size - 1
        status_code = 200

        if range_header:
            m = _RANGE_RE.match(range_header.strip())
            if m:
                start_str, end_str = m.group(1), m.group(2)
                if start_str:
                    start = int(start_str)
                    end = int(end_str) if end_str else file_size - 1
                elif end_str:
                    suffix_len = int(end_str)
                    start = max(0, file_size - suffix_len)
                    end = file_size - 1
                if start >= file_size or start > end:
                    raise HTTPException(
                        status_code=416,
                        detail="Requested Range Not Satisfiable",
                        headers={"Content-Range": f"bytes */{file_size}"},
                    )
                end = min(end, file_size - 1)
                status_code = 206

        content_length = end - start + 1
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Cache-Control": "no-cache",
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

        if request.method == "HEAD":
            return Response(status_code=status_code, media_type=media_type, headers=headers)

        def _file_iterator(path: Path, offset: int, length: int) -> Iterator[bytes]:
            with path.open("rb") as f:
                f.seek(offset)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(_STREAM_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return StreamingResponse(
            _file_iterator(video_path, start, content_length),
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    @app.get("/api/videos/{video_id}/subtitle/vtt")
    def get_subtitle_vtt(video_id: int):
        record = db.get_video(video_id)
        if not record or not record.subtitle_path:
            raise HTTPException(status_code=404, detail="Subtitle not found")
        sub_path = Path(record.subtitle_path)
        if not sub_path.exists() or not sub_path.is_file():
            raise HTTPException(status_code=404, detail="Subtitle file missing")
        raw = sub_path.read_bytes()
        text = decode_subtitle_bytes(raw)
        vtt = subtitle_text_to_webvtt(text)
        return PlainTextResponse(
            vtt,
            media_type="text/vtt; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/videos/{video_id}/subtitle/raw")
    def get_subtitle_raw(video_id: int):
        record = db.get_video(video_id)
        if not record or not record.subtitle_path:
            raise HTTPException(status_code=404, detail="Subtitle not found")
        sub_path = Path(record.subtitle_path)
        if not sub_path.exists() or not sub_path.is_file():
            raise HTTPException(status_code=404, detail="Subtitle file missing")
        return FileResponse(str(sub_path), filename=sub_path.name)

    @app.post("/api/videos/{video_id}/code")
    def update_code(video_id: int, body: CodeUpdateRequest):
        updated = db.update_custom_code(video_id, body.custom_code)
        if not updated:
            raise HTTPException(status_code=404, detail="Video not found")
        db.add_log("INFO", "library", f"手动修改番号: {updated.filename} -> {updated.effective_code}")
        return {"item": updated.model_dump()}

    @app.post("/api/videos/{video_id}/scrape")
    def scrape_single(video_id: int, body: ScrapeRequest):
        res = pipeline.scrape_video(
            video_id,
            download_subtitle=body.download_subtitle,
            force=body.force,
        )
        return res.model_dump()

    @app.post("/api/videos/{video_id}/subtitle/auto")
    def subtitle_auto(video_id: int, body: SubtitleAutoRequest):
        res = pipeline.download_subtitle_only(video_id, force=body.force)
        return res.model_dump()

    @app.get("/api/videos/{video_id}/subtitle/search")
    def subtitle_search(video_id: int, query: str = Query("")):
        candidates = pipeline.search_subtitles(video_id, query_override=query)
        return {"candidates": [c.model_dump() for c in candidates]}

    @app.post("/api/videos/{video_id}/subtitle/apply")
    def subtitle_apply(video_id: int, candidate: SubtitleCandidate):
        res = pipeline.apply_subtitle_candidate(video_id, candidate)
        return res.model_dump()

    @app.post("/api/videos/{video_id}/subtitle/upload")
    async def subtitle_upload(video_id: int, file: UploadFile = File(...)):
        content = await file.read()
        res = pipeline.save_uploaded_subtitle(video_id, content, file.filename or "subtitle.srt")
        return res.model_dump()

    @app.post("/api/scan")
    def trigger_scan():
        result = pipeline.scan_media()
        return {"success": True, **result, "stats": db.get_stats()}

    @app.post("/api/batch")
    def trigger_batch(body: BatchRequest):
        ok, msg = pipeline.start_batch(
            mode=body.mode,
            force=body.force,
            video_ids=body.video_ids,
            download_subtitle=body.download_subtitle,
        )
        return {"success": ok, "message": msg, "job": pipeline.get_job_state()}

    @app.post("/api/batch/cancel")
    def cancel_batch():
        ok = pipeline.cancel_batch()
        return {"success": ok, "job": pipeline.get_job_state()}

    @app.get("/api/job")
    def job_status():
        return pipeline.get_job_state()

    @app.get("/api/logs")
    def get_logs(limit: int = Query(150, ge=10, le=1000)):
        return {"logs": [entry.model_dump() for entry in db.get_logs(limit=limit)]}

    @app.delete("/api/logs")
    def clear_logs():
        db.clear_logs()
        return {"success": True}

    @app.get("/api/config")
    def get_config():
        return config_mgr.config.model_dump()

    @app.put("/api/config")
    def update_config(patch: dict):
        try:
            updated = config_mgr.update(patch)
            db.add_log("INFO", "config", "系统配置已更新并保存")
            return {"success": True, "config": updated.model_dump()}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"配置校验失败: {exc}")

    @app.post("/api/test-connectivity")
    def test_connectivity():
        return pipeline.test_connectivity().model_dump()

    @app.get("/api/duplicates")
    def list_duplicates():
        return pipeline.detect_duplicates()

    @app.post("/api/duplicates/resolve")
    def resolve_duplicates(body: DedupResolveRequest):
        return pipeline.resolve_duplicates(
            keep_overrides=body.keep_overrides or None,
            group_keys=body.group_keys or None,
            force_unsafe=body.force_unsafe,
        )

    @app.post("/api/dedup/test-downloaders")
    def test_downloaders():
        return pipeline.test_downloaders()

    return app


app = create_app()
