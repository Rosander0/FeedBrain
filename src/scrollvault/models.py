"""Canonical data models for ScrollVault."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

Platform = Literal["instagram", "x", "youtube", "tiktok", "reddit", "local", "web"]
MediaType = Literal[
    "reel",
    "slideshow_reel",
    "carousel",
    "image",
    "x_video",
    "x_thread",
    "youtube_video",
    "reddit_post",
    "article",
    "video",
]
QueueStatus = Literal["pending", "done", "failed", "unavailable"]


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_iso() -> str:
    """Return current UTC date in YYYY-MM-DD format."""
    return datetime.now(timezone.utc).date().isoformat()


@dataclass
class QueueItem:
    """An ingested URL or local media path waiting for or finished with analysis."""

    id: str
    source_url: str
    platform: Platform
    status: QueueStatus = "pending"
    collections: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    added_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    attempts: int = 0
    last_error: str = ""
    note_path: str = ""
    user_note: str = ""
    saved_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueueItem:
        return cls(
            id=str(data["id"]),
            source_url=str(data["source_url"]),
            platform=data.get("platform", "web"),
            status=data.get("status", "pending"),
            collections=list(data.get("collections", [])),
            tags=list(data.get("tags", [])),
            added_at=str(data.get("added_at", utc_now_iso())),
            updated_at=str(data.get("updated_at", utc_now_iso())),
            attempts=int(data.get("attempts", 0)),
            last_error=str(data.get("last_error", "")),
            note_path=str(data.get("note_path", "")),
            user_note=str(data.get("user_note", "")),
            saved_at=str(data.get("saved_at", "")),
        )


@dataclass
class MediaBundle:
    """Fetched media artifacts and metadata ready for multimodal analysis."""

    item_id: str
    source_url: str
    platform: Platform
    media_type: MediaType
    creator: str = ""
    caption: str = ""
    title_hint: str = ""
    duration_seconds: float | None = None
    video_path: Path | None = None
    image_paths: list[Path] = field(default_factory=list)
    thumbnail_path: Path | None = None
    collections: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    user_note: str = ""
    outbound_links: list[str] = field(default_factory=list)
    raw_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CodeSnippet:
    """A code block, prompt, or CLI command extracted from a reel or post."""

    language: str = "text"
    code: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "language": self.language,
            "code": self.code,
            "description": self.description,
        }


@dataclass
class FeedNote:
    """Canonical structured note written to the Obsidian vault and indexed for search."""

    id: str
    title: str
    source: str
    platform: Platform
    media_type: MediaType
    creator: str = ""
    collections: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    domain: str = "general"
    signal_score: int = 3
    watched_at: str = field(default_factory=today_iso)
    analyzer: str = "gemini-3.5-flash-lite"
    tldr: str = ""
    when_to_use: list[str] = field(default_factory=list)
    playbook: list[str] = field(default_factory=list)
    code_snippets: list[CodeSnippet] = field(default_factory=list)
    tools_and_links: list[str] = field(default_factory=list)
    visual_notes: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    my_notes: str = ""
    note_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data


@dataclass
class SearchHit:
    """A ranked search match returned from the SQLite FTS5 index."""

    id: str
    title: str
    domain: str
    media_type: str
    platform: str
    creator: str
    signal_score: int
    tags: list[str]
    collections: list[str]
    tldr: str
    when_to_use: str
    note_path: str
    source: str
    score: float
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
