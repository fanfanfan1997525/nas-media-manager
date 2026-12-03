"""Kodi / Emby / ZSpace 极影视 compatible NFO XML writer and reader."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from app.config import ScraperConfig
from app.models import MovieMetadata


def build_nfo_xml(
    metadata: MovieMetadata,
    scraper_cfg: ScraperConfig,
    *,
    is_uncensored_leak: bool = False,
    has_chinese_sub: bool = False,
    poster_filename: str = "poster.jpg",
    fanart_filename: str = "fanart.jpg",
) -> str:
    """Render MovieMetadata as a clean UTF-8 Kodi/Emby/极影视 XML NFO string."""
    root = ET.Element("movie")

    formatted_title = _format_title(scraper_cfg.title_format, metadata)
    _add_text(root, "title", formatted_title)
    _add_text(root, "originaltitle", metadata.original_title or formatted_title)
    _add_text(root, "sorttitle", metadata.code or formatted_title)
    _add_text(root, "plot", metadata.plot or formatted_title)
    _add_text(root, "outline", metadata.title or formatted_title)
    # Prevent Emby / Jellyfin / MetaTube from overwriting our scraped NFO with wrong matches
    _add_text(root, "lockdata", "true")

    if metadata.year:
        _add_text(root, "year", metadata.year)
    if metadata.release_date:
        _add_text(root, "premiered", metadata.release_date)
        _add_text(root, "releasedate", metadata.release_date)
    if metadata.runtime:
        _add_text(root, "runtime", str(metadata.runtime))

    if metadata.code:
        _add_text(root, "num", metadata.code)
        _add_text(root, "id", metadata.code)
        uid = ET.SubElement(root, "uniqueid", {"type": "custom", "default": "true"})
        uid.text = metadata.code

    if metadata.director:
        _add_text(root, "director", metadata.director)
    if metadata.studio:
        _add_text(root, "studio", metadata.studio)
        _add_text(root, "maker", metadata.studio)
    if metadata.label:
        _add_text(root, "label", metadata.label)
    if metadata.series:
        set_el = ET.SubElement(root, "set")
        _add_text(set_el, "name", metadata.series)

    # Genres & tags
    genres = list(dict.fromkeys(g.strip() for g in metadata.genres if g.strip()))
    tags = list(dict.fromkeys(t.strip() for t in metadata.tags if t.strip()))

    if scraper_cfg.tag_extended_edition and is_uncensored_leak:
        if "U版" not in tags:
            tags.append("U版")
        if "U版" not in genres:
            genres.append("U版")
    if scraper_cfg.tag_chinese_sub and has_chinese_sub:
        if "中文字幕" not in tags:
            tags.append("中文字幕")
        if "中文字幕" not in genres:
            genres.append("中文字幕")
    if metadata.series and metadata.series not in tags:
        tags.append(metadata.series)
    if metadata.studio and metadata.studio not in tags:
        tags.append(metadata.studio)

    for genre in genres:
        _add_text(root, "genre", genre)
    for tag in tags:
        _add_text(root, "tag", tag)

    # Actors (prefer local relative .actors/ path; avoid unreachable external URLs for 极影视)
    for actor in metadata.actors:
        actor_el = ET.SubElement(root, "actor")
        _add_text(actor_el, "name", actor.name)
        _add_text(actor_el, "type", "Actor")
        if actor.local_avatar:
            local_name = Path(actor.local_avatar).name
            _add_text(actor_el, "thumb", f".actors/{local_name}")

    # Artwork references (compatible with 极影视 / Kodi / Emby / Jellyfin)
    if poster_filename:
        _add_text(root, "poster", poster_filename)
        _add_text(root, "cover", poster_filename)
        thumb_el = ET.SubElement(root, "thumb", {"aspect": "poster"})
        thumb_el.text = poster_filename
    if fanart_filename:
        fanart_el = ET.SubElement(root, "fanart")
        _add_text(fanart_el, "thumb", fanart_filename)
    if poster_filename or fanart_filename:
        art_el = ET.SubElement(root, "art")
        if poster_filename:
            _add_text(art_el, "poster", poster_filename)
        if fanart_filename:
            _add_text(art_el, "fanart", fanart_filename)

    if metadata.source_url:
        _add_text(root, "website", metadata.source_url)

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ", level=0)
    xml_body = ET.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n{xml_body}\n'


def write_nfo_files(
    metadata: MovieMetadata,
    video_path: Path,
    scraper_cfg: ScraperConfig,
    *,
    is_single_video_dir: bool,
    is_uncensored_leak: bool = False,
    has_chinese_sub: bool = False,
    poster_filename: str = "poster.jpg",
    fanart_filename: str = "fanart.jpg",
    force_overwrite: bool = False,
) -> str:
    """Write NFO file(s) beside the video and return the primary NFO path."""
    folder = video_path.parent
    stem = video_path.stem
    overwrite = force_overwrite or scraper_cfg.overwrite_existing_nfo

    targets: list[Path] = []
    if scraper_cfg.write_video_nfo:
        targets.append(folder / f"{stem}.nfo")
    if is_single_video_dir and scraper_cfg.write_movie_nfo:
        targets.append(folder / "movie.nfo")
    if not targets:
        targets.append(folder / f"{stem}.nfo")

    xml_content = build_nfo_xml(
        metadata,
        scraper_cfg,
        is_uncensored_leak=is_uncensored_leak,
        has_chinese_sub=has_chinese_sub,
        poster_filename=poster_filename,
        fanart_filename=fanart_filename,
    )

    for target in targets:
        if overwrite or not target.exists():
            target.write_text(xml_content, encoding="utf-8")

    for target in targets:
        if target.exists():
            return str(target)
    return str(targets[0])


def read_nfo_summary(nfo_path: Path) -> dict:
    """Parse an existing NFO file to populate library display fields."""
    result = {
        "title": "",
        "plot": "",
        "release_date": "",
        "runtime": "",
        "director": "",
        "studio": "",
        "label": "",
        "series": "",
        "actors": [],
        "genres": [],
    }
    if not nfo_path.exists():
        return result
    try:
        tree = ET.parse(str(nfo_path))
        root = tree.getroot()
        result["title"] = (root.findtext("title") or "").strip()
        result["plot"] = (root.findtext("plot") or root.findtext("outline") or "").strip()
        result["release_date"] = (
            root.findtext("premiered") or root.findtext("releasedate") or root.findtext("year") or ""
        ).strip()
        result["runtime"] = (root.findtext("runtime") or "").strip()
        result["director"] = (root.findtext("director") or "").strip()
        result["studio"] = (root.findtext("studio") or root.findtext("maker") or "").strip()
        result["label"] = (root.findtext("label") or "").strip()
        set_el = root.find("set")
        if set_el is not None:
            result["series"] = (set_el.findtext("name") or set_el.text or "").strip()
        actors = []
        for actor_el in root.findall("actor"):
            name = (actor_el.findtext("name") or "").strip()
            if name and name not in actors:
                actors.append(name)
        result["actors"] = actors
        genres = []
        for g_el in root.findall("genre"):
            g = (g_el.text or "").strip()
            if g and g not in genres:
                genres.append(g)
        result["genres"] = genres
    except Exception:
        pass
    return result


def _format_title(template: str, metadata: MovieMetadata) -> str:
    safe_template = template or "{code} {title}"
    actors_str = " ".join(a.name for a in metadata.actors[:3])
    try:
        rendered = safe_template.format(
            code=metadata.code,
            title=metadata.title,
            year=metadata.year,
            studio=metadata.studio,
            actors=actors_str,
        )
    except Exception:
        rendered = f"{metadata.code} {metadata.title}"
    return " ".join(rendered.split()).strip()


def _add_text(parent: ET.Element, tag: str, value: Optional[str]) -> None:
    if value is None:
        return
    el = ET.SubElement(parent, tag)
    el.text = value
