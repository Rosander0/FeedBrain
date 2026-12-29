"""Tests for multimodal analyzer payload parsing and context formatting."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scrollvault.core.analyzer import GeminiAnalyzer, build_context_text, parse_analyzer_payload
from scrollvault.models import MediaBundle


def test_gemini_analyzer_retries_on_503_and_fails_fast_on_400() -> None:
    analyzer = GeminiAnalyzer(retry_delays=(0.0, 0.0))

    class Fake503(RuntimeError):
        code = 503

    client = MagicMock()
    client.models.generate_content.side_effect = [
        Fake503("503 UNAVAILABLE"),
        ConnectionResetError("[WinError 10054] An existing connection was forcibly closed"),
        SimpleNamespace(text="ok"),
    ]
    resp = analyzer._generate_with_retry(client, ["hi"], None)
    assert resp.text == "ok"
    assert client.models.generate_content.call_count == 3

    class Fake400(RuntimeError):
        code = 400

    client_bad = MagicMock()
    client_bad.models.generate_content.side_effect = Fake400("400 INVALID_ARGUMENT")
    with pytest.raises(Fake400):
        analyzer._generate_with_retry(client_bad, ["hi"], None)
    assert client_bad.models.generate_content.call_count == 1


def test_parse_analyzer_payload_strips_fences_and_clamps_score() -> None:
    bundle = MediaBundle(
        item_id="ig_XYZ789",
        source_url="https://www.instagram.com/reel/XYZ789/",
        platform="instagram",
        media_type="reel",
        creator="@csswizard",
        caption="Drop-in CSS scroll-driven animation!",
        collections=["Frontend"],
        tags=["css"],
    )
    raw = """```json
    {
      "title": "CSS Scroll-Driven Reveal Animation",
      "domain": "Frontend",
      "tags": ["scroll-animation", "CSS", "zero-js"],
      "signal_score": 9,
      "tldr": "Uses animation-timeline: view() for native scroll reveals without JS.",
      "when_to_use": ["Animating sections on scroll without IntersectionObserver"],
      "playbook": ["Apply animation-timeline: view() and animation-range: entry 0% cover 30%."],
      "code_snippets": [
        {
          "language": "CSS",
          "description": "Reveal rule",
          "code": ".reveal { animation: fadeIn linear both; animation-timeline: view(); }"
        }
      ],
      "tools_and_links": ["MDN animation-timeline"],
      "visual_notes": ["Cards fade and slide up 16px smoothly on scroll."]
    }
    ```"""
    note = parse_analyzer_payload(raw, bundle, analyzer_name="gemini-2.5-flash")
    assert note.id == "ig_XYZ789"
    assert note.domain == "frontend"
    assert note.signal_score == 5
    assert "scrollvault" in note.tags
    assert "scroll-animation" in note.tags
    assert len(note.code_snippets) == 1
    assert note.code_snippets[0].language == "css"

    ctx = build_context_text(bundle)
    assert "@csswizard" in ctx
    assert "Drop-in CSS scroll-driven animation!" in ctx
