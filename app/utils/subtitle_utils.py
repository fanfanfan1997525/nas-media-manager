"""Subtitle encoding normalization, archive extraction, validation, and T2S conversion."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Optional

try:
    from charset_normalizer import from_bytes as detect_charset  # type: ignore
except ImportError:  # pragma: no cover
    detect_charset = None

try:
    import zhconv  # type: ignore
except ImportError:  # pragma: no cover
    zhconv = None


SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub"}
_SRT_TIME_RE = re.compile(r"\d{1,2}:\d{2}:\d{2}[,.]\d{2,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{2,3}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def decode_subtitle_bytes(raw: bytes) -> str:
    """Decode raw subtitle bytes into a clean UTF-8 string."""
    if not raw:
        return ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue

    if detect_charset is not None:
        best = detect_charset(raw).best()
        if best is not None:
            return str(best)

    return raw.decode("utf-8", errors="replace")


def convert_traditional_to_simplified(text: str) -> str:
    """Convert Traditional Chinese subtitle text into Simplified Chinese (zh-cn)."""
    if not text or zhconv is None:
        return text
    return zhconv.convert(text, "zh-cn")


def validate_subtitle_text(text: str) -> bool:
    """Check whether decoded text looks like a valid SRT/VTT/ASS subtitle file."""
    if not text or len(text.strip()) < 20:
        return False
    head = text[:500].lower()
    if "<html" in head or "<!doctype html" in head:
        return False
    if _SRT_TIME_RE.search(text):
        return True
    if "[events]" in text.lower() and "dialogue:" in text.lower():
        return True
    return False


def contains_chinese(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def extract_subtitle_from_payload(raw: bytes, filename_hint: str = "") -> tuple[bytes, str]:
    """Extract the best Chinese subtitle file from a ZIP archive or return raw bytes."""
    if raw[:2] == b"PK" and zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            candidates: list[tuple[int, str]] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                ext = Path(info.filename).suffix.lower()
                if ext not in SUBTITLE_EXTENSIONS:
                    continue
                lower = info.filename.lower()
                score = 0
                if ext == ".srt":
                    score += 30
                elif ext == ".ass":
                    score += 20
                if any(k in lower for k in ("chs", "zh-cn", "zh_cn", "sc", "gb", "简体", "简中")):
                    score += 50
                elif any(k in lower for k in ("cht", "zh-tw", "zh_tw", "tc", "big5", "繁体", "繁中")):
                    score += 35
                elif any(k in lower for k in ("zh", "cn", "中")):
                    score += 25
                score += min(info.file_size // 1024, 20)
                candidates.append((score, info.filename))

            if not candidates:
                raise RuntimeError("下载的压缩包中未包含有效字幕文件 (.srt/.ass/.vtt)")
            candidates.sort(key=lambda x: x[0], reverse=True)
            chosen_name = candidates[0][1]
            ext = Path(chosen_name).suffix.lower().lstrip(".") or "srt"
            return zf.read(chosen_name), ext

    ext = Path(filename_hint).suffix.lower().lstrip(".") if filename_hint else "srt"
    if f".{ext}" not in SUBTITLE_EXTENSIONS:
        ext = "srt"
    return raw, ext


def find_existing_subtitle(video_path: Path) -> Optional[Path]:
    """Find an existing sidecar subtitle file belonging to the given video."""
    folder = video_path.parent
    stem = video_path.stem
    if not folder.exists():
        return None

    # Preferred exact-stem order
    preferred_suffixes = [
        ".zh.srt",
        ".chs.srt",
        ".zh-CN.srt",
        ".sc.srt",
        ".cht.srt",
        ".zh-TW.srt",
        ".srt",
        ".zh.ass",
        ".chs.ass",
        ".ass",
        ".zh.vtt",
        ".vtt",
    ]
    for suffix in preferred_suffixes:
        cand = folder / f"{stem}{suffix}"
        if cand.exists() and cand.stat().st_size > 50:
            return cand

    # Fallback: any subtitle file starting with stem
    stem_lower = stem.lower()
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() in SUBTITLE_EXTENSIONS:
            if p.stem.lower().startswith(stem_lower) and p.stat().st_size > 50:
                return p
    return None


def code_matches_text(code: str, text: str) -> bool:
    """Return True if a JAV code matches a candidate title/filename loosely."""
    norm_code = re.sub(r"[^A-Z0-9]", "", code.upper())
    norm_text = re.sub(r"[^A-Z0-9]", "", text.upper())
    if not norm_code or not norm_text:
        return False
    if norm_code in norm_text:
        return True
    # Also match zero-padded variants like DEMO-101 vs DEMO00101
    m = re.match(r"^([A-Z]+)(\d+)$", norm_code)
    if m:
        prefix, digits = m.group(1), m.group(2)
        padded = f"{prefix}{digits.zfill(5)}"
        if padded in norm_text:
            return True
    return False


_SRT_CUE_TIME_RE = re.compile(
    r"(\d{1,2}:\d{2}:\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2})[,.](\d{1,3})(.*)"
)
_ASS_DIALOGUE_RE = re.compile(
    r"^Dialogue:\s*\d+,(\d+:\d{2}:\d{2}\.\d{2}),(\d+:\d{2}:\d{2}\.\d{2}),[^,]*,[^,]*,\d+,\d+,\d+,[^,]*,(.*)$"
)
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")


def subtitle_text_to_webvtt(text: str) -> str:
    """Convert SRT / ASS / VTT subtitle text into browser-ready UTF-8 WebVTT."""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").strip()
    if not normalized:
        return "WEBVTT\n\n"
    if normalized.upper().startswith("WEBVTT"):
        return normalized + "\n"

    # Handle ASS / SSA format
    if "[events]" in normalized.lower() and "dialogue:" in normalized.lower():
        cues: list[str] = ["WEBVTT", ""]
        for line in normalized.split("\n"):
            m = _ASS_DIALOGUE_RE.match(line.strip())
            if not m:
                continue
            start = _pad_ass_time(m.group(1))
            end = _pad_ass_time(m.group(2))
            body = _ASS_TAG_RE.sub("", m.group(3)).replace("\\N", "\n").replace("\\n", "\n").strip()
            if body:
                cues.append(f"{start} --> {end}")
                cues.append(body)
                cues.append("")
        return "\n".join(cues)

    # Standard SRT -> WebVTT
    out_lines: list[str] = ["WEBVTT", ""]
    for line in normalized.split("\n"):
        m = _SRT_CUE_TIME_RE.match(line.strip())
        if m:
            t1 = _pad_hms(m.group(1))
            ms1 = m.group(2).ljust(3, "0")[:3]
            t2 = _pad_hms(m.group(3))
            ms2 = m.group(4).ljust(3, "0")[:3]
            rest = m.group(5) or ""
            out_lines.append(f"{t1}.{ms1} --> {t2}.{ms2}{rest}")
        else:
            out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def _pad_hms(hms: str) -> str:
    parts = hms.split(":")
    if len(parts) == 3:
        return f"{parts[0].zfill(2)}:{parts[1].zfill(2)}:{parts[2].zfill(2)}"
    return hms


def _pad_ass_time(ts: str) -> str:
    # ASS uses H:MM:SS.cc (centiseconds) -> HH:MM:SS.ccc
    if "." in ts:
        hms, frac = ts.split(".", 1)
        return f"{_pad_hms(hms)}.{frac.ljust(3, '0')[:3]}"
    return f"{_pad_hms(ts)}.000"

