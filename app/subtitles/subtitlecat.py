"""SubtitleCat (subtitlecat.com) provider - top coverage for JAV Chinese subtitles."""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from app.config import SubtitleConfig
from app.models import SubtitleCandidate
from app.subtitles.base import SubtitleProvider
from app.utils.http_client import ProxyHttpClient
from app.utils.subtitle_utils import code_matches_text


class SubtitleCatProvider(SubtitleProvider):
    name = "subtitlecat"
    display_name = "SubtitleCat (字幕猫)"

    def __init__(self, cfg: SubtitleConfig, http_client: ProxyHttpClient) -> None:
        self.cfg = cfg
        self.http = http_client
        self.base_url = cfg.subtitlecat_base_url.strip().rstrip("/") or "https://www.subtitlecat.com"

    def is_configured(self) -> tuple[bool, str]:
        return True, "免登录，支持多语种与自动中文翻译字幕"

    def test_connectivity(self) -> tuple[bool, str]:
        try:
            url = f"{self.base_url}/index.php?search=Inception"
            resp = self.http.get(url, timeout=15, retries=0)
            if resp.status_code == 200 and ("subtitle" in resp.text.lower() or "sub-table" in resp.text.lower()):
                return True, f"连接正常 ({self.base_url})"
            return False, f"返回异常 HTTP {resp.status_code}"
        except Exception as exc:
            return False, f"连接失败: {exc}"

    def search(self, code: str) -> list[SubtitleCandidate]:
        search_url = f"{self.base_url}/index.php?search={quote(code)}"
        resp = self.http.get(search_url, headers={"Referer": f"{self.base_url}/"})
        if resp.status_code != 200:
            return []
        return self.parse_search_html(resp.text, code=code, base_url=self.base_url)

    @classmethod
    def parse_search_html(
        cls,
        html: str,
        *,
        code: str,
        base_url: str = "https://www.subtitlecat.com",
    ) -> list[SubtitleCandidate]:
        """Parse SubtitleCat search page table into ranked SubtitleCandidate entries."""
        soup = BeautifulSoup(html, "html.parser")
        candidates: list[SubtitleCandidate] = []
        seen_urls: set[str] = set()

        rows = soup.select("table.sub-table tbody tr") or soup.select("table tbody tr") or soup.select("table tr")
        for idx, row in enumerate(rows):
            link_tag = row.select_one("td a[href]") or row.select_one("a[href*='subs/']")
            if not link_tag:
                continue
            href = (link_tag.get("href") or "").strip()
            if not href or "index.php" in href:
                continue
            detail_url = urljoin(base_url + "/", href)
            if detail_url in seen_urls:
                continue

            title = link_tag.get_text(" ", strip=True)
            if not title:
                continue
            if not code_matches_text(code, f"{title} {href}"):
                continue

            seen_urls.add(detail_url)
            row_text = row.get_text(" ", strip=True)
            row_lower = row_text.lower()

            # Detect original language ("translated from Chinese" vs "translated from Japanese")
            is_native_zh = any(
                marker in row_lower
                for marker in ("from chinese", "from zh", "简体", "繁体", "中文", "chs", "cht", "-c.", ".zh.")
            )
            is_traditional = any(k in row_lower for k in ("traditional", "zh-tw", "cht", "繁体"))

            # Extract downloads number if present
            downloads = 0
            for td in row.find_all("td")[1:]:
                t = td.get_text(strip=True)
                m = re.search(r"(\d+)\s*download", t, re.IGNORECASE)
                if m:
                    downloads = int(m.group(1))
                    break
                if t.isdigit():
                    downloads = max(downloads, int(t))

            score = 60.0
            if is_native_zh:
                score += 25.0
            if not is_traditional:
                score += 5.0
            if re.search(rf"\b{re.escape(code)}\b", title, re.IGNORECASE):
                score += 10.0
            score += min(downloads / 20.0, 15.0)

            candidates.append(
                SubtitleCandidate(
                    provider=cls.name,
                    id=f"subcat-{idx}-{href}",
                    title=title,
                    language="zh-TW" if is_traditional else "zh-CN",
                    is_simplified=not is_traditional,
                    is_machine_translated=not is_native_zh,
                    downloads=downloads,
                    score=round(score, 2),
                    detail_url=detail_url,
                    file_format="srt",
                )
            )

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates[:15]

    def download(self, candidate: SubtitleCandidate) -> tuple[bytes, str]:
        """Visit candidate detail page, extract zh-CN (or zh-TW) SRT link, and download it."""
        if candidate.download_url:
            resp = self.http.get(candidate.download_url, headers={"Referer": candidate.detail_url or self.base_url})
            if resp.status_code == 200:
                return resp.content, "srt"

        detail_resp = self.http.get(candidate.detail_url, headers={"Referer": f"{self.base_url}/"})
        if detail_resp.status_code != 200:
            raise RuntimeError(f"SubtitleCat 详情页请求失败 (HTTP {detail_resp.status_code})")

        dl_url = self.extract_download_url(
            detail_resp.text,
            page_url=candidate.detail_url,
            prefer_simplified=self.cfg.prefer_simplified,
            allow_translate=self.cfg.subtitlecat_allow_translate,
        )
        if not dl_url:
            raise RuntimeError("在 SubtitleCat 详情页未找到中文字幕下载链接")

        sub_resp = self.http.get(dl_url, headers={"Referer": candidate.detail_url})
        if sub_resp.status_code != 200:
            raise RuntimeError(f"SubtitleCat 字幕文件下载失败 (HTTP {sub_resp.status_code})")
        return sub_resp.content, "srt"

    @classmethod
    def extract_download_url(
        cls,
        html: str,
        *,
        page_url: str,
        prefer_simplified: bool = True,
        allow_translate: bool = True,
    ) -> str:
        """Locate the best Chinese (.srt) download link on a SubtitleCat detail page."""
        soup = BeautifulSoup(html, "html.parser")

        preferred_ids = ["#download_zh-CN", "#download_zh-TW"] if prefer_simplified else ["#download_zh-TW", "#download_zh-CN"]
        for selector in preferred_ids:
            el = soup.select_one(selector)
            if el and el.get("href"):
                return urljoin(page_url, el["href"].strip())

        # Inspect .sub-single language blocks
        zh_cn_link = ""
        zh_tw_link = ""
        for block in soup.select(".sub-single"):
            txt = block.get_text(" ", strip=True).lower()
            link = block.select_one("a.green-link[href], a[href$='.srt'], a[href*='download']")
            if not link:
                continue
            href = (link.get("href") or "").strip()
            if not href or href.startswith("javascript"):
                continue
            if "chinese (simplified)" in txt or "zh-cn" in href.lower() or "简体" in txt:
                zh_cn_link = urljoin(page_url, href)
            elif "chinese (traditional)" in txt or "zh-tw" in href.lower() or "繁体" in txt:
                zh_tw_link = urljoin(page_url, href)

        if prefer_simplified and zh_cn_link:
            return zh_cn_link
        if not prefer_simplified and zh_tw_link:
            return zh_tw_link
        if zh_cn_link or zh_tw_link:
            return zh_cn_link or zh_tw_link

        # Direct .srt links anywhere on the page
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            href_lower = href.lower()
            if href_lower.endswith(".srt"):
                if "zh-cn" in href_lower or "zh-tw" in href_lower or "chs" in href_lower or "cht" in href_lower:
                    return urljoin(page_url, href)

        # Fallback: original SRT if it is already Chinese (or if translate is allowed, check original download link)
        if allow_translate:
            for a in soup.select("a.green-link[href]"):
                href = a["href"].strip()
                if href.lower().endswith(".srt"):
                    return urljoin(page_url, href)

        return ""
