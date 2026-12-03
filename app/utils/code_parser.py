"""Accurate alphanumeric media ID extraction from filenames and parent directories."""

from __future__ import annotations

import re
from pathlib import Path

from app.models import ParsedCode

# Common site / release group prefixes and noise tokens to strip before regex matching
_NOISE_PATTERNS = [
    re.compile(r"^[a-zA-Z0-9.-]+\.(?:com|net|org|cc|tv|me|xyz|club|la|top|info|vip|pw|io)@", re.IGNORECASE),
    re.compile(r"\[[^\]]*(?:\.com|\.cc|\.net|\.tv|hd|1080p|2160p|4k|fhd|mp4|mkv|ch|sub)[^\]]*\]", re.IGNORECASE),
    re.compile(r"(?:^|[\s._-])(?:1080p|2160p|720p|480p|4k|8k|fhd|uhd|hd|bdrip|webrip|h\.?264|h\.?265|x264|x265|hevc|avc|aac|60fps)(?=$|[\s._-])", re.IGNORECASE),
    re.compile(r"(?:^|[\s._-])(?:ltx|rip|remux|bluray)(?=$|[\s._-])", re.IGNORECASE),
]

# Extended/alternate edition (-U, -UC, -CU) and Chinese subtitle (-C, -UC, -CU, -CH, chs) tags
_UC_TAG_RE = re.compile(r"(?:^|[-_\s.])(UC|CU)(?=$|[-_\s.])", re.IGNORECASE)
_U_TAG_RE = re.compile(r"(?:^|[-_\s.])(U|UNCENSORED|LEAK|LEAKED|EXTENDED)(?=$|[-_\s.])", re.IGNORECASE)
_C_TAG_RE = re.compile(r"(?:^|[-_\s.])(C|CH|CHS|CHT|CN|SUB|中字|中文字幕)(?=$|[-_\s.])", re.IGNORECASE)

# Ordered media ID extraction patterns (most specific -> most general)
_FC2_RE = re.compile(r"FC2[-_\s.]*(?:PPV[-_\s.]*)?(\d{5,7})", re.IGNORECASE)
_HEYZO_RE = re.compile(r"(HEYZO)[-_\s.]*(\d{3,4})", re.IGNORECASE)
_SHORT_SERIES_RE = re.compile(r"(?:^|[-_\s.])([nk]\d{4})(?=$|[-_\s.])", re.IGNORECASE)
_DATE_ID_RE = re.compile(r"(?:^|[-_\s.])(\d{6}[-_]\d{2,3})(?=$|[-_\s.])")
# Numeric prefix studio IDs like 300XXXX-123, 200ABCD-1234
_NUMERIC_PREFIX_RE = re.compile(r"(?:^|[^A-Za-z0-9])(\d{2,4}[A-Za-z]{2,6})[-_\s]?(\d{2,5})(?=$|[^0-9])")
# Alphanumeric prefix IDs like T28-555, S2MBD-001
_ALNUM_PREFIX_RE = re.compile(r"(?:^|[^A-Za-z0-9])([A-Za-z]{1,4}\d{1,2}[A-Za-z]{0,3})-(\d{2,5})(?=$|[^0-9])")
# Standard hyphenated IDs: ABC-123, START-001
_STANDARD_HYPHEN_RE = re.compile(r"(?:^|[^A-Za-z0-9])([A-Za-z]{2,6})-(\d{2,5})(?=$|[^0-9])")
# Non-hyphenated standard IDs: ABC123, abc00123 (5-digit zero-padded -> ABC-123)
_STANDARD_NO_HYPHEN_RE = re.compile(r"(?:^|[^A-Za-z0-9])([A-Za-z]{2,6})(00\d{3}|\d{3,5})(?=$|[^0-9])")

_BLACKLIST_PREFIXES = {
    "MP4", "MKV", "AVI", "WMV", "MOV", "ISO", "SRT", "ASS", "NFO", "JPG", "PNG",
    "X264", "X265", "H264", "H265", "HEVC", "AAC", "DTS", "FLAC", "HTTP", "HTTPS",
    "FULL", "PART", "DISC", "DISK", "DEMO", "CLIP", "TEST", "TEMP", "DOWNLOAD",
}


