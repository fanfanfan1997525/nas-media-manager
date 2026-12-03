"""Generic HTML metadata source scraper (user-configured base URL, no bundled sites)."""

from __future__ import annotations

import re
import time
from typing import Optional
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup, Tag

from app.config import MetadataSourceConfig, ProxyConfig
from app.models import ActorInfo, MovieMetadata
from app.utils.http_client import ProxyHttpClient

_IGNORED_GENRE_TEXTS = {
    "多選提交",
    "多选提交",
    "提交",
    "submit",
    "multi-select",
}


class MetadataSourceError(RuntimeError):
    """Raised when metadata scraping fails."""


class HtmlMetadataScraper:
    """Scrapes structured movie metadata, artwork URLs, and actor info from a user-configured HTML source."""

    def __init__(
        self,
        source_config: MetadataSourceConfig,
        proxy_config: ProxyConfig,
        http_client: Optional[ProxyHttpClient] = None,
    ) -> None:
        self.cfg = source_config
        self.http = http_client or ProxyHttpClient(
            proxy_config=proxy_config,
            user_agent=source_config.user_agent,
            timeout=source_config.timeout,
        )
        self._last_request_ts: float = 0.0

    def _candidate_bases(self) -> list[str]:
        bases: list[str] = []
        primary = self.cfg.base_url.strip().rstrip("/")
        if primary:
            bases.append(primary)
        for mirror in self.cfg.mirror_urls:
            m = mirror.strip().rstrip("/")
            if m and m not in bases:
                bases.append(m)
        return bases

    def _headers(self, base_url: str) -> dict[str, str]:
        headers = {
            "Referer": f"{base_url}/",
            "User-Agent": self.cfg.user_agent,
            "Accept-Language": "zh-CN,zh;q=0.9,zh-TW;q=0.8",
        }
        cookie = self.cfg.cookie.strip()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _throttle(self) -> None:
        delay = max(0.0, float(self.cfg.request_delay))
        if delay <= 0:
            return
        elapsed = time.time() - self._last_request_ts
        if elapsed < delay:
            time.sleep(delay - elapsed)
        self._last_request_ts = time.time()

    @staticmethod
    def _is_cloudflare_blocked(status_code: int, html: str) -> bool:
        lower = html.lower()
        if status_code in (403, 503):
            if (
                "cloudflare" in lower
                or "cf-browser-verification" in lower
                or "just a moment" in lower
                or "attention required" in lower
            ):
                return True
        if "<title>just a moment...</title>" in lower or "cf_chl_opt" in lower:
            return True
        return False

    @staticmethod
    def _is_gate_page(html: str) -> bool:
        lower = html.lower()
        return "driver-verify" in lower or "age verification" in lower or "年齡認證" in html or "年龄认证" in html

    def test_connectivity(self) -> tuple[bool, str, str]:
        """Test connectivity against configured metadata source primary & mirror domains."""
        bases = self._candidate_bases()
        if not bases:
            return False, "", "尚未配置元数据源主站地址（请在「设置 → 自定义元数据源」中填写）"

        errors: list[str] = []
        for base in bases:
            try:
                resp = self.http.get(base + "/", headers=self._headers(base), timeout=15, retries=0)
                if self._is_cloudflare_blocked(resp.status_code, resp.text):
                    errors.append(f"{base}: 触发人机验证 (HTTP {resp.status_code})，请更新 Cookie 与 User-Agent")
                    continue
                if resp.status_code == 200:
                    return True, base, f"访问正常 ({base})"
                errors.append(f"{base}: HTTP {resp.status_code}")
            except Exception as exc:
                errors.append(f"{base}: {exc}")
        return False, self.cfg.base_url, "; ".join(errors) or "无法连接自定义元数据源"

    def scrape(self, code: str) -> MovieMetadata:
        """Fetch and parse metadata for the given media ID from the user-configured source."""
        clean_code = code.strip().upper()
        if not clean_code:
            raise MetadataSourceError("媒体编号为空，无法刮削")

        bases = self._candidate_bases()
        if not bases:
            raise MetadataSourceError("尚未配置元数据源地址，请先在「设置 → 自定义元数据源」中填写站点域名")

        errors: list[str] = []
        for base in bases:
            try:
                meta = self._scrape_from_base(base, clean_code)
                if meta:
                    return meta
                errors.append(f"{base}: 未找到编号 {clean_code}")
            except MetadataSourceError as exc:
                errors.append(f"{base}: {exc}")
            except Exception as exc:
                errors.append(f"{base}: 请求异常 ({exc})")

        raise MetadataSourceError(" | ".join(errors))

    def _scrape_from_base(self, base: str, code: str) -> Optional[MovieMetadata]:
        headers = self._headers(base)
        direct_url = f"{base}/{quote(code)}"
        self._throttle()
        resp = self.http.get(direct_url, headers=headers, retries=1)

        if self._is_cloudflare_blocked(resp.status_code, resp.text):
            raise MetadataSourceError(
                f"触发站点防护 (HTTP {resp.status_code})，请在设置中更新对应 Cookie 与 User-Agent"
            )
        if self._is_gate_page(resp.text):
            raise MetadataSourceError("站点要求验证 Cookie，请在设置中补充对应 Cookie")

        if resp.status_code == 200 and self._looks_like_detail_page(resp.text):
            return self.parse_detail_html(
                resp.text,
                base_url=base,
                source_url=resp.url or direct_url,
                fallback_code=code,
            )

        # Fallback: standard search endpoints
        for search_path in (f"/search/{quote(code)}", f"/uncensored/search/{quote(code)}"):
            search_url = f"{base}{search_path}"
            self._throttle()
            sresp = self.http.get(search_url, headers=headers, retries=1)
            if self._is_cloudflare_blocked(sresp.status_code, sresp.text):
                raise MetadataSourceError(f"搜索页触发站点防护 (HTTP {sresp.status_code})")
            if sresp.status_code != 200:
                continue
            detail_url = self.extract_best_search_match(sresp.text, base_url=base, target_code=code)
            if detail_url:
                self._throttle()
                dresp = self.http.get(detail_url, headers=headers, retries=1)
                if dresp.status_code == 200 and self._looks_like_detail_page(dresp.text):
                    return self.parse_detail_html(
                        dresp.text,
                        base_url=base,
                        source_url=dresp.url or detail_url,
                        fallback_code=code,
                    )

        return None

    @staticmethod
    def _looks_like_detail_page(html: str) -> bool:
        return ("bigImage" in html or 'class="row movie"' in html or "class='row movie'" in html) and "<h3" in html

    @staticmethod
    def extract_best_search_match(html: str, base_url: str, target_code: str) -> Optional[str]:
        """Parse search result grid and pick the closest matching item URL."""
        soup = BeautifulSoup(html, "html.parser")
        normalized_target = re.sub(r"[^A-Z0-9]", "", target_code.upper())
        fallback_href: Optional[str] = None

        for box in soup.select("a.movie-box"):
            href = (box.get("href") or "").strip()
            if not href:
                continue
            full_url = urljoin(base_url + "/", href)
            dates = box.find_all("date")
            candidate_code = dates[0].get_text(strip=True) if dates else ""
            norm_cand = re.sub(r"[^A-Z0-9]", "", candidate_code.upper())
            if norm_cand == normalized_target:
                return full_url
            if normalized_target in norm_cand or norm_cand in normalized_target:
                if not fallback_href:
                    fallback_href = full_url

        return fallback_href

    @classmethod
    def parse_detail_html(
        cls,
        html: str,
        *,
        base_url: str = "https://example.com",
        source_url: str = "",
        fallback_code: str = "",
    ) -> MovieMetadata:
        """Parse a standard detail HTML page into structured MovieMetadata."""
        soup = BeautifulSoup(html, "html.parser")

        h3 = soup.select_one("div.container h3") or soup.find("h3")
        raw_title = h3.get_text(" ", strip=True) if h3 else fallback_code

        cover_url = ""
        big_img_a = soup.select_one("a.bigImage")
        if big_img_a:
            cover_href = (big_img_a.get("href") or "").strip()
            if not cover_href:
                img_tag = big_img_a.find("img")
                if img_tag:
                    cover_href = (img_tag.get("src") or "").strip()
            if cover_href:
                cover_url = urljoin(base_url + "/", cover_href)

        info_div = soup.select_one("div.info") or soup.select_one("div.col-md-3.info")
        code = fallback_code
        release_date = ""
        runtime: Optional[int] = None
        director = ""
        studio = ""
        label = ""
        series = ""
        genres: list[str] = []

        if info_div:
            for p in info_div.find_all("p"):
                header_span = p.find("span", class_="header")
                if header_span:
                    header_text = header_span.get_text(strip=True).rstrip(":：").strip()
                    full_text = p.get_text(" ", strip=True)
                    val_text = full_text.replace(header_span.get_text(strip=True), "", 1).strip()

                    if header_text in ("識別碼", "识别码", "ID"):
                        spans = p.find_all("span")
                        if len(spans) >= 2:
                            code = spans[1].get_text(strip=True) or code
                        elif val_text:
                            code = val_text.split()[0]
                    elif header_text in ("發行日期", "发行日期", "Release Date"):
                        m = re.search(r"\d{4}-\d{2}-\d{2}", val_text)
                        release_date = m.group(0) if m else val_text
                    elif header_text in ("長度", "长度", "Length"):
                        m = re.search(r"(\d+)", val_text)
                        if m:
                            runtime = int(m.group(1))
                    elif header_text in ("導演", "导演", "Director"):
                        a_tag = p.find("a")
                        director = a_tag.get_text(strip=True) if a_tag else val_text
                    elif header_text in ("製作商", "制作商", "Studio"):
                        a_tag = p.find("a")
                        studio = a_tag.get_text(strip=True) if a_tag else val_text
                    elif header_text in ("發行商", "发行商", "Label"):
                        a_tag = p.find("a")
                        label = a_tag.get_text(strip=True) if a_tag else val_text
                    elif header_text in ("系列", "Series"):
                        a_tag = p.find("a")
                        series = a_tag.get_text(strip=True) if a_tag else val_text
                else:
                    for g_span in p.select("span.genre"):
                        if g_span.get("onmouseover"):
                            continue
                        a_tag = g_span.find("a")
                        if a_tag:
                            href = a_tag.get("href") or ""
                            if "/star/" in href:
                                continue
                            g_text = a_tag.get_text(strip=True)
                        else:
                            g_text = g_span.get_text(strip=True)
                        if g_text and g_text.lower() not in _IGNORED_GENRE_TEXTS and g_text not in genres:
                            genres.append(g_text)

        cleaned_title = raw_title
        if code:
            cleaned_title = re.sub(
                rf"^\s*{re.escape(code)}\s*",
                "",
                cleaned_title,
                flags=re.IGNORECASE,
            ).strip()
        if not cleaned_title:
            cleaned_title = raw_title or code

        year = release_date[:4] if len(release_date) >= 4 and release_date[:4].isdigit() else ""

        actors: list[ActorInfo] = []
        seen_actors: set[str] = set()
        for box in soup.select("#avatar-waterfall a.avatar-box, div.star-box a.avatar-box, a.avatar-box"):
            actor = cls._parse_avatar_box(box, base_url)
            if actor and actor.name not in seen_actors:
                seen_actors.add(actor.name)
                actors.append(actor)

        if not actors and info_div:
            for a_tag in info_div.select("a[href*='/star/']"):
                name = a_tag.get_text(strip=True)
                if name and name not in seen_actors:
                    seen_actors.add(name)
                    actors.append(
                        ActorInfo(
                            name=name,
                            profile_url=urljoin(base_url + "/", a_tag.get("href") or ""),
                        )
                    )

        sample_urls: list[str] = []
        for s_tag in soup.select("#sample-waterfall a.sample-box, a.sample-box"):
            href = (s_tag.get("href") or "").strip()
            if href:
                full = urljoin(base_url + "/", href)
                if full not in sample_urls:
                    sample_urls.append(full)

        plot_parts = []
        if cleaned_title:
            plot_parts.append(cleaned_title)
        meta_bits = []
        if code:
            meta_bits.append(f"编号: {code}")
        if release_date:
            meta_bits.append(f"发行日期: {release_date}")
        if runtime:
            meta_bits.append(f"片长: {runtime} 分钟")
        if studio:
            meta_bits.append(f"制作方: {studio}")
        if series:
            meta_bits.append(f"系列: {series}")
        if actors:
            meta_bits.append("演职员: " + "、".join(a.name for a in actors))
        if meta_bits:
            plot_parts.append(" | ".join(meta_bits))

        return MovieMetadata(
            code=code.upper(),
            title=cleaned_title,
            original_title=raw_title,
            plot="\n".join(plot_parts),
            release_date=release_date,
            year=year,
            runtime=runtime,
            director=director,
            studio=studio,
            label=label,
            series=series,
            genres=genres,
            actors=actors,
            cover_url=cover_url,
            sample_urls=sample_urls,
            source_url=source_url,
            source="custom",
        )

    @staticmethod
    def _parse_avatar_box(box: Tag, base_url: str) -> Optional[ActorInfo]:
        span = box.find("span")
        img = box.find("img")
        name = ""
        if span:
            name = span.get_text(strip=True)
        elif img:
            name = (img.get("title") or img.get("alt") or "").strip()
        if not name:
            return None

        avatar_url: Optional[str] = None
        if img:
            src = (img.get("src") or img.get("data-original") or "").strip()
            if src and "nowprinting" not in src.lower():
                avatar_url = urljoin(base_url + "/", src)

        profile_href = (box.get("href") or "").strip()
        profile_url = urljoin(base_url + "/", profile_href) if profile_href else None
        return ActorInfo(name=name, avatar_url=avatar_url, profile_url=profile_url)
