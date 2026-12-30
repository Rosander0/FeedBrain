"""Thin private Telegram bot adapter for forwarding Reels, carousels, and X posts from mobile.

Uses Telegram's Bot API long-polling (`getUpdates`) over `requests` — zero extra dependencies.
Requires `TELEGRAM_BOT_TOKEN` and an explicit numeric user allowlist (`TELEGRAM_ALLOWED_USERS`
or `telegram_allowed_users` in `.scrollvault/config.toml`).
"""

from __future__ import annotations

import os
import time
from typing import Any

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.analyzer import Analyzer
from scrollvault.core.inbox import parse_inbox_line
from scrollvault.core.ingest import QueueStore
from scrollvault.core.pipeline import add_and_process
from scrollvault.core.search import SearchIndex


def parse_allowed_users(raw: str) -> set[int]:
    """Parse comma/space-separated numeric Telegram user IDs."""
    ids: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            ids.add(int(cleaned))
    return ids


def _tg_call(token: str, method: str, payload: dict[str, Any], *, timeout: int = 35) -> dict[str, Any]:
    import requests  # Lazy import

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/{method}",
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    return dict(resp.json())


def handle_telegram_message(
    message: dict[str, Any],
    config: ScrollVaultConfig,
    *,
    allowed_users: set[int],
    analyzer: Analyzer | None = None,
    cookies_browser: str = "",
    queue_only: bool = False,
) -> str | None:
    """Process one Telegram message object and return reply text (or None if unauthorized/ignored)."""
    sender = message.get("from") or {}
    sender_id = sender.get("id")
    if not isinstance(sender_id, int) or sender_id not in allowed_users:
        return None

    text = str(message.get("text") or message.get("caption") or "").strip()
    if not text:
        return None

    if text.startswith("/start") or text.startswith("/help"):
        return (
            "ScrollVault Bot ready.\n"
            "- Forward or paste any Instagram Reel, carousel, or X/Twitter URL "
            "(optional #tags @Collection | note).\n"
            "- /search <query> — search your Obsidian ScrollVault.\n"
            "- /status — show vault & queue counts."
        )

    if text.startswith("/status"):
        queue = QueueStore(config.queue_path)
        counts: dict[str, int] = {"pending": 0, "done": 0, "failed": 0, "unavailable": 0}
        for item in queue.load():
            counts[item.status] = counts.get(item.status, 0) + 1
        stats = SearchIndex(config.index_db_path).stats()
        return (
            f"ScrollVault ({config.vault_path.name})\n"
            f"Indexed: {stats['total']} (embedded: {stats['embedded']})\n"
            f"Queue: pending={counts['pending']} done={counts['done']} "
            f"failed={counts['failed']} unavailable={counts['unavailable']}"
        )

    if text.startswith("/search"):
        query = text[len("/search") :].strip()
        if not query:
            return "Usage: /search <keywords or concept>"
        index = SearchIndex(config.index_db_path)
        hits = index.search(query, limit=3)
        if not hits and index.has_embeddings(config.embedding_model):
            try:
                from scrollvault.core.embeddings import get_embedder

                embedder = get_embedder(config, required=False)
                if embedder is not None:
                    qvec = embedder.embed_query(query)
                    hits = index.search(
                        query,
                        limit=3,
                        query_vector=qvec,
                        mode="hybrid",
                        embedding_model=embedder.model,
                    )
            except Exception:
                pass
        if not hits:
            return f"No matching notes for: {query}"
        lines = []
        for h in hits:
            lines.append(f"[{h.signal_score}/5] {h.title} ({h.domain})\n  {h.tldr[:140]}\n  ID: {h.id}")
        return "\n\n".join(lines)

    # Otherwise extract URLs line by line (supports forwarding multi-line messages with notes)
    entries = []
    for line in text.splitlines():
        parsed = parse_inbox_line(line)
        if parsed is not None:
            entries.append(parsed)
    if not entries:
        parsed_whole = parse_inbox_line(text.replace("\n", " "))
        if parsed_whole is not None:
            entries.append(parsed_whole)

    if not entries:
        return "Send an Instagram/X/video URL to save it, or use /search <query> or /status."

    replies: list[str] = []
    for entry in entries[:5]:
        try:
            res = add_and_process(
                entry.url,
                config,
                collections=entry.collections,
                tags=entry.tags,
                user_note=entry.note,
                cookies_browser=cookies_browser,
                analyzer=analyzer,
                queue_only=queue_only,
            )
            status = res["status"]
            if status == "queued":
                replies.append(f"Queued: {res['item']['id']} ({entry.url})")
            elif status == "already_processed":
                replies.append(f"Already in vault: {res['item']['id']} -> {res['note_path']}")
            else:
                note = res["note"]
                replies.append(
                    f"Saved [{note['signal_score']}/5] {note['title']}\n"
                    f"Domain: {note['domain']} | ID: {note['id']}\n"
                    f"{note['tldr']}"
                )
        except Exception as exc:
            replies.append(f"Failed ({entry.url}): {str(exc)[:180]}")

    return "\n\n".join(replies)


def run_telegram_bot(
    config: ScrollVaultConfig,
    *,
    token: str | None = None,
    allowed_users_raw: str | None = None,
    analyzer: Analyzer | None = None,
    cookies_browser: str = "",
    queue_only: bool = False,
    poll_timeout: int = 25,
) -> None:
    """Run private Telegram long-polling bot until interrupted (Ctrl+C)."""
    bot_token = (token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not bot_token:
        raise RuntimeError(
            "Missing TELEGRAM_BOT_TOKEN environment variable (create a bot via @BotFather)."
        )

    allowed = parse_allowed_users(
        allowed_users_raw if allowed_users_raw is not None else config.telegram_allowed_users
    )
    if not allowed:
        raise RuntimeError(
            "Refusing to start public bot without an allowlist. Set TELEGRAM_ALLOWED_USERS "
            "(comma-separated numeric Telegram user IDs) or telegram_allowed_users in .scrollvault/config.toml."
        )

    offset = 0
    print(
        f"ScrollVault Telegram bot polling for {len(allowed)} allowed user(s) -> {config.vault_path}",
        flush=True,
    )
    while True:
        try:
            data = _tg_call(
                bot_token,
                "getUpdates",
                {"offset": offset, "timeout": poll_timeout, "allowed_updates": ["message"]},
                timeout=poll_timeout + 10,
            )
            for update in data.get("result") or []:
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                msg = update.get("message")
                if not isinstance(msg, dict):
                    continue
                chat_id = (msg.get("chat") or {}).get("id")
                if chat_id is None:
                    continue
                reply = handle_telegram_message(
                    msg,
                    config,
                    allowed_users=allowed,
                    analyzer=analyzer,
                    cookies_browser=cookies_browser,
                    queue_only=queue_only,
                )
                if reply:
                    _tg_call(
                        bot_token,
                        "sendMessage",
                        {"chat_id": chat_id, "text": reply[:4000]},
                        timeout=15,
                    )
        except KeyboardInterrupt:
            print("Stopping ScrollVault Telegram bot.", flush=True)
            return
        except Exception as exc:
            print(f"Telegram poll error (retrying in 5s): {exc}", flush=True)
            time.sleep(5)
