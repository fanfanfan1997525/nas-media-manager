"""SubHD (subhd.tv) Chinese subtitle provider with optional user cookie auth."""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from app.config import SubtitleConfig
from app.models import SubtitleCandidate
from app.subtitles.base import SubtitleProvider
from app.utils.http_client import ProxyHttpClient
from app.utils.subtitle_utils import code_matches_text


class SubHDProvider(SubtitleProvider):
    name = "subhd"
    display_name = "SubHD (字幕站)"

    def __init__(self, cfg: SubtitleConfig, http_client: ProxyHttpClient) -> None:
        self.cfg = cfg
        self.http = http_client
        self.base_url = cfg.subhd_base_url.strip().rstrip("/") or "https://subhd.tv"

    def is_configured(self) -> tuple[bool, str]:
        if self.cfg.subhd_cookie.strip():
            return True, "已配置 SubHD Cookie"
        return True, "未配置 Cookie（若触发验证请在设置页补充 SubHD Cookie）"

    def _headers(self, referer: str = "") -> dict[str, str]:
        headers = {"Referer": referer or f"{self.base_url}/"}
        if self.cfg.subhd_cookie.strip():
            headers["Cookie"] = self.cfg.subhd_cookie.strip()
        return headers

    def test_connectivity(self) -> tuple[bool, str]:
        try:
            resp = self.http.get(f"{self.base_url}/search/Inception", headers=self._headers(), timeout=15, retries=0)
            if resp.status_code == 200 and "subhd" in resp.text.lower():
                return True, f"连接正常 ({self.base_url})"
            return False, f"返回 HTTP {resp.status_code}（可能需要配置 SubHD Cookie）"
        except Exception as exc:
            return False, f"连接失败: {exc}"

    def search(self, code: str) -> list[SubtitleCandidate]:
        url = f"{self.base_url}/search/{quote(code)}"
        resp = self.http.get(url, headers=self._headers())
        if resp.status_code != 200:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        candidates: list[SubtitleCandidate] = []
        seen: set[str] = set()

        for a in soup.select("a[href^='/a/'], a[href*='/a/']"):
            href = (a.get("href") or "").strip()
            if not re.search(r"/a/\d+", href):
                continue
            detail_url = urljoin(self.base_url + "/", href)
            if detail_url in seen:
                continue
            title = a.get_text(" ", strip=True)
            if not title or not code_matches_text(code, title):
                continue
            seen.add(detail_url)
            sid = href.rstrip("/").split("/")[-1]
            is_traditional = any(k in title.lower() for k in ("繁", "cht", "zh-tw"))
            candidates.append(
                SubtitleCandidate(
                    provider=self.name,
                    id=sid,
                    title=title,
                    language="zh-TW" if is_traditional else "zh-CN",
                    is_simplified=not is_traditional,
                    is_machine_translated=False,
                    score=76.0 if not is_traditional else 72.0,
                    detail_url=detail_url,
                    file_format="srt",
                )
            )
        return candidates[:10]

    def download(self, candidate: SubtitleCandidate) -> tuple[bytes, str]:
        detail_resp = self.http.get(candidate.detail_url, headers=self._headers())
        if detail_resp.status_code != 200:
            raise RuntimeError(f"SubHD 详情页请求失败 (HTTP {detail_resp.status_code})")

        soup = BeautifulSoup(detail_resp.text, "html.parser")
        dl_url = ""
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if any(k in href.lower() for k in ("/ajax/down", "download", ".srt", ".zip", ".ass")):
                dl_url = urljoin(candidate.detail_url, href)
                break

        if not dl_url:
            raise RuntimeError("SubHD 未找到直接下载链接（站点可能要求人机验证，可优先使用 SubtitleCat 或 OpenSubtitles）")

        dl_resp = self.http.get(dl_url, headers=self._headers(referer=candidate.detail_url))
        if dl_resp.status_code != 200:
            raise RuntimeError(f"SubHD 下载失败 (HTTP {dl_resp.status_code})")
        return dl_resp.content, "srt"
