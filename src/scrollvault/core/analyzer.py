"""Pluggable multimodal video/image analyzer with Gemini Flash default."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.ingest import merge_unique, normalize_tag
from scrollvault.models import CodeSnippet, FeedNote, MediaBundle, today_iso

EXTRACTION_PROMPT = """\
You are ScrollVault, an expert knowledge distiller building an Obsidian knowledge base for both \
the user and their AI agents to retrieve and apply high-signal techniques, workflows, UI patterns, \
prompts, tools, playbooks, and curated references from saved short-form videos, reels, carousels, \
X/Twitter posts, YouTube transcripts/chapters, Reddit threads, and web articles across tech and everyday domains.

Analyze the attached media (video, slideshow frames, and/or ordered carousel images) together with \
the post metadata/caption below.

Rules:
1. Extract concrete, actionable knowledge that a person or AI agent can actually execute or apply.
2. Read ALL visible on-screen text, slide text, code snippets, terminal commands, UI animations, \
   and diagrams — do not rely only on spoken audio or the post caption (captions are often clickbait or empty).
3. When an image, infographic, or carousel is a grid, checklist, table, or numbered list (e.g. 12 font \
   pairings, 10 tips, 7 games/tools), transcribe ALL visible items rather than sampling only a few examples.
4. If any code, URL, or on-screen text is blurry or cut off, write `[unclear]` instead of guessing.
5. Score `signal_score` strictly from 1 to 5 based on actionable value within its domain:
   - 1 = entertainment / meme / vague hype with no actionable insight
   - 2 = lightweight opinion, aesthetic clip, or surface-level mention
   - 3 = solid tip, tool/resource discovery, or reference list worth recalling
   - 4 = clear repeatable workflow, UI/design pattern, routine, or architecture technique
   - 5 = dense, high-craft playbook with concrete code/prompts/steps ready to apply directly
6. Return ONLY a valid JSON object matching this exact schema (no markdown fences):

