"""Tests for media routing, local carousel/image/video fetching, and slideshow detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from feedbrain.config import init_vault
from feedbrain.core.fetcher import choose_fetch_strategy, fetch_media
from feedbrain.models import QueueItem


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
        patch("feedbrain.core.fetcher.get_video_duration", return_value=4.0),
        patch("feedbrain.core.fetcher.compress_video", return_value=clip),
        patch("feedbrain.core.fetcher.extract_thumbnail", return_value=slide1),
        patch("feedbrain.core.fetcher.inspect_video_slides", return_value=(True, [slide1, slide2])),
    ):
        bundle = fetch_media(item, config)
        assert bundle.media_type == "slideshow_reel"
        assert len(bundle.image_paths) == 2
        assert bundle.video_path == clip
