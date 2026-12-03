"""Multi-provider Chinese subtitle search, ranking, post-processing, and saving."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.config import ProxyConfig, SubtitleConfig
from app.models import SubtitleCandidate
from app.subtitles.assrt import AssrtProvider
from app.subtitles.base import SubtitleProvider
from app.subtitles.opensubtitles import OpenSubtitlesProvider
from app.subtitles.subhd import SubHDProvider
from app.subtitles.subtitlecat import SubtitleCatProvider
from app.utils.http_client import ProxyHttpClient
from app.utils.subtitle_utils import (
    convert_traditional_to_simplified,
    decode_subtitle_bytes,
    extract_subtitle_from_payload,
    validate_subtitle_text,
)


class SubtitleManager:
    """Orchestrates searching and downloading Chinese subtitles across multiple providers."""

    def __init__(
        self,
        sub_cfg: SubtitleConfig,
        proxy_cfg: ProxyConfig,
        http_client: Optional[ProxyHttpClient] = None,
    ) -> None:
        self.cfg = sub_cfg
        self.http = http_client or ProxyHttpClient(
            proxy_config=proxy_cfg,
            timeout=sub_cfg.timeout,
        )
        self._provider_map: dict[str, SubtitleProvider] = {
            "subtitlecat": SubtitleCatProvider(sub_cfg, self.http),
            "opensubtitles": OpenSubtitlesProvider(sub_cfg, self.http),
            "subhd": SubHDProvider(sub_cfg, self.http),
            "assrt": AssrtProvider(sub_cfg, self.http),
        }

    def ordered_providers(self) -> list[SubtitleProvider]:
        result: list[SubtitleProvider] = []
        for name in self.cfg.providers:
            key = name.strip().lower()
            if key in self._provider_map:
                result.append(self._provider_map[key])
        if not result:
            result.append(self._provider_map["subtitlecat"])
        return result

    def search_all(self, code: str) -> list[SubtitleCandidate]:
        """Search all configured providers and return candidates sorted by quality score."""
        all_candidates: list[SubtitleCandidate] = []
        for idx, provider in enumerate(self.ordered_providers()):
            configured, _ = provider.is_configured()
            if not configured:
                continue
            try:
                found = provider.search(code)
                # Slight priority bonus based on user's configured provider order
                priority_bonus = max(0.0, (len(self.cfg.providers) - idx) * 2.0)
                for cand in found:
                    cand.score = round(cand.score + priority_bonus, 2)
                all_candidates.extend(found)
            except Exception:
                continue

        all_candidates.sort(key=lambda c: c.score, reverse=True)
        return all_candidates

    def download_candidate(self, candidate: SubtitleCandidate, video_path: Path) -> Path:
        """Download, normalize, optionally T2S-convert, and save a specific subtitle candidate."""
        provider = self._provider_map.get(candidate.provider)
        if not provider:
            raise RuntimeError(f"未知字幕源: {candidate.provider}")

        raw_bytes, filename_hint = provider.download(candidate)
        extracted_bytes, ext = extract_subtitle_from_payload(raw_bytes, filename_hint)
        text = decode_subtitle_bytes(extracted_bytes)
        if not validate_subtitle_text(text):
            raise RuntimeError(f"下载的内容不是有效字幕文件 (来源: {provider.display_name})")

        if self.cfg.convert_t2s:
            text = convert_traditional_to_simplified(text)

        target_path = self.resolve_output_path(video_path, ext)
        target_path.write_text(text, encoding="utf-8")
        return target_path

    def auto_download(self, code: str, video_path: Path) -> tuple[Optional[Path], Optional[SubtitleCandidate], str]:
        """Automatically search and download the highest-scoring valid Chinese subtitle."""
        candidates = self.search_all(code)
        if not candidates:
            return None, None, f"所有字幕源均未找到 {code} 的中文字幕"

        errors: list[str] = []
        for cand in candidates[:6]:
            try:
                saved = self.download_candidate(cand, video_path)
                return saved, cand, f"已从 {cand.provider} 下载字幕: {saved.name}"
            except Exception as exc:
                errors.append(f"{cand.provider}({cand.title}): {exc}")

        return None, None, "尝试下载候选字幕均失败: " + " | ".join(errors[:3])

    def resolve_output_path(self, video_path: Path, ext: str = "srt") -> Path:
        suffix = self.cfg.subtitle_suffix.strip() or ".zh.srt"
        if not suffix.startswith("."):
            suffix = "." + suffix
        # Preserve non-srt extension if archive contained .ass/.vtt
        clean_ext = ext.lower().lstrip(".")
        if clean_ext in ("ass", "ssa", "vtt") and suffix.lower().endswith(".srt"):
            suffix = suffix[:-4] + f".{clean_ext}"
        return video_path.parent / f"{video_path.stem}{suffix}"

    def test_all_providers(self) -> dict[str, dict]:
        report: dict[str, dict] = {}
        for key, provider in self._provider_map.items():
            configured, note = provider.is_configured()
            if not configured:
                report[key] = {
                    "name": provider.display_name,
                    "configured": False,
                    "ok": False,
                    "detail": note,
                }
                continue
            ok, detail = provider.test_connectivity()
            report[key] = {
                "name": provider.display_name,
                "configured": True,
                "ok": ok,
                "detail": detail,
            }
        return report
