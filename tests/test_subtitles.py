"""Unit tests for SubtitleCat parsing and subtitle utilities."""

import io
import zipfile

from app.subtitles.subtitlecat import SubtitleCatProvider
from app.utils.subtitle_utils import (
    decode_subtitle_bytes,
    extract_subtitle_from_payload,
    validate_subtitle_text,
)

SEARCH_HTML = """
<table class="sub-table">
  <tbody>
    <tr>
      <td><a href="subs/1234/DEMO-101-C.srt.html">DEMO-101-C.srt</a> (translated from Chinese)</td>
      <td>45 downloads</td>
    </tr>
    <tr>
      <td><a href="subs/5678/DEMO-101.srt.html">DEMO-101.srt</a> (translated from Japanese)</td>
      <td>120 downloads</td>
    </tr>
    <tr>
      <td><a href="subs/9999/OTHER-001.srt.html">OTHER-001.srt</a></td>
      <td>10 downloads</td>
    </tr>
  </tbody>
</table>
"""

DETAIL_HTML = """
<div class="sub-single">
  <span>Chinese (Simplified)</span>
  <a id="download_zh-CN" class="green-link" href="/subs/1234/DEMO-101-zh-CN.srt">Download</a>
</div>
<div class="sub-single">
  <span>Chinese (Traditional)</span>
  <a id="download_zh-TW" class="green-link" href="/subs/1234/DEMO-101-zh-TW.srt">Download</a>
</div>
"""


def test_subtitlecat_search_and_detail_parsing():
    cands = SubtitleCatProvider.parse_search_html(SEARCH_HTML, code="DEMO-101")
    assert len(cands) == 2
    assert cands[0].title == "DEMO-101-C.srt"
    assert cands[0].is_machine_translated is False

    dl = SubtitleCatProvider.extract_download_url(
        DETAIL_HTML,
        page_url="https://www.subtitlecat.com/subs/1234/DEMO-101-C.srt.html",
        prefer_simplified=True,
    )
    assert dl == "https://www.subtitlecat.com/subs/1234/DEMO-101-zh-CN.srt"


def test_zip_subtitle_extraction_and_validation():
    srt_content = "1\n00:00:01,000 --> 00:00:03,500\n你好，测试中文字幕。\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("DEMO-101.en.srt", "1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        zf.writestr("DEMO-101.chs.srt", srt_content.encode("utf-8"))

    raw, ext = extract_subtitle_from_payload(buf.getvalue(), "bundle.zip")
    assert ext == "srt"
    decoded = decode_subtitle_bytes(raw)
    assert validate_subtitle_text(decoded) is True
    assert "测试中文字幕" in decoded
    assert validate_subtitle_text("<html><body>403 Forbidden</body></html>") is False
