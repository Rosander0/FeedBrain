"""End-to-end CLI integration tests with mocked multimodal analyzer."""

from __future__ import annotations

import json
from pathlib import Path

from scrollvault.interfaces.cli import main


def test_cli_end_to_end_local_carousel_and_search(tmp_path: Path, capsys) -> None:
    vault = tmp_path / "MyObsidianVault"

    # 1. init
    rc = main(["init", "--vault", str(vault), "--no-global-default", "--json"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert Path(init_out["vault_path"]) == vault.resolve()
    assert (vault / ".scrollvault" / ".gitignore").is_file()

    # 2. add a local multi-slide carousel using built-in stub analyzer (no API key needed)
    carousel_dir = tmp_path / "prompt_engineering_slides"
    carousel_dir.mkdir()
    (carousel_dir / "slide1.jpg").write_bytes(b"fake-jpg-1")
    (carousel_dir / "slide2.jpg").write_bytes(b"fake-jpg-2")

    rc = main(
        [
            "--vault",
            str(vault),
            "add",
            str(carousel_dir),
            "--tags",
            "prompting,agents",
            "--collection",
            "AI Craft",
            "--note",
            "Great reference for system prompt structure.",
            "--analyzer",
            "stub",
            "--json",
        ]
    )
    assert rc == 0
    add_out = json.loads(capsys.readouterr().out)
    assert add_out["status"] == "processed"
    note_id = add_out["note"]["id"]
    assert add_out["note"]["media_type"] == "carousel"
    assert len(add_out["note"]["assets"]) >= 2

    # 3. search via CLI
    rc = main(["--vault", str(vault), "search", "prompting", "--json"])
    assert rc == 0
    hits = json.loads(capsys.readouterr().out)
    assert len(hits) == 1
    assert hits[0]["id"] == note_id

    # 4. show via CLI
    rc = main(["--vault", str(vault), "show", note_id])
    assert rc == 0
    md = capsys.readouterr().out
    assert "Great reference for system prompt structure." in md
    assert "media_type: carousel" in md

    # 5. import IG export dry-run + real import
    ig_export = tmp_path / "saved_collections.json"
    ig_export.write_text(
        json.dumps(
            {
                "saved_saved_collections": [
                    {"title": "Collection", "string_map_data": {"Name": {"value": "Dev"}}},
                    {
                        "string_map_data": {
                            "Name": {"href": "https://www.instagram.com/reel/TEST123/"}
                        }
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    rc = main(
        [
            "--vault",
            str(vault),
            "import",
            str(ig_export),
            "--collection",
            "Dev",
            "--json",
        ]
    )
    assert rc == 0
    imp_out = json.loads(capsys.readouterr().out)
    assert imp_out["added"] == 1

    # 6. status & list queue
    rc = main(["--vault", str(vault), "status", "--json"])
    assert rc == 0
    stat = json.loads(capsys.readouterr().out)
    assert stat["index"]["total"] == 1
    assert stat["queue"]["done"] == 1
    assert stat["queue"]["pending"] == 1
