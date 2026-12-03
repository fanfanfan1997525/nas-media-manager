"""OpenSubtitles.com official REST API v1 provider (API Key + optional user login)."""

from __future__ import annotations

import time

from app.config import SubtitleConfig
from app.models import SubtitleCandidate
from app.subtitles.base import SubtitleProvider
from app.utils.http_client import ProxyHttpClient
from app.utils.subtitle_utils import code_matches_text


class OpenSubtitlesProvider(SubtitleProvider):
    name = "opensubtitles"
    display_name = "OpenSubtitles API v1"
    API_BASE = "https://api.opensubtitles.com/api/v1"
    APP_USER_AGENT = "NASMediaManager v1.1.0"

    def __init__(self, cfg: SubtitleConfig, http_client: ProxyHttpClient) -> None:
        self.cfg = cfg
        self.http = http_client
        self._jwt_token: str = ""
        self._token_expires_at: float = 0.0

    def is_configured(self) -> tuple[bool, str]:
        if not self.cfg.opensubtitles_api_key.strip():
            return False, "未配置 OpenSubtitles API Key（可在 opensubtitles.com 免费申请）"
        return True, "已配置 API Key"

    def _headers(self, include_auth: bool = False) -> dict[str, str]:
        headers = {
            "Api-Key": self.cfg.opensubtitles_api_key.strip(),
            "User-Agent": self.APP_USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if include_auth and self._jwt_token:
            headers["Authorization"] = f"Bearer {self._jwt_token}"
        return headers

    def _ensure_login(self) -> None:
        if self._jwt_token and time.time() < self._token_expires_at:
            return
        if not (self.cfg.opensubtitles_username.strip() and self.cfg.opensubtitles_password.strip()):
            return
        resp = self.http.post(
            f"{self.API_BASE}/login",
            headers=self._headers(include_auth=False),
            json_body={
                "username": self.cfg.opensubtitles_username.strip(),
                "password": self.cfg.opensubtitles_password.strip(),
            },
            timeout=15,
            retries=1,
        )
        if resp.status_code == 200:
            data = resp.json()
            token = data.get("token", "")
            if token:
                self._jwt_token = token
                self._token_expires_at = time.time() + 12 * 3600

    def test_connectivity(self) -> tuple[bool, str]:
        ok, msg = self.is_configured()
        if not ok:
            return False, msg
        try:
            resp = self.http.get(
                f"{self.API_BASE}/subtitles",
                headers=self._headers(),
                params={"query": "Inception", "languages": "zh-cn,zh-tw"},
                timeout=15,
                retries=0,
            )
            if resp.status_code == 200:
                if self.cfg.opensubtitles_username.strip() and self.cfg.opensubtitles_password.strip():
                    self._ensure_login()
                    if self._jwt_token:
                        return True, "API Key 与账号登录均验证通过"
                    return False, "API Key 有效，但账号登录失败，请检查用户名/密码"
                return True, "API Key 验证通过（建议同时填写账号密码以提升每日下载额度）"
            return False, f"API 返回 HTTP {resp.status_code}"
        except Exception as exc:
            return False, f"连接失败: {exc}"

    def search(self, code: str) -> list[SubtitleCandidate]:
        ok, _ = self.is_configured()
        if not ok:
            return []

        resp = self.http.get(
            f"{self.API_BASE}/subtitles",
            headers=self._headers(),
            params={"query": code, "languages": "zh-cn,zh-tw,ze"},
        )
        if resp.status_code != 200:
            return []

        payload = resp.json()
        candidates: list[SubtitleCandidate] = []
        for item in payload.get("data", []):
            attrs = item.get("attributes") or {}
            files = attrs.get("files") or []
            if not files:
                continue
            file_id = files[0].get("file_id")
            file_name = files[0].get("file_name") or attrs.get("release") or code
            if not file_id:
                continue
            if not code_matches_text(code, f"{file_name} {attrs.get('release', '')}"):
                continue

            lang = (attrs.get("language") or "zh-cn").lower()
            is_simplified = lang in ("zh-cn", "ze", "zh")
            is_mt = bool(attrs.get("machine_translated") or attrs.get("ai_translated"))
            downloads = int(attrs.get("download_count") or 0)

            score = 75.0
            if not is_mt:
                score += 15.0
            if is_simplified:
                score += 5.0
            score += min(downloads / 15.0, 15.0)

            candidates.append(
                SubtitleCandidate(
                    provider=self.name,
                    id=str(file_id),
                    title=file_name,
                    language="zh-CN" if is_simplified else "zh-TW",
                    is_simplified=is_simplified,
                    is_machine_translated=is_mt,
                    downloads=downloads,
                    score=round(score, 2),
                    detail_url=attrs.get("url") or "",
                    file_format="srt",
                    extra={"file_id": file_id},
                )
            )

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates[:10]

    def download(self, candidate: SubtitleCandidate) -> tuple[bytes, str]:
        self._ensure_login()
        file_id = candidate.extra.get("file_id") or int(candidate.id)
        resp = self.http.post(
            f"{self.API_BASE}/download",
            headers=self._headers(include_auth=True),
            json_body={"file_id": file_id},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"OpenSubtitles 获取下载链接失败 (HTTP {resp.status_code}): {resp.text[:200]}")

        link = resp.json().get("link")
        if not link:
            raise RuntimeError("OpenSubtitles 未返回下载链接")

        dl = self.http.get(link)
        if dl.status_code != 200:
            raise RuntimeError(f"OpenSubtitles 下载字幕失败 (HTTP {dl.status_code})")
        return dl.content, "srt"
