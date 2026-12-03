"""Shared Pydantic data models for ZSpace JAV Manager."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class ActorInfo(BaseModel):
    name: str
    avatar_url: Optional[str] = None
    profile_url: Optional[str] = None
    local_avatar: Optional[str] = None


class MovieMetadata(BaseModel):
    code: str
    title: str
    original_title: str = ""
    plot: str = ""
    release_date: str = ""
    year: str = ""
    runtime: Optional[int] = None
    director: str = ""
    studio: str = ""
    label: str = ""
    series: str = ""
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    actors: list[ActorInfo] = Field(default_factory=list)
    cover_url: str = ""
    sample_urls: list[str] = Field(default_factory=list)
    source_url: str = ""
    source: str = "custom"


class ParsedCode(BaseModel):
    code: str = ""
    is_uncensored_leak: bool = False
    has_chinese_sub_tag: bool = False
    part: str = ""
    source: str = "filename"  # filename | folder | custom


class SubtitleCandidate(BaseModel):
    provider: str
    id: str
    title: str
    language: str = "zh-CN"  # zh-CN | zh-TW | zh | unknown
    is_simplified: bool = True
    is_machine_translated: bool = False
    downloads: int = 0
    score: float = 0.0
    detail_url: str = ""
    download_url: str = ""
    file_format: str = "srt"
    extra: dict = Field(default_factory=dict)


class VideoRecord(BaseModel):
    id: int
    file_path: str
    dir_path: str
    filename: str
    file_size: int = 0
    code: str = ""
    custom_code: str = ""
    effective_code: str = ""
    is_uncensored_leak: bool = False
    has_chinese_sub_tag: bool = False
    part: str = ""
    title: str = ""
    release_date: str = ""
    studio: str = ""
    actors: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    has_nfo: bool = False
    has_poster: bool = False
    has_fanart: bool = False
    has_subtitle: bool = False
    poster_path: str = ""
    fanart_path: str = ""
    nfo_path: str = ""
    subtitle_path: str = ""
    scrape_status: str = "pending"  # pending | scraped | failed
    subtitle_status: str = "pending"  # pending | downloaded | not_found | failed
    last_error: str = ""
    updated_at: str = ""
    is_favorite: bool = False
    play_count: int = 0
    resume_seconds: float = 0.0
    last_played_at: str = ""


class TaskResult(BaseModel):
    success: bool
    message: str
    video_id: Optional[int] = None
    code: str = ""
    details: dict = Field(default_factory=dict)


class LogEntry(BaseModel):
    id: int
    timestamp: str
    level: str
    category: str
    message: str


class ConnectivityReport(BaseModel):
    checked_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    proxy_enabled: bool = False
    proxy_url: str = ""
    proxy_ok: bool = False
    proxy_detail: str = ""
    metadata_ok: bool = False
    metadata_url: str = ""
    metadata_detail: str = ""
    subtitle_providers: dict[str, dict] = Field(default_factory=dict)
