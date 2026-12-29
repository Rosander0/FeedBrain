"""Tests for URL canonicalization, Instagram Data Export parsing, and QueueStore."""

from __future__ import annotations

import json
from pathlib import Path

from scrollvault.core.ingest import (
    QueueStore,
    canonicalize_source,
    filter_records_by_collections,
    parse_import_file,
    parse_instagram_export,
)


def test_canonicalize_instagram_and_x_urls() -> None:
    ig_id, ig_url, ig_plat = canonicalize_source(
        "https://instagram.com/reels/C8xYz123/?igsh=abc123&utm_source=ig_web"
    )
    assert ig_id == "ig_C8xYz123"
    assert ig_url == "https://www.instagram.com/reel/C8xYz123/"
    assert ig_plat == "instagram"

    p_id, p_url, p_plat = canonicalize_source("https://www.instagram.com/p/D9aBc456/")
    assert p_id == "ig_D9aBc456"
    assert p_url == "https://www.instagram.com/p/D9aBc456/"
    assert p_plat == "instagram"

    x_id, x_url, x_plat = canonicalize_source(
        "https://twitter.com/karpathy/status/1890123456789?s=20&t=xyz"
    )
    assert x_id == "x_1890123456789"
    assert x_url == "https://x.com/karpathy/status/1890123456789"
    assert x_plat == "x"


def test_parse_instagram_saved_collections_and_filter() -> None:
    payload = {
        "saved_saved_collections": [
            {
                "title": "Collection",
                "string_map_data": {"Name": {"value": "AI & Dev"}},
            },
            {
                "string_map_data": {
                    "Name": {
                        "href": "https://www.instagram.com/reel/AAA111/",
                        "value": "devcreator",
                    },
                    "Added Time": {"timestamp": 1730000000},
                }
            },
            {
                "title": "Collection",
                "string_map_data": {"Name": {"value": "Memes"}},
            },
            {
                "string_map_data": {
                    "Name": {
                        "href": "https://www.instagram.com/p/BBB222/",
                        "value": "memepage",
                    }
                }
            },
        ]
    }
    records = parse_instagram_export(payload)
    assert len(records) == 2
    assert records[0].collections == ["AI & Dev"]
    assert records[0].saved_at == "2024-10-27"
    assert records[1].collections == ["Memes"]

    filtered = filter_records_by_collections(records, ["ai & dev"])
    assert len(filtered) == 1
    assert filtered[0].url == "https://www.instagram.com/reel/AAA111/"


def test_parse_instagram_saved_posts_and_text_file(tmp_path: Path) -> None:
    posts_json = tmp_path / "saved_posts.json"
    posts_json.write_text(
        json.dumps(
            {
                "saved_saved_media": [
                    {
                        "title": "designguru",
                        "string_map_data": {
                            "Saved on": {
                                "href": "https://www.instagram.com/p/CCC333/",
                                "timestamp": 1730000000,
                            }
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    recs = parse_import_file(posts_json)
    assert len(recs) == 1
    assert recs[0].creator_hint == "designguru"
    assert recs[0].url == "https://www.instagram.com/p/CCC333/"

    txt_file = tmp_path / "urls.txt"
    txt_file.write_text(
        "# Saved links\n\nhttps://x.com/user/status/999 # cool thread\n",
        encoding="utf-8",
    )
    txt_recs = parse_import_file(txt_file)
    assert len(txt_recs) == 1
    assert txt_recs[0].url == "https://x.com/user/status/999"


def test_queue_store_deduplicates_and_merges_tags(tmp_path: Path) -> None:
    queue = QueueStore(tmp_path / "queue.json")
    item1, is_new1 = queue.enqueue(
        "https://www.instagram.com/reel/C8xYz123/?igsh=111",
        collections=["Frontend"],
        tags=["CSS"],
    )
    assert is_new1 is True
    assert item1.id == "ig_C8xYz123"

    item2, is_new2 = queue.enqueue(
        "https://instagram.com/reels/C8xYz123/",
        collections=["UI Motion"],
        tags=["tailwind", "css"],
    )
    assert is_new2 is False
    assert item2.id == "ig_C8xYz123"
    assert item2.collections == ["Frontend", "UI Motion"]
    assert item2.tags == ["css", "tailwind"]
    assert len(queue.load()) == 1
