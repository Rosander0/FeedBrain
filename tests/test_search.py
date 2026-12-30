"""Tests for SQLite FTS5 indexing, BM25 ranking, filtering, and vault reindex."""

from __future__ import annotations

from pathlib import Path

from scrollvault.config import init_vault
from scrollvault.core.pipeline import reindex_vault
from scrollvault.core.search import SearchIndex, build_fts_query
from scrollvault.core.vault import write_note
from scrollvault.models import FeedNote


def test_build_fts_query_preserves_boolean_or_safely() -> None:
    assert build_fts_query("microscope OR pond") == '"microscope"* OR "pond"*'
    assert build_fts_query("OR") == '"OR"*'
    assert build_fts_query("microscope OR") == '"microscope"* "OR"*'
    assert build_fts_query("a OR OR b") == '"a"* OR "OR"* "b"*'


def test_fts5_search_filters_and_reindex(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "ObsidianVault", set_global_default=False)

    n1 = FeedNote(
        id="ig_101",
        title="Glassmorphism Bento Card System",
        source="https://www.instagram.com/reel/101/",
        platform="instagram",
        media_type="reel",
        domain="frontend",
        signal_score=5,
        tags=["scrollvault", "frontend", "css", "glassmorphism"],
        collections=["UI Polish"],
        tldr="Crisp translucent card borders with backdrop-filter and subtle noise.",
        when_to_use=["Building modern dark-mode dashboards"],
        playbook=["Use backdrop-filter: blur(12px) with 1px rgba border."],
    )
    n2 = FeedNote(
        id="ig_102",
        title="Funny Cat Coding Meme",
        source="https://www.instagram.com/reel/102/",
        platform="instagram",
        media_type="reel",
        domain="general",
        signal_score=1,
        tags=["scrollvault", "meme"],
        tldr="Cat walking on keyboard during CSS debugging.",
    )
    n3 = FeedNote(
        id="x_203",
        title="Multi-Agent Context Compression Playbook",
        source="https://x.com/dev/status/203",
        platform="x",
        media_type="x_thread",
        domain="ai-agents",
        signal_score=4,
        tags=["scrollvault", "ai-agents", "context"],
        collections=["Agent Craft"],
        tldr="Summarizes subagent transcripts before passing back to orchestrator.",
        my_notes="Apply this to our nightly research agent.",
    )

    for note in (n1, n2, n3):
        write_note(note, config)

    # Rebuild DB cleanly from Obsidian Markdown files
    summary = reindex_vault(config)
    assert summary["indexed"] == 3

    index = SearchIndex(config.index_db_path)

    # Keyword + min_score filter should exclude low-signal meme
    hits = index.search("css", min_score=3)
    assert len(hits) == 1
    assert hits[0].id == "ig_101"

    # Hyphenated/punctuation query should not crash FTS5
    hits_hyphen = index.search("multi-agent context!", min_score=3)
    assert len(hits_hyphen) == 1
    assert hits_hyphen[0].id == "x_203"

    # Search should also match content inside user's ## My Notes
    hits_notes = index.search("nightly research agent")
    assert len(hits_notes) == 1
    assert hits_notes[0].id == "x_203"

    # Filter by media_type & domain
    hits_domain = index.search("", domain="ai-agents", media_type="x_thread")
    assert [h.id for h in hits_domain] == ["x_203"]


def test_local_state_dir_keeps_index_and_cache_outside_cloud_vault(tmp_path: Path) -> None:
    vault = tmp_path / "GoogleDriveVault"
    local_state = tmp_path / "local_state"
    config = init_vault(vault, set_global_default=False)
    config.local_state_dir = str(local_state)
    config.ensure_dirs()

    assert config.index_db_path == local_state.resolve() / "index.db"
    assert config.cache_dir == local_state.resolve() / "cache"
    assert config.queue_path == vault.resolve() / ".scrollvault" / "queue.json"

    config.local_state_dir = "auto"
    assert vault.resolve() not in config.index_db_path.parents


def test_hybrid_semantic_search_and_cached_reindex_embeddings(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "ObsidianVault", set_global_default=False)

    ui_note = FeedNote(
        id="ig_ui",
        title="19 Curated GitHub Repos for Aesthetic Web Design",
        source="https://www.instagram.com/reel/ui/",
        platform="instagram",
        media_type="reel",
        domain="frontend",
        signal_score=5,
        tags=["scrollvault", "frontend", "design"],
        tldr="Curated component libraries and shaders to prevent boilerplate interfaces.",
    )
    cook_note = FeedNote(
        id="ig_cook",
        title="Sourdough Fermentation Temperature Guide",
        source="https://www.instagram.com/reel/cook/",
        platform="instagram",
        media_type="reel",
        domain="cooking",
        signal_score=4,
        tags=["scrollvault", "cooking"],
        tldr="Control bulk fermentation times by dough temperature.",
    )
    write_note(ui_note, config)
    write_note(cook_note, config)

    class FakeEmbedder:
        model = "fake-embed-v1"
        dims = 3
        calls = 0

        def embed_document(self, text: str) -> list[float]:
            self.calls += 1
            return [1.0, 0.0, 0.0] if "Web Design" in text else [0.0, 1.0, 0.0]

        def embed_query(self, text: str) -> list[float]:
            return [0.98, 0.05, 0.0]

    embedder = FakeEmbedder()
    r1 = reindex_vault(config, embed=True, embedder=embedder)
    assert r1["indexed"] == 2
    assert r1["embedded_new"] == 2
    assert r1["embedded_skipped"] == 0
    assert embedder.calls == 2

    # Second reindex --embed must skip unchanged notes via text_hash cache
    r2 = reindex_vault(config, embed=True, embedder=embedder)
    assert r2["embedded_new"] == 0
    assert r2["embedded_skipped"] == 2
    assert embedder.calls == 2

    index = SearchIndex(config.index_db_path)
    assert index.stats()["embedded"] == 2

    # Concept query with ZERO overlapping keywords finds ui_note via hybrid/semantic search
    assert index.search("avoid generic AI slop") == []
    hits = index.search(
        "avoid generic AI slop",
        query_vector=embedder.embed_query("avoid generic AI slop"),
        mode="hybrid",
        embedding_model=embedder.model,
    )
    assert len(hits) == 1
    assert hits[0].id == "ig_ui"
