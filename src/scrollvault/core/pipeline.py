"""High-level processing pipeline shared by CLI, future MCP server, and capture bots."""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.analyzer import Analyzer, get_analyzer
from scrollvault.core.fetcher import (
    MediaFetchError,
    MediaUnavailableError,
    cleanup_cache,
    fetch_media,
    fetch_saved_urls,
)
from scrollvault.core.ingest import QueueStore, canonicalize_source
from scrollvault.core.search import SearchIndex
from scrollvault.core.vault import (
    copy_vault_assets,
    iter_vault_notes,
    rebuild_topic_moc,
    write_note,
)
from scrollvault.models import FeedNote, QueueItem


def _maybe_embed_note(
    note: FeedNote,
    index: SearchIndex,
    config: ScrollVaultConfig,
    *,
    embedder: Any = None,
) -> bool:
    """Best-effort embedding update for a note; never fails ingestion when offline/unconfigured."""
    if note.analyzer == "stub-offline" and embedder is None:
        return False
    try:
        from scrollvault.core.embeddings import get_embedder, note_embedding_text, text_sha256

        active = embedder or get_embedder(config, required=False)
        if active is None:
            return False
        text = note_embedding_text(note)
        digest = text_sha256(text)
        existing = index.get_embedding_hashes(active.model)
        if existing.get(note.id) == digest:
            return False
        vec = active.embed_document(text)
        index.upsert_embedding(note.id, active.model, digest, vec)
        return True
    except Exception:
        return False


def process_queue_item(
    item: QueueItem,
    config: ScrollVaultConfig,
    *,
    analyzer: Analyzer | None = None,
    embedder: Any = None,
    cookies_browser: str = "",
    keep_cache: bool = False,
) -> FeedNote:
    """Run fetch -> analyze -> Obsidian vault write -> FTS5 + vector index for one QueueItem."""
    queue = QueueStore(config.queue_path)
    index = SearchIndex(config.index_db_path)
    active_analyzer = analyzer or get_analyzer(config)

    try:
        bundle = fetch_media(item, config, cookies_browser=cookies_browser)
        note = active_analyzer.analyze(bundle)
        note.assets = copy_vault_assets(bundle, config)
        note_file = write_note(note, config)
        index.upsert_note(note)
        _maybe_embed_note(note, index, config, embedder=embedder)
        try:
            link_related_notes(config, index=index, notes=[note], note_ids={note.id})
        except Exception:
            pass
        rel_note = note_file.resolve().relative_to(config.vault_path.resolve()).as_posix()
        queue.update_status(
            item.id,
            "done",
            note_path=rel_note,
            error="",
            increment_attempts=True,
        )
        return note
    except MediaUnavailableError as exc:
        queue.update_status(
            item.id,
            "unavailable",
            error=str(exc),
            increment_attempts=True,
        )
        raise
    except (MediaFetchError, Exception) as exc:
        queue.update_status(
            item.id,
            "failed",
            error=str(exc),
            increment_attempts=True,
        )
        raise
    finally:
        if not keep_cache:
            cleanup_cache(item.id, config)


def add_and_process(
    raw_source: str,
    config: ScrollVaultConfig,
    *,
    collections: list[str] | None = None,
    tags: list[str] | None = None,
    user_note: str = "",
    cookies_browser: str = "",
    analyzer: Analyzer | None = None,
    force: bool = False,
    queue_only: bool = False,
) -> dict[str, Any]:
    """Enqueue a single URL or local path and optionally process it immediately."""
    config.ensure_dirs()
    queue = QueueStore(config.queue_path)
    item, is_new = queue.enqueue(
        raw_source,
        collections=collections,
        tags=tags,
        user_note=user_note,
        force_requeue=force,
    )

    if queue_only:
        return {"status": "queued", "is_new": is_new, "item": item.to_dict()}

    if not force and item.status == "done" and item.note_path:
        return {
            "status": "already_processed",
            "is_new": False,
            "item": item.to_dict(),
            "note_path": item.note_path,
        }

    note = process_queue_item(
        item,
        config,
        analyzer=analyzer,
        cookies_browser=cookies_browser,
    )
    return {
        "status": "processed",
        "is_new": is_new,
        "item": queue.get(item.id).to_dict() if queue.get(item.id) else item.to_dict(),
        "note": note.to_dict(),
    }


