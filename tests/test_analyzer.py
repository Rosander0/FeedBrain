"""Tests for multimodal analyzer payload parsing and context formatting."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from scrollvault.config import init_vault
from scrollvault.core.analyzer import (
    GeminiAnalyzer,
    OpenAICompatibleAnalyzer,
    build_context_text,
    get_analyzer,
    parse_analyzer_payload,
)
from scrollvault.models import MediaBundle


def test_openai_compatible_analyzer_and_outbound_link_merge(tmp_path: Path) -> None:
    img = tmp_path / "slide.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    bundle = MediaBundle(
        item_id="x_42",
        source_url="https://x.com/dev/status/42",
        platform="x",
        media_type="x_thread",
        creator="@dev",
        caption="[1/2] Fast local LLM workflow",
        image_paths=[img],
        outbound_links=["https://github.com/example/local-agent"],
    )
    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": (
                        '{"title":"Local Agent Workflow","domain":"ai-agents",'
                        '"tags":["ollama"],"signal_score":4,"tldr":"Runs locally.",'
                        '"when_to_use":["Offline dev"],"playbook":["Run ollama serve"],'
                        '"code_snippets":[],"tools_and_links":["Ollama"],"visual_notes":[]}'
                    )
                }
            }
        ]
    }
    analyzer = OpenAICompatibleAnalyzer(
        base_url="http://localhost:11434/v1", model="gemma3", name_prefix="ollama"
    )
    with patch("requests.post", return_value=fake_resp) as post_mock:
        note = analyzer.analyze(bundle)
    assert post_mock.called
    assert note.analyzer == "ollama:gemma3"
    assert note.domain == "ai-agents"
    assert "https://github.com/example/local-agent" in note.tools_and_links

    cfg = init_vault(tmp_path / "v", set_global_default=False)
    assert isinstance(get_analyzer(cfg, override="ollama"), OpenAICompatibleAnalyzer)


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
