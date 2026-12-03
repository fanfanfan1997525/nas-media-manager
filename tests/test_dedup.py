"""Tests for duplicate detection, multi-part exclusion, hardlink safety, and qB/TR path mapping."""

import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import DedupConfig
from app.main import create_app
from app.utils.qbittorrent import QBittorrentClient
from app.utils.transmission import TransmissionClient


def test_downloader_path_mapping():
    cfg = DedupConfig(
        local_media_prefix="/media",
        qb_container_prefix="/downloads/lib",
        tr_container_prefix="/downloads/tr_lib",
        qb_url="http://192.168.1.10:8080",
        tr_url="http://192.168.1.10:9091",
    )
    qb = QBittorrentClient(cfg)
    tr = TransmissionClient(cfg)
    assert qb.local_to_qb_path("/media/DEMO-219/DEMO-219.mp4") == "/downloads/lib/DEMO-219/DEMO-219.mp4"
    assert tr.local_to_tr_path("/media/DEMO-219/DEMO-219.mp4") == "/downloads/tr_lib/DEMO-219/DEMO-219.mp4"
    assert tr.rpc_url == "http://192.168.1.10:9091/transmission/rpc"


def test_duplicate_detection_scoring_and_hardlink_safe_move(tmp_path: Path):
    media = tmp_path / "media"
    seeding_pool = tmp_path / "seeding_pool"
    seeding_pool.mkdir(parents=True)

    dir1 = media / "src1" / "DEMO-219"
    dir1.mkdir(parents=True)
    seed_orig1 = seeding_pool / "DEMO-219-C.mp4"
    seed_orig1.write_bytes(b"a" * 1000)
    v1 = dir1 / "DEMO-219-C.mp4"
    os.link(seed_orig1, v1)
    (dir1 / "movie.nfo").write_text("<movie><title>DEMO-219</title></movie>", encoding="utf-8")

    dir2 = media / "src2" / "DEMO-219"
    dir2.mkdir(parents=True)
    v2 = dir2 / "DEMO-219-UC.1080p.mp4"
    v2.write_bytes(b"b" * 3000)

    dir3 = media / "src3" / "DEMO-219"
    dir3.mkdir(parents=True)
    v3 = dir3 / "DEMO-219-U.mp4"
    v3.write_bytes(b"c" * 2000)

    dir4 = media / "src1" / "OTHER-079"
    dir4.mkdir(parents=True)
    (dir4 / "OTHER-079-UC.mp4").write_bytes(b"d" * 2000)

    dir5 = media / "src1" / "SERIES-001"
    dir5.mkdir(parents=True)
    (dir5 / "SERIES-001-CD1.mp4").write_bytes(b"e" * 1000)
    (dir5 / "SERIES-001-CD2.mp4").write_bytes(b"f" * 1000)

    app = create_app(
        config_path=tmp_path / "config.yaml",
        db_path=tmp_path / "test.db",
        enable_scheduler=False,
    )
    dup_dir = media / "重复"
    app.state.config_mgr.update(
        {
            "scraper": {"media_dirs": [str(media)], "min_file_size_mb": 0},
            "dedup": {"duplicate_dir": str(dup_dir), "protect_seeding": True},
        }
    )

    client = TestClient(app)
    assert client.post("/api/scan").json()["scanned"] == 6

    dups = client.get("/api/duplicates").json()
    assert dups["group_count"] == 1
    group = dups["groups"][0]
    assert group["code"] == "DEMO-219"
    assert group["count"] == 3
    recommended = [it for it in group["items"] if it["recommended_keep"]][0]
    assert recommended["video"]["filename"] == "DEMO-219-UC.1080p.mp4"

    res_safe = client.post("/api/duplicates/resolve", json={"force_unsafe": False}).json()
    assert res_safe["moved"] == 1
    assert res_safe["skipped"] == 1
    assert seed_orig1.exists()
    assert not v1.exists()
    assert v2.exists()
    assert v3.exists()
    assert (dup_dir / "src1" / "DEMO-219" / "DEMO-219-C.mp4").exists()

    rescan = client.post("/api/scan").json()
    assert rescan["scanned"] == 5

    res_force = client.post("/api/duplicates/resolve", json={"force_unsafe": True}).json()
    assert res_force["moved"] == 1
    assert not v3.exists()
    assert (dup_dir / "src3" / "DEMO-219" / "DEMO-219-U.mp4").exists()
    assert client.get("/api/duplicates").json()["group_count"] == 0
