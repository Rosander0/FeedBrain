"""Tests for watched inbox.txt capture and private Telegram bot message handling."""

from __future__ import annotations

from pathlib import Path

from scrollvault.config import init_vault
from scrollvault.core.analyzer import StubAnalyzer
from scrollvault.core.inbox import drain_inbox_file, parse_inbox_line
from scrollvault.interfaces.telegram_bot import handle_telegram_message, parse_allowed_users


def test_parse_inbox_line_extracts_url_tags_collections_and_note() -> None:
    assert parse_inbox_line("# comment https://example.com") is None
    assert parse_inbox_line("   ") is None

    entry = parse_inbox_line(
        "https://www.instagram.com/reel/ABC123/ #frontend #css @UI_Polish | Use for pricing cards"
    )
    assert entry is not None
    assert entry.url == "https://www.instagram.com/reel/ABC123/"
    assert entry.tags == ["frontend", "css"]
    assert entry.collections == ["UI Polish"]
    assert entry.note == "Use for pricing cards"


def test_drain_inbox_file_queues_and_marks_processed_idempotently(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    inbox = config.inbox_path
    inbox.write_text(
        "# My Inbox\n"
        "https://www.instagram.com/reel/R1/ #frontend | Save for hero\n"
        "https://x.com/dev/status/999 #ai\n",
        encoding="utf-8",
    )

    res1 = drain_inbox_file(config, process=False)
    assert res1["found"] == 2
    assert res1["queued"] == 2
    assert res1["failed"] == 0

    content = inbox.read_text(encoding="utf-8")
    assert "# [queued ig_R1]" in content
    assert "# [queued x_999]" in content

    # Second drain should find 0 new lines
    res2 = drain_inbox_file(config, process=False)
    assert res2["found"] == 0


def test_telegram_bot_enforces_allowlist_and_handles_commands(tmp_path: Path) -> None:
    config = init_vault(tmp_path / "vault", set_global_default=False)
    allowed = parse_allowed_users("11111, 22222")
    assert allowed == {11111, 22222}

    # Unauthorized sender must be silently ignored
    unauth = {"from": {"id": 99999}, "text": "https://www.instagram.com/reel/X1/"}
    assert handle_telegram_message(unauth, config, allowed_users=allowed, queue_only=True) is None

    # Authorized URL capture (queue_only)
    msg_url = {
        "from": {"id": 11111},
        "text": "https://www.instagram.com/reel/TG01/ #css | Hover effect",
    }
    reply = handle_telegram_message(
        msg_url, config, allowed_users=allowed, analyzer=StubAnalyzer(), queue_only=True
    )
    assert reply is not None
    assert "Queued: ig_TG01" in reply

    # Authorized /status command
    status_reply = handle_telegram_message(
        {"from": {"id": 22222}, "text": "/status"}, config, allowed_users=allowed
    )
    assert status_reply is not None
    assert "pending=1" in status_reply