def sync_queue(
    config: ScrollVaultConfig,
    *,
    limit: int | None = None,
    delay_seconds: float = 2.0,
    include_failed: bool = False,
    cookies_browser: str = "",
    analyzer: Analyzer | None = None,
) -> dict[str, Any]:
    """Process pending (and optionally failed) queue items with polite rate-limit jitter."""
    config.ensure_dirs()
    queue = QueueStore(config.queue_path)
    candidates = [
        item
        for item in queue.load()
        if item.status == "pending" or (include_failed and item.status == "failed")
    ]
    if limit is not None:
        candidates = candidates[:limit]

    active_analyzer = analyzer or get_analyzer(config)
    processed: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for idx, item in enumerate(candidates):
        if idx > 0 and delay_seconds > 0:
            jitter = random.uniform(0.0, delay_seconds * 0.4)
            time.sleep(delay_seconds + jitter)
        try:
            note = process_queue_item(
                item,
                config,
                analyzer=active_analyzer,
                cookies_browser=cookies_browser,
            )
            processed.append({"id": note.id, "title": note.title, "note_path": note.note_path})
        except MediaUnavailableError as exc:
            unavailable.append({"id": item.id, "source_url": item.source_url, "error": str(exc)})
        except Exception as exc:
            failed.append({"id": item.id, "source_url": item.source_url, "error": str(exc)})

    return {
        "attempted": len(candidates),
        "processed": len(processed),
        "unavailable": len(unavailable),
        "failed": len(failed),
        "results": {
            "processed": processed,
            "unavailable": unavailable,
            "failed": failed,
        },
    }


def pull_saved(
    config: ScrollVaultConfig,
    *,
    source: str = "instagram",
    limit: int = 10,
    delay_seconds: float = 3.0,
    collections: list[str] | None = None,
    tags: list[str] | None = None,
    cookies_browser: str = "",
    analyzer: Analyzer | None = None,
    stop_on_seen: bool = True,
    dry_run: bool = False,
    queue_only: bool = False,
) -> dict[str, Any]:
    """Pull newest saved Instagram posts / X bookmarks, stopping at already-seen items."""
    config.ensure_dirs()
    effective_source = source.strip() or config.pull_url or "instagram"
    discovered = fetch_saved_urls(
        effective_source,
        config,
        limit=limit,
        cookies_browser=cookies_browser,
    )

    queue = QueueStore(config.queue_path)
    existing_ids = {item.id for item in queue.load()}

    new_entries: list[dict[str, str]] = []
    stopped_early = False
    for entry in discovered:
        item_id, canonical_url, _ = canonicalize_source(entry["url"])
        if item_id in existing_ids:
            if stop_on_seen:
                stopped_early = True
                break
            continue
        new_entries.append({**entry, "id": item_id, "url": canonical_url})
        existing_ids.add(item_id)
        if len(new_entries) >= limit:
            break

    added_ids: list[str] = []
    if not dry_run:
        for entry in new_entries:
            entry_collections = list(collections or [])
            detected_col = entry.get("collection", "").strip()
            if detected_col and detected_col not in entry_collections:
                entry_collections.append(detected_col)
            item, is_new = queue.enqueue(
                entry["url"],
                collections=entry_collections,
                tags=tags,
            )
            if is_new:
                added_ids.append(item.id)

    summary: dict[str, Any] = {
        "source": effective_source,
        "discovered": len(discovered),
        "new_count": len(new_entries),
        "stopped_on_seen": stopped_early,
        "dry_run": dry_run,
        "new_items": new_entries,
    }

    if not dry_run and not queue_only and added_ids:
        summary["sync"] = sync_queue(
            config,
            limit=len(added_ids),
            delay_seconds=delay_seconds,
            cookies_browser=cookies_browser,
            analyzer=analyzer,
        )

    return summary


