"""Lightweight embedding providers and stdlib vector math for hybrid semantic search."""

from __future__ import annotations

import hashlib
import math
import os
from array import array
from typing import Any, Protocol

from scrollvault.config import ScrollVaultConfig
from scrollvault.models import FeedNote


class Embedder(Protocol):
    """Pluggable text embedding provider."""

    model: str
    dims: int

    def embed_document(self, text: str) -> list[float]:
        """Return an embedding vector for an indexed document."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Return an embedding vector for a search query."""
        ...


def note_embedding_text(note: FeedNote) -> str:
    """Build canonical searchable text representing a FeedNote for semantic embedding."""
    parts: list[str] = [note.title]
    if note.domain:
        parts.append(f"Domain: {note.domain}")
    if note.tags:
        parts.append(f"Tags: {', '.join(note.tags)}")
    if note.collections:
        parts.append(f"Collections: {', '.join(note.collections)}")
    if note.tldr:
        parts.append(note.tldr)
    if note.when_to_use:
        parts.append("When to use: " + " ".join(note.when_to_use))
    if note.playbook:
        parts.append("Playbook: " + " ".join(note.playbook))
    if note.tools_and_links:
        parts.append("Tools: " + ", ".join(note.tools_and_links))
    if note.my_notes:
        parts.append("My Notes: " + note.my_notes)
    return "\n".join(p.strip() for p in parts if p and p.strip())


def text_sha256(text: str) -> str:
    """Short stable content hash used to skip re-embedding unchanged notes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def normalize_vector(vec: list[float]) -> list[float]:
    """L2-normalize a vector so cosine similarity reduces to a dot product."""
    norm = math.sqrt(math.fsum(x * x for x in vec))
    if norm <= 0.0:
        return list(vec)
    inv = 1.0 / norm
    return [x * inv for x in vec]


def pack_vector(vec: list[float]) -> bytes:
    """Serialize a float vector into compact float32 bytes (L2-normalized)."""
    arr = array("f", normalize_vector(vec))
    return arr.tobytes()


def unpack_vector(blob: bytes) -> array:
    """Deserialize compact float32 bytes into an array('f')."""
    arr = array("f")
    arr.frombytes(blob)
    return arr


def dot_similarity(a: list[float] | array, b: list[float] | array) -> float:
    """Cosine similarity for pre-normalized vectors (plain dot product)."""
    if len(a) != len(b) or not a:
        return 0.0
    return float(math.fsum(x * y for x, y in zip(a, b)))


class GeminiEmbedder:
    """Embedding provider backed by Google Gemini (`gemini-embedding-001`)."""

    def __init__(
        self,
        model: str = "gemini-embedding-001",
        dims: int = 768,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        self.dims = dims
        self.api_key = api_key
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = (
            self.api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        )
        if not api_key:
            raise RuntimeError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) for GeminiEmbedder.")
        from google import genai  # Lazy import to preserve fast CLI startup

        self._client = genai.Client(api_key=api_key)
        return self._client

    def _embed(self, text: str, task_type: str) -> list[float]:
        from google.genai import types  # Lazy import

        client = self._get_client()
        cfg = types.EmbedContentConfig(
            task_type=task_type,
            output_dimensionality=self.dims,
        )
        resp = client.models.embed_content(model=self.model, contents=text[:8000], config=cfg)
        return normalize_vector(list(resp.embeddings[0].values))

    def embed_document(self, text: str) -> list[float]:
        return self._embed(text, "RETRIEVAL_DOCUMENT")

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text, "RETRIEVAL_QUERY")


class OpenAICompatibleEmbedder:
    """Embedding provider for OpenAI, Ollama (`/v1/embeddings`), or compatible endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dims: int = 0,
        api_key: str = "",
        timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dims = dims
        self.api_key = api_key
        self.timeout = timeout

    def _embed(self, text: str) -> list[float]:
        import requests  # Lazy import

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict[str, Any] = {"model": self.model, "input": text[:8000]}
        if self.dims > 0 and "openai.com" in self.base_url:
            payload["dimensions"] = self.dims
        resp = requests.post(
            f"{self.base_url}/embeddings",
            headers=headers,
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        vec = list(resp.json()["data"][0]["embedding"])
        self.dims = len(vec)
        return normalize_vector(vec)

    def embed_document(self, text: str) -> list[float]:
        return self._embed(text)

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def get_embedder(config: ScrollVaultConfig, *, required: bool = False) -> Embedder | None:
    """Return configured Embedder if credentials/config exist, else None (unless required=True)."""
    model = (config.embedding_model or "").strip()
    if not model or model.lower() in {"none", "off", "disabled"}:
        if required:
            raise RuntimeError("Embeddings are disabled in config (embedding_model is empty).")
        return None

    backend = config.analyzer.strip().lower()
    if backend == "ollama" or model.startswith("ollama:"):
        clean_model = model.removeprefix("ollama:")
        return OpenAICompatibleEmbedder(
            base_url=config.ollama_base_url,
            model=clean_model,
            dims=0,
        )

    if backend == "openai" or model.startswith("text-embedding-"):
        api_key = os.environ.get("SCROLLVAULT_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        if api_key:
            return OpenAICompatibleEmbedder(
                base_url=config.openai_base_url,
                model=model,
                dims=config.embedding_dims,
                api_key=api_key,
            )
        if required:
            raise RuntimeError("Missing OPENAI_API_KEY for OpenAI embeddings.")
        return None

    # Default: Gemini embeddings when GEMINI_API_KEY / GOOGLE_API_KEY is available
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if api_key:
        return GeminiEmbedder(
            model=model,
            dims=config.embedding_dims,
            api_key=api_key,
        )
    if required:
        raise RuntimeError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) for semantic embeddings.")
    return None
