"""Fast local SQLite FTS5 search index stored at .scrollvault/index.db (stdlib-only)."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from array import array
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

CREATE TABLE IF NOT EXISTS item_embeddings (
    id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    dims INTEGER NOT NULL,
    vector BLOB NOT NULL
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
        """Rebuild the entire FTS5 database cleanly in one transaction, preserving valid embeddings."""
        live_ids = {note.id for note in notes}
        with self._connect() as conn:
            conn.execute("DELETE FROM items")
            conn.execute("DELETE FROM items_fts")
            for note in notes:
                self._upsert_in_conn(conn, note)
            if live_ids:
                placeholders = ",".join("?" for _ in live_ids)
                conn.execute(
                    f"DELETE FROM item_embeddings WHERE id NOT IN ({placeholders})",
                    list(live_ids),
                )
            else:
                conn.execute("DELETE FROM item_embeddings")
        return len(notes)

    def upsert_embedding(
        self, item_id: str, model: str, text_hash: str, vector: list[float]
    ) -> None:
        """Store a normalized float32 embedding vector for a note inside index.db."""
        norm = math.sqrt(math.fsum(x * x for x in vector))
        normed = [x / norm for x in vector] if norm > 0.0 else list(vector)
        blob = array("f", normed).tobytes()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO item_embeddings (id, model, text_hash, dims, vector)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    model=excluded.model,
                    text_hash=excluded.text_hash,
                    dims=excluded.dims,
                    vector=excluded.vector
                """,
                (item_id, model, text_hash, len(normed), blob),
            )

    def get_embedding_hashes(self, model: str) -> dict[str, str]:
        """Return {item_id: text_hash} for embeddings already stored under `model`."""
        if not self.db_path.is_file():
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, text_hash FROM item_embeddings WHERE model = ?",
                (model,),
            ).fetchall()
            return {row["id"]: row["text_hash"] for row in rows}

    def has_embeddings(self, model: str | None = None) -> bool:
        """Return True if at least one semantic embedding is stored in index.db."""
        if not self.db_path.is_file():
            return False
        with self._connect() as conn:
            if model:
                row = conn.execute(
                    "SELECT 1 FROM item_embeddings WHERE model = ? LIMIT 1", (model,)
                ).fetchone()
            else:
                row = conn.execute("SELECT 1 FROM item_embeddings LIMIT 1").fetchone()
            return row is not None

    def get_by_id(self, item_id: str) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                return None
            return dict(row)

    def _row_to_hit(self, row: sqlite3.Row, *, score: float | None = None, snippet: str | None = None) -> SearchHit:
        return SearchHit(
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
            score=float(row["rank_score"]) if score is None else float(score),
            snippet=str(
                snippet if snippet is not None else (row["match_snippet"] or row["tldr"])
            ),
        )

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
        query_vector: list[float] | None = None,
        mode: str = "fts",
        embedding_model: str | None = None,
        min_similarity: float = 0.35,
    ) -> list[SearchHit]:
        """Search indexed notes with BM25 FTS5 and optional hybrid RRF / semantic vector ranking."""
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
            # Hybrid or semantic vector mode when a query vector is provided
            if query_vector and mode in {"hybrid", "semantic"}:
                q_norm = math.sqrt(math.fsum(x * x for x in query_vector))
                q_vec = [x / q_norm for x in query_vector] if q_norm > 0.0 else list(query_vector)
                q_dims = len(q_vec)

                # 1. FTS5 candidates (skipped in pure semantic mode or empty query)
                fts_ranks: dict[str, int] = {}
                fts_snippets: dict[str, str] = {}
                rows_by_id: dict[str, sqlite3.Row] = {}
                if mode == "hybrid" and fts_query:
                    fts_sql = f"""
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
                    for rank_idx, row in enumerate(
                        conn.execute(fts_sql, [fts_query, *params, max(limit * 4, 25)]).fetchall(),
                        start=1,
                    ):
                        rid = row["id"]
                        fts_ranks[rid] = rank_idx
                        fts_snippets[rid] = str(row["match_snippet"] or row["tldr"])
                        rows_by_id[rid] = row

                # 2. Vector cosine scan over filtered notes
                # ponytail: O(n) brute-force float32 scan over SQLite BLOBs — fast up to ~20k notes
                # (<25ms for 1k notes); upgrade to sqlite-vec ANN index if vaults exceed ~25k notes.
                vec_where = f"{where_sql} AND e.dims = ?"
                vec_params: list[Any] = [*params, q_dims]
                if embedding_model:
                    vec_where += " AND e.model = ?"
                    vec_params.append(embedding_model)
                vec_sql = f"""
                    SELECT i.*, e.vector AS emb_vector
                    FROM items i
                    JOIN item_embeddings e ON e.id = i.id
                    WHERE {vec_where}
                """
                scored_vecs: list[tuple[float, str, sqlite3.Row]] = []
                for row in conn.execute(vec_sql, vec_params).fetchall():
                    arr = array("f")
                    arr.frombytes(row["emb_vector"])
                    sim = float(math.fsum(a * b for a, b in zip(q_vec, arr)))
                    scored_vecs.append((sim, row["id"], row))
                scored_vecs.sort(key=lambda t: t[0], reverse=True)

                vec_ranks: dict[str, int] = {}
                vec_sims: dict[str, float] = {}
                for rank_idx, (sim, rid, row) in enumerate(scored_vecs[: max(limit * 4, 25)], start=1):
                    if sim < min_similarity and rid not in fts_ranks:
                        continue
                    vec_ranks[rid] = rank_idx
                    vec_sims[rid] = sim
                    rows_by_id.setdefault(rid, row)

                # 3. Fuse rankings (pure cosine for semantic mode, RRF k=60 for hybrid mode)
                fused: list[tuple[float, str]] = []
                for rid in rows_by_id:
                    if mode == "semantic":
                        if rid in vec_sims:
                            fused.append((vec_sims[rid], rid))
                    else:
                        rrf = 0.0
                        if rid in fts_ranks:
                            rrf += 0.5 / (60.0 + fts_ranks[rid])
                        if rid in vec_ranks:
                            rrf += 0.5 / (60.0 + vec_ranks[rid])
                        fused.append((rrf, rid))

                fused.sort(
                    key=lambda t: (t[0], int(rows_by_id[t[1]]["signal_score"])),
                    reverse=True,
                )
                return [
                    self._row_to_hit(
                        rows_by_id[rid],
                        score=round(score_val, 6),
                        snippet=fts_snippets.get(rid, rows_by_id[rid]["tldr"]),
                    )
                    for score_val, rid in fused[:limit]
                ]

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

        return [self._row_to_hit(row) for row in rows]

    def find_related(
        self,
        item_id: str,
        *,
        limit: int = 3,
        min_similarity: float = 0.82,
        duplicate_threshold: float = 0.93,
        embedding_model: str | None = None,
    ) -> list[dict[str, Any]]:
        """Find top-K semantically similar notes from item_embeddings (zero API calls)."""
        if not self.db_path.is_file() or limit <= 0:
            return []
        with self._connect() as conn:
            if embedding_model:
                src = conn.execute(
                    "SELECT model, dims, vector FROM item_embeddings WHERE id = ? AND model = ?",
                    (item_id, embedding_model),
                ).fetchone()
            else:
                src = conn.execute(
                    "SELECT model, dims, vector FROM item_embeddings WHERE id = ?",
                    (item_id,),
                ).fetchone()
            if src is None:
                return []

            src_vec = array("f")
            src_vec.frombytes(src["vector"])
            model = src["model"]
            dims = int(src["dims"])

            # ponytail: O(n) cosine scan per note — fast up to ~20k notes; upgrade to ANN if larger.
            rows = conn.execute(
                """
                SELECT i.id, i.title, i.note_path, e.vector AS emb_vector
                FROM item_embeddings e
                JOIN items i ON i.id = e.id
                WHERE e.id != ? AND e.model = ? AND e.dims = ?
                """,
                (item_id, model, dims),
            ).fetchall()

        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            vec = array("f")
            vec.frombytes(row["emb_vector"])
            sim = float(math.fsum(a * b for a, b in zip(src_vec, vec)))
            if sim >= min_similarity:
                scored.append((sim, row))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "note_path": row["note_path"],
                "stem": Path(row["note_path"]).stem if row["note_path"] else row["id"],
                "similarity": round(sim, 4),
                "is_duplicate": sim >= duplicate_threshold,
            }
            for sim, row in scored[:limit]
        ]

    def stats(self) -> dict[str, Any]:
        """Return summary counts by domain, media_type, and semantic embeddings."""
        if not self.db_path.is_file():
            return {"total": 0, "embedded": 0, "domains": {}, "media_types": {}}
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            embedded = conn.execute("SELECT COUNT(*) FROM item_embeddings").fetchone()[0]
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
        return {
            "total": int(total),
            "embedded": int(embedded),
            "domains": domains,
            "media_types": media_types,
        }
