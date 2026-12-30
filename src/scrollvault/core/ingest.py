"""Ingestion, URL canonicalization, Instagram export parsing, and persistent queue."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from scrollvault.models import Platform, QueueItem, QueueStatus, utc_now_iso

_IG_PATH_RE = re.compile(r"^/(?:reels?|p|tv)/([A-Za-z0-9_-]+)", re.IGNORECASE)
_X_STATUS_RE = re.compile(r"^/([A-Za-z0-9_]+)/status/(\d+)", re.IGNORECASE)
_YT_SHORTS_RE = re.compile(r"^/shorts/([A-Za-z0-9_-]{6,})", re.IGNORECASE)
_YT_LIVE_RE = re.compile(r"^/live/([A-Za-z0-9_-]{6,})", re.IGNORECASE)
_TIKTOK_RE = re.compile(r"^/@[^/]+/video/(\d+)", re.IGNORECASE)
_REDDIT_POST_RE = re.compile(r"^/r/([^/]+)/comments/([A-Za-z0-9]+)", re.IGNORECASE)
_REDDIT_SHORT_RE = re.compile(r"^/comments/([A-Za-z0-9]+)", re.IGNORECASE)


def normalize_tag(value: str) -> str:
    """Normalize a tag or collection label into a clean Obsidian-friendly slug."""
    cleaned = value.strip().lower().lstrip("#")
    cleaned = re.sub(r"[^a-z0-9/_-]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-/")
    return cleaned


def merge_unique(existing: list[str], incoming: list[str]) -> list[str]:
    """Merge string lists preserving order and case-insensitive uniqueness."""
    seen: set[str] = set()
    result: list[str] = []
    for item in [*existing, *incoming]:
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def canonicalize_source(raw_source: str) -> tuple[str, str, Platform]:
    """Return (canonical_id, canonical_url_or_path, platform) for a URL or local path."""
    candidate = raw_source.strip()
    if not candidate:
        raise ValueError("Source URL or path cannot be empty.")

    # Check if this is an existing local file/directory or explicit local path
    local_path = Path(candidate).expanduser()
    if (
        not re.match(r"^https?://", candidate, re.IGNORECASE)
        and (local_path.exists() or candidate.startswith(("/", "./", "../", "~")))
    ):
        resolved = str(local_path.resolve())
        digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
        return f"local_{digest}", resolved, "local"

    if not re.match(r"^https?://", candidate, re.IGNORECASE):
        candidate = f"https://{candidate}"

    parsed = urlparse(candidate)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    path = parsed.path.rstrip("/")

    # Instagram Reels, Posts/Carousels, TV
    if host in {"instagram.com", "instagr.am"}:
        match = _IG_PATH_RE.match(path)
        if match:
            code = match.group(1)
            segment = path.split("/")[1].lower()
            canonical_segment = "p" if segment == "p" else "reel"
            return (
                f"ig_{code}",
                f"https://www.instagram.com/{canonical_segment}/{code}/",
                "instagram",
            )
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
        return f"ig_{digest}", candidate, "instagram"

    # X / Twitter
    if host in {"x.com", "twitter.com", "vxtwitter.com", "fxtwitter.com"}:
        match = _X_STATUS_RE.match(path)
        if match:
            user, status_id = match.group(1), match.group(2)
            return f"x_{status_id}", f"https://x.com/{user}/status/{status_id}", "x"
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
        return f"x_{digest}", candidate, "x"

    # YouTube Shorts / Live / Watch
    if host in {"youtube.com", "youtu.be"}:
        if host == "youtu.be" and path.lstrip("/"):
            vid = path.lstrip("/").split("/")[0]
            return f"yt_{vid}", f"https://www.youtube.com/watch?v={vid}", "youtube"
        shorts = _YT_SHORTS_RE.match(path)
        if shorts:
            vid = shorts.group(1)
            return f"yt_{vid}", f"https://www.youtube.com/shorts/{vid}", "youtube"
        live = _YT_LIVE_RE.match(path)
        if live:
            vid = live.group(1)
            return f"yt_{vid}", f"https://www.youtube.com/watch?v={vid}", "youtube"
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            vid = qs["v"][0]
            return f"yt_{vid}", f"https://www.youtube.com/watch?v={vid}", "youtube"

    # Reddit posts / threads
    if host in {"reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com", "redd.it"}:
        if host == "redd.it" and path.lstrip("/"):
            post_id = path.lstrip("/").split("/")[0]
            return f"rd_{post_id}", f"https://www.reddit.com/comments/{post_id}/", "reddit"
        match = _REDDIT_POST_RE.match(path)
        if match:
            sub, post_id = match.group(1), match.group(2)
            return f"rd_{post_id}", f"https://www.reddit.com/r/{sub}/comments/{post_id}/", "reddit"
        short = _REDDIT_SHORT_RE.match(path)
        if short:
            post_id = short.group(1)
            return f"rd_{post_id}", f"https://www.reddit.com/comments/{post_id}/", "reddit"
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
        return f"rd_{digest}", candidate, "reddit"

    # TikTok
    if host.endswith("tiktok.com"):
        match = _TIKTOK_RE.match(path)
        if match:
            vid = match.group(1)
            return f"tt_{vid}", f"https://{parsed.netloc}{path}", "tiktok"
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
        return f"tt_{digest}", candidate, "tiktok"

    # Generic web URL (strip tracking query params)
    clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if parsed.query:
        qs = {
            k: v
            for k, v in parse_qs(parsed.query).items()
            if not k.lower().startswith(("utm_", "igsh", "fbclid", "si", "s", "t"))
        }
        if qs:
            query_str = "&".join(f"{k}={vals[0]}" for k, vals in sorted(qs.items()))
            clean_url = f"{clean_url}?{query_str}"
    digest = hashlib.sha256(clean_url.encode("utf-8")).hexdigest()[:12]
    return f"web_{digest}", clean_url, "web"


@dataclass
class ImportedRecord:
    """A parsed record from a URL text file, Instagram export, or JSON bookmark dump."""

    url: str
    collections: list[str]
    tags: list[str]
    saved_at: str = ""
    creator_hint: str = ""


def _timestamp_to_iso(ts: Any) -> str:
    try:
        val = int(ts)
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def parse_instagram_export(data: Any) -> list[ImportedRecord]:
    """Parse Meta's saved_collections.json or saved_posts.json export payload."""
    records: list[ImportedRecord] = []

    if isinstance(data, dict) and "saved_saved_collections" in data:
        current_collection = ""
        for entry in data.get("saved_saved_collections", []):
            if not isinstance(entry, dict):
                continue
            smap = entry.get("string_map_data") or {}
            name_field = smap.get("Name") if isinstance(smap, dict) else None

            # Collection header marker: title == "Collection" OR Name has value without href
            if entry.get("title") == "Collection" or (
                isinstance(name_field, dict)
                and name_field.get("value")
                and not name_field.get("href")
            ):
                if isinstance(name_field, dict) and name_field.get("value"):
                    current_collection = str(name_field["value"]).strip()
                continue

            # Saved item inside the current collection
            href = ""
            creator = ""
            saved_at = ""
            if isinstance(name_field, dict):
                href = str(name_field.get("href", "")).strip()
                creator = str(name_field.get("value", "")).strip()
            if not href and isinstance(smap, dict):
                for val in smap.values():
                    if isinstance(val, dict) and val.get("href"):
                        href = str(val["href"]).strip()
                        saved_at = saved_at or _timestamp_to_iso(val.get("timestamp"))
                        break
            if isinstance(smap, dict):
                for key in ("Added Time", "Saved on", "Creation Time"):
                    field = smap.get(key)
                    if isinstance(field, dict) and field.get("timestamp"):
                        saved_at = _timestamp_to_iso(field.get("timestamp"))
                        break

            if href:
                collections = [current_collection] if current_collection else []
                records.append(
                    ImportedRecord(
                        url=href,
                        collections=collections,
                        tags=[],
                        saved_at=saved_at,
                        creator_hint=creator,
                    )
                )
        return records

    if isinstance(data, dict) and "saved_saved_media" in data:
        for entry in data.get("saved_saved_media", []):
            if not isinstance(entry, dict):
                continue
            creator = str(entry.get("title", "")).strip()
            smap = entry.get("string_map_data") or {}
            saved_on = smap.get("Saved on") if isinstance(smap, dict) else None
            href = ""
            saved_at = ""
            if isinstance(saved_on, dict):
                href = str(saved_on.get("href", "")).strip()
                saved_at = _timestamp_to_iso(saved_on.get("timestamp"))
            if href:
                records.append(
                    ImportedRecord(
                        url=href,
                        collections=[],
                        tags=[],
                        saved_at=saved_at,
                        creator_hint=creator,
                    )
                )
        return records

    # Generic JSON list of strings or dicts ({url/href, collections, tags})
    items = data if isinstance(data, list) else data.get("items", []) if isinstance(data, dict) else []
    for entry in items:
        if isinstance(entry, str) and entry.strip():
            records.append(ImportedRecord(url=entry.strip(), collections=[], tags=[]))
        elif isinstance(entry, dict):
            url = str(entry.get("url") or entry.get("href") or entry.get("source_url") or "").strip()
            if not url:
                continue
            raw_cols = entry.get("collections") or (
                [entry["collection"]] if entry.get("collection") else []
            )
            raw_tags = entry.get("tags") or []
            records.append(
                ImportedRecord(
                    url=url,
                    collections=[str(c).strip() for c in raw_cols if str(c).strip()],
                    tags=[str(t).strip() for t in raw_tags if str(t).strip()],
                    saved_at=str(entry.get("saved_at", "")),
                    creator_hint=str(entry.get("creator", "")),
                )
            )
    return records


