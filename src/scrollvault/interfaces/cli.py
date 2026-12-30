"""Thin ScrollVault CLI with lazy imports for fast agent search startup (~40-60ms)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scrollvault import __version__
from scrollvault.config import init_vault, load_config


def _split_csv_list(values: list[str] | None) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                result.append(cleaned)
    return result


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _cmd_init(args: argparse.Namespace) -> int:
    config = init_vault(
        args.vault,
        root_folder=args.root_folder,
        analyzer=args.analyzer,
        gemini_model=args.gemini_model,
        set_global_default=not args.no_global_default,
    )
    payload = {
        "vault_path": str(config.vault_path),
        "kb_root": str(config.kb_root),
        "meta_dir": str(config.meta_dir),
        "analyzer": config.analyzer,
        "gemini_model": config.gemini_model,
    }
    if args.json:
        _emit_json(payload)
    else:
        print(f"Initialized ScrollVault vault at: {config.vault_path}")
        print(f"  Obsidian notes: {config.items_dir}")
        print(f"  Assets folder:  {config.assets_dir}")
        print(f"  Topic MOCs:     {config.topics_dir}")
        print(f"  Hidden meta:    {config.meta_dir}")
    return 0


def _cmd_add(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.pipeline import add_and_process

    config = load_config(explicit_vault=args.vault)
    analyzer = get_analyzer(config, override=args.analyzer) if not args.queue_only else None
    result = add_and_process(
        args.source,
        config,
        collections=_split_csv_list(args.collection),
        tags=_split_csv_list(args.tags),
        user_note=args.note or "",
        cookies_browser=args.cookies or "",
        analyzer=analyzer,
        force=args.force,
        queue_only=args.queue_only,
    )
    if args.json:
        _emit_json(result)
        return 0

    status = result["status"]
    if status == "queued":
        item = result["item"]
        verb = "Queued" if result["is_new"] else "Updated in queue"
        print(f"{verb}: {item['id']} ({item['source_url']})")
    elif status == "already_processed":
        print(f"Already processed: {result['item']['id']} -> {result['note_path']}")
        print("Pass --force to re-analyze while preserving your ## My Notes section.")
    else:
        note = result["note"]
        print(f"Saved [{note['signal_score']}/5] {note['title']}")
        print(f"  ID:     {note['id']}")
        print(f"  Domain: {note['domain']} | Media: {note['media_type']}")
        print(f"  Note:   {note['note_path']}")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    from scrollvault.core.ingest import (
        QueueStore,
        filter_records_by_collections,
        parse_import_file,
    )

    config = load_config(explicit_vault=args.vault)
    config.ensure_dirs()
    import_path = Path(args.file).expanduser().resolve()
    if not import_path.is_file():
        print(f"Error: import file not found: {import_path}", file=sys.stderr)
        return 1

    records = parse_import_file(import_path)
    allowed_cols = _split_csv_list(args.collection)
    filtered = filter_records_by_collections(records, allowed_cols)

    queue = QueueStore(config.queue_path)
    summary = queue.import_records(
        filtered,
        extra_tags=_split_csv_list(args.tags),
        limit=args.limit,
        dry_run=args.dry_run,
    )

    if args.sync and not args.dry_run and summary["added"] > 0:
        from scrollvault.core.analyzer import get_analyzer
        from scrollvault.core.pipeline import sync_queue

        analyzer = get_analyzer(config, override=args.analyzer)
        summary["sync"] = sync_queue(
            config,
            limit=args.limit,
            delay_seconds=args.delay,
            cookies_browser=args.cookies or "",
            analyzer=analyzer,
        )

    if args.json:
        _emit_json(summary)
    else:
        prefix = "[DRY RUN] " if args.dry_run else ""
        print(
            f"{prefix}Parsed {len(records)} item(s), matched {len(filtered)}, "
            f"added {summary['added']}, merged {summary['merged']}, skipped {summary['skipped']}."
        )
        if "sync" in summary:
            s = summary["sync"]
            print(
                f"Synced {s['attempted']}: {s['processed']} processed, "
                f"{s['unavailable']} unavailable, {s['failed']} failed."
            )
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.pipeline import sync_queue

    config = load_config(explicit_vault=args.vault)
    analyzer = get_analyzer(config, override=args.analyzer)
    result = sync_queue(
        config,
        limit=args.limit,
        delay_seconds=args.delay,
        include_failed=args.retry_failed,
        cookies_browser=args.cookies or "",
        analyzer=analyzer,
    )
    if args.json:
        _emit_json(result)
    else:
        print(
            f"Processed {result['processed']}/{result['attempted']} "
            f"(unavailable: {result['unavailable']}, failed: {result['failed']})."
        )
        for ok in result["results"]["processed"]:
            print(f"  + [{ok['id']}] {ok['title']} -> {ok['note_path']}")
        for err in result["results"]["unavailable"]:
            print(f"  ! [{err['id']}] unavailable: {err['error']}")
        for err in result["results"]["failed"]:
            print(f"  x [{err['id']}] failed: {err['error']}")
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    # Fast path: only stdlib sqlite3 + json unless semantic/hybrid is explicitly requested or needed
    from scrollvault.core.search import SearchIndex

    config = load_config(explicit_vault=args.vault)
    index = SearchIndex(config.index_db_path)
    query = args.query or ""
    mode = "semantic" if args.semantic else ("hybrid" if args.hybrid else args.mode)

    search_kwargs: dict[str, Any] = {
        "domain": args.domain,
        "tag": args.tag,
        "collection": args.collection,
        "media_type": args.media_type,
        "platform": args.platform,
        "min_score": args.min_score,
        "limit": args.limit,
    }

    if mode in {"hybrid", "semantic"} and query.strip():
        from scrollvault.core.embeddings import get_embedder

        embedder = get_embedder(config, required=True)
        qvec = embedder.embed_query(query)
        hits = index.search(
            query,
            **search_kwargs,
            query_vector=qvec,
            mode=mode,
            embedding_model=embedder.model,
        )
    else:
        hits = index.search(query, **search_kwargs)
        # In `auto` mode, only invoke semantic fallback when exact FTS5 found 0 hits and embeddings exist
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
                        **search_kwargs,
                        query_vector=qvec,
                        mode="hybrid",
                        embedding_model=embedder.model,
                    )
            except Exception:
                pass

    if args.json:
        _emit_json([h.to_dict() for h in hits])
        return 0

    if not hits:
        print("No matching notes found.")
        return 0

    for hit in hits:
        tags_str = ", ".join(hit.tags[:5])
        print(f"[{hit.signal_score}/5] {hit.id} — {hit.title}")
        print(f"  domain={hit.domain} | media={hit.media_type} | tags=[{tags_str}]")
        if hit.tldr:
            print(f"  TL;DR: {hit.tldr}")
        print(f"  Note:  {hit.note_path}")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    # Fast path: resolve note path via SQLite index first, then read Markdown directly
    from scrollvault.core.search import SearchIndex

    config = load_config(explicit_vault=args.vault)
    index = SearchIndex(config.index_db_path)
    row = index.get_by_id(args.id)

    note_file: Path | None = None
    if row and row.get("note_path"):
        candidate = config.vault_path / row["note_path"]
        if candidate.is_file():
            note_file = candidate

    if note_file is None:
        from scrollvault.core.vault import find_existing_note_file

        note_file = find_existing_note_file(args.id, config)

    if note_file is None or not note_file.is_file():
        print(f"Note not found for id: {args.id}", file=sys.stderr)
        return 1

    if args.json:
        from scrollvault.core.vault import parse_note_file

        note = parse_note_file(note_file, vault_path=config.vault_path)
        _emit_json(note.to_dict())
    else:
        print(note_file.read_text(encoding="utf-8"), end="")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    config = load_config(explicit_vault=args.vault)
    if args.status:
        from scrollvault.core.ingest import QueueStore

        queue = QueueStore(config.queue_path)
        status_filter = None if args.status == "all" else args.status
        items = queue.list_items(status=status_filter)
        if args.json:
            _emit_json([i.to_dict() for i in items])
            return 0
        if not items:
            print(f"No queue items with status '{args.status}'.")
            return 0
        for item in items:
            cols = f" collections={item.collections}" if item.collections else ""
            print(f"[{item.status:11}] {item.id} ({item.platform}) {item.source_url}{cols}")
        return 0

    from scrollvault.core.search import SearchIndex

    index = SearchIndex(config.index_db_path)
    hits = index.search(
        "",
        domain=args.domain,
        tag=args.tag,
        min_score=args.min_score,
        limit=args.limit,
    )
    if args.json:
        _emit_json([h.to_dict() for h in hits])
        return 0
    if not hits:
        print("No indexed notes yet. Run `scrollvault add <url>` or `scrollvault reindex`.")
        return 0
    for hit in hits:
        print(
            f"[{hit.signal_score}/5] {hit.id} ({hit.domain}/{hit.media_type}) — {hit.title}"
        )
    return 0


def _cmd_reindex(args: argparse.Namespace) -> int:
    from scrollvault.core.pipeline import reindex_vault

    config = load_config(explicit_vault=args.vault)
    result = reindex_vault(
        config,
        embed=args.embed,
        link=args.link,
        min_similarity=args.min_similarity,
        duplicate_threshold=args.duplicate_threshold,
    )
    if args.json:
        _emit_json(result)
    else:
        msg = f"Reindexed {result['indexed']} note(s) across {len(result['domains'])} domain(s)."
        if args.embed:
            msg += (
                f" Embeddings: +{result['embedded_new']} new, "
                f"{result['embedded_skipped']} cached, {result['embedding_errors']} failed."
            )
        if args.link:
            msg += (
                f" Linked: {result['linked']} updated, "
                f"{len(result['duplicates'])} possible duplicate pair(s)."
            )
        print(msg)
        for dup in result.get("duplicates") or []:
            pct = round(float(dup["similarity"]) * 100)
            print(f"  ! Possible duplicate ({pct}%): {dup['a']} <-> {dup['b']} ({dup['titles'][0]} / {dup['titles'][1]})")
    return 0


def _cmd_distill(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.distill import distill_notes

    config = load_config(explicit_vault=args.vault)
    analyzer = get_analyzer(config, override=args.analyzer)
    result = distill_notes(
        config,
        domain=args.domain,
        collection=args.collection,
        tag=args.tag,
        query=args.query or "",
        min_score=args.min_score,
        limit=args.limit,
        fmt=args.format,
        output_path=args.output,
        write_file=not args.stdout or bool(args.output),
        analyzer=analyzer,
    )
    if args.json:
        _emit_json(result)
    elif args.stdout:
        print(result["content"], end="")
    else:
        print(
            f"Distilled {result['source_count']} note(s) into {result['format']} "
            f"({result['topic']}) -> {result['output_path']}"
        )
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from scrollvault.interfaces.mcp_server import run_mcp_server

    run_mcp_server(vault=args.vault, transport=args.transport)
    return 0


def _cmd_inbox(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.inbox import drain_inbox_file, watch_inbox

    config = load_config(explicit_vault=args.vault)
    inbox_path = Path(args.file).expanduser().resolve() if args.file else config.inbox_path
    analyzer = get_analyzer(config, override=args.analyzer) if not args.queue_only else None

    if args.watch:
        print(f"Watching {inbox_path} every {args.interval:.0f}s (Ctrl+C to stop)...", flush=True)
        try:
            watch_inbox(
                config,
                inbox_path=inbox_path,
                interval=args.interval,
                process=not args.queue_only,
                analyzer=analyzer,
                cookies_browser=args.cookies or "",
                on_batch=lambda s: print(
                    f"Inbox batch: processed={s['processed']} queued={s['queued']} failed={s['failed']}",
                    flush=True,
                ),
            )
        except KeyboardInterrupt:
            print("Stopped watching inbox.")
        return 0

    summary = drain_inbox_file(
        config,
        inbox_path=inbox_path,
        process=not args.queue_only,
        analyzer=analyzer,
        cookies_browser=args.cookies or "",
    )
    if args.json:
        _emit_json(summary)
    else:
        print(
            f"Inbox ({summary['inbox_path']}): found={summary['found']} "
            f"processed={summary['processed']} queued={summary['queued']} failed={summary['failed']}"
        )
    return 0


def _cmd_pull(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.core.pipeline import pull_saved

    config = load_config(explicit_vault=args.vault)
    source = args.source or config.pull_url or "instagram"
    analyzer = (
        get_analyzer(config, override=args.analyzer)
        if not args.dry_run and not args.queue_only
        else None
    )
    summary = pull_saved(
        config,
        source=source,
        limit=args.limit,
        delay_seconds=args.delay,
        collections=_split_csv_list(args.collection),
        tags=_split_csv_list(args.tags),
        cookies_browser=args.cookies or "",
        analyzer=analyzer,
        stop_on_seen=not args.no_stop_on_seen,
        dry_run=args.dry_run,
        queue_only=args.queue_only,
    )
    if args.json:
        _emit_json(summary)
        return 0

    prefix = "[DRY RUN] " if args.dry_run else ""
    stop_note = " (stopped at already-seen post)" if summary["stopped_on_seen"] else ""
    print(
        f"{prefix}Found {summary['new_count']} new item(s) from {summary['source']}{stop_note}."
    )
    for item in summary["new_items"]:
        who = f" {item['creator']}" if item.get("creator") else ""
        preview = f" — {item['preview']}" if item.get("preview") else ""
        print(f"  + {item['id']}{who} ({item['url']}){preview}")
    if "sync" in summary:
        s = summary["sync"]
        print(
            f"Synced {s['attempted']}: {s['processed']} processed, "
            f"{s['unavailable']} unavailable, {s['failed']} failed."
        )
    return 0


def _cmd_bot(args: argparse.Namespace) -> int:
    from scrollvault.core.analyzer import get_analyzer
    from scrollvault.interfaces.telegram_bot import run_telegram_bot

    config = load_config(explicit_vault=args.vault)
    analyzer = get_analyzer(config, override=args.analyzer) if not args.queue_only else None
    run_telegram_bot(
        config,
        token=args.token,
        allowed_users_raw=args.allowed_users,
        analyzer=analyzer,
        cookies_browser=args.cookies or "",
        queue_only=args.queue_only,
    )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    from scrollvault.core.ingest import QueueStore
    from scrollvault.core.search import SearchIndex

    config = load_config(explicit_vault=args.vault)
    queue = QueueStore(config.queue_path)
    q_items = queue.load()
    q_counts: dict[str, int] = {"pending": 0, "done": 0, "failed": 0, "unavailable": 0}
    for item in q_items:
        q_counts[item.status] = q_counts.get(item.status, 0) + 1

    index = SearchIndex(config.index_db_path)
    payload = {
        "vault_path": str(config.vault_path),
        "kb_root": str(config.kb_root),
        "analyzer": config.analyzer,
        "gemini_model": config.gemini_model,
        "embedding_model": config.embedding_model,
        "queue": q_counts,
        "index": index.stats(),
    }
    if args.json:
        _emit_json(payload)
    else:
        print(f"ScrollVault Vault: {config.vault_path}")
        print(f"Analyzer:          {config.analyzer} ({config.gemini_model})")
        print(
            f"Indexed Notes:     {payload['index']['total']} "
            f"(embedded: {payload['index']['embedded']})"
        )
        print(
            f"Queue:             pending={q_counts['pending']} done={q_counts['done']} "
            f"failed={q_counts['failed']} unavailable={q_counts['unavailable']}"
        )
        if payload["index"]["domains"]:
            dom_str = ", ".join(f"{k}:{v}" for k, v in payload["index"]["domains"].items())
            print(f"Domains:           {dom_str}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrollvault",
        description="Obsidian-native knowledge base for saved Reels, carousels, and X/Twitter posts.",
    )
    parser.add_argument("--version", action="version", version=f"scrollvault {__version__}")
    parser.add_argument(
        "--vault",
        help="Path to your Obsidian vault (overrides SCROLLVAULT_VAULT_PATH).",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize ScrollVault folders inside an Obsidian vault.")
    p_init.add_argument("--vault", required=True, help="Path to your Obsidian vault directory.")
    p_init.add_argument("--root-folder", default="ScrollVault", help="Vault folder name (default: ScrollVault).")
    p_init.add_argument("--analyzer", default="gemini", help="Default analyzer backend (default: gemini).")
    p_init.add_argument("--gemini-model", default="gemini-3.5-flash-lite", help="Gemini model name.")
    p_init.add_argument("--no-global-default", action="store_true", help="Do not update ~/.config/scrollvault/config.toml.")
    p_init.add_argument("--json", action="store_true", help="Output JSON.")
    p_init.set_defaults(func=_cmd_init)

    # add
    p_add = sub.add_parser("add", help="Ingest and analyze a single Reel, carousel, X post, or local file/dir.")
    p_add.add_argument("source", help="Instagram/X/video URL or local file/folder path.")
    p_add.add_argument("--tags", action="append", help="Comma-separated tags to attach.")
    p_add.add_argument("--collection", action="append", help="Comma-separated collection names.")
    p_add.add_argument("--note", help="Optional personal context note saved under ## My Notes.")
    p_add.add_argument("--cookies", help="Browser name for yt-dlp/gallery-dl --cookies-from-browser (e.g. chrome).")
    p_add.add_argument("--analyzer", help="Override analyzer backend (e.g. gemini, stub).")
    p_add.add_argument("--force", action="store_true", help="Re-analyze even if already processed.")
    p_add.add_argument("--queue-only", action="store_true", help="Only enqueue without downloading/analyzing yet.")
    p_add.add_argument("--json", action="store_true", help="Output JSON.")
    p_add.set_defaults(func=_cmd_add)

    # import
    p_imp = sub.add_parser("import", help="Import URLs from an Instagram Data Export JSON or text file.")
    p_imp.add_argument("file", help="Path to saved_collections.json, saved_posts.json, or urls.txt.")
    p_imp.add_argument("--collection", action="append", help="Filter by collection name (repeatable/comma-separated).")
    p_imp.add_argument("--tags", action="append", help="Extra tags to add to imported items.")
    p_imp.add_argument("--limit", type=int, help="Maximum number of items to import.")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview import without modifying the queue.")
    p_imp.add_argument("--sync", action="store_true", help="Immediately process newly imported items.")
    p_imp.add_argument("--delay", type=float, default=2.0, help="Seconds between items when --sync is set.")
    p_imp.add_argument("--cookies", help="Browser name for cookies when --sync is set.")
    p_imp.add_argument("--analyzer", help="Override analyzer backend when --sync is set.")
    p_imp.add_argument("--json", action="store_true", help="Output JSON.")
    p_imp.set_defaults(func=_cmd_import)

    # sync
    p_sync = sub.add_parser("sync", help="Process pending items in .scrollvault/queue.json.")
    p_sync.add_argument("--limit", type=int, help="Maximum items to process in this run.")
    p_sync.add_argument("--delay", type=float, default=2.0, help="Polite base delay (seconds) between downloads.")
    p_sync.add_argument("--retry-failed", action="store_true", help="Also retry previously failed items.")
    p_sync.add_argument("--cookies", help="Browser name for --cookies-from-browser.")
    p_sync.add_argument("--analyzer", help="Override analyzer backend (e.g. gemini, stub).")
    p_sync.add_argument("--json", action="store_true", help="Output JSON.")
    p_sync.set_defaults(func=_cmd_sync)

    # search
    p_search = sub.add_parser("search", help="Fast full-text search across your ScrollVault Obsidian notes.")
    p_search.add_argument("query", nargs="?", default="", help="Search query (leave empty to browse by filters).")
    p_search.add_argument("--domain", help="Filter by primary domain (e.g. frontend, ai-agents).")
    p_search.add_argument("--tag", help="Filter by tag.")
    p_search.add_argument("--collection", help="Filter by saved collection.")
    p_search.add_argument("--media-type", help="Filter by media type (reel, carousel, image, x_video, etc.).")
    p_search.add_argument("--platform", help="Filter by platform (instagram, x, local, etc.).")
    p_search.add_argument("--min-score", type=int, default=1, help="Minimum signal score 1-5 (default: 1).")
    p_search.add_argument("--limit", type=int, default=5, help="Maximum results to return (default: 5).")
    p_search.add_argument(
        "--mode",
        choices=["auto", "fts", "hybrid", "semantic"],
        default="auto",
        help="Search mode: auto (fast FTS5 + semantic fallback), fts, hybrid (BM25+vector RRF), or semantic.",
    )
    p_search.add_argument("--hybrid", action="store_true", help="Shortcut for --mode hybrid.")
    p_search.add_argument("--semantic", action="store_true", help="Shortcut for --mode semantic.")
    p_search.add_argument("--json", action="store_true", help="Output JSON for agent consumption.")
    p_search.set_defaults(func=_cmd_search)

    # show
    p_show = sub.add_parser("show", help="Print a specific ScrollVault note by ID.")
    p_show.add_argument("id", help="Canonical item ID (e.g. ig_C8xYz123).")
    p_show.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_show.set_defaults(func=_cmd_show)

    # list
    p_list = sub.add_parser("list", help="List indexed notes or queue items.")
    p_list.add_argument("--domain", help="Filter indexed notes by domain.")
    p_list.add_argument("--tag", help="Filter indexed notes by tag.")
    p_list.add_argument("--min-score", type=int, default=1, help="Minimum signal score (default: 1).")
    p_list.add_argument("--limit", type=int, default=20, help="Maximum notes to display.")
    p_list.add_argument(
        "--status",
        choices=["all", "pending", "done", "failed", "unavailable"],
        help="List queue items by status instead of indexed notes.",
    )
    p_list.add_argument("--json", action="store_true", help="Output JSON.")
    p_list.set_defaults(func=_cmd_list)

    # reindex
    p_reidx = sub.add_parser("reindex", help="Rebuild .scrollvault/index.db and Topic MOCs from Obsidian notes.")
    p_reidx.add_argument("--embed", action="store_true", help="Compute/sync semantic embeddings for notes.")
    p_reidx.add_argument("--link", action="store_true", help="Auto-populate ## Related Saves wikilinks & detect near-duplicates.")
    p_reidx.add_argument("--min-similarity", type=float, default=0.82, help="Cosine threshold for ## Related Saves (default: 0.82).")
    p_reidx.add_argument("--duplicate-threshold", type=float, default=0.93, help="Cosine threshold to flag near-duplicates (default: 0.93).")
    p_reidx.add_argument("--json", action="store_true", help="Output JSON.")
    p_reidx.set_defaults(func=_cmd_reindex)

    # distill
    p_distill = sub.add_parser("distill", help="Synthesize related notes into a master playbook, Agent Skill, or rules file.")
    p_distill.add_argument("--domain", help="Filter source notes by domain (e.g. frontend, health).")
    p_distill.add_argument("--collection", help="Filter source notes by saved collection (e.g. gym).")
    p_distill.add_argument("--tag", help="Filter source notes by tag.")
    p_distill.add_argument("--query", default="", help="Optional FTS5 query to narrow source notes.")
    p_distill.add_argument("--min-score", type=int, default=3, help="Minimum signal score 1-5 (default: 3).")
    p_distill.add_argument("--limit", type=int, default=25, help="Maximum source notes to synthesize (default: 25).")
    p_distill.add_argument(
        "--format",
        choices=["playbook", "skill", "rules"],
        default="playbook",
        help="Output format: playbook (Obsidian note), skill (SKILL.md), or rules (AGENTS.md/.cursorrules).",
    )
    p_distill.add_argument("--output", help="Custom output file path (defaults to ScrollVault/Topics/...).")
    p_distill.add_argument("--stdout", action="store_true", help="Print distilled Markdown to stdout instead of writing a file.")
    p_distill.add_argument("--analyzer", help="Override analyzer backend (gemini, openai, ollama, stub).")
    p_distill.add_argument("--json", action="store_true", help="Output JSON.")
    p_distill.set_defaults(func=_cmd_distill)

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run the ScrollVault FastMCP server (requires `uv sync --extra mcp`).")
    p_mcp.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    # inbox
    p_inbox = sub.add_parser("inbox", help="Drain or watch ScrollVault/inbox.txt for pasted URLs.")
    p_inbox.add_argument("--file", help="Path to inbox file (default: <Vault>/ScrollVault/inbox.txt).")
    p_inbox.add_argument("--watch", action="store_true", help="Continuously watch inbox.txt for new URLs.")
    p_inbox.add_argument("--interval", type=float, default=15.0, help="Polling interval in seconds with --watch.")
    p_inbox.add_argument("--queue-only", action="store_true", help="Only enqueue URLs without analyzing yet.")
    p_inbox.add_argument("--cookies", help="Browser name or cookies.txt path for authenticated fetches.")
    p_inbox.add_argument("--analyzer", help="Override analyzer backend (gemini, openai, ollama, stub).")
    p_inbox.add_argument("--json", action="store_true", help="Output JSON.")
    p_inbox.set_defaults(func=_cmd_inbox)

    # pull
    p_pull = sub.add_parser(
        "pull",
        help="Pull newest saved Instagram posts / Collection or X bookmarks using browser cookies.",
    )
    p_pull.add_argument(
        "source",
        nargs="?",
        default="",
        help="Preset ('instagram', 'x') or explicit Instagram Saved Collection URL (default: config pull_url or instagram).",
    )
    p_pull.add_argument("--limit", type=int, default=10, help="Max new items to pull (default: 10).")
    p_pull.add_argument("--delay", type=float, default=3.0, help="Polite base delay (seconds) between downloads.")
    p_pull.add_argument("--collection", action="append", help="Collection label(s) to attach.")
    p_pull.add_argument("--tags", action="append", help="Extra comma-separated tags to attach.")
    p_pull.add_argument("--cookies", help="Browser name or cookies.txt path (defaults to config cookies_from_browser).")
    p_pull.add_argument("--analyzer", help="Override analyzer backend (gemini, openai, ollama, stub).")
    p_pull.add_argument("--no-stop-on-seen", action="store_true", help="Keep scanning past already-seen posts.")
    p_pull.add_argument("--dry-run", action="store_true", help="Preview new saved posts without queueing or downloading.")
    p_pull.add_argument("--queue-only", action="store_true", help="Enqueue new posts without analyzing yet.")
    p_pull.add_argument("--json", action="store_true", help="Output JSON.")
    p_pull.set_defaults(func=_cmd_pull)

    # bot
    p_bot = sub.add_parser("bot", help="Run private Telegram long-polling bot for mobile link capture.")
    p_bot.add_argument("--token", help="Telegram Bot API token (overrides TELEGRAM_BOT_TOKEN).")
    p_bot.add_argument("--allowed-users", help="Comma-separated numeric Telegram user IDs (overrides TELEGRAM_ALLOWED_USERS).")
    p_bot.add_argument("--cookies", help="Browser name or cookies.txt path for authenticated fetches.")
    p_bot.add_argument("--analyzer", help="Override analyzer backend (gemini, openai, ollama, stub).")
    p_bot.add_argument("--queue-only", action="store_true", help="Only enqueue forwarded URLs without analyzing yet.")
    p_bot.set_defaults(func=_cmd_bot)

    # status
    p_stat = sub.add_parser("status", help="Show ScrollVault vault, queue, and index stats.")
    p_stat.add_argument("--json", action="store_true", help="Output JSON.")
    p_stat.set_defaults(func=_cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
