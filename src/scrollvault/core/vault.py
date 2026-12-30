"""Obsidian-native Markdown vault writer, parser, asset manager, and Topic MOC generator."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import yaml

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.ingest import merge_unique
from scrollvault.models import CodeSnippet, FeedNote, MediaBundle

MY_NOTES_PLACEHOLDER = "<!-- User-editable section: automatically preserved if the note is ever re-analyzed -->"
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
_CODE_BLOCK_RE = re.compile(r"(?:^###\s*(.+?)\n)?```([A-Za-z0-9_+-]*)\n(.*?)\n```", re.DOTALL | re.MULTILINE)


def slugify(text: str, max_len: int = 56) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "note"


def note_filename(note: FeedNote) -> str:
    safe_id = note.id.replace("_", "-")
    return f"{safe_id}-{slugify(note.title)}.md"


def domain_title(domain: str) -> str:
    return " ".join(part.upper() if part in {"ai", "ui", "ux", "css", "cli", "sql", "api", "llm"} else part.capitalize() for part in domain.replace("_", "-").split("-"))


def copy_vault_assets(bundle: MediaBundle, config: ScrollVaultConfig) -> list[str]:
    """Copy lightweight thumbnail and optional carousel slide images into ScrollVault/Assets/<id>/."""
    asset_rel_paths: list[str] = []
    dest_dir = config.assets_dir / bundle.item_id
    should_copy_slides = config.keep_carousel_assets and bundle.media_type in {
        "carousel",
        "image",
        "x_thread",
        "slideshow_reel",
    }

    if not config.keep_thumbnails and not should_copy_slides:
        return asset_rel_paths

    dest_dir.mkdir(parents=True, exist_ok=True)

    copied_thumb_src: Path | None = None
    if config.keep_thumbnails and bundle.thumbnail_path and bundle.thumbnail_path.is_file():
        ext = bundle.thumbnail_path.suffix.lower() or ".jpg"
        thumb_dst = dest_dir / f"thumb{ext}"
        shutil.copy2(bundle.thumbnail_path, thumb_dst)
        copied_thumb_src = bundle.thumbnail_path.resolve()
        asset_rel_paths.append(thumb_dst.relative_to(config.vault_path).as_posix())

    # Skip duplicating a single image as slide-01 when it was already copied as thumb
    is_single_same_image = (
        copied_thumb_src is not None
        and len(bundle.image_paths) == 1
        and bundle.image_paths[0].is_file()
        and bundle.image_paths[0].resolve() == copied_thumb_src
    )
    if should_copy_slides and bundle.image_paths and not is_single_same_image:
        for idx, img_path in enumerate(bundle.image_paths[:15], start=1):
            if not img_path.is_file():
                continue
            ext = img_path.suffix.lower() or ".jpg"
            slide_dst = dest_dir / f"slide-{idx:02d}{ext}"
            shutil.copy2(img_path, slide_dst)
            rel = slide_dst.relative_to(config.vault_path).as_posix()
            if rel not in asset_rel_paths:
                asset_rel_paths.append(rel)

    return asset_rel_paths


def find_existing_note_file(item_id: str, config: ScrollVaultConfig) -> Path | None:
    """Locate an existing Obsidian note in Items/ by id prefix or frontmatter id."""
    if not config.items_dir.is_dir():
        return None
    safe_prefix = f"{item_id.replace('_', '-')}-"
    for candidate in sorted(config.items_dir.glob("*.md")):
        if candidate.name.startswith(safe_prefix):
            return candidate
    for candidate in sorted(config.items_dir.glob("*.md")):
        try:
            head = candidate.read_text(encoding="utf-8")[:600]
            if f"id: {item_id}\n" in head or f'id: "{item_id}"\n' in head:
                return candidate
        except OSError:
            continue
    return None


def _split_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current_heading = "_preamble"
    buf: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            sections[current_heading] = "\n".join(buf).strip()
            current_heading = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    sections[current_heading] = "\n".join(buf).strip()
    return sections


def _parse_bullets(section_text: str) -> list[str]:
    items: list[str] = []
    for line in section_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cleaned = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", stripped).strip()
        if cleaned and not cleaned.startswith("<!--"):
            items.append(cleaned)
    return items


def _clean_my_notes(text: str) -> str:
    cleaned = text.replace(MY_NOTES_PLACEHOLDER, "").strip()
    return cleaned


def parse_note_file(path: Path, *, vault_path: Path | None = None) -> FeedNote:
    """Parse an Obsidian ScrollVault Markdown note back into a FeedNote."""
    raw = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(raw)
    meta: dict[str, Any] = {}
    body = raw
    if match:
        loaded = yaml.safe_load(match.group(1))
        if isinstance(loaded, dict):
            meta = loaded
        body = match.group(2)

    sections = _split_sections(body)
    code_section = sections.get("Extracted Code, Prompts & Commands", "")
    snippets: list[CodeSnippet] = []
    for cm in _CODE_BLOCK_RE.finditer(code_section):
        desc = (cm.group(1) or "").strip()
        lang = (cm.group(2) or "text").strip()
        code = (cm.group(3) or "").rstrip()
        if code:
            snippets.append(CodeSnippet(language=lang, code=code, description=desc))

    assets = re.findall(r"!\[\[([^|\]]+)(?:\|[^\]]+)?\]\]", body)

    raw_score = meta.get("signal_score", 3)
    try:
        signal_score = max(1, min(5, int(raw_score)))
    except (TypeError, ValueError):
        signal_score = 3

    rel_path = (
        path.resolve().relative_to(vault_path.resolve()).as_posix()
        if vault_path is not None
        else path.name
    )

    return FeedNote(
        id=str(meta.get("id") or path.stem),
        title=str(meta.get("title") or path.stem),
        source=str(meta.get("source") or ""),
        platform=meta.get("platform", "web"),
        media_type=meta.get("media_type", "video"),
        creator=str(meta.get("creator") or ""),
        collections=[str(c) for c in (meta.get("collections") or [])],
        tags=[str(t) for t in (meta.get("tags") or [])],
        domain=str(meta.get("domain") or "general"),
        signal_score=signal_score,
        watched_at=str(meta.get("watched_at") or ""),
        analyzer=str(meta.get("analyzer") or ""),
        tldr=sections.get("TL;DR", "").strip(),
        when_to_use=_parse_bullets(sections.get("When an Agent Should Use This", "")),
        playbook=_parse_bullets(sections.get("Actionable Playbook", "")),
        code_snippets=snippets,
        tools_and_links=_parse_bullets(sections.get("Tools, Libraries & Links Mentioned", "")),
        visual_notes=_parse_bullets(sections.get("Visual & Design Notes", "")),
        assets=assets,
        related=_parse_bullets(sections.get("Related Saves", "")),
        my_notes=_clean_my_notes(sections.get("My Notes", "")),
        note_path=rel_path,
    )


class _ObsidianYamlDumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


def render_note_markdown(note: FeedNote) -> str:
    """Render a FeedNote as an Obsidian-friendly Markdown document with YAML Properties."""
    frontmatter_data: dict[str, Any] = {
        "id": note.id,
        "title": note.title,
        "source": note.source,
        "platform": note.platform,
        "media_type": note.media_type,
        "creator": note.creator,
        "collections": note.collections,
        "tags": note.tags,
        "domain": note.domain,
        "signal_score": note.signal_score,
        "watched_at": note.watched_at,
        "analyzer": note.analyzer,
    }
    fm_yaml = yaml.dump(
        frontmatter_data,
        Dumper=_ObsidianYamlDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        indent=2,
    ).strip()

    lines: list[str] = ["---", fm_yaml, "---", "", f"# {note.title}", ""]

    # Embed thumbnail near the top for instant visual recognition in Obsidian
    thumb_assets = [a for a in note.assets if "/thumb." in a or a.endswith("thumb.jpg")]
    slide_assets = [a for a in note.assets if a not in thumb_assets]
    if thumb_assets:
        lines.append(f"![[{thumb_assets[0]}|320]]")
        lines.append("")
        # Avoid re-embedding a single duplicate slide on single-image posts
        bottom_slides = [] if (note.media_type == "image" and len(slide_assets) == 1) else slide_assets
    elif slide_assets:
        lines.append(f"![[{slide_assets[0]}|360]]")
        lines.append("")
        bottom_slides = slide_assets[1:]
    else:
        bottom_slides = []

    lines.append("## TL;DR")
    lines.append(note.tldr or "_No summary extracted._")
    lines.append("")

    lines.append("## When an Agent Should Use This")
    if note.when_to_use:
        for item in note.when_to_use:
            lines.append(f"- {item}")
    else:
        lines.append("- General reference")
    lines.append("")

    lines.append("## Actionable Playbook")
    if note.playbook:
        for idx, step in enumerate(note.playbook, start=1):
            lines.append(f"{idx}. {step}")
    else:
        lines.append("1. Review the source post for details.")
    lines.append("")

    if note.code_snippets:
        lines.append("## Extracted Code, Prompts & Commands")
        for snippet in note.code_snippets:
            if snippet.description:
                lines.append(f"### {snippet.description}")
            lang = snippet.language or "text"
            lines.append(f"```{lang}")
            lines.append(snippet.code)
            lines.append("```")
            lines.append("")

    if note.tools_and_links:
        lines.append("## Tools, Libraries & Links Mentioned")
        for tool in note.tools_and_links:
            lines.append(f"- {tool}")
        lines.append("")

    if note.visual_notes or bottom_slides:
        lines.append("## Visual & Design Notes")
        for vnote in note.visual_notes:
            lines.append(f"- {vnote}")
        if bottom_slides:
            if note.visual_notes:
                lines.append("")
            for slide in bottom_slides:
                lines.append(f"![[{slide}|400]]")
        lines.append("")

    if note.related:
        lines.append("## Related Saves")
        for rel in note.related:
            lines.append(f"- {rel}")
        lines.append("")

    lines.append("## My Notes")
    lines.append(MY_NOTES_PLACEHOLDER)
    if note.my_notes.strip():
        lines.append(note.my_notes.strip())
    lines.append("")

    return "\n".join(lines)


def write_note(note: FeedNote, config: ScrollVaultConfig) -> Path:
    """Write or update a FeedNote inside ScrollVault/Items/, preserving user edits in ## My Notes."""
    config.ensure_dirs()
    existing_path = find_existing_note_file(note.id, config)

    if existing_path is not None:
        existing = parse_note_file(existing_path, vault_path=config.vault_path)
        # Preserve user's Obsidian edits and custom tags/collections
        if existing.my_notes and not note.my_notes:
            note.my_notes = existing.my_notes
        elif existing.my_notes and note.my_notes and existing.my_notes not in note.my_notes:
            note.my_notes = f"{existing.my_notes}\n\n{note.my_notes}"
        note.tags = merge_unique(note.tags, existing.tags)
        note.collections = merge_unique(note.collections, existing.collections)
        if existing.assets and not note.assets:
            note.assets = existing.assets
        if existing.related and not note.related:
            note.related = existing.related

    target_path = config.items_dir / note_filename(note)
    markdown = render_note_markdown(note)
    target_path.write_text(markdown, encoding="utf-8")

    # Clean up old filename if the title slug changed on re-analysis
    if existing_path is not None and existing_path.resolve() != target_path.resolve():
        existing_path.unlink(missing_ok=True)

    note.note_path = target_path.resolve().relative_to(config.vault_path.resolve()).as_posix()

    if config.update_topic_mocs:
        rebuild_topic_moc(note.domain, config)

    return target_path


