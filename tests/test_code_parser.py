"""Unit tests for media ID extraction from filenames and parent folders."""

from app.utils.code_parser import parse_jav_code


def test_standard_hyphenated_code_with_tags():
    parsed = parse_jav_code("/media/collection/DEMO-101/DEMO-101-U.ltx.mp4")
    assert parsed.code == "DEMO-101"
    assert parsed.is_uncensored_leak is True
    assert parsed.has_chinese_sub_tag is False
    assert parsed.source == "filename"


def test_site_prefix_and_uc_tag():
    parsed = parse_jav_code("/media/example.com@ABC-001-UC.1080p.mp4")
    assert parsed.code == "ABC-001"
    assert parsed.is_uncensored_leak is True
    assert parsed.has_chinese_sub_tag is True


def test_numeric_prefix_and_padded_codes():
    assert parse_jav_code("/media/300TEST-987.mp4").code == "300TEST-987"
    assert parse_jav_code("/media/FC2PPV-1234567-C.mkv").code == "FC2-PPV-1234567"
    assert parse_jav_code("/media/abc00123.mp4").code == "ABC-123"
    assert parse_jav_code("/media/T28-555.mp4").code == "T28-555"


def test_folder_fallback_when_filename_is_generic():
    parsed = parse_jav_code("/media/collection/DEMO-101/movie_1080p.mp4")
    assert parsed.code == "DEMO-101"
    assert parsed.source == "folder"


def test_multipart_detection():
    parsed = parse_jav_code("/media/XYZ-543-CD1-C.mp4")
    assert parsed.code == "XYZ-543"
    assert parsed.part == "CD1"
    assert parsed.has_chinese_sub_tag is True

    parsed_a = parse_jav_code("/media/XYZ-543-A.mp4")
    assert parsed_a.code == "XYZ-543"
    assert parsed_a.part == "A"
