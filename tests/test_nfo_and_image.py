"""Unit tests for Kodi/Emby/NAS compatible NFO writer and poster cropper."""

from pathlib import Path

from PIL import Image

from app.config import ScraperConfig
from app.models import ActorInfo, MovieMetadata
from app.nfo.writer import read_nfo_summary, write_nfo_files
from app.utils.image_processor import crop_poster_image


def test_nfo_write_and_read(tmp_path: Path):
    video = tmp_path / "DEMO-101-U.ltx.mp4"
    video.write_bytes(b"fake")

    meta = MovieMetadata(
        code="DEMO-101",
        title="示例标题",
        original_title="DEMO-101 示例标题",
        release_date="2024-05-01",
        year="2024",
        runtime=120,
        studio="Demo Studio",
        genres=["剧情", "高清"],
        actors=[ActorInfo(name="示例演员", local_avatar=str(tmp_path / ".actors" / "示例演员.jpg"))],
        source_url="https://example.com/DEMO-101",
    )
    cfg = ScraperConfig()

    nfo_path = write_nfo_files(
        meta,
        video,
        cfg,
        is_single_video_dir=True,
        is_uncensored_leak=True,
        has_chinese_sub=True,
        force_overwrite=True,
    )
    assert Path(nfo_path).exists()
    assert (tmp_path / "DEMO-101-U.ltx.nfo").exists()
    assert (tmp_path / "movie.nfo").exists()

    summary = read_nfo_summary(Path(nfo_path))
    assert summary["title"] == "DEMO-101 示例标题"
    assert summary["release_date"] == "2024-05-01"
    assert summary["studio"] == "Demo Studio"
    assert summary["actors"] == ["示例演员"]
    assert "U版" in summary["genres"]
    assert "中文字幕" in summary["genres"]


def test_poster_right_crop_for_landscape_cover():
    landscape = Image.new("RGB", (800, 538), color=(10, 20, 30))
    cropped = crop_poster_image(landscape, mode="right", ratio=0.472)
    assert cropped.size == (378, 538)

    vertical = Image.new("RGB", (400, 600), color=(10, 20, 30))
    untouched = crop_poster_image(vertical, mode="right", ratio=0.472)
    assert untouched.size == (400, 600)