{
  "title": "Short, descriptive, specific title (5-10 words)",
  "domain": "Single primary lowercase domain slug (e.g. frontend, backend, ai-agents, engineering, prompting, devops, design, science, craft, productivity, learning, career, marketing, finance, health, communication, cooking, gaming, lifestyle, general)",
  "tags": ["3 to 8 lowercase hyphenated tags"],
  "signal_score": 4,
  "tldr": "2-3 crisp sentences summarizing the core technique and why it matters.",
  "when_to_use": [
    "Concrete situation/trigger when the user or an AI agent should retrieve and apply this note"
  ],
  "playbook": [
    "Ordered, concrete actionable steps, rules, complete list items, or gotchas extracted from the media"
  ],
  "code_snippets": [
    {
      "language": "css",
      "description": "Short label of what this snippet/prompt/command does",
      "code": "Exact transcribed code, prompt, or CLI command (do NOT put bare URLs or repo links here; return [] if no actual code/commands)"
    }
  ],
  "tools_and_links": [
    "Tool, library, or repo mentioned — pair name with URL when visible (e.g. 'unslop — github.com/heydamir/unslop')"
  ],
  "visual_notes": [
    "Notable visual/UI/animation/layout/diagram details observed on screen"
  ]
}
"""


class Analyzer(Protocol):
    """Pluggable interface for video/image knowledge extraction backends."""

    name: str

    def analyze(self, bundle: MediaBundle) -> FeedNote:
        """Analyze a fetched MediaBundle and return a structured FeedNote."""
        ...


def build_context_text(bundle: MediaBundle) -> str:
    """Build metadata context passed alongside media to the multimodal model."""
    lines = [
        f"Source URL: {bundle.source_url}",
        f"Platform: {bundle.platform}",
        f"Media Type: {bundle.media_type}",
    ]
    if bundle.creator:
        lines.append(f"Creator: {bundle.creator}")
    if bundle.collections:
        lines.append(f"Saved Collections: {', '.join(bundle.collections)}")
    if bundle.tags:
        lines.append(f"User Tags: {', '.join(bundle.tags)}")
    if bundle.duration_seconds:
        lines.append(f"Duration: {bundle.duration_seconds:.1f}s")
    if bundle.caption:
        lines.append(f"Post Caption / Text:\n{bundle.caption}")
    if bundle.outbound_links:
        lines.append("Outbound Links Found:\n" + "\n".join(f"- {u}" for u in bundle.outbound_links))
    if bundle.user_note:
        lines.append(f"User Context Note:\n{bundle.user_note}")
    return "\n".join(lines)


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def parse_analyzer_payload(
    raw_json: str | dict[str, Any],
    bundle: MediaBundle,
    *,
    analyzer_name: str,
) -> FeedNote:
    """Coerce structured LLM output into a validated FeedNote."""
    data = json.loads(_strip_json_fences(raw_json)) if isinstance(raw_json, str) else raw_json

    raw_score = data.get("signal_score", 3)
    try:
        signal_score = max(1, min(5, int(raw_score)))
    except (TypeError, ValueError):
        signal_score = 3

    domain = normalize_tag(str(data.get("domain") or "general")) or "general"
    extracted_tags = [
        normalize_tag(str(t)) for t in (data.get("tags") or []) if normalize_tag(str(t))
    ]
    all_tags = merge_unique(["scrollvault", domain], [*bundle.tags, *extracted_tags])

    snippets: list[CodeSnippet] = []
    for item in data.get("code_snippets") or []:
        if isinstance(item, dict) and str(item.get("code", "")).strip():
            snippets.append(
                CodeSnippet(
                    language=str(item.get("language") or "text").strip().lower(),
                    description=str(item.get("description") or "").strip(),
                    code=str(item.get("code") or "").rstrip(),
                )
            )

    def _str_list(key: str) -> list[str]:
        raw = data.get(key) or []
        if isinstance(raw, str):
            return [raw.strip()] if raw.strip() else []
        return [str(x).strip() for x in raw if str(x).strip()]

    tools_and_links = _str_list("tools_and_links")
    if bundle.outbound_links:
        existing_blob = " ".join(tools_and_links).lower()
        for link in bundle.outbound_links:
            if link.lower().rstrip("/") not in existing_blob:
                tools_and_links.append(link)

    title = str(data.get("title") or bundle.title_hint or bundle.item_id).strip()
    return FeedNote(
        id=bundle.item_id,
        title=title,
        source=bundle.source_url,
        platform=bundle.platform,
        media_type=bundle.media_type,
        creator=bundle.creator,
        collections=list(bundle.collections),
        tags=all_tags,
        domain=domain,
        signal_score=signal_score,
        watched_at=today_iso(),
        analyzer=analyzer_name,
        tldr=str(data.get("tldr") or "").strip(),
        when_to_use=_str_list("when_to_use"),
        playbook=_str_list("playbook"),
        code_snippets=snippets,
        tools_and_links=tools_and_links,
        visual_notes=_str_list("visual_notes"),
        my_notes=bundle.user_note,
    )


_TRANSIENT_HTTP_CODES = {429, 500, 503, 504}
_TRANSIENT_ERR_MARKERS = (
    "503",
    "429",
    "unavailable",
    "resource_exhausted",
    "high demand",
    "deadline_exceeded",
    "10054",
    "connection reset",
    "forcibly closed",
    "remoteprotocolerror",
)


def _is_transient_gemini_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in _TRANSIENT_HTTP_CODES:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_ERR_MARKERS)


class GeminiAnalyzer:
    """Native multimodal video + multi-image analyzer powered by Google Gemini."""

    def __init__(
        self,
        model: str = "gemini-3.5-flash-lite",
        api_key: str | None = None,
        retry_delays: tuple[float, ...] = (2.0, 5.0, 10.0),
    ) -> None:
        self.model = model
        self.name = model
        self.api_key = api_key
        self.retry_delays = retry_delays

    def _generate_with_retry(self, client: Any, contents: list[Any], config: Any) -> Any:
        for attempt in range(len(self.retry_delays) + 1):
            try:
                return client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                if attempt >= len(self.retry_delays) or not _is_transient_gemini_error(exc):
                    raise
                time.sleep(self.retry_delays[attempt])
        raise RuntimeError("Unreachable")

    def _get_client(self) -> Any:
        api_key = (
            self.api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
        )
        if not api_key:
            raise RuntimeError(
                "Missing GEMINI_API_KEY (or GOOGLE_API_KEY) environment variable for GeminiAnalyzer."
            )
        from google import genai  # Lazy import to keep CLI search instant

        return genai.Client(api_key=api_key)

    def generate_text(self, prompt: str, *, system_prompt: str = "") -> str:
        """Generate plain Markdown/text using the configured Gemini model."""
        from google.genai import types  # Lazy import

        client = self._get_client()
        contents = [f"{system_prompt}\n\n{prompt}".strip()] if system_prompt else [prompt]
        response = self._generate_with_retry(
            client,
            contents,
            types.GenerateContentConfig(temperature=0.3),
        )
        return (response.text or "").strip()

    def analyze(self, bundle: MediaBundle) -> FeedNote:
        from google.genai import types  # Lazy import

        client = self._get_client()
        uploaded_files: list[Any] = []
        contents: list[Any] = []

        try:
            # Static-image reels with a single clean extracted frame don't need full video upload
            # unless there's likely spoken voiceover; sending video + slides covers both cleanly.
            if bundle.video_path and bundle.video_path.is_file():
                uploaded = client.files.upload(file=str(bundle.video_path))
                uploaded_files.append(uploaded)
                # Poll until Gemini finishes processing the uploaded video
                deadline = time.monotonic() + 180
                while getattr(uploaded, "state", None) and str(uploaded.state).endswith("PROCESSING"):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Timed out waiting for Gemini video processing.")
                    time.sleep(2)
                    uploaded = client.files.get(name=uploaded.name)
                if getattr(uploaded, "state", None) and str(uploaded.state).endswith("FAILED"):
                    raise RuntimeError(f"Gemini failed to process uploaded video: {uploaded.name}")
                contents.append(uploaded)

            # Attach ordered carousel slides, image posts, or rapid-cut slideshow keyframes
            if bundle.image_paths:
                for idx, img_path in enumerate(bundle.image_paths[:15], start=1):
                    if not img_path.is_file():
                        continue
                    mime, _ = mimetypes.guess_type(str(img_path))
                    mime = mime or "image/jpeg"
                    contents.append(f"Image / Slide {idx}:")
                    contents.append(
                        types.Part.from_bytes(data=img_path.read_bytes(), mime_type=mime)
                    )

            contents.append(build_context_text(bundle))
            contents.append(EXTRACTION_PROMPT)

            response = self._generate_with_retry(
                client,
                contents,
                types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            raw_text = response.text or ""
            return parse_analyzer_payload(raw_text, bundle, analyzer_name=self.name)
        finally:
            for remote_file in uploaded_files:
                try:
                    client.files.delete(name=remote_file.name)
                except Exception:
                    pass


class OpenAICompatibleAnalyzer:
    """Pluggable vision/text analyzer for OpenAI, local Ollama, OpenRouter, or vLLM endpoints.

    Uses `ffmpeg` keyframe extraction for videos so any OpenAI-compatible vision model
    (e.g., `gpt-4o-mini`, `gemma3`, `qwen2.5vl`, `llama3.2-vision`) can analyze Reels & carousels.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        name_prefix: str = "openai",
        max_keyframes: int = 8,
        timeout: int = 120,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.name = f"{name_prefix}:{model}"
        self.max_keyframes = max_keyframes
        self.timeout = timeout

    def _encode_image(self, path: Path) -> dict[str, Any]:
        mime, _ = mimetypes.guess_type(str(path))
        mime = mime or "image/jpeg"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

    def generate_text(self, prompt: str, *, system_prompt: str = "") -> str:
        """Generate plain Markdown/text via an OpenAI-compatible chat completions endpoint."""
        import requests  # Lazy import

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={"model": self.model, "temperature": 0.3, "messages": messages},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return str(resp.json()["choices"][0]["message"]["content"]).strip()

    def analyze(self, bundle: MediaBundle) -> FeedNote:
        import requests  # Lazy import
        from scrollvault.core.fetcher import extract_video_keyframes

        user_content: list[dict[str, Any]] = [
            {"type": "text", "text": build_context_text(bundle)},
        ]

        frame_paths: list[Path] = [p for p in bundle.image_paths[:12] if p.is_file()]
        tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        try:
            if not frame_paths and bundle.video_path and bundle.video_path.is_file():
                tmp_dir = tempfile.TemporaryDirectory(prefix="sv-frames-")
                frame_paths = extract_video_keyframes(
                    bundle.video_path,
                    Path(tmp_dir.name),
                    max_frames=self.max_keyframes,
                    duration_seconds=bundle.duration_seconds,
                )
                if not frame_paths and bundle.thumbnail_path and bundle.thumbnail_path.is_file():
                    frame_paths = [bundle.thumbnail_path]

            for idx, img_path in enumerate(frame_paths[:12], start=1):
                user_content.append({"type": "text", "text": f"Image / Frame {idx}:"})
                user_content.append(self._encode_image(img_path))

            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"

            payload: dict[str, Any] = {
                "model": self.model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": EXTRACTION_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            }
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["choices"][0]["message"]["content"]
            return parse_analyzer_payload(raw_text, bundle, analyzer_name=self.name)
        finally:
            if tmp_dir is not None:
                tmp_dir.cleanup()


class StubAnalyzer:
    """Offline/dry-run analyzer that produces a structured placeholder note without API calls."""

    name = "stub-offline"

    def generate_text(self, prompt: str, *, system_prompt: str = "") -> str:
        """Offline fallback text synthesis without API calls."""
        return prompt.strip()

    def analyze(self, bundle: MediaBundle) -> FeedNote:
        title = bundle.title_hint or f"Saved {bundle.media_type} ({bundle.item_id})"
        caption_preview = (bundle.caption or "No caption captured.").strip()
        if len(caption_preview) > 240:
            caption_preview = caption_preview[:237] + "..."
        return FeedNote(
            id=bundle.item_id,
            title=title,
            source=bundle.source_url,
            platform=bundle.platform,
            media_type=bundle.media_type,
            creator=bundle.creator,
            collections=list(bundle.collections),
            tags=merge_unique(["scrollvault", "unprocessed"], bundle.tags),
            domain="general",
            signal_score=3,
            watched_at=today_iso(),
            analyzer=self.name,
            tldr=caption_preview,
            when_to_use=["Review manually or re-run with a multimodal analyzer."],
            playbook=[
                f"Captured {bundle.media_type} from {bundle.platform} ({len(bundle.image_paths)} image(s)).",
                "Re-analyze with `scrollvault add <url> --force` once an LLM API key is configured.",
            ],
            visual_notes=[
                f"Video attached: {'yes' if bundle.video_path else 'no'}",
                f"Images attached: {len(bundle.image_paths)}",
            ],
            my_notes=bundle.user_note,
        )


def get_analyzer(config: ScrollVaultConfig, *, override: str | None = None) -> Analyzer:
    """Instantiate the configured Analyzer backend."""
    backend = (override or config.analyzer).strip().lower()
    if backend in {"gemini", "gemini-flash"}:
        return GeminiAnalyzer(model=config.gemini_model)
    if backend in {"openai", "openai-compatible"}:
        api_key = (
            os.environ.get("SCROLLVAULT_OPENAI_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or ""
        )
        if not api_key and "openai.com" in config.openai_base_url:
            raise RuntimeError(
                "Missing OPENAI_API_KEY (or SCROLLVAULT_OPENAI_API_KEY) for OpenAI analyzer."
            )
        return OpenAICompatibleAnalyzer(
            base_url=config.openai_base_url,
            model=config.openai_model,
            api_key=api_key,
            name_prefix="openai",
        )
    if backend in {"ollama", "local"}:
        return OpenAICompatibleAnalyzer(
            base_url=config.ollama_base_url,
            model=config.ollama_model,
            api_key="",
            name_prefix="ollama",
        )
    if backend in {"stub", "offline"}:
        return StubAnalyzer()
    raise ValueError(
        f"Unknown analyzer backend '{backend}'. Supported backends: gemini, openai, ollama, stub."
    )
