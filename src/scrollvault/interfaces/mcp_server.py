"""Thin FastMCP server exposing ScrollVault's Obsidian knowledge base as native MCP tools."""

from __future__ import annotations

import argparse
from typing import Any

from scrollvault.config import load_config


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def tool_search(
    query: str = "",
    *,
    domain: str = "",
    tag: str = "",
    collection: str = "",
    media_type: str = "",
    platform: str = "",
    min_score: int = 1,
    limit: int = 5,
    mode: str = "auto",
    vault: str | None = None,
) -> list[dict[str, Any]]:
    """Search ScrollVault notes via fast SQLite FTS5 with optional hybrid/semantic vector ranking."""
    from scrollvault.core.search import SearchIndex

    config = load_config(explicit_vault=vault)
    index = SearchIndex(config.index_db_path)
    kwargs: dict[str, Any] = {
        "domain": domain or None,
        "tag": tag or None,
        "collection": collection or None,
        "media_type": media_type or None,
        "platform": platform or None,
        "min_score": min_score,
        "limit": limit,
    }

    if mode in {"hybrid", "semantic"} and query.strip():
        from scrollvault.core.embeddings import get_embedder

        embedder = get_embedder(config, required=True)
        qvec = embedder.embed_query(query)
        hits = index.search(
            query,
            **kwargs,
            query_vector=qvec,
            mode=mode,
            embedding_model=embedder.model,
        )
    else:
        hits = index.search(query, **kwargs)
        if (
            mode == "auto"
            and not hits
            and query.strip()
            and index.has_embeddings(config.embedding_model)
        ):
            try:
                from scrollvault.core.embeddings import get_embedder

                embedder = get_embedder(config, required=False)
                if embedder is not None:
                    qvec = embedder.embed_query(query)
                    hits = index.search(
                        query,
                        **kwargs,
                        query_vector=qvec,
                        mode="hybrid",
                        embedding_model=embedder.model,
                    )
            except Exception:
                pass
    return [h.to_dict() for h in hits]


def tool_show(item_id: str, *, vault: str | None = None) -> dict[str, Any]:
    """Return full Markdown and structured fields for a ScrollVault note ID."""
    from scrollvault.core.search import SearchIndex
    from scrollvault.core.vault import find_existing_note_file, parse_note_file

    config = load_config(explicit_vault=vault)
    index = SearchIndex(config.index_db_path)
    row = index.get_by_id(item_id)

    note_file = None
    if row and row.get("note_path"):
        candidate = config.vault_path / row["note_path"]
        if candidate.is_file():
            note_file = candidate
    if note_file is None:
        note_file = find_existing_note_file(item_id, config)
    if note_file is None or not note_file.is_file():
        raise FileNotFoundError(f"Note not found for id: {item_id}")

    note = parse_note_file(note_file, vault_path=config.vault_path)
    return {
        "note": note.to_dict(),
        "markdown": note_file.read_text(encoding="utf-8"),
    }


def tool_add(
    source: str,
    *,
    tags: str = "",
    collections: str = "",
    note: str = "",
    force: bool = False,
    queue_only: bool = False,
    analyzer: str = "",
    vault: str | None = None,
) -> dict[str, Any]:
    """Ingest and analyze an Instagram Reel/carousel, X post, YouTube video, Reddit thread, web article, or local file."""
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.pipeline import add_and_process

    config = load_config(explicit_vault=vault)
    active = get_analyzer(config, override=analyzer or None) if not queue_only else None
    return add_and_process(
        source,
        config,
        collections=_split_csv(collections),
        tags=_split_csv(tags),
        user_note=note,
        analyzer=active,
        force=force,
        queue_only=queue_only,
    )


def tool_pull(
    source: str = "",
    *,
    limit: int = 10,
    dry_run: bool = False,
    queue_only: bool = False,
    collections: str = "",
    tags: str = "",
    vault: str | None = None,
) -> dict[str, Any]:
    """Pull newest saved Instagram posts / Collection or X Bookmarks, stopping at already-seen items."""
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.pipeline import pull_saved

    config = load_config(explicit_vault=vault)
    active = get_analyzer(config) if not dry_run and not queue_only else None
    return pull_saved(
        config,
        source=source or config.pull_url or "instagram",
        limit=limit,
        collections=_split_csv(collections),
        tags=_split_csv(tags),
        analyzer=active,
        dry_run=dry_run,
        queue_only=queue_only,
    )


def tool_distill(
    *,
    domain: str = "",
    collection: str = "",
    tag: str = "",
    query: str = "",
    format: str = "playbook",
    min_score: int = 3,
    limit: int = 25,
    write_file: bool = True,
    analyzer: str = "",
    vault: str | None = None,
) -> dict[str, Any]:
    """Synthesize matching ScrollVault notes into a master playbook, Agent Skill (SKILL.md), or rules file."""
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.distill import distill_notes

    config = load_config(explicit_vault=vault)
    active = get_analyzer(config, override=analyzer or None)
    return distill_notes(
        config,
        domain=domain or None,
        collection=collection or None,
        tag=tag or None,
        query=query,
        min_score=min_score,
        limit=limit,
        fmt=format,  # type: ignore[arg-type]
        write_file=write_file,
        analyzer=active,
    )


