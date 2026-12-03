"""Unit tests for generic HTML metadata source parsing and legacy config migration."""

from pathlib import Path

from app.config import ConfigManager
from app.scrapers.html_source import HtmlMetadataScraper

SAMPLE_HTML = """
<!DOCTYPE html>
<html>
<body>
<div class="container">
  <h3>DEMO-101 示例影片标题</h3>
  <div class="row movie">
    <div class="col-md-9 screencap">
      <a class="bigImage" href="/pics/cover/demo101_b.jpg">
        <img src="/pics/cover/demo101_b.jpg" />
      </a>
    </div>
    <div class="col-md-3 info">
      <p><span class="header">識別碼:</span> <span style="color:#CC0000;">DEMO-101</span></p>
      <p><span class="header">發行日期:</span> 2024-05-01</p>
      <p><span class="header">長度:</span> 120分鐘</p>
      <p><span class="header">導演:</span> <a href="/director/123">示例导演</a></p>
      <p><span class="header">製作商:</span> <a href="/studio/456">示例制作社</a></p>
      <p><span class="header">發行商:</span> <a href="/label/789">示例发行社</a></p>
      <p><span class="header">系列:</span> <a href="/series/111">示例系列</a></p>
      <p class="header">類別:</p>
      <p>
        <span class="genre"><a href="/genre/1">剧情</a></span>
        <span class="genre"><a href="/genre/2">高清</a></span>
        <span class="genre">多選提交</span>
        <span class="genre" onmouseover="hoverdiv(event,'star_abc')"><a href="/star/abc">示例演员</a></span>
      </p>
    </div>
  </div>
  <div id="avatar-waterfall">
    <a class="avatar-box" href="/star/abc">
      <div class="photo-frame"><img src="/pics/actress/abc_a.jpg" title="示例演员" /></div>
      <span>示例演员</span>
    </a>
  </div>
  <div id="sample-waterfall">
    <a class="sample-box" href="/pics/sample/demo101_1.jpg"><img src="/pics/sample/thumb1.jpg" /></a>
    <a class="sample-box" href="/pics/sample/demo101_2.jpg"><img src="/pics/sample/thumb2.jpg" /></a>
  </div>
</div>
</body>
</html>
"""


def test_parse_detail_html():
    meta = HtmlMetadataScraper.parse_detail_html(
        SAMPLE_HTML,
        base_url="https://example.com",
        source_url="https://example.com/DEMO-101",
        fallback_code="DEMO-101",
    )
    assert meta.code == "DEMO-101"
    assert meta.title == "示例影片标题"
    assert meta.release_date == "2024-05-01"
    assert meta.year == "2024"
    assert meta.runtime == 120
    assert meta.director == "示例导演"
    assert meta.studio == "示例制作社"
    assert meta.label == "示例发行社"
    assert meta.series == "示例系列"
    assert meta.genres == ["剧情", "高清"]
    assert len(meta.actors) == 1
    assert meta.actors[0].name == "示例演员"
    assert meta.actors[0].avatar_url == "https://example.com/pics/actress/abc_a.jpg"
    assert meta.cover_url == "https://example.com/pics/cover/demo101_b.jpg"
    assert len(meta.sample_urls) == 2


def test_cloudflare_detection():
    assert HtmlMetadataScraper._is_cloudflare_blocked(403, "<title>Just a moment...</title>") is True
    assert HtmlMetadataScraper._is_cloudflare_blocked(200, SAMPLE_HTML) is False


def test_config_persistence_and_migration(tmp_path: Path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "metadata_source:\n  base_url: https://custom.example.org\nscraper:\n  tag_uncensored: false\n",
        encoding="utf-8",
    )
    mgr = ConfigManager(cfg_file)
    assert mgr.config.metadata_source.base_url == "https://custom.example.org"
    assert mgr.config.scraper.tag_extended_edition is False
