"""Watched inbox.txt capture pipeline for zero-friction mobile/desktop URL drops."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.analyzer import Analyzer
from scrollvault.core.ingest import normalize_tag
from scrollvault.core.pipeline import add_and_process

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9/_-]+)")
_COL_RE = re.compile(r"(?:^|\s)@([A-Za-z0-9/_-]+)")

INBOX_HEADER = """\
# ScrollVault Capture Inbox
# Paste one Instagram Reel, Carousel, X/Twitter, or video URL per line (from phone, Obsidian Mobile, or Drive).
# Optional inline syntax: https://... #tag1 #tag2 @Collection | Personal note saved under ## My Notes
# Run `scrollvault inbox` (or `scrollvault inbox --watch`) to ingest new lines automatically.
"""


@dataclass
class InboxEntry:
    """A parsed capture line from inbox.txt."""

    url: str
    tags: list[str] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)
    note: str = ""
    raw_line: str = ""


def parse_inbox_line(raw_line: str) -> InboxEntry | None:
    """Parse a single non-comment inbox.txt line into an InboxEntry, or None if ignored."""
    stripped = raw_line.strip()
    if not stripped or stripped.startswith("#"):
        return None

    url_match = _URL_RE.search(stripped)
    if not url_match:
        return None

    url = url_match.group(0).rstrip(".,);]>")
    remainder = (stripped[: url_match.start()] + " " + stripped[url_match.end() :]).strip()

    note = ""
    if "|" in remainder:
        meta_part, note_part = remainder.split("|", 1)
        note = note_part.strip()
    else:
        meta_part = remainder

    tags = [normalize_tag(m) for m in _TAG_RE.findall(meta_part) if normalize_tag(m)]
    collections = [m.replace("-", " ").replace("_", " ").strip() for m in _COL_RE.findall(meta_part)]
    collections = [c for c in collections if c]

    # Any remaining plain text outside #tags/@collections becomes a note if no `|` was used
    if not note:
        leftover = _TAG_RE.sub("", meta_part)
        leftover = _COL_RE.sub("", leftover).strip(" -—:")
        if leftover:
            note = leftover

    return InboxEntry(
        url=url,
        tags=tags,
        collections=collections,
        note=note,
        raw_line=raw_line,
    )


def ensure_inbox_file(inbox_path: Path) -> Path:
    """Create a starter inbox.txt with usage comments if it does not yet exist."""
    inbox_path.parent.mkdir(parents=True, exist_ok=True)
    if not inbox_path.exists():
        inbox_path.write_text(INBOX_HEADER + "\n", encoding="utf-8")
    return inbox_path


def drain_inbox_file(
    config: ScrollVaultConfig,
    *,
    inbox_path: Path | None = None,
    process: bool = True,
    analyzer: Analyzer | None = None,
    cookies_browser: str = "",
) -> dict[str, Any]:
    """Ingest all active URL lines in inbox.txt and mark processed lines as commented."""
    config.ensure_dirs()
    target = ensure_inbox_file(inbox_path or config.inbox_path)
    original_lines = target.read_text(encoding="utf-8").splitlines()

    new_lines: list[str] = []
    processed: list[dict[str, Any]] = []
    queued: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    changed = False

    for line in original_lines:
        entry = parse_inbox_line(line)
        if entry is None:
            new_lines.append(line)
            continue

        changed = True
        try:
            res = add_and_process(
                entry.url,
                config,
                collections=entry.collections,
                tags=entry.tags,
                user_note=entry.note,
                cookies_browser=cookies_browser,
                analyzer=analyzer,
                queue_only=not process,
            )
            status = res["status"]
            if status == "queued":
                item_id = res["item"]["id"]
                queued.append({"id": item_id, "url": entry.url})
                new_lines.append(f"# [queued {item_id}] {line.strip()}")
            elif status == "already_processed":
                item_id = res["item"]["id"]
                processed.append({"id": item_id, "status": "already_processed", "url": entry.url})
                new_lines.append(f"# [exists {item_id}] {line.strip()}")
            else:
                note = res["note"]
                processed.append(
                    {"id": note["id"], "title": note["title"], "note_path": note["note_path"]}
                )
                new_lines.append(f"# [done {note['id']}] {line.strip()}")
        except Exception as exc:
            err_msg = str(exc).splitlines()[0][:140]
            failed.append({"url": entry.url, "error": err_msg})
            new_lines.append(f"# [failed: {err_msg}] {line.strip()}")

    if changed:
        target.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")

    return {
        "inbox_path": str(target),
        "found": len(processed) + len(queued) + len(failed),
        "processed": len(processed),
        "queued": len(queued),
        "failed": len(failed),
        "results": {
            "processed": processed,
            "queued": queued,
            "failed": failed,
        },
    }


def watch_inbox(
    config: ScrollVaultConfig,
    *,
    inbox_path: Path | None = None,
    interval: float = 15.0,
    process: bool = True,
    analyzer: Analyzer | None = None,
    cookies_browser: str = "",
    on_batch: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Poll inbox.txt for changes (works reliably on cloud-synced drives like Google Drive)."""
    target = ensure_inbox_file(inbox_path or config.inbox_path)
    last_sig: tuple[int, int] | None = None

    while True:
        stat = target.stat()
        sig = (stat.st_mtime_ns, stat.st_size)
        if sig != last_sig:
            summary = drain_inbox_file(
                config,
                inbox_path=target,
                process=process,
                analyzer=analyzer,
                cookies_browser=cookies_browser,
            )
            if summary["found"] > 0 and on_batch is not None:
                on_batch(summary)
            new_stat = target.stat()
            last_sig = (new_stat.st_mtime_ns, new_stat.st_size)
        time.sleep(max(1.0, interval))
