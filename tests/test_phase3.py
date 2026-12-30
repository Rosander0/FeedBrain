"""Tests for Phase 3 features: auto-linked graph, distillation, YouTube/Reddit/web fetchers, and MCP."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

from scrollvault.config import init_vault
from scrollvault.core.analyzer import StubAnalyzer
from scrollvault.core.distill import distill_notes
from scrollvault.core.fetcher import (
    choose_fetch_strategy,
    extract_html_article,
    parse_reddit_json,
    parse_subtitle_text,
)
from scrollvault.core.ingest import canonicalize_source
from scrollvault.core.pipeline import link_related_notes, reindex_vault
from scrollvault.core.search import SearchIndex
from scrollvault.core.vault import parse_note_file, write_note
from scrollvault.interfaces.cli import main
from scrollvault.interfaces.mcp_server import (
    create_mcp_server,
    tool_distill,
    tool_search,
    tool_show,
    tool_status,
)
from scrollvault.models import CodeSnippet, FeedNote, QueueItem


def _make_note(
    item_id: str,
    title: str,
    *,
    domain: str = "frontend",
    tldr: str = "Summary",
    collections: list[str] | None = None,
    my_notes: str = "",
) -> FeedNote:
    return FeedNote(
        id=item_id,
        title=title,
        source=f"https://example.com/{item_id}",
        platform="instagram",
        media_type="reel",
        domain=domain,
        signal_score=4,
        collections=collections or [],
        tags=["scrollvault", domain],
        tldr=tldr,
        when_to_use=[f"Use when working on {title.lower()}"],
        playbook=[f"Apply {title}"],
        code_snippets=[CodeSnippet(language="css", description="Demo", code=".box { display: grid; }")],
        my_notes=my_notes,
    )


def test_auto_linked_graph_and_duplicate_detection(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    n1 = _make_note("ig_A", "CSS Bento Grid Spotlight", my_notes="Keep dark border subtle.")
    n2 = _make_note("ig_B", "CSS Spotlight Card Hover")
    n3 = _make_note("ig_C", "Kettlebell Swing Form", domain="health")
    for n in (n1, n2, n3):
        write_note(n, config)

    index = SearchIndex(config.index_db_path)
    index.rebuild([n1, n2, n3])
    # n1 and n2 are near-duplicates (cosine ~0.99); n3 is orthogonal
    index.upsert_embedding("ig_A", "test-emb", "h1", [1.0, 0.05, 0.0])
    index.upsert_embedding("ig_B", "test-emb", "h2", [1.0, 0.08, 0.0])
    index.upsert_embedding("ig_C", "test-emb", "h3", [0.0, 0.0, 1.0])

    res = reindex_vault(config, link=True, min_similarity=0.60, duplicate_threshold=0.88)
    assert res["linked"] == 2
    assert len(res["duplicates"]) == 1
    assert {res["duplicates"][0]["a"], res["duplicates"][0]["b"]} == {"ig_A", "ig_B"}

    # Verify ## Related Saves written and ## My Notes preserved
    reloaded = parse_note_file(config.vault_path / n1.note_path, vault_path=config.vault_path)
    assert len(reloaded.related) == 1
    assert "CSS Spotlight Card Hover" in reloaded.related[0]
    assert "possible duplicate" in reloaded.related[0]
    assert reloaded.my_notes == "Keep dark border subtle."

    # Idempotent second pass touches 0 files
    res2 = link_related_notes(config, index=index)
    assert res2["linked"] == 0


def test_distill_notes_playbook_skill_and_rules(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    n1 = _make_note("ig_1", "Magnetic Hover Card", collections=["ui"], my_notes="Prefer 180ms easing.")
    n2 = _make_note("ig_2", "Fluid Bento Layout", collections=["ui"])
    for n in (n1, n2):
        write_note(n, config)
    reindex_vault(config)

    # 1. Offline StubAnalyzer playbook written into Topics/
    pb = distill_notes(config, collection="ui", fmt="playbook", analyzer=StubAnalyzer())
    assert pb["source_count"] == 2
    assert pb["output_path"].endswith("UI Playbook.md")
    written = (config.vault_path / pb["output_path"]).read_text(encoding="utf-8")
    assert "scrollvault-distilled" in written
    assert "Magnetic Hover Card" in written
    assert "Prefer 180ms easing." in written

    # 2. Mocked LLM generating a SKILL.md
    fake_llm = MagicMock()
    fake_llm.name = "fake-gemini"
    fake_llm.generate_text.return_value = (
        "```markdown\n---\nname: ui-craft\ndescription: Apply saved UI patterns.\n---\n\n# UI Craft\n```"
    )
    sk = distill_notes(config, domain="frontend", fmt="skill", write_file=False, analyzer=fake_llm)
    assert sk["output_path"] == ""
    assert sk["content"].startswith("---\nname: ui-craft")
    assert "```" not in sk["content"]

    # 3. CLI distill --format rules --stdout
    rc = main(
        [
            "--vault",
            str(config.vault_path),
            "distill",
            "--domain",
            "frontend",
            "--format",
            "rules",
            "--analyzer",
            "stub",
            "--stdout",
        ]
    )
    assert rc == 0


def test_youtube_reddit_and_web_article_parsing() -> None:
    # Canonicalization & routing
    rid, rurl, rplat = canonicalize_source("https://old.reddit.com/r/LocalLLaMA/comments/abc123/cool_guide/?utm_source=x")
    assert (rid, rurl, rplat) == ("rd_abc123", "https://www.reddit.com/r/LocalLLaMA/comments/abc123/", "reddit")
    assert canonicalize_source("https://redd.it/xyz99")[0] == "rd_xyz99"
    assert canonicalize_source("https://www.youtube.com/live/dQw4w9WgXcQ")[0] == "yt_dQw4w9WgXcQ"

    assert choose_fetch_strategy(QueueItem(id="rd_1", source_url=rurl, platform="reddit")) == "reddit"
    assert choose_fetch_strategy(QueueItem(id="yt_1", source_url="https://www.youtube.com/watch?v=abc", platform="youtube")) == "youtube"
    assert choose_fetch_strategy(QueueItem(id="yt_2", source_url="https://www.youtube.com/shorts/abc", platform="youtube")) == "video_first"
    assert choose_fetch_strategy(QueueItem(id="web_1", source_url="https://example.com/blog/post", platform="web")) == "article"

    # VTT rolling auto-caption cleanup
    vtt = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.000
Hello <c>world</c>

00:00:03.000 --> 00:00:05.000
Hello world this is a test

00:00:05.000 --> 00:00:07.000
Hello world this is a test
"""
    assert parse_subtitle_text(vtt) == "Hello world this is a test"

    # Reddit JSON parser
    reddit_payload = [
        {
            "data": {
                "children": [
                    {
                        "data": {
                            "title": "Best CSS Grid Trick &amp; Guide",
                            "subreddit_name_prefixed": "r/webdev",
                            "author": "csswizard",
                            "selftext": "Use subgrid everywhere. Docs: https://developer.mozilla.org/en-US/docs/Web/CSS",
                            "score": 412,
                            "url_overridden_by_dest": "https://css-tricks.com/subgrid",
                        }
                    }
                ]
            }
        },
        {
            "data": {
                "children": [
                    {"kind": "t1", "data": {"author": "AutoModerator", "body": "Welcome!", "score": 1}},
                    {"kind": "t1", "data": {"author": "dev2", "body": "Combine with container queries.", "score": 88}},
                ]
            }
        },
    ]
    parsed_rd = parse_reddit_json(reddit_payload, source_url=rurl)
    assert parsed_rd["title"] == "Best CSS Grid Trick & Guide"
    assert parsed_rd["creator"] == "u/csswizard"
    assert "AutoModerator" not in parsed_rd["caption"]
    assert "Combine with container queries." in parsed_rd["caption"]
    assert "https://css-tricks.com/subgrid" in parsed_rd["outbound_links"]

    # HTML article extractor
    html = """
    <html><head>
      <title>Fallback Title</title>
      <meta property="og:title" content="Deep Dive into SQLite FTS5" />
      <meta name="author" content="Jane Dev" />
      <meta property="og:image" content="/hero.png" />
    </head><body>
      <nav>Home | Pricing | Login</nav>
      <article>
        <h1>Deep Dive into SQLite FTS5</h1>
        <p>SQLite FTS5 supports fast BM25 ranking and porter stemming out of the box for local search engines across thousands of documents with minimal memory overhead.</p>
        <pre>CREATE VIRTUAL TABLE docs USING fts5(title, body);</pre>
        <a href="https://sqlite.org/fts5.html">FTS5 Docs</a>
      </article>
      <footer>Copyright 2026</footer>
    </body></html>
    """
    parsed_html = extract_html_article(html, base_url="https://blog.example.com/fts5")
    assert parsed_html["title"] == "Deep Dive into SQLite FTS5"
    assert parsed_html["author"] == "Jane Dev"
    assert parsed_html["og_image"] == "https://blog.example.com/hero.png"
    assert "Home | Pricing" not in parsed_html["caption"]
    assert "Copyright 2026" not in parsed_html["caption"]
    assert "CREATE VIRTUAL TABLE docs" in parsed_html["caption"]
    assert "https://sqlite.org/fts5.html" in parsed_html["outbound_links"]


