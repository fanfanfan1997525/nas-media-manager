"""Transmission RPC client for seed-safe torrent relocation (torrent-set-location)."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app.config import DedupConfig


@dataclass
class TrTorrentMatch:
    torrent_id: int
    torrent_hash: str
    torrent_name: str
    download_dir: str
    has_subfolder: bool
    is_pack_torrent: bool


class TransmissionClient:
    """Lightweight Transmission RPC client using httpx (no external library required)."""

    def __init__(self, cfg: DedupConfig, timeout: int = 15) -> None:
        self.cfg = cfg
        raw = cfg.tr_url.strip().rstrip("/")
        if raw and not raw.endswith("/transmission/rpc"):
            self.rpc_url = f"{raw}/transmission/rpc"
        else:
            self.rpc_url = raw
        self.timeout = timeout
        self._session_id: str = ""
        self._client: Optional[httpx.Client] = None

    def is_enabled(self) -> bool:
        return bool(self.cfg.tr_enabled and self.rpc_url)

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            auth = None
            if self.cfg.tr_username.strip() or self.cfg.tr_password:
                auth = (self.cfg.tr_username.strip(), self.cfg.tr_password)
            # Never route LAN Transmission RPC through outbound HTTP proxy
            self._client = httpx.Client(timeout=self.timeout, auth=auth, trust_env=False)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _rpc(self, method: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self.rpc_url:
            raise RuntimeError("未配置 Transmission RPC 地址")
        client = self._get_client()
        payload: dict[str, Any] = {"method": method}
        if arguments is not None:
            payload["arguments"] = arguments

        headers: dict[str, str] = {}
        if self._session_id:
            headers["X-Transmission-Session-Id"] = self._session_id

        resp = client.post(self.rpc_url, json=payload, headers=headers)
        if resp.status_code == 409:
            self._session_id = resp.headers.get("X-Transmission-Session-Id", "")
            if not self._session_id:
                raise RuntimeError("Transmission 返回 409 但未提供 Session ID")
            headers["X-Transmission-Session-Id"] = self._session_id
            resp = client.post(self.rpc_url, json=payload, headers=headers)

        if resp.status_code == 401:
            raise RuntimeError("Transmission 认证失败，请检查用户名/密码")
        resp.raise_for_status()
        data = resp.json()
        if data.get("result") != "success":
            raise RuntimeError(f"Transmission RPC 返回错误: {data.get('result')}")
        return data.get("arguments") or {}

    def test_connection(self) -> tuple[bool, str]:
        try:
            sess = self._rpc("session-get")
            torrents = self._rpc("torrent-get", {"fields": ["id"]}).get("torrents") or []
            ver = sess.get("version", "")
            return True, f"连接成功 (Transmission {ver})，当前共检测到 {len(torrents)} 个种子任务"
        except Exception as exc:
            return False, f"无法连接 Transmission ({self.rpc_url}): {exc}"

    def set_location(self, torrent_id: int, new_tr_location: str) -> None:
        self._rpc(
            "torrent-set-location",
            {"ids": [torrent_id], "location": new_tr_location, "move": True},
        )

    def local_to_tr_path(self, local_path: str) -> str:
        """Map container path (/media/...) to Transmission's download path (/downloads/a/...)."""
        norm_local = local_path.replace("\\", "/")
        local_prefix = self.cfg.local_media_prefix.strip().replace("\\", "/").rstrip("/")
        tr_prefix = self.cfg.tr_container_prefix.strip().replace("\\", "/").rstrip("/")
        if local_prefix and (norm_local == local_prefix or norm_local.startswith(local_prefix + "/")):
            suffix = norm_local[len(local_prefix) :]
            return f"{tr_prefix}{suffix}" if tr_prefix else suffix
        return norm_local

    def build_path_index(self, video_extensions: set[str]) -> dict[str, TrTorrentMatch]:
        """Build a lookup map from normalized Transmission file path -> TrTorrentMatch."""
        args = self._rpc(
            "torrent-get",
            {"fields": ["id", "hashString", "name", "downloadDir", "files"]},
        )
        torrents = args.get("torrents") or []
        index: dict[str, TrTorrentMatch] = {}

        for t in torrents:
            tid = int(t.get("id", 0))
            thash = t.get("hashString", "")
            tname = t.get("name", "")
            download_dir = (t.get("downloadDir") or "").replace("\\", "/").rstrip("/")
            files = t.get("files") or []
            if not tid or not download_dir or not files:
                continue

            video_files = [
                f
                for f in files
                if posixpath.splitext((f.get("name") or "").lower())[1] in video_extensions
                and int(f.get("length") or 0) >= 30 * 1024 * 1024
            ]
            if not video_files:
                continue

            distinct_dirs = {
                posixpath.dirname((f.get("name") or "").replace("\\", "/"))
                for f in video_files
            }
            is_pack = len(video_files) > 2 or len(distinct_dirs) > 1
            # True if files live inside a torrent-owned subfolder (e.g., "DEMO-101/DEMO-101.mp4")
            has_subfolder = any("/" in (f.get("name") or "").replace("\\", "/") for f in video_files)

            match = TrTorrentMatch(
                torrent_id=tid,
                torrent_hash=thash,
                torrent_name=tname,
                download_dir=download_dir,
                has_subfolder=has_subfolder,
                is_pack_torrent=is_pack,
            )
            for f in video_files:
                rel = (f.get("name") or "").replace("\\", "/").lstrip("/")
                full_tr_path = f"{download_dir}/{rel}"
                index[full_tr_path.lower()] = match

        return index