def format_related_links(matches: list[dict[str, Any]]) -> list[str]:
    """Format semantic neighbors as Obsidian wikilink bullets with duplicate flags."""
    lines: list[str] = []
    for m in matches:
        pct = round(float(m["similarity"]) * 100)
        suffix = " — possible duplicate" if m.get("is_duplicate") else ""
        lines.append(f"[[{m['stem']}|{m['title']}]] ({pct}% match{suffix})")
    return lines


def link_related_notes(
    config: ScrollVaultConfig,
    *,
    index: SearchIndex | None = None,
    notes: list[FeedNote] | None = None,
    note_ids: set[str] | None = None,
    top_k: int = 3,
    min_similarity: float = 0.82,
    duplicate_threshold: float = 0.93,
    embedding_model: str | None = None,
) -> dict[str, Any]:
    """Populate `## Related Saves` wikilinks from existing embeddings without touching unchanged notes."""
    idx = index or SearchIndex(config.index_db_path)
    if not idx.has_embeddings(embedding_model):
        return {"linked": 0, "duplicates": []}

    target_notes = notes if notes is not None else iter_vault_notes(config)
    updated = 0
    seen_pairs: set[tuple[str, str]] = set()
    duplicates: list[dict[str, Any]] = []

    for note in target_notes:
        if note_ids is not None and note.id not in note_ids:
            continue
        matches = idx.find_related(
            note.id,
            limit=top_k,
            min_similarity=min_similarity,
            duplicate_threshold=duplicate_threshold,
            embedding_model=embedding_model,
        )
        for m in matches:
            if m["is_duplicate"]:
                pair = tuple(sorted((note.id, m["id"])))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    duplicates.append(
                        {
                            "a": note.id,
                            "b": m["id"],
                            "similarity": m["similarity"],
                            "titles": [note.title, m["title"]],
                        }
                    )

        formatted = format_related_links(matches)
        if formatted != note.related:
            note.related = formatted
            target = (config.vault_path / note.note_path) if note.note_path else None
            if target is not None and target.is_file():
                from scrollvault.core.vault import render_note_markdown

                target.write_text(render_note_markdown(note), encoding="utf-8")
                updated += 1

    return {"linked": updated, "duplicates": duplicates}


def reindex_vault(
    config: ScrollVaultConfig,
    *,
    embed: bool = False,
    embedder: Any = None,
    link: bool = False,
    min_similarity: float = 0.82,
    duplicate_threshold: float = 0.93,
) -> dict[str, Any]:
    """Rebuild .scrollvault/index.db and Topic MOCs from canonical Obsidian Markdown files."""
    config.ensure_dirs()
    notes = iter_vault_notes(config)
    index = SearchIndex(config.index_db_path)
    count = index.rebuild(notes)

    domains = sorted({note.domain for note in notes})
    if config.update_topic_mocs:
        for dom in domains:
            rebuild_topic_moc(dom, config, all_notes=notes)

    embedded_new = 0
    embedded_skipped = 0
    embedding_errors = 0
    if embed:
        from scrollvault.core.embeddings import get_embedder, note_embedding_text, text_sha256

        active = embedder or get_embedder(config, required=True)
        existing = index.get_embedding_hashes(active.model)
        for note in notes:
            text = note_embedding_text(note)
            digest = text_sha256(text)
            if existing.get(note.id) == digest:
                embedded_skipped += 1
                continue
            try:
                vec = active.embed_document(text)
                index.upsert_embedding(note.id, active.model, digest, vec)
                embedded_new += 1
            except Exception:
                embedding_errors += 1

    link_result: dict[str, Any] = {"linked": 0, "duplicates": []}
    if link:
        link_result = link_related_notes(
            config,
            index=index,
            notes=notes,
            min_similarity=min_similarity,
            duplicate_threshold=duplicate_threshold,
        )

    return {
        "indexed": count,
        "domains": domains,
        "embedded_new": embedded_new,
        "embedded_skipped": embedded_skipped,
        "embedding_errors": embedding_errors,
        "linked": link_result["linked"],
        "duplicates": link_result["duplicates"],
    }