def iter_vault_notes(config: ScrollVaultConfig) -> list[FeedNote]:
    """Parse all ScrollVault Markdown notes currently in ScrollVault/Items/."""
    if not config.items_dir.is_dir():
        return []
    notes: list[FeedNote] = []
    for md_file in sorted(config.items_dir.glob("*.md")):
        try:
            notes.append(parse_note_file(md_file, vault_path=config.vault_path))
        except Exception:
            continue
    return notes


def rebuild_topic_moc(
    domain: str, config: ScrollVaultConfig, *, all_notes: list[FeedNote] | None = None
) -> Path:
    """Generate/refresh an Obsidian Map of Content page under ScrollVault/Topics/."""
    config.topics_dir.mkdir(parents=True, exist_ok=True)
    source_notes = all_notes if all_notes is not None else iter_vault_notes(config)
    notes = [n for n in source_notes if n.domain.lower() == domain.lower()]
    notes.sort(key=lambda n: (n.signal_score, n.watched_at), reverse=True)

    nice_name = domain_title(domain)
    moc_path = config.topics_dir / f"{nice_name}.md"
    lines = [
        "---",
        f"title: {nice_name} — ScrollVault Topic MOC",
        f"domain: {domain}",
        "tags:",
        "  - scrollvault-moc",
        f"  - {domain}",
        "---",
        "",
        f"# {nice_name}",
        "",
        f"Auto-generated topic index of `{domain}` notes saved in ScrollVault ({len(notes)} item(s)).",
        "",
    ]
    for item in notes:
        stem = Path(item.note_path).stem if item.note_path else note_filename(item)[:-3]
        tldr_line = item.tldr.replace("\n", " ").strip()
        if len(tldr_line) > 140:
            tldr_line = tldr_line[:137] + "..."
        lines.append(
            f"- **[{item.signal_score}/5]** [[{stem}|{item.title}]] (`{item.media_type}`) — {tldr_line}"
        )
    lines.append("")
    moc_path.write_text("\n".join(lines), encoding="utf-8")
    return moc_path
