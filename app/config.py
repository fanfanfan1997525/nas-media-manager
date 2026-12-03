"""Configuration loading, validation, and atomic persistence."""

from __future__ import annotations

import os
from pathlib import Path
from threading import RLock
from typing import Optional

import yaml
from pydantic import BaseModel, Field


class SecurityConfig(BaseModel):
    web_password: str = ""


class ProxyConfig(BaseModel):
    enabled: bool = False
    http_proxy: str = ""
    https_proxy: str = ""
    no_proxy: str = "localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8"

    def as_requests_proxies(self) -> Optional[dict[str, str]]:
        if not self.enabled:
            return None
        proxies: dict[str, str] = {}
        if self.http_proxy.strip():
            proxies["http"] = self._normalize_proxy(self.http_proxy.strip())
        if self.https_proxy.strip():
            proxies["https"] = self._normalize_proxy(self.https_proxy.strip())
        elif "http" in proxies:
            proxies["https"] = proxies["http"]
        return proxies or None

    @staticmethod
    def _normalize_proxy(url: str) -> str:
        if "://" not in url:
            return f"http://{url}"
        return url


class MetadataSourceConfig(BaseModel):
    """User-configured compatible HTML metadata source (no third-party site URLs bundled)."""

    base_url: str = ""
    mirror_urls: list[str] = Field(default_factory=list)
    cookie: str = ""
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    request_delay: float = 1.5
    timeout: int = 25
    download_actor_avatars: bool = True
    download_extrafanart: bool = False
    max_extrafanart: int = 6


class SubtitleConfig(BaseModel):
    enabled: bool = True
    providers: list[str] = Field(
        default_factory=lambda: ["subtitlecat", "opensubtitles", "subhd", "assrt"]
    )
    prefer_simplified: bool = True
    convert_t2s: bool = True
    subtitle_suffix: str = ".zh.srt"
    skip_if_exists: bool = True
    subtitlecat_base_url: str = "https://www.subtitlecat.com"
    subtitlecat_allow_translate: bool = True
    opensubtitles_api_key: str = ""
    opensubtitles_username: str = ""
    opensubtitles_password: str = ""
    subhd_base_url: str = "https://subhd.tv"
    subhd_cookie: str = ""
    assrt_token: str = ""
    timeout: int = 25


class ScraperConfig(BaseModel):
    media_dirs: list[str] = Field(default_factory=lambda: ["/media"])
    video_extensions: list[str] = Field(
        default_factory=lambda: [
            ".mp4",
            ".mkv",
            ".avi",
            ".wmv",
            ".mov",
            ".ts",
            ".m2ts",
            ".flv",
            ".strm",
        ]
    )
    min_file_size_mb: int = 50
    ignore_keywords: list[str] = Field(
        default_factory=lambda: ["trailer", "sample", "预告", "宣传", "preview"]
    )
    ignore_dirs: list[str] = Field(
        default_factory=lambda: ["重复", "duplicates"]
    )
    # In-place output compatibility options for NAS media players (Kodi / Emby / Jellyfin / 极影视)
    write_video_nfo: bool = True
    write_movie_nfo: bool = True
    write_poster_jpg: bool = True
    write_video_poster: bool = True
    write_fanart_jpg: bool = True
    write_video_fanart: bool = True
    poster_crop_mode: str = "right"  # right | center | none
    poster_crop_ratio: float = 0.472
    title_format: str = "{code} {title}"
    tag_extended_edition: bool = True
    tag_chinese_sub: bool = True
    overwrite_existing_nfo: bool = False
    overwrite_existing_artwork: bool = False
    auto_scan_enabled: bool = True
    auto_scan_interval_minutes: int = 30
    auto_scrape_on_scan: bool = False
    auto_subtitle_on_scan: bool = False


class DedupConfig(BaseModel):
    duplicate_dir: str = "/media/重复"
    prefer_extended_edition: bool = True
    prefer_chinese_sub: bool = True
    protect_seeding: bool = True
    auto_dedup_on_scan: bool = False
    # Optional qBittorrent WebUI integration for zero-downtime seed-safe move
    qb_enabled: bool = False
    qb_url: str = ""
    qb_username: str = "admin"
    qb_password: str = ""
    qb_container_prefix: str = "/downloads"
    # Optional Transmission RPC integration for zero-downtime seed-safe move
    tr_enabled: bool = False
    tr_url: str = ""
    tr_username: str = ""
    tr_password: str = ""
    tr_container_prefix: str = "/downloads"
    local_media_prefix: str = "/media"


