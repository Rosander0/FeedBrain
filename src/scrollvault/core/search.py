"""Fast local SQLite FTS5 search index stored at .scrollvault/index.db (stdlib-only)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from scrollvault.models import FeedNote, SearchHit

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    platform TEXT NOT NULL,
    media_type TEXT NOT NULL,
    creator TEXT NOT NULL,
    domain TEXT NOT NULL,
    signal_score INTEGER NOT NULL,
    watched_at TEXT NOT NULL,
    analyzer TEXT NOT NULL,
    note_path TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    collections_json TEXT NOT NULL,
    tldr TEXT NOT NULL,
    when_to_use_text TEXT NOT NULL,
    playbook_text TEXT NOT NULL,
    code_text TEXT NOT NULL,
    tools_text TEXT NOT NULL,
    visual_notes_text TEXT NOT NULL,
    my_notes TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    id UNINDEXED,
    title,
    domain,
    tags,
    collections,
    tldr,
    when_to_use,
    playbook,
    code,
    tools,
    visual_notes,
    my_notes,
    tokenize='porter unicode61'
);
"""

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def build_fts_query(raw_query: str) -> str:
    """Convert arbitrary user/agent search text into a safe FTS5 prefix query."""
    tokens = _TOKEN_RE.findall(raw_query.strip())
    if not tokens:
        return ""
    parts: list[str] = []
    for idx, tok in enumerate(tokens):
        if tok == "OR" and parts and parts[-1] != "OR" and idx + 1 < len(tokens):
            parts.append("OR")
        else:
            parts.append(f'"{tok}"*')
    return " ".join(parts)


