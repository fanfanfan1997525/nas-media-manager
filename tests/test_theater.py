"""Tests for cinema poster wall APIs, HTTP Range streaming, SRT/ASS -> WebVTT, and optional login auth."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.utils.subtitle_utils import subtitle_text_to_webvtt


def test_srt_and_ass_to_webvtt():
    srt = "1\n00:00:01,250 --> 00:00:04,500\n你好，这是中文字幕。\n"
    vtt = subtitle_text_to_webvtt(srt)
    assert vtt.startswith("WEBVTT")
    assert "00:00:01.250 --> 00:00:04.500" in vtt
    assert "你好，这是中文字幕。" in vtt

    ass = "[Events]\nDialogue: 0,0:00:02.10,0:00:05.50,Default,,0,0,0,,{\\b1}测试台词\\N第二行\n"
    vtt2 = subtitle_text_to_webvtt(ass)
    assert "00:00:02.100 --> 00:00:05.500" in vtt2
    assert "测试台词\n第二行" in vtt2


def test_theater_endpoints_range_streaming_and_vtt(tmp_path: Path):
    media_dir = tmp_path / "media" / "DEMO-202"
    media_dir.mkdir(parents=True)
    video = media_dir / "DEMO-202-U.mp4"
    payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    video.write_bytes(payload)

    sub = media_dir / "DEMO-202-U.zh.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:03,000\n测试中文字幕\n", encoding="utf-8")

    cfg_path = tmp_path / "config.yaml"
    db_path = tmp_path / "test.db"
    app = create_app(config_path=cfg_path, db_path=db_path, enable_scheduler=False)
    app.state.config_mgr.update({"scraper": {"media_dirs": [str(tmp_path / "media")], "min_file_size_mb": 0}})

    client = TestClient(app)

    scan = client.post("/api/scan")
    assert scan.status_code == 200
    assert scan.json()["scanned"] == 1

    videos = client.get("/api/videos").json()["items"]
    assert len(videos) == 1
    vid = videos[0]["id"]
    assert videos[0]["effective_code"] == "DEMO-202"
    assert videos[0]["has_subtitle"] is True

    fav = client.post(f"/api/videos/{vid}/favorite")
    assert fav.status_code == 200
    assert fav.json()["item"]["is_favorite"] is True

    prog = client.post(f"/api/videos/{vid}/progress", json={"seconds": 125.5, "increment_play": True})
    assert prog.status_code == 200

    detail = client.get(f"/api/videos/{vid}").json()
    assert detail["item"]["play_count"] == 1
    assert detail["item"]["resume_seconds"] == 125.5

    head_resp = client.head(f"/api/videos/{vid}/stream")
    assert head_resp.status_code == 200
    assert head_resp.headers["accept-ranges"] == "bytes"

    range_resp = client.get(f"/api/videos/{vid}/stream", headers={"Range": "bytes=0-9"})
    assert range_resp.status_code == 206
    assert range_resp.content == b"0123456789"
    assert range_resp.headers["content-range"] == f"bytes 0-9/{len(payload)}"

    vtt_resp = client.get(f"/api/videos/{vid}/subtitle/vtt")
    assert vtt_resp.status_code == 200
    assert "WEBVTT" in vtt_resp.text
    assert "00:00:01.000 --> 00:00:03.000" in vtt_resp.text
    assert "测试中文字幕" in vtt_resp.text


def test_optional_web_password_auth(tmp_path: Path):
    app = create_app(
        config_path=tmp_path / "config.yaml",
        db_path=tmp_path / "test.db",
        enable_scheduler=False,
    )
    app.state.config_mgr.update({"security": {"web_password": "secret-pass"}})
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/stats").status_code == 401
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401

    ok = client.post("/api/auth/login", json={"password": "secret-pass"})
    assert ok.status_code == 200
    assert client.get("/api/stats").status_code == 200
