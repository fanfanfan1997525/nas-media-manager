"""Artwork downloading, JAV cover right-side vertical cropping, and actor avatar caching."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Optional

from PIL import Image

from app.config import MetadataSourceConfig, ScraperConfig
from app.models import MovieMetadata
from app.utils.http_client import ProxyHttpClient


def crop_poster_image(
    img: Image.Image,
    mode: str = "right",
    ratio: float = 0.472,
) -> Image.Image:
    """Crop a landscape wrap-around cover into a clean vertical poster for NAS media walls.

    In 'right' mode, extracts the front vertical jacket art on the right side of a landscape cover.
    If the image is already vertical (h >= w), it is returned untouched.
    """
    rgb = img.convert("RGB")
    width, height = rgb.size
    if mode == "none" or height >= width:
        return rgb

    if mode == "center":
        target_w = min(width, max(1, int(round(height * (2.0 / 3.0)))))
        left = max(0, (width - target_w) // 2)
        return rgb.crop((left, 0, left + target_w, height))

    # Default: "right" (classic JAV right-half front cover crop)
    clamped_ratio = min(max(float(ratio), 0.35), 0.70)
    crop_w = max(1, int(round(width * clamped_ratio)))
    left = max(0, width - crop_w)
    return rgb.crop((left, 0, width, height))


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip()


class ArtworkManager:
    """Downloads fanart, crops posters, and fetches actor avatars / extrafanart."""

    def __init__(
        self,
        http_client: ProxyHttpClient,
        source_cfg: MetadataSourceConfig,
        scraper_cfg: ScraperConfig,
    ) -> None:
        self.http = http_client
        self.source_cfg = source_cfg
        self.scraper_cfg = scraper_cfg

    def _download_bytes(self, url: str, referer: str = "") -> bytes:
        base_ref = (self.source_cfg.base_url.rstrip("/") + "/") if self.source_cfg.base_url.strip() else ""
        headers = {
            "Referer": referer or base_ref,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        resp = self.http.get(url, headers=headers, retries=2)
        if resp.status_code != 200 or len(resp.content) < 1024:
            raise RuntimeError(f"图片下载失败 (HTTP {resp.status_code}, {len(resp.content)} bytes): {url}")
        return resp.content

    def process_artwork(
        self,
        metadata: MovieMetadata,
        video_path: Path,
        *,
        is_single_video_dir: bool,
        force_overwrite: bool = False,
    ) -> dict[str, str]:
        """Download fanart, generate cropped poster, and optionally fetch actor avatars."""
        folder = video_path.parent
        stem = video_path.stem
        overwrite = force_overwrite or self.scraper_cfg.overwrite_existing_artwork
        base_ref = (self.source_cfg.base_url.rstrip("/") + "/") if self.source_cfg.base_url.strip() else ""
        referer = metadata.source_url or base_ref

        outputs: dict[str, str] = {"poster_path": "", "fanart_path": ""}

        # Determine target paths
        fanart_targets: list[Path] = []
        poster_targets: list[Path] = []

        if self.scraper_cfg.write_video_fanart:
            fanart_targets.append(folder / f"{stem}-fanart.jpg")
        if is_single_video_dir and self.scraper_cfg.write_fanart_jpg:
            fanart_targets.append(folder / "fanart.jpg")
        if not fanart_targets:
            fanart_targets.append(folder / "fanart.jpg")

        if self.scraper_cfg.write_video_poster:
            poster_targets.append(folder / f"{stem}-poster.jpg")
        if is_single_video_dir and self.scraper_cfg.write_poster_jpg:
            poster_targets.append(folder / "poster.jpg")
        if not poster_targets:
            poster_targets.append(folder / "poster.jpg")

        need_download = overwrite or any(not p.exists() for p in fanart_targets + poster_targets)

        if metadata.cover_url and need_download:
            raw_bytes = self._download_bytes(metadata.cover_url, referer=referer)
            img = Image.open(io.BytesIO(raw_bytes))
            rgb_fanart = img.convert("RGB")
            rgb_poster = crop_poster_image(
                rgb_fanart,
                mode=self.scraper_cfg.poster_crop_mode,
                ratio=self.scraper_cfg.poster_crop_ratio,
            )

            for target in fanart_targets:
                if overwrite or not target.exists():
                    rgb_fanart.save(target, format="JPEG", quality=93, optimize=True)

            for target in poster_targets:
                if overwrite or not target.exists():
                    rgb_poster.save(target, format="JPEG", quality=93, optimize=True)

        # Pick canonical existing paths for DB record
        for p in poster_targets:
            if p.exists():
                outputs["poster_path"] = str(p)
                break
        for p in fanart_targets:
            if p.exists():
                outputs["fanart_path"] = str(p)
                break

        # Actor avatars -> .actors/<name>.jpg
        if self.source_cfg.download_actor_avatars and metadata.actors:
            actors_dir = folder / ".actors"
            for actor in metadata.actors:
                if not actor.avatar_url:
                    continue
                safe_name = sanitize_filename(actor.name)
                if not safe_name:
                    continue
                avatar_file = actors_dir / f"{safe_name}.jpg"
                if avatar_file.exists() and not overwrite:
                    actor.local_avatar = str(avatar_file)
                    continue
                try:
                    data = self._download_bytes(actor.avatar_url, referer=referer)
                    actors_dir.mkdir(parents=True, exist_ok=True)
                    actor_img = Image.open(io.BytesIO(data)).convert("RGB")
                    actor_img.save(avatar_file, format="JPEG", quality=90)
                    actor.local_avatar = str(avatar_file)
                except Exception:
                    # Non-fatal: actor avatar download failure should not abort scraping
                    pass

        # Optional extrafanart
        if self.source_cfg.download_extrafanart and metadata.sample_urls:
            extra_dir = folder / "extrafanart"
            extra_dir.mkdir(parents=True, exist_ok=True)
            for idx, sample_url in enumerate(metadata.sample_urls[: self.source_cfg.max_extrafanart], 1):
                target = extra_dir / f"fanart{idx}.jpg"
                if target.exists() and not overwrite:
                    continue
                try:
                    data = self._download_bytes(sample_url, referer=referer)
                    sample_img = Image.open(io.BytesIO(data)).convert("RGB")
                    sample_img.save(target, format="JPEG", quality=90)
                except Exception:
                    pass

        return outputs