class SearchIndex:
    """SQLite FTS5 index derived from canonical Obsidian Markdown notes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA_SQL)
        return conn

    def _upsert_in_conn(self, conn: sqlite3.Connection, note: FeedNote) -> None:
        when_text = "\n".join(note.when_to_use)
        playbook_text = "\n".join(note.playbook)
        code_text = "\n".join(
            f"{s.description}\n{s.code}".strip() for s in note.code_snippets
        )
        tools_text = "\n".join(note.tools_and_links)
        visual_text = "\n".join(note.visual_notes)
        tags_text = " ".join(note.tags)
        collections_text = " ".join(note.collections)

        conn.execute(
            """
            INSERT INTO items (
                id, title, source, platform, media_type, creator, domain,
                signal_score, watched_at, analyzer, note_path, tags_json,
                collections_json, tldr, when_to_use_text, playbook_text,
                code_text, tools_text, visual_notes_text, my_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title,
                source=excluded.source,
                platform=excluded.platform,
                media_type=excluded.media_type,
                creator=excluded.creator,
                domain=excluded.domain,
                signal_score=excluded.signal_score,
                watched_at=excluded.watched_at,
                analyzer=excluded.analyzer,
                note_path=excluded.note_path,
                tags_json=excluded.tags_json,
                collections_json=excluded.collections_json,
                tldr=excluded.tldr,
                when_to_use_text=excluded.when_to_use_text,
                playbook_text=excluded.playbook_text,
                code_text=excluded.code_text,
                tools_text=excluded.tools_text,
                visual_notes_text=excluded.visual_notes_text,
                my_notes=excluded.my_notes
            """,
            (
                note.id,
                note.title,
                note.source,
                note.platform,
                note.media_type,
                note.creator,
                note.domain,
                note.signal_score,
                note.watched_at,
                note.analyzer,
                note.note_path,
                json.dumps(note.tags),
                json.dumps(note.collections),
                note.tldr,
                when_text,
                playbook_text,
                code_text,
                tools_text,
                visual_text,
                note.my_notes,
            ),
        )
        conn.execute("DELETE FROM items_fts WHERE id = ?", (note.id,))
        conn.execute(
            """
            INSERT INTO items_fts (
                id, title, domain, tags, collections, tldr, when_to_use,
                playbook, code, tools, visual_notes, my_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                note.id,
                note.title,
                note.domain,
                tags_text,
                collections_text,
                note.tldr,
                when_text,
                playbook_text,
                code_text,
                tools_text,
                visual_text,
                note.my_notes,
            ),
        )

    def upsert_note(self, note: FeedNote) -> None:
        """Insert or update a single FeedNote in the SQLite FTS5 index."""
        with self._connect() as conn:
            self._upsert_in_conn(conn, note)

    def rebuild(self, notes: list[FeedNote]) -> int:
        """Rebuild the entire FTS5 database cleanly in one transaction."""
        with self._connect() as conn:
            conn.execute("DELETE FROM items")
            conn.execute("DELETE FROM items_fts")
            for note in notes:
                self._upsert_in_conn(conn, note)
        return len(notes)

    def get_by_id(self, item_id: str) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                return None
            return dict(row)

    def search(
        self,
        query: str = "",
        *,
        domain: str | None = None,
        tag: str | None = None,
        collection: str | None = None,
        media_type: str | None = None,
        platform: str | None = None,
        min_score: int = 1,
        limit: int = 10,
    ) -> list[SearchHit]:
        """Search indexed notes with BM25 ranking and optional metadata filters."""
        if not self.db_path.is_file():
            return []

        fts_query = build_fts_query(query)
        where_clauses: list[str] = ["i.signal_score >= ?"]
        params: list[Any] = [min_score]

        if domain:
            where_clauses.append("LOWER(i.domain) = LOWER(?)")
            params.append(domain.strip())
        if media_type:
            where_clauses.append("LOWER(i.media_type) = LOWER(?)")
            params.append(media_type.strip())
        if platform:
            where_clauses.append("LOWER(i.platform) = LOWER(?)")
            params.append(platform.strip())
        if tag:
            where_clauses.append("LOWER(i.tags_json) LIKE ?")
            params.append(f'%"{tag.strip().lower()}"%')
        if collection:
            where_clauses.append("LOWER(i.collections_json) LIKE ?")
            params.append(f'%"{collection.strip().lower()}"%')

        where_sql = " AND ".join(where_clauses)

        with self._connect() as conn:
            if fts_query:
                sql = f"""
                    SELECT
                        i.*,
                        bm25(items_fts, 10.0, 5.0, 4.0, 3.0, 6.0, 5.0, 4.0, 3.0, 3.0, 2.0, 4.0) AS rank_score,
                        snippet(items_fts, -1, '[', ']', '...', 18) AS match_snippet
                    FROM items_fts
                    JOIN items i ON i.id = items_fts.id
                    WHERE items_fts MATCH ? AND {where_sql}
                    ORDER BY rank_score ASC, i.signal_score DESC, i.watched_at DESC
                    LIMIT ?
                """
                rows = conn.execute(sql, [fts_query, *params, limit]).fetchall()
            else:
                sql = f"""
                    SELECT
                        i.*,
                        0.0 AS rank_score,
                        i.tldr AS match_snippet
                    FROM items i
                    WHERE {where_sql}
                    ORDER BY i.signal_score DESC, i.watched_at DESC
                    LIMIT ?
                """
                rows = conn.execute(sql, [*params, limit]).fetchall()

        hits: list[SearchHit] = []
        for row in rows:
            hits.append(
                SearchHit(
                    id=row["id"],
                    title=row["title"],
                    domain=row["domain"],
                    media_type=row["media_type"],
                    platform=row["platform"],
                    creator=row["creator"],
                    signal_score=int(row["signal_score"]),
                    tags=json.loads(row["tags_json"]),
                    collections=json.loads(row["collections_json"]),
                    tldr=row["tldr"],
                    when_to_use=row["when_to_use_text"],
                    note_path=row["note_path"],
                    source=row["source"],
                    score=float(row["rank_score"]),
                    snippet=str(row["match_snippet"] or row["tldr"]),
                )
            )
        return hits

    def stats(self) -> dict[str, Any]:
        """Return summary counts by domain and media_type."""
        if not self.db_path.is_file():
            return {"total": 0, "domains": {}, "media_types": {}}
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            domains = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT domain, COUNT(*) FROM items GROUP BY domain ORDER BY COUNT(*) DESC"
                ).fetchall()
            }
            media_types = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT media_type, COUNT(*) FROM items GROUP BY media_type ORDER BY COUNT(*) DESC"
                ).fetchall()
            }
        return {"total": int(total), "domains": domains, "media_types": media_types}
