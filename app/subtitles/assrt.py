"""Assrt (伪射手) official JSON API subtitle provider."""

from __future__ import annotations

from app.config import SubtitleConfig
from app.models import SubtitleCandidate
from app.subtitles.base import SubtitleProvider
from app.utils.http_client import ProxyHttpClient
from app.utils.subtitle_utils import code_matches_text


class AssrtProvider(SubtitleProvider):
    name = "assrt"
    display_name = "Assrt (伪射手 API)"
    API_BASE = "https://api.assrt.net/v1"

    def __init__(self, cfg: SubtitleConfig, http_client: ProxyHttpClient) -> None:
        self.cfg = cfg
        self.http = http_client

    def is_configured(self) -> tuple[bool, str]:
        if not self.cfg.assrt_token.strip():
            return False, "未配置 Assrt Token（可在 assrt.net 免费注册获取）"
        return True, "已配置 Token"

    def test_connectivity(self) -> tuple[bool, str]:
        ok, msg = self.is_configured()
        if not ok:
            return False, msg
        try:
            resp = self.http.get(
                f"{self.API_BASE}/sub/search",
                params={"token": self.cfg.assrt_token.strip(), "q": "Inception", "cnt": 1},
                timeout=15,
                retries=0,
            )
            if resp.status_code == 200 and resp.json().get("status") == 0:
                return True, "Assrt API Token 验证通过"
            return False, f"Assrt API 返回异常: {resp.text[:120]}"
        except Exception as exc:
            return False, f"连接失败: {exc}"

    def search(self, code: str) -> list[SubtitleCandidate]:
        ok, _ = self.is_configured()
        if not ok:
            return []
        resp = self.http.get(
            f"{self.API_BASE}/sub/search",
            params={"token": self.cfg.assrt_token.strip(), "q": code, "cnt": 10},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if data.get("status") != 0:
            return []

        subs = (data.get("sub") or {}).get("subs") or []
        candidates: list[SubtitleCandidate] = []
        for item in subs:
            sub_id = str(item.get("id") or "")
            title = item.get("native_name") or item.get("videoname") or ""
            if not sub_id or not code_matches_text(code, title):
                continue
            lang_desc = ((item.get("lang") or {}).get("desc") or "").lower()
            is_simplified = "简" in lang_desc or "chs" in lang_desc or "繁" not in lang_desc
            score = 72.0 + (6.0 if is_simplified else 2.0) + (5.0 if "双语" in lang_desc else 0.0)
            candidates.append(
                SubtitleCandidate(
                    provider=self.name,
                    id=sub_id,
                    title=title,
                    language="zh-CN" if is_simplified else "zh-TW",
                    is_simplified=is_simplified,
                    is_machine_translated=False,
                    downloads=int(item.get("vote_score") or 0),
                    score=round(score, 2),
                    detail_url=f"https://assrt.net/xml/sub/{sub_id[:3]}/{sub_id}.xml",
                    file_format="srt",
                )
            )
        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates

    def download(self, candidate: SubtitleCandidate) -> tuple[bytes, str]:
        resp = self.http.get(
            f"{self.API_BASE}/sub/detail",
            params={"token": self.cfg.assrt_token.strip(), "id": candidate.id},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Assrt 详情接口失败 (HTTP {resp.status_code})")
        subs = (resp.json().get("sub") or {}).get("subs") or []
        if not subs:
            raise RuntimeError("Assrt 未返回字幕下载信息")
        dl_url = subs[0].get("url")
        if not dl_url:
            raise RuntimeError("Assrt 未提供有效下载链接")
        dl = self.http.get(dl_url)
        if dl.status_code != 200:
            raise RuntimeError(f"Assrt 下载失败 (HTTP {dl.status_code})")
        return dl.content, subs[0].get("filename", "subtitle.srt")