def parse_import_file(path: Path) -> list[ImportedRecord]:
    """Parse a JSON export (Instagram/bookmarks) or newline-delimited URL text file."""
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if path.suffix.lower() == ".json" or stripped.startswith(("{", "[")):
        data = json.loads(text)
        return parse_instagram_export(data)

    records: list[ImportedRecord] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Support optional inline `# comment` separated by whitespace
        url = line.split()[0]
        records.append(ImportedRecord(url=url, collections=[], tags=[]))
    return records


def filter_records_by_collections(
    records: list[ImportedRecord],
    allowed_collections: list[str] | None,
) -> list[ImportedRecord]:
    """Filter imported records by case-insensitive collection match."""
    if not allowed_collections:
        return records
    targets = {c.strip().lower() for c in allowed_collections if c.strip()}
    if not targets:
        return records
    filtered: list[ImportedRecord] = []
    for rec in records:
        rec_cols = {c.strip().lower() for c in rec.collections}
        if rec_cols & targets or any(t in col for t in targets for col in rec_cols):
            filtered.append(rec)
    return filtered


class QueueStore:
    """Atomic JSON-backed ingestion queue stored at .scrollvault/queue.json."""

    def __init__(self, queue_path: Path) -> None:
        self.queue_path = queue_path

    def load(self) -> list[QueueItem]:
        if not self.queue_path.is_file():
            return []
        raw = json.loads(self.queue_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        return [QueueItem.from_dict(item) for item in raw]

    def save(self, items: list[QueueItem]) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.queue_path.with_suffix(".json.tmp")
        payload = json.dumps([item.to_dict() for item in items], indent=2) + "\n"
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.queue_path)

    def get(self, item_id: str) -> QueueItem | None:
        for item in self.load():
            if item.id == item_id:
                return item
        return None

    def enqueue(
        self,
        raw_source: str,
        *,
        collections: list[str] | None = None,
        tags: list[str] | None = None,
        user_note: str = "",
        saved_at: str = "",
        force_requeue: bool = False,
    ) -> tuple[QueueItem, bool]:
        """Add or merge an item into the queue. Returns (item, is_new)."""
        item_id, canonical_url, platform = canonicalize_source(raw_source)
        clean_tags = [normalize_tag(t) for t in (tags or []) if normalize_tag(t)]
        clean_cols = [c.strip() for c in (collections or []) if c.strip()]

        items = self.load()
        for existing in items:
            if existing.id == item_id:
                existing.collections = merge_unique(existing.collections, clean_cols)
                existing.tags = merge_unique(existing.tags, clean_tags)
                if user_note:
                    existing.user_note = user_note
                if saved_at and not existing.saved_at:
                    existing.saved_at = saved_at
                if force_requeue:
                    existing.status = "pending"
                    existing.last_error = ""
                existing.updated_at = utc_now_iso()
                self.save(items)
                return existing, False

        new_item = QueueItem(
            id=item_id,
            source_url=canonical_url,
            platform=platform,
            status="pending",
            collections=merge_unique([], clean_cols),
            tags=merge_unique([], clean_tags),
            user_note=user_note,
            saved_at=saved_at,
        )
        items.append(new_item)
        self.save(items)
        return new_item, True

    def import_records(
        self,
        records: list[ImportedRecord],
        *,
        extra_collections: list[str] | None = None,
        extra_tags: list[str] | None = None,
        limit: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Bulk-enqueue parsed records with deduplication."""
        selected = records[:limit] if limit is not None else records
        existing_items = self.load()
        by_id: dict[str, QueueItem] = {item.id: item for item in existing_items}

        added: list[QueueItem] = []
        merged: list[QueueItem] = []
        skipped = 0

        for rec in selected:
            try:
                item_id, canonical_url, platform = canonicalize_source(rec.url)
            except ValueError:
                skipped += 1
                continue

            cols = merge_unique(rec.collections, extra_collections or [])
            tags = [
                normalize_tag(t)
                for t in merge_unique(rec.tags, extra_tags or [])
                if normalize_tag(t)
            ]

            if item_id in by_id:
                existing = by_id[item_id]
                existing.collections = merge_unique(existing.collections, cols)
                existing.tags = merge_unique(existing.tags, tags)
                if rec.saved_at and not existing.saved_at:
                    existing.saved_at = rec.saved_at
                existing.updated_at = utc_now_iso()
                merged.append(existing)
            else:
                new_item = QueueItem(
                    id=item_id,
                    source_url=canonical_url,
                    platform=platform,
                    status="pending",
                    collections=cols,
                    tags=tags,
                    saved_at=rec.saved_at,
                )
                by_id[item_id] = new_item
                existing_items.append(new_item)
                added.append(new_item)

        if not dry_run:
            self.save(existing_items)

        return {
            "total_input": len(selected),
            "added": len(added),
            "merged": len(merged),
            "skipped": skipped,
            "dry_run": dry_run,
            "items": [item.to_dict() for item in added],
        }

    def update_status(
        self,
        item_id: str,
        status: QueueStatus,
        *,
        note_path: str = "",
        error: str = "",
        increment_attempts: bool = False,
    ) -> QueueItem | None:
        items = self.load()
        target: QueueItem | None = None
        for item in items:
            if item.id == item_id:
                item.status = status
                if note_path:
                    item.note_path = note_path
                item.last_error = error
                if increment_attempts:
                    item.attempts += 1
                item.updated_at = utc_now_iso()
                target = item
                break
        if target is not None:
            self.save(items)
        return target

    def list_items(self, status: QueueStatus | None = None) -> list[QueueItem]:
        items = self.load()
        if status is None:
            return items
        return [item for item in items if item.status == status]
