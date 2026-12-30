"""Tests for media routing, local carousel/image/video fetching, and slideshow detection."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from scrollvault.config import init_vault
from scrollvault.core.fetcher import (
    MediaFetchError,
    _cookie_args,
    _extract_creator_from_meta,
    _resolve_tool,
    choose_fetch_strategy,
    compress_video,
    extract_outbound_links,
    fetch_media,
    parse_gallery_dl_saved_json,
    stitch_x_thread_metadata,
)
from scrollvault.core.ingest import QueueStore
from scrollvault.core.pipeline import pull_saved
from scrollvault.models import QueueItem


def test_pull_saved_parses_ig_and_x_and_stops_on_seen(tmp_path: Path) -> None:
    raw = [
        [2, "u1", {"post_shortcode": "NEW1", "extension": "mp4", "username": "dev1", "description": "New reel", "collection_name": "gym"}],
        [2, "u2", {"post_shortcode": "NEW1", "extension": "jpg", "username": "dev1"}],  # dup slide
        [2, "u3", {"post_shortcode": "SEEN1", "extension": "jpg", "username": "dev2", "description": "Already saved"}],
        [2, "u4", {"post_shortcode": "OLDER1", "extension": "mp4", "username": "dev3", "description": "Older"}],
        [2, "u5", {"tweet_id": "98765", "author": {"name": "xdev"}, "content": "Bookmarked X thread"}],
    ]
    parsed = parse_gallery_dl_saved_json(raw)
    assert [p["url"] for p in parsed] == [
        "https://www.instagram.com/reel/NEW1/",
        "https://www.instagram.com/p/SEEN1/",
        "https://www.instagram.com/reel/OLDER1/",
        "https://x.com/xdev/status/98765",
    ]
    assert parsed[0]["collection"] == "gym"

    config = init_vault(tmp_path / "vault", set_global_default=False)
    QueueStore(config.queue_path).enqueue("https://www.instagram.com/p/SEEN1/")

    with patch("scrollvault.core.pipeline.fetch_saved_urls", return_value=parsed):
        dry = pull_saved(config, source="instagram", dry_run=True, stop_on_seen=True)
        assert dry["new_count"] == 1
        assert dry["stopped_on_seen"] is True
        assert dry["new_items"][0]["id"] == "ig_NEW1"
        assert len(QueueStore(config.queue_path).load()) == 1  # dry-run didn't mutate queue

        queued = pull_saved(config, source="instagram", queue_only=True, stop_on_seen=False)
        assert queued["new_count"] == 3
        assert len(QueueStore(config.queue_path).load()) == 4
        assert QueueStore(config.queue_path).get("ig_NEW1").collections == ["gym"]


def test_x_thread_stitching_and_outbound_link_extraction() -> None:
    records = [
        {
            "tweet_id": 200,
            "author": {"name": "devbuilder"},
            "content": "2/ Check the repo here https://t.co/abc123",
            "entities": {"urls": [{"expanded_url": "https://github.com/org/cool-ui"}]},
        },
        {
            "tweet_id": 100,
            "author": {"name": "devbuilder"},
            "content": "1/ How we cut bundle size by 60% using https://vitejs.dev",
        },
        {
            "tweet_id": 200,  # duplicate JSON from second image on same tweet
            "author": {"name": "devbuilder"},
            "content": "2/ Check the repo here https://t.co/abc123",
        },
        {
            "tweet_id": 250,
            "author": {"name": "random_reply_guy"},
            "content": "Nice post! https://spam.example.com",
        },
    ]
    stitched, creator, links, count = stitch_x_thread_metadata(
        records, source_url="https://x.com/devbuilder/status/100"
    )
    assert creator == "@devbuilder"
    assert count == 2
    assert stitched.startswith("[1/2] 1/ How we cut bundle size")
    assert "[2/2] 2/ Check the repo here" in stitched
    assert "random_reply_guy" not in stitched
    assert "https://vitejs.dev" in links
    assert "https://github.com/org/cool-ui" in links
    assert not any("t.co" in u or "spam.example.com" in u for u in links)

    # Outbound extractor ignores self-platform post links
    assert extract_outbound_links(
        "Check https://www.instagram.com/reel/XYZ/ and https://docs.python.org/3/",
        source_url="https://www.instagram.com/reel/XYZ/",
    ) == ["https://docs.python.org/3/"]


def test_compress_video_skips_small_mp4_and_falls_back_on_timeout(tmp_path: Path) -> None:
    small = tmp_path / "small.mp4"
    small.write_bytes(b"0" * 1024)
    dst = tmp_path / "out.mp4"

    with patch("scrollvault.core.fetcher.has_ffmpeg", return_value=True):
        with patch("scrollvault.core.fetcher._run_cmd") as run_mock:
            assert compress_video(small, dst) == small
            run_mock.assert_not_called()

        with patch(
            "scrollvault.core.fetcher._run_cmd",
            side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=120),
        ):
            assert compress_video(small, dst, skip_under_bytes=100) == small


def test_cookie_args_supports_browser_and_cookies_file(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    assert _cookie_args("", config) == []
    assert _cookie_args("chrome", config) == ["--cookies-from-browser", "chrome"]

    default_cookies = config.meta_dir / "cookies.txt"
    default_cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    assert _cookie_args("", config) == ["--cookies", str(default_cookies)]
    assert _cookie_args(str(default_cookies), config) == ["--cookies", str(default_cookies)]


def test_extract_creator_prefers_handle_over_numeric_uploader_id() -> None:
    meta = {"uploader": "artem novitckii", "uploader_id": "47640533743", "channel": "artem.novitckii"}
    assert _extract_creator_from_meta(meta) == "@artem.novitckii"
    assert _extract_creator_from_meta({"uploader_id": "elonmusk", "channel": "Elon"}) == "@elonmusk"
    assert _extract_creator_from_meta({"uploader_id": "12345"}) == "@12345"


def test_gallery_first_surfaces_auth_error_over_ytdlp_no_video(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    item = QueueItem(
        id="ig_post",
        source_url="https://www.instagram.com/p/Dg31KsOxw4p/",
        platform="instagram",
    )
    gdl_401 = subprocess.CompletedProcess(
        args=["gallery-dl"],
        returncode=1,
        stdout="",
        stderr="[instagram][error] HttpError: '401 Unauthorized' for 'https://www.instagram.com/api/v1/media/1/info/'",
    )
    yt_novid = subprocess.CompletedProcess(
        args=["yt-dlp"],
        returncode=1,
        stdout="",
        stderr="ERROR: [Instagram] Dg31KsOxw4p: There is no video in this post",
    )
    with patch("scrollvault.core.fetcher._run_cmd", side_effect=[gdl_401, yt_novid]):
        with pytest.raises(MediaFetchError, match="--cookies"):
            fetch_media(item, config)


def test_resolve_tool_finds_venv_binary() -> None:
    resolved = Path(_resolve_tool("yt-dlp"))
    assert resolved.is_file()
    assert resolved.parent == Path(sys.executable).parent


def test_choose_fetch_strategy_routes_correctly() -> None:
    ig_reel = QueueItem(
        id="ig_1",
        source_url="https://www.instagram.com/reel/ABC/",
        platform="instagram",
    )
    ig_carousel = QueueItem(
        id="ig_2",
        source_url="https://www.instagram.com/p/XYZ/",
        platform="instagram",
    )
    x_post = QueueItem(
        id="x_1",
        source_url="https://x.com/user/status/123",
        platform="x",
    )
    local_item = QueueItem(
        id="local_1",
        source_url="/tmp/slides",
        platform="local",
    )
    assert choose_fetch_strategy(ig_reel) == "video_first"
    assert choose_fetch_strategy(ig_carousel) == "gallery_first"
    assert choose_fetch_strategy(x_post) == "gallery_first"
    assert choose_fetch_strategy(local_item) == "local"


def test_fetch_local_image_and_carousel_folder(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)

    # Single image
    img = tmp_path / "diagram.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    single_item = QueueItem(id="local_img", source_url=str(img), platform="local")
    bundle = fetch_media(single_item, config)
    assert bundle.media_type == "image"
    assert bundle.image_paths == [img.resolve()]
    assert bundle.thumbnail_path == img.resolve()

    # Multi-slide carousel directory
    slides_dir = tmp_path / "carousel_post"
    slides_dir.mkdir()
    s1 = slides_dir / "01.jpg"
    s2 = slides_dir / "02.jpg"
    s1.write_bytes(b"jpg1")
    s2.write_bytes(b"jpg2")
    carousel_item = QueueItem(
        id="local_car", source_url=str(slides_dir), platform="local", tags=["design"]
    )
    cbundle = fetch_media(carousel_item, config)
    assert cbundle.media_type == "carousel"
    assert len(cbundle.image_paths) == 2
    assert cbundle.tags == ["design"]


def test_fetch_local_slideshow_reel_detection(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    clip = tmp_path / "fast_slides.mp4"
    clip.write_bytes(b"fake-mp4")

    slide1 = tmp_path / "s1.jpg"
    slide2 = tmp_path / "s2.jpg"
    slide1.write_bytes(b"jpg1")
    slide2.write_bytes(b"jpg2")

    item = QueueItem(id="local_vid", source_url=str(clip), platform="local")
    with (
        patch("scrollvault.core.fetcher.get_video_duration", return_value=4.0),
        patch("scrollvault.core.fetcher.compress_video", return_value=clip),
        patch("scrollvault.core.fetcher.extract_thumbnail", return_value=slide1),
        patch("scrollvault.core.fetcher.inspect_video_slides", return_value=(True, [slide1, slide2])),
    ):
        bundle = fetch_media(item, config)
        assert bundle.media_type == "slideshow_reel"
        assert len(bundle.image_paths) == 2
        assert bundle.video_path == clip