def test_mcp_server_tools_and_handlers(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    n1 = _make_note("ig_mcp1", "MCP Vector Search Pattern", domain="ai-agents")
    write_note(n1, config)
    reindex_vault(config)

    # Verify real MCP server registration
    server = create_mcp_server(vault=str(config.vault_path))
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == {"search", "show", "add", "pull", "distill", "status"}

    # Verify thin handlers directly
    hits = tool_search("Vector Search", vault=str(config.vault_path))
    assert len(hits) == 1 and hits[0]["id"] == "ig_mcp1"

    shown = tool_show("ig_mcp1", vault=str(config.vault_path))
    assert shown["note"]["title"] == "MCP Vector Search Pattern"
    assert "# MCP Vector Search Pattern" in shown["markdown"]

    distilled = tool_distill(
        domain="ai-agents", format="rules", write_file=False, analyzer="stub", vault=str(config.vault_path)
    )
    assert distilled["source_count"] == 1

    stat = tool_status(vault=str(config.vault_path))
    assert stat["index"]["total"] == 1
    assert json.dumps(stat)  # JSON-serializable for MCP clients


def test_reddit_html_gate_raises_clean_error(tmp_path: Path) -> None:
    import io
    from unittest.mock import patch
    import pytest
    from scrollvault.core.fetcher import MediaFetchError, _fetch_reddit

    config = init_vault(tmp_path / "vault", set_global_default=False)
    item = QueueItem(
        id="rd_abc",
        source_url="https://www.reddit.com/r/webdev/comments/abc/title/",
        platform="reddit",
    )

    class _FakeResp:
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def read(self, _n: int = -1) -> bytes:
            return b"<!DOCTYPE html><html><title>Welcome to Reddit</title></html>"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpener:
        def open(self, _req, timeout=20):
            return _FakeResp()

    with patch("scrollvault.core.fetcher.urllib.request.build_opener", return_value=_FakeOpener()):
        with pytest.raises(MediaFetchError, match="Reddit blocked automated JSON access"):
            _fetch_reddit(item, tmp_path / "work", config)