def parse_jav_code(file_path: str | Path) -> ParsedCode:
    """Extract normalized JAV code and metadata flags from a video path."""
    path = Path(file_path)
    stem = path.stem
    parent_name = path.parent.name if path.parent else ""

    flags_text = f"{stem} {parent_name}"
    is_uc = bool(_UC_TAG_RE.search(stem))
    is_uncensored = is_uc or bool(_U_TAG_RE.search(stem))
    has_cn_sub = is_uc or bool(_C_TAG_RE.search(stem))

    part = _extract_part(stem)

    code = _extract_code_from_text(stem)
    source = "filename"

    if not code and parent_name:
        code = _extract_code_from_text(parent_name)
        source = "folder"
        if not is_uncensored:
            is_uncensored = bool(_UC_TAG_RE.search(flags_text) or _U_TAG_RE.search(parent_name))
        if not has_cn_sub:
            has_cn_sub = bool(_UC_TAG_RE.search(flags_text) or _C_TAG_RE.search(parent_name))

    return ParsedCode(
        code=code,
        is_uncensored_leak=is_uncensored,
        has_chinese_sub_tag=has_cn_sub,
        part=part,
        source=source,
    )


def _extract_part(stem: str) -> str:
    m = re.search(r"[-_\s.](CD\d+|PART\d+|DISC\d+)(?=$|[-_\s.])", stem, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    # Match trailing -A/-B or -1/-2 immediately after a standard hyphenated code (never matching -C/-U)
    m2 = re.search(r"[A-Za-z]-\d{2,5}[-_](?:([ABab])|([1-4]))(?=$|[-_\s.])", stem)
    if m2:
        if m2.group(1):
            return m2.group(1).upper()
        if m2.group(2):
            return f"P{m2.group(2)}"
    return ""


def _clean_text(text: str) -> str:
    cleaned = text.strip()
    for pat in _NOISE_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    return cleaned.strip()


def _extract_code_from_text(text: str) -> str:
    cleaned = _clean_text(text)

    # 1. FC2
    m = _FC2_RE.search(cleaned)
    if m:
        return f"FC2-PPV-{m.group(1)}"

    # 2. HEYZO
    m = _HEYZO_RE.search(cleaned)
    if m:
        return f"HEYZO-{m.group(2)}"

    # 3. Date-based IDs (6 digits + separator + 2-3 digits)
    m = _DATE_ID_RE.search(cleaned)
    if m:
        return m.group(1)

    # 4. Numeric-prefixed IDs
    m = _NUMERIC_PREFIX_RE.search(cleaned)
    if m:
        prefix = m.group(1).upper()
        num = m.group(2)
        if prefix not in _BLACKLIST_PREFIXES:
            return f"{prefix}-{num}"

    # 5. Standard hyphenated IDs
    m = _STANDARD_HYPHEN_RE.search(cleaned)
    if m:
        prefix = m.group(1).upper()
        num = _normalize_number(m.group(2))
        if prefix not in _BLACKLIST_PREFIXES:
            return f"{prefix}-{num}"

    # 6. Alphanumeric prefix with hyphen
    m = _ALNUM_PREFIX_RE.search(cleaned)
    if m:
        prefix = m.group(1).upper()
        num = _normalize_number(m.group(2))
        if prefix not in _BLACKLIST_PREFIXES:
            return f"{prefix}-{num}"

    # 7. Short series IDs (n1234 / k1234)
    m = _SHORT_SERIES_RE.search(cleaned)
    if m:
        return m.group(1).lower()

    # 8. Standard non-hyphenated IDs (e.g., DEMO101, demo00101)
    m = _STANDARD_NO_HYPHEN_RE.search(cleaned)
    if m:
        prefix = m.group(1).upper()
        num = _normalize_number(m.group(2))
        if prefix not in _BLACKLIST_PREFIXES:
            return f"{prefix}-{num}"

    return ""


def _normalize_number(num: str) -> str:
    # Convert 5-digit DMM style zero-padded numbers like 00583 -> 583
    if len(num) == 5 and num.startswith("00"):
        return num[2:]
    return num
