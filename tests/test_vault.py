"""Tests for Obsidian vault Markdown writer, YAML Properties, and ## My Notes preservation."""

from __future__ import annotations

from pathlib import Path

from scrollvault.config import init_vault
from scrollvault.core.vault import copy_vault_assets, parse_note_file, render_note_markdown, write_note
from scrollvault.models import CodeSnippet, FeedNote, MediaBundle


def test_single_image_post_avoids_duplicate_slide_asset_and_embed(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "ObsidianVault", set_global_default=False)
    img = tmp_path / "infographic.jpg"
    img.write_bytes(b"fake-jpg")

    bundle = MediaBundle(
        item_id="ig_single",
        source_url="https://www.instagram.com/p/single/",
        platform="instagram",
        media_type="image",
        image_paths=[img],
        thumbnail_path=img,
    )
    assets = copy_vault_assets(bundle, config)
    assert assets == ["ScrollVault/Assets/ig_single/thumb.jpg"]

    md = render_note_markdown(
        FeedNote(
            id="ig_single",
            title="Font Pairing Grid",
            source=bundle.source_url,
            platform="instagram",
            media_type="image",
            assets=["ScrollVault/Assets/ig_single/thumb.jpg", "ScrollVault/Assets/ig_single/slide-01.jpg"],
        )
    )
    assert md.count("![[") == 1


def test_write_and_parse_obsidian_note_roundtrip(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "ObsidianVault", set_global_default=False)
    note = FeedNote(
        id="ig_C8xYz123",
        title="Magnetic Hover Card in Pure CSS",
        source="https://www.instagram.com/reel/C8xYz123/",
        platform="instagram",
        media_type="reel",
        creator="@exampledev",
        collections=["Frontend"],
        tags=["scrollvault", "css", "micro-interactions"],
        domain="frontend",
        signal_score=5,
        watched_at="2026-12-27",
        analyzer="gemini-2.5-flash",
        tldr="Uses CSS custom properties and radial gradients for tactile hover cards.",
        when_to_use=["Designing interactive bento grids", "Adding subtle hover polish"],
        playbook=["Track pointer coordinates into CSS vars.", "Layer radial highlight over card border."],
        code_snippets=[
            CodeSnippet(
                language="css",
                description="Spotlight radial gradient",
                code=".card { background: radial-gradient(circle at var(--x) var(--y), #fff2, transparent); }",
            )
        ],
        tools_and_links=["[[Tailwind CSS]]"],
        visual_notes=["Smooth 180ms ease-out glow follows pointer."],
        assets=["ScrollVault/Assets/ig_C8xYz123/thumb.jpg"],
    )

    note_file = write_note(note, config)
    assert note_file.is_file()
    assert note_file.parent == config.items_dir

    # Topic MOC should be auto-created
    moc_file = config.topics_dir / "Frontend.md"
    assert moc_file.is_file()
    assert "Magnetic Hover Card in Pure CSS" in moc_file.read_text(encoding="utf-8")

    # Round-trip parse
    parsed = parse_note_file(note_file, vault_path=config.vault_path)
    assert parsed.id == note.id
    assert parsed.title == note.title
    assert parsed.signal_score == 5
    assert parsed.domain == "frontend"
    assert parsed.when_to_use == note.when_to_use
    assert parsed.playbook == note.playbook
    assert len(parsed.code_snippets) == 1
    assert parsed.code_snippets[0].language == "css"
    assert "radial-gradient" in parsed.code_snippets[0].code
    assert parsed.assets == ["ScrollVault/Assets/ig_C8xYz123/thumb.jpg"]


def test_reanalysis_preserves_user_my_notes_and_custom_tags(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "ObsidianVault", set_global_default=False)
    v1 = FeedNote(
        id="ig_ABC999",
        title="Original Title",
        source="https://www.instagram.com/reel/ABC999/",
        platform="instagram",
        media_type="reel",
        domain="ai-agents",
        tags=["scrollvault", "ai-agents"],
        tldr="First pass summary.",
    )
    path_v1 = write_note(v1, config)

    # Simulate user editing the note inside Obsidian (adding custom tag + My Notes)
    content = path_v1.read_text(encoding="utf-8")
    content = content.replace("  - ai-agents\n", "  - ai-agents\n  - favorite-pattern\n")
    content += "\nTested this in my production agent — works best with temperature 0.1!\n"
    path_v1.write_text(content, encoding="utf-8")

    # Re-analyze with a better title and updated summary
    v2 = FeedNote(
        id="ig_ABC999",
        title="Improved Agent Memory Pattern",
        source="https://www.instagram.com/reel/ABC999/",
        platform="instagram",
        media_type="reel",
        domain="ai-agents",
        tags=["scrollvault", "ai-agents", "memory"],
        tldr="Updated deeper summary.",
    )
    path_v2 = write_note(v2, config)

    # Old slug filename should be cleaned up; only 1 note exists
    assert not path_v1.exists()
    assert path_v2.exists()
    assert len(list(config.items_dir.glob("*.md"))) == 1

    reloaded = parse_note_file(path_v2, vault_path=config.vault_path)
    assert reloaded.title == "Improved Agent Memory Pattern"
    assert "favorite-pattern" in reloaded.tags
    assert "memory" in reloaded.tags
    assert "works best with temperature 0.1!" in reloaded.my_notes
