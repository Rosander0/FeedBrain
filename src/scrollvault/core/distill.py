"""Synthesize clusters of ScrollVault notes into master playbooks, Agent Skills, or project rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from scrollvault.config import ScrollVaultConfig
from scrollvault.core.analyzer import Analyzer, StubAnalyzer, get_analyzer
from scrollvault.core.search import SearchIndex
from scrollvault.core.vault import (
    domain_title,
    note_filename,
    parse_note_file,
    slugify,
)
from scrollvault.models import FeedNote, today_iso

DistillFormat = Literal["playbook", "skill", "rules"]

_FORMAT_INSTRUCTIONS: dict[str, str] = {
    "playbook": """\
Synthesize the saved ScrollVault notes below into ONE clean, high-signal, Obsidian-native Master Playbook in Markdown.
Rules:
1. Merge overlapping tips into a unified, non-redundant workflow (deduplicate repeated advice; keep specific numbers, rules, and edge cases).
2. Treat any `User Notes (My Notes)` as highest-priority user preferences.
3. Preserve concrete code snippets, prompts, commands, and named tools/URLs verbatim when useful.
4. Cite source notes inline or in a final `## Source Notes` section using exact Obsidian `[[stem|Title]]` wikilinks provided below.
5. Output ONLY the Markdown body (starting with `# <Title>` — do NOT wrap in ```markdown fences and do NOT add YAML frontmatter; frontmatter is added automatically).
""",
    "skill": """\
Synthesize the saved ScrollVault notes below into ONE portable Agent Skill (`SKILL.md`) for AI coding/general agents.
Rules:
1. Start immediately with valid YAML frontmatter:
   ---
   name: <short-lowercase-slug>
   description: <1-2 crisp sentences stating what this skill covers and exact triggers for when an agent should load it>
   ---
2. Organize the body into concise, imperative sections: `## When to Apply`, `## Core Rules & Workflow`, `## Recipes & Snippets` (if code/prompts exist), and `## Anti-Patterns / Gotchas`.
3. Treat `User Notes (My Notes)` as non-negotiable user preferences.
4. Keep it tight, concrete, and directly executable — no filler prose. Do NOT wrap the output in ```markdown fences.
""",
    "rules": """\
Synthesize the saved ScrollVault notes below into ONE concise project rules file (`.cursorrules` / `AGENTS.md` style).
Rules:
1. Use crisp, scannable sections with direct imperative directives (`MUST`, `PREFER`, `AVOID`).
2. Deduplicate overlapping points and prioritize `User Notes (My Notes)` as hard constraints.
3. Include only high-value concrete examples, commands, or values — no fluff.
4. Output plain Markdown starting with `# <Topic> Rules` (no outer ```markdown fences).
""",
}


def _strip_markdown_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return cleaned


def _format_notes_digest(notes: list[FeedNote]) -> str:
    blocks: list[str] = []
    for idx, note in enumerate(notes, start=1):
        stem = Path(note.note_path).stem if note.note_path else note_filename(note)[:-3]
        parts = [
            f"### Note {idx}: {note.title}",
            f"- Wikilink: [[{stem}|{note.title}]]",
            f"- Domain: {note.domain} | Score: {note.signal_score}/5 | Media: {note.media_type}",
        ]
        if note.tags:
            parts.append(f"- Tags: {', '.join(note.tags)}")
        if note.tldr:
            parts.append(f"- TL;DR: {note.tldr}")
        if note.when_to_use:
            parts.append("- When to use:\n" + "\n".join(f"  - {w}" for w in note.when_to_use))
        if note.playbook:
            parts.append("- Playbook:\n" + "\n".join(f"  {i}. {s}" for i, s in enumerate(note.playbook, 1)))
        if note.code_snippets:
            for sn in note.code_snippets:
                hdr = f" ({sn.description})" if sn.description else ""
                parts.append(f"- Snippet{hdr}:\n```{sn.language}\n{sn.code}\n```")
        if note.tools_and_links:
            parts.append("- Tools & links: " + "; ".join(note.tools_and_links))
        if note.visual_notes:
            parts.append("- Visual notes: " + "; ".join(note.visual_notes))
        if note.my_notes:
            parts.append(f"- User Notes (My Notes): {note.my_notes}")
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def _stub_distill(topic_label: str, notes: list[FeedNote], fmt: DistillFormat) -> str:
    slug = slugify(topic_label, max_len=32)
    lines: list[str] = []
    if fmt == "skill":
        lines.extend(
            [
                "---",
                f"name: {slug}",
                f"description: Synthesized ScrollVault techniques for {topic_label} ({len(notes)} notes).",
                "---",
                "",
                f"# {topic_label} Skill",
                "",
            ]
        )
    elif fmt == "rules":
        lines.extend([f"# {topic_label} Rules", ""])
    else:
        lines.extend([f"# {topic_label} — Master Playbook", ""])

    lines.append("## Core Takeaways")
    for note in notes:
        stem = Path(note.note_path).stem if note.note_path else note_filename(note)[:-3]
        lines.append(f"- **{note.title}** ([[{stem}|{note.id}]]): {note.tldr or 'See source note.'}")
        for step in note.playbook[:3]:
            lines.append(f"  - {step}")
        if note.my_notes:
            lines.append(f"  - *My Notes*: {note.my_notes}")
    lines.append("")
    lines.append("## Source Notes")
    for note in notes:
        stem = Path(note.note_path).stem if note.note_path else note_filename(note)[:-3]
        lines.append(f"- **[{note.signal_score}/5]** [[{stem}|{note.title}]]")
    return "\n".join(lines)


def _select_notes(
    config: ScrollVaultConfig,
    *,
    domain: str | None = None,
    collection: str | None = None,
    tag: str | None = None,
    query: str = "",
    min_score: int = 3,
    limit: int = 25,
) -> list[FeedNote]:
    index = SearchIndex(config.index_db_path)
    hits = index.search(
        query,
        domain=domain,
        collection=collection,
        tag=tag,
        min_score=min_score,
        limit=limit,
    )
    notes: list[FeedNote] = []
    for hit in hits:
        note_file = config.vault_path / hit.note_path
        if note_file.is_file():
            try:
                notes.append(parse_note_file(note_file, vault_path=config.vault_path))
            except Exception:
                continue
    return notes


def _default_output_path(config: ScrollVaultConfig, label: str, fmt: DistillFormat) -> Path:
    config.topics_dir.mkdir(parents=True, exist_ok=True)
    nice = domain_title(label)
    slug = slugify(label, max_len=40)
    if fmt == "skill":
        return config.topics_dir / f"{slug}-SKILL.md"
    if fmt == "rules":
        return config.topics_dir / f"{slug}-rules.md"
    return config.topics_dir / f"{nice} Playbook.md"


def distill_notes(
    config: ScrollVaultConfig,
    *,
    domain: str | None = None,
    collection: str | None = None,
    tag: str | None = None,
    query: str = "",
    min_score: int = 3,
    limit: int = 25,
    fmt: DistillFormat = "playbook",
    output_path: str | Path | None = None,
    write_file: bool = True,
    analyzer: Analyzer | None = None,
) -> dict[str, Any]:
    """Synthesize matching ScrollVault notes into a playbook, Agent Skill, or rules file."""
    if fmt not in _FORMAT_INSTRUCTIONS:
        raise ValueError(f"Unsupported distill format '{fmt}'. Choose from: playbook, skill, rules.")

    notes = _select_notes(
        config,
        domain=domain,
        collection=collection,
        tag=tag,
        query=query,
        min_score=min_score,
        limit=limit,
    )
    if not notes:
        raise ValueError(
            "No matching notes found for distillation. Try lowering --min-score or broadening filters."
        )

    label_raw = domain or collection or tag or query or "scrollvault"
    topic_label = domain_title(label_raw)
    active = analyzer or get_analyzer(config)

    if isinstance(active, StubAnalyzer):
        body = _stub_distill(topic_label, notes, fmt)
    else:
        digest = _format_notes_digest(notes)
        prompt = f"Topic / Scope: {topic_label}\nTotal Source Notes: {len(notes)}\n\n{digest}"
        gen_fn = getattr(active, "generate_text", None)
        if not callable(gen_fn):
            raise RuntimeError(f"Analyzer '{active.name}' does not support text distillation.")
        body = _strip_markdown_fence(gen_fn(prompt, system_prompt=_FORMAT_INSTRUCTIONS[fmt]))

    if fmt == "playbook" and not body.startswith("---\n"):
        slug = slugify(label_raw, max_len=40)
        frontmatter = "\n".join(
            [
                "---",
                f"title: {topic_label} — Distilled Playbook",
                f"topic: {slug}",
                f"source_count: {len(notes)}",
                f"generated_at: '{today_iso()}'",
                f"analyzer: {active.name}",
                "tags:",
                "  - scrollvault-distilled",
                f"  - {slug}",
                "---",
                "",
            ]
        )
        content = frontmatter + body.rstrip() + "\n"
    else:
        content = body.rstrip() + "\n"

    saved_path: str = ""
    if write_file or output_path is not None:
        target = (
            Path(output_path).expanduser().resolve()
            if output_path is not None
            else _default_output_path(config, label_raw, fmt)
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        try:
            saved_path = target.resolve().relative_to(config.vault_path.resolve()).as_posix()
        except ValueError:
            saved_path = str(target)

    return {
        "topic": topic_label,
        "format": fmt,
        "analyzer": active.name,
        "source_count": len(notes),
        "source_ids": [n.id for n in notes],
        "output_path": saved_path,
        "content": content,
    }
