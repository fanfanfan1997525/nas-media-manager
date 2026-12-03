"""Proxy-aware HTTP client with browser TLS impersonation (curl_cffi) and httpx fallback."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

from app.config import ProxyConfig

try:
    from curl_cffi import requests as curl_requests  # type: ignore
except ImportError:  # pragma: no cover
    curl_requests = None

import httpx


@dataclass
class HttpResponse:
    status_code: int
    text: str
    content: bytes
    url: str
    headers: dict[str, str]

    def json(self) -> Any:
        import json

        return json.loads(self.text)


class ProxyHttpClient:
    """Unified HTTP wrapper supporting proxy config, cookies, and browser TLS fingerprint."""

    def __init__(
        self,
        proxy_config: ProxyConfig,
        user_agent: str = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        timeout: int = 25,
        use_impersonate: bool = True,
    ) -> None:
        self.proxy_config = proxy_config
        self.user_agent = user_agent
        self.timeout = timeout
        self.use_impersonate = use_impersonate and (curl_requests is not None)

    def _build_headers(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,zh-TW;q=0.8,en;q=0.7",
        }
        if extra:
            headers.update(extra)
        return headers

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, Any]] = None,
        data: Optional[Any] = None,
        json_body: Optional[dict[str, Any]] = None,
        timeout: Optional[int] = None,
        allow_redirects: bool = True,
        retries: int = 2,
    ) -> HttpResponse:
        req_timeout = timeout or self.timeout
        req_headers = self._build_headers(headers)
        proxies = self.proxy_config.as_requests_proxies()
        last_exc: Optional[Exception] = None

        for attempt in range(retries + 1):
            try:
                if self.use_impersonate and curl_requests is not None:
                    resp = curl_requests.request(
                        method=method.upper(),
                        url=url,
                        headers=req_headers,
                        params=params,
                        data=data,
                        json=json_body,
                        proxies=proxies,
                        timeout=req_timeout,
                        allow_redirects=allow_redirects,
                        impersonate="chrome124",
                    )
                    return HttpResponse(
                        status_code=int(resp.status_code),
                        text=resp.text,
                        content=bytes(resp.content),
                        url=str(resp.url),
                        headers={k.lower(): v for k, v in resp.headers.items()},
                    )

                proxy_url = None
                if proxies:
                    proxy_url = proxies.get("https") or proxies.get("http")
                with httpx.Client(
                    proxy=proxy_url,
                    timeout=req_timeout,
                    follow_redirects=allow_redirects,
                ) as client:
                    resp = client.request(
                        method=method.upper(),
                        url=url,
                        headers=req_headers,
                        params=params,
                        data=data,
                        json=json_body,
                    )
                    return HttpResponse(
                        status_code=int(resp.status_code),
                        text=resp.text,
                        content=bytes(resp.content),
                        url=str(resp.url),
                        headers={k.lower(): v for k, v in resp.headers.items()},
                    )
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.0 * (attempt + 1))
                else:
                    raise

        raise RuntimeError(f"HTTP request failed: {last_exc}")

    def get(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("POST", url, **kwargs)

    def test_proxy(self) -> tuple[bool, str]:
        """Verify outbound connectivity through the configured proxy."""
        try:
            resp = self.get("https://api.ipify.org?format=json", timeout=12, retries=1)
            if resp.status_code == 200:
                try:
                    ip = resp.json().get("ip", "")
                    return True, f"出口 IP: {ip}" if ip else "代理连接正常 (HTTP 200)"
                except Exception:
                    return True, "代理连接正常 (HTTP 200)"
            return False, f"测试端点返回 HTTP {resp.status_code}"
        except Exception as exc:
            return False, f"代理连接失败: {exc}"