class AppConfig(BaseModel):
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    metadata_source: MetadataSourceConfig = Field(default_factory=MetadataSourceConfig)
    subtitle: SubtitleConfig = Field(default_factory=SubtitleConfig)
    scraper: ScraperConfig = Field(default_factory=ScraperConfig)
    dedup: DedupConfig = Field(default_factory=DedupConfig)


def _migrate_legacy_dict(raw: dict) -> dict:
    """Migrate legacy config keys cleanly."""
    data = dict(raw or {})
    if isinstance(data.get("scraper"), dict):
        sc = dict(data["scraper"])
        if "tag_extended_edition" not in sc and "tag_uncensored" in sc:
            sc["tag_extended_edition"] = sc.pop("tag_uncensored")
        data["scraper"] = sc
    if isinstance(data.get("dedup"), dict):
        dd = dict(data["dedup"])
        if "prefer_extended_edition" not in dd and "prefer_uncensored" in dd:
            dd["prefer_extended_edition"] = dd.pop("prefer_uncensored")
        data["dedup"] = dd
    return data


class ConfigManager:
    """Thread-safe YAML configuration manager with environment bootstrap."""

    def __init__(self, config_path: Optional[str | Path] = None) -> None:
        env_path = os.environ.get("CONFIG_PATH")
        if config_path:
            resolved = Path(config_path)
        elif env_path:
            resolved = Path(env_path)
        elif Path("/config").exists():
            resolved = Path("/config/config.yaml")
        else:
            resolved = Path("data/config/config.yaml")
        self.config_path = resolved
        self._lock = RLock()
        self._config = self._load_or_init()

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def _load_or_init(self) -> AppConfig:
        if self.config_path.exists():
            raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
            migrated = _migrate_legacy_dict(raw)
            cfg = AppConfig.model_validate(migrated)
            # Allow WEB_PASSWORD env var override even when config.yaml exists
            env_pw = os.environ.get("WEB_PASSWORD")
            if env_pw is not None and env_pw.strip() and not cfg.security.web_password:
                cfg.security.web_password = env_pw.strip()
            return cfg

        cfg = AppConfig()
        env_pw = os.environ.get("WEB_PASSWORD")
        if env_pw:
            cfg.security.web_password = env_pw.strip()

        env_http = os.environ.get("APP_HTTP_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
        env_https = os.environ.get("APP_HTTPS_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        env_proxy_enabled = os.environ.get("PROXY_ENABLED")
        if env_proxy_enabled is not None:
            cfg.proxy.enabled = env_proxy_enabled.strip().lower() in {"1", "true", "yes", "on"}
        elif env_http or env_https:
            cfg.proxy.enabled = True
        if env_http:
            cfg.proxy.http_proxy = env_http.strip()
        if env_https:
            cfg.proxy.https_proxy = env_https.strip()
        elif env_http:
            cfg.proxy.https_proxy = env_http.strip()

        env_media_dirs = os.environ.get("MEDIA_DIRS")
        if env_media_dirs:
            dirs = [d.strip() for d in env_media_dirs.split(",") if d.strip()]
            if dirs:
                cfg.scraper.media_dirs = dirs

        env_meta_url = os.environ.get("METADATA_BASE_URL")
        if env_meta_url:
            cfg.metadata_source.base_url = env_meta_url.strip().rstrip("/")

        env_meta_cookie = os.environ.get("METADATA_COOKIE")
        if env_meta_cookie:
            cfg.metadata_source.cookie = env_meta_cookie.strip()

        env_auto_scrape = os.environ.get("AUTO_SCRAPE_ON_SCAN")
        if env_auto_scrape is not None:
            cfg.scraper.auto_scrape_on_scan = env_auto_scrape.strip().lower() in {"1", "true", "yes", "on"}

        env_auto_sub = os.environ.get("AUTO_SUBTITLE_ON_SCAN")
        if env_auto_sub is not None:
            cfg.scraper.auto_subtitle_on_scan = env_auto_sub.strip().lower() in {"1", "true", "yes", "on"}

        self.save(cfg)
        return cfg

    def save(self, new_config: AppConfig) -> AppConfig:
        with self._lock:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            data = new_config.model_dump()
            tmp_path = self.config_path.with_suffix(".yaml.tmp")
            tmp_path.write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            tmp_path.replace(self.config_path)
            self._config = new_config.model_copy(deep=True)
            return self.config

    def update(self, patch: dict) -> AppConfig:
        with self._lock:
            current = self._config.model_dump()
            merged = _deep_merge(current, _migrate_legacy_dict(patch))
            validated = AppConfig.model_validate(merged)
            return self.save(validated)


def _deep_merge(base: dict, patch: dict) -> dict:
    result = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result