def tool_status(*, vault: str | None = None) -> dict[str, Any]:
    """Return ScrollVault vault path, indexed/embedded note counts, queue stats, and domain breakdown."""
    from scrollvault.core.ingest import QueueStore
    from scrollvault.core.search import SearchIndex

    config = load_config(explicit_vault=vault)
    queue = QueueStore(config.queue_path)
    q_counts: dict[str, int] = {"pending": 0, "done": 0, "failed": 0, "unavailable": 0}
    for item in queue.load():
        q_counts[item.status] = q_counts.get(item.status, 0) + 1
    index = SearchIndex(config.index_db_path)
    return {
        "vault_path": str(config.vault_path),
        "kb_root": str(config.kb_root),
        "analyzer": config.analyzer,
        "gemini_model": config.gemini_model,
        "embedding_model": config.embedding_model,
        "queue": q_counts,
        "index": index.stats(),
    }


def create_mcp_server(*, vault: str | None = None) -> Any:
    """Create and configure an MCP server (supports both mcp v2 MCPServer and v1 FastMCP)."""
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]
        except ImportError as exc:
            raise RuntimeError(
                "The optional `mcp` package is not installed. Run `uv sync --extra mcp` "
                "(or `pip install 'scrollvault[mcp]'`) to enable the ScrollVault MCP server."
            ) from exc

    mcp = MCPServer(
        "scrollvault",
        instructions=(
            "Query and update the user's Obsidian-native ScrollVault knowledge base of saved "
            "Reels, carousels, X threads, YouTube videos, Reddit threads, and web articles. "
            "Always call `search` first, then `show` on the top 1-3 matches."
        ),
    )

    @mcp.tool()
    def search(
        query: str = "",
        domain: str = "",
        tag: str = "",
        collection: str = "",
        media_type: str = "",
        platform: str = "",
        min_score: int = 1,
        limit: int = 5,
        mode: str = "auto",
    ) -> list[dict[str, Any]]:
        """Search saved ScrollVault notes (fast FTS5 + automatic semantic fallback, or mode='hybrid'/'semantic')."""
        return tool_search(
            query,
            domain=domain,
            tag=tag,
            collection=collection,
            media_type=media_type,
            platform=platform,
            min_score=min_score,
            limit=limit,
            mode=mode,
            vault=vault,
        )

    @mcp.tool()
    def show(item_id: str) -> dict[str, Any]:
        """Read the full Obsidian Markdown note and structured metadata for a ScrollVault item ID."""
        return tool_show(item_id, vault=vault)

    @mcp.tool()
    def add(
        source: str,
        tags: str = "",
        collections: str = "",
        note: str = "",
        force: bool = False,
        queue_only: bool = False,
    ) -> dict[str, Any]:
        """Ingest and analyze a URL (Instagram, X, YouTube, Reddit, web article) or local file/folder."""
        return tool_add(
            source,
            tags=tags,
            collections=collections,
            note=note,
            force=force,
            queue_only=queue_only,
            vault=vault,
        )

    @mcp.tool()
    def pull(
        source: str = "",
        limit: int = 10,
        dry_run: bool = False,
        queue_only: bool = False,
        collections: str = "",
        tags: str = "",
    ) -> dict[str, Any]:
        """Pull newest saves from Instagram Saved / pinned Collection or X Bookmarks, stopping at already-seen posts."""
        return tool_pull(
            source,
            limit=limit,
            dry_run=dry_run,
            queue_only=queue_only,
            collections=collections,
            tags=tags,
            vault=vault,
        )

    @mcp.tool()
    def distill(
        domain: str = "",
        collection: str = "",
        tag: str = "",
        query: str = "",
        format: str = "playbook",
        min_score: int = 3,
        limit: int = 25,
        write_file: bool = True,
    ) -> dict[str, Any]:
        """Synthesize a cluster of saved notes into a master Obsidian playbook, Agent Skill (SKILL.md), or rules doc."""
        return tool_distill(
            domain=domain,
            collection=collection,
            tag=tag,
            query=query,
            format=format,
            min_score=min_score,
            limit=limit,
            write_file=write_file,
            vault=vault,
        )

    @mcp.tool()
    def status() -> dict[str, Any]:
        """Return ScrollVault vault path, indexed/embedded note counts, queue counts, and domain breakdown."""
        return tool_status(vault=vault)

    return mcp


def run_mcp_server(*, vault: str | None = None, transport: str = "stdio") -> None:
    """Start the ScrollVault MCP server on the requested transport (default: stdio)."""
    mcp = create_mcp_server(vault=vault)
    mcp.run(transport=transport)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the ScrollVault MCP server.")
    parser.add_argument("--vault", help="Path to your Obsidian vault.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    args = parser.parse_args(argv)
    run_mcp_server(vault=args.vault, transport=args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
