"""qBittorrent WebUI API v2 client for seed-safe torrent location migration."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import DedupConfig


@dataclass
class TorrentMatch:
    torrent_hash: str
    torrent_name: str
    save_path: str
    content_path: str
    is_pack_torrent: bool  # True if torrent contains multiple distinct movies


class QBittorrentClient:
    """Lightweight qBittorrent WebUI API v2 client (zero external dependencies beyond httpx)."""

    def __init__(self, cfg: DedupConfig, timeout: int = 15) -> None:
        self.cfg = cfg
        self.base_url = cfg.qb_url.strip().rstrip("/")
        self.timeout = timeout
        self._client: Optional[httpx.Client] = None

    def is_enabled(self) -> bool:
        return bool(self.cfg.qb_enabled and self.base_url)

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            # Never route LAN qBittorrent calls through outbound HTTP proxy
            self._client = httpx.Client(timeout=self.timeout, trust_env=False)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def login(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "未配置 qBittorrent WebUI 地址"
        client = self._get_client()
        try:
            resp = client.post(
                f"{self.base_url}/api/v2/auth/login",
                data={
                    "username": self.cfg.qb_username.strip(),
                    "password": self.cfg.qb_password,
                },
                headers={"Referer": self.base_url},
            )
            if resp.status_code == 200 and "ok" in resp.text.lower():
                return True, "登录成功"
            # Some local qB instances have LAN auth bypass enabled -> test version endpoint directly
            ver = client.get(f"{self.base_url}/api/v2/app/version")
            if ver.status_code == 200:
                return True, f"免密直连成功 (qB {ver.text.strip()})"
            return False, f"登录失败 (HTTP {resp.status_code}): {resp.text.strip()[:120]}"
        except Exception as exc:
            return False, f"无法连接 qBittorrent ({self.base_url}): {exc}"

    def test_connection(self) -> tuple[bool, str]:
        ok, msg = self.login()
        if not ok:
            return False, msg
        try:
            torrents = self.list_torrents()
            return True, f"{msg}，当前共检测到 {len(torrents)} 个种子任务"
        except Exception as exc:
            return False, f"读取种子列表失败: {exc}"

    def list_torrents(self) -> list[dict]:
        client = self._get_client()
        resp = client.get(f"{self.base_url}/api/v2/torrents/info")
        if resp.status_code == 403:
            ok, msg = self.login()
            if not ok:
                raise RuntimeError(msg)
            resp = client.get(f"{self.base_url}/api/v2/torrents/info")
        resp.raise_for_status()
        return resp.json()

    def get_torrent_files(self, torrent_hash: str) -> list[dict]:
        client = self._get_client()
        resp = client.get(
            f"{self.base_url}/api/v2/torrents/files",
            params={"hash": torrent_hash},
        )
        resp.raise_for_status()
        return resp.json()

    def set_location(self, torrent_hash: str, new_qb_location: str) -> None:
        client = self._get_client()
        resp = client.post(
            f"{self.base_url}/api/v2/torrents/setLocation",
            data={"hashes": torrent_hash, "location": new_qb_location},
        )
        if resp.status_code not in (200, 204):
            raise RuntimeError(f"qBittorrent setLocation 失败 (HTTP {resp.status_code}): {resp.text[:200]}")

    def local_to_qb_path(self, local_path: str) -> str:
        """Map a path inside this container (/media/...) to qBittorrent's path (/downloads/a/...)."""
        norm_local = local_path.replace("\\", "/")
        local_prefix = self.cfg.local_media_prefix.strip().replace("\\", "/").rstrip("/")
        qb_prefix = self.cfg.qb_container_prefix.strip().replace("\\", "/").rstrip("/")
        if local_prefix and (norm_local == local_prefix or norm_local.startswith(local_prefix + "/")):
            suffix = norm_local[len(local_prefix) :]
            return f"{qb_prefix}{suffix}" if qb_prefix else suffix
        return norm_local

    def build_path_index(self, video_extensions: set[str]) -> dict[str, TorrentMatch]:
        """Build a lookup map from normalized qB file path -> TorrentMatch."""
        ok, msg = self.login()
        if not ok:
            raise RuntimeError(msg)
        torrents = self.list_torrents()
        index: dict[str, TorrentMatch] = {}

        for t in torrents:
            thash = t.get("hash", "")
            tname = t.get("name", "")
            save_path = (t.get("save_path") or "").replace("\\", "/").rstrip("/")
            content_path = (t.get("content_path") or "").replace("\\", "/").rstrip("/")
            if not thash or not save_path:
                continue

            # Fast path: single video file directly at content_path
            ext = posixpath.splitext(content_path)[1].lower()
            if ext in video_extensions:
                index[content_path.lower()] = TorrentMatch(
                    torrent_hash=thash,
                    torrent_name=tname,
                    save_path=save_path,
                    content_path=content_path,
                    is_pack_torrent=False,
                )
                continue

            # Folder torrent: inspect files inside to check if single-movie or multi-movie pack
            try:
                files = self.get_torrent_files(thash)
            except Exception:
                continue
            video_files = [
                f for f in files
                if posixpath.splitext((f.get("name") or "").lower())[1] in video_extensions
                and int(f.get("size") or 0) >= 30 * 1024 * 1024
            ]
            if not video_files:
                continue

            # Check whether this torrent holds multiple distinct subfolders/movies
            distinct_dirs = {
                posixpath.dirname((f.get("name") or "").replace("\\", "/"))
                for f in video_files
            }
            is_pack = len(video_files) > 2 or len(distinct_dirs) > 1

            match = TorrentMatch(
                torrent_hash=thash,
                torrent_name=tname,
                save_path=save_path,
                content_path=content_path,
                is_pack_torrent=is_pack,
            )
            for f in video_files:
                rel = (f.get("name") or "").replace("\\", "/").lstrip("/")
                full_qb_path = f"{save_path}/{rel}"
                index[full_qb_path.lower()] = match

        return index
