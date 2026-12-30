<div align="center">
  <img src="docs/assets/banner-light.png" alt="ScrollVault — Turn saved Reels, threads, and videos into an Obsidian knowledge base for AI agents." width="100%" />

  <p>
    <img src="https://img.shields.io/badge/Python-3.12%2B-555C27?style=flat-square&logo=python&logoColor=F2EFE7" alt="Python 3.12+" />
    <img src="https://img.shields.io/badge/Search-SQLite_FTS5_%2B_Vectors-8A905D?style=flat-square" alt="SQLite FTS5 + Vectors" />
    <img src="https://img.shields.io/badge/Interfaces-CLI_%C2%B7_MCP_%C2%B7_Telegram-555C27?style=flat-square" alt="CLI, MCP, Telegram" />
    <img src="https://img.shields.io/badge/Version-0.2.0-5C6148?style=flat-square" alt="Version 0.2.0" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-5C6148?style=flat-square" alt="MIT License" /></a>
  </p>

  <p>
    <a href="#why-scrollvault">Why</a> ·
    <a href="#see-it-in-action">See It in Action</a> ·
    <a href="#architecture">Architecture</a> ·
    <a href="#quick-start">Quick Start</a> ·
    <a href="#connect-to-ai-agents">AI Agents &amp; MCP</a> ·
    <a href="#practical-notes--faq">FAQ</a> ·
    <a href="#privacy--license">Privacy</a>
  </p>
</div>

---

## Why ScrollVault

Most saved Reels, carousels, and X posts sit trapped as unsearchable videos and screenshots you never revisit. Generic AI web search cannot replace them:

| Capability | Standard AI Web Search | ScrollVault |
| :--- | :--- | :--- |
| **Visual social media** | Cannot watch Instagram Reels, inspect multi-slide carousels, or read login-gated X videos | Downloads media via `yt-dlp` / `gallery-dl` and analyzes audio, video, and slides with multimodal Gemini (or OpenAI / Ollama) |
| **Signal &amp; taste** | Returns generic SEO-ranked blog posts and boilerplate | Retrieves *your* curated saves plus your preserved `## My Notes` overrides |
| **Speed &amp; token cost** | Slow multi-page fetches and noisy HTML every session | Distills each save once into a scored Markdown playbook searchable offline via SQLite FTS5 in ~40–60 ms |
| **Ownership** | Ephemeral chat context | Permanent plain-Markdown Obsidian vault shared by you and any AI coding agent |

> [!NOTE]
> **Obsidian Vault = Source of Truth.** Notes use clean 2-space YAML properties, embedded thumbnails/slides, auto-updated Topic MOCs, and auto-linked `## Related Saves`. Your `## My Notes` section and custom tags are preserved across `--force` re-analysis, and `index.db` is purely derived (`scrollvault reindex --embed --link`).

---

## See It in Action

### 1. Ingest a Reel, carousel, video, or article

```bash
scrollvault add "https://www.instagram.com/reel/C8xYz123/" --tags frontend,css
```

### 2. Query from your AI agent

Ask your coding agent: *"Build a pricing card using that magnetic hover reel I saved."* With [`skill/SKILL.md`](skill/SKILL.md) (or the MCP server) installed, the agent runs fast offline lookups before writing code:

```bash
scrollvault search "magnetic hover card" --min-score 3 --json
scrollvault show ig_C8xYz123
```

<details>
<summary><strong>Inspect a generated Obsidian note</strong> (<code>ScrollVault/Items/ig-C8xYz123-magnetic-hover-card-in-pure-css.md</code>)</summary>

````markdown
---
id: ig_C8xYz123
title: Magnetic Hover Card in Pure CSS
source: https://www.instagram.com/reel/C8xYz123/
platform: instagram
media_type: reel
creator: '@exampledev'
collections: []
tags:
  - scrollvault
  - frontend
  - css
  - micro-interactions
domain: frontend
signal_score: 5
watched_at: '2026-12-29'
analyzer: gemini-3.5-flash-lite
---

# Magnetic Hover Card in Pure CSS

![[ScrollVault/Assets/ig_C8xYz123/thumb.jpg|320]]

## TL;DR
Uses CSS custom properties updated on `pointermove` with a layered radial-gradient spotlight to create tactile hover cards without animation libraries.

## When an Agent Should Use This
- Building interactive pricing cards or bento grids that need subtle hover polish without extra JS dependencies.

## Actionable Playbook
1. Track cursor `--x` and `--y` coordinates relative to the card bounding box on `pointermove`.
2. Render a `radial-gradient(circle at var(--x) var(--y), ...)` highlight over a 1px translucent border.

## Extracted Code, Prompts & Commands
### Spotlight radial gradient
```css
.card {
  background: radial-gradient(circle at var(--x) var(--y), rgba(255, 255, 255, 0.14), transparent 60%);
}
```

## Tools, Libraries & Links Mentioned
- Tailwind CSS — tailwindcss.com

## Visual & Design Notes
- Soft 180ms glow tracks pointer across a dark-surface card border.

## My Notes
<!-- User-editable section: automatically preserved if the note is ever re-analyzed -->
Prefer `opacity: 0` when pointer leaves so the spotlight fades cleanly.
````

</details>

---

## Architecture

One interface-agnostic core engine powers three thin adapters — CLI, MCP server, and private Telegram capture bot:

```mermaid
flowchart LR
  SRC["Saved Content<br/>IG · X · YouTube · Reddit · Web"] --> FETCH["core/fetcher.py<br/>yt-dlp · gallery-dl · HTMLParser"]
  FETCH --> ANALYZE["core/analyzer.py<br/>Gemini · OpenAI · Ollama · Stub"]
  ANALYZE --> VAULT["Obsidian Vault<br/>Items/ · Assets/ · Topics/"]
  VAULT --> IDX["core/search.py + embeddings.py<br/>SQLite FTS5 + 768d Cosine RRF"]
  IDX --> CLI["CLI (scrollvault)<br/>~40-60ms offline lookup"]
  IDX --> MCP["MCP Server (scrollvault mcp)"]
  TG["Telegram Bot / inbox.txt"] --> FETCH
```

| Path | Responsibility |
| :--- | :--- |
| `src/scrollvault/core/` | Interface-agnostic engine (`ingest`, `fetcher`, `analyzer`, `embeddings`, `distill`, `vault`, `search`, `inbox`, `pipeline`) |
| `src/scrollvault/interfaces/` | Thin adapters — `cli.py` (lazy-imported for fast offline search), `mcp_server.py`, and `telegram_bot.py` |
| `skill/SKILL.md` | Portable Agent Skill for Antigravity, Claude Code, Cursor, and Codex |
| `tests/` | Unit and integration suite covering fetcher, analyzer, vault, search, inbox, ingest, and CLI |

---

## Quick Start

### Prerequisites

- **Python `>= 3.12`** and **[uv](https://docs.astral.sh/uv/)**
- **`ffmpeg`** + `ffprobe` *(recommended for downscaling >15 MB videos, extracting thumbnails, and slideshow keyframes)*

### 1. Install & Initialize Vault

```bash
git clone https://github.com/Rosander0/ScrollVault.git
cd ScrollVault
uv sync --extra dev

# Optional: expose `scrollvault` globally on PATH
uv tool install --editable .

# Initialize inside your Obsidian vault (writes default path to ~/.config/scrollvault/config.toml)
uv run scrollvault init --vault /path/to/YourObsidianVault
```

This creates `ScrollVault/Items/`, `ScrollVault/Assets/`, `ScrollVault/Topics/`, and `.scrollvault/` (`config.toml`, `queue.json`, `.gitignore`, and derived `index.db`).

### 2. Configure an Analyzer Key

```bash
# macOS / Linux
export GEMINI_API_KEY="your-api-key"

# Windows PowerShell (persistent)
setx GEMINI_API_KEY "your-api-key"
```

*(Pass `--analyzer stub` to test the full pipeline offline with zero API calls, or use `--analyzer openai` / `--analyzer ollama`.)*

### 3. Ingest, Sync, Search & Distill

```bash
# Ingest single links (Instagram, YouTube, Reddit, X, web articles, or local files)
scrollvault add "https://www.instagram.com/reel/EXAMPLE/" --tags frontend,css
scrollvault add "https://www.instagram.com/p/EXAMPLE/" --cookies firefox
scrollvault add "https://www.youtube.com/watch?v=EXAMPLE"
scrollvault add "https://www.reddit.com/r/webdev/comments/EXAMPLE/post/"
scrollvault add "https://example.com/blog/great-article"

# Pull directly from saved feeds (stops automatically at items already in your vault)
scrollvault pull --dry-run
scrollvault pull --limit 5
scrollvault pull x --limit 5
scrollvault pull reddit --limit 5
scrollvault pull "https://www.youtube.com/playlist?list=PLAYLIST_ID" --limit 5

# Search (offline FTS5 default + semantic fallback; supports uppercase OR and --hybrid)
scrollvault search "magnetic hover card" --min-score 3 --json
scrollvault search "tailwind OR glassmorphism" --domain frontend --json
scrollvault search "make my UI look less generic" --hybrid --json
scrollvault show ig_EXAMPLE
scrollvault status

# Backfill embeddings, auto-link ## Related Saves, and flag near-duplicates
scrollvault reindex --embed --link

# Distill a domain or collection into a Master Playbook, portable SKILL.md, or rules
scrollvault distill --domain frontend --format playbook
scrollvault distill --collection gym --format skill --output ./SKILL.md
scrollvault distill --domain ai-agents --format rules --stdout
```

<details>
<summary><strong>More capture workflows:</strong> Meta Data Export import, Capture Inbox, and Telegram Bot</summary>

```bash
# Import from Meta's official Instagram Data Export (filter by collection)
scrollvault import ~/Downloads/saved_collections.json --collection "AI & Dev" --dry-run
scrollvault import ~/Downloads/saved_collections.json --collection "AI & Dev"
scrollvault sync --limit 10 --delay 3

# Zero-friction capture inbox (append links to ScrollVault/inbox.txt)
scrollvault inbox
scrollvault inbox --watch --interval 15

# Private Telegram capture bot (strict user allowlist)
export TELEGRAM_BOT_TOKEN="your-botfather-token"
export TELEGRAM_ALLOWED_USERS="123456789"
scrollvault bot
```

</details>

---

## Connect to AI Agents

### Option A — Portable Agent Skill *(zero extra dependencies, ~40–60 ms CLI lookup)*

```bash
mkdir -p ~/.gemini/config/skills/scrollvault
cp skill/SKILL.md ~/.gemini/config/skills/scrollvault/SKILL.md
```

### Option B — Native MCP Server *(exposes `search`, `show`, `add`, `pull`, `distill`, `status`)*

```bash
uv sync --extra mcp
```

```json
{
  "mcpServers": {
    "scrollvault": {
      "command": "scrollvault",
      "args": ["mcp"],
      "env": {
        "GEMINI_API_KEY": "your-api-key"
      }
    }
  }
}
```

> [!TIP]
> Offline FTS `search`, `show`, and `status` work with zero `env` keys. Include `GEMINI_API_KEY` when your MCP client sanitizes child environment variables so `add`, `distill`, and `--hybrid` work seamlessly.

---

## Practical Notes & FAQ

<details>
<summary><strong>Platform authentication, cookies &amp; Windows notes</strong></summary>

- Public Instagram Reels, X videos, and YouTube videos usually work via `yt-dlp` without cookies.
- Login-gated content (Instagram `/p/` carousels, `scrollvault pull`, X Bookmarks, Reddit saved/videos, private YouTube playlists) uses browser cookies: pass `--cookies firefox`, `--cookies /path/to/cookies.txt`, place a gitignored file at `.scrollvault/cookies.txt`, or set `cookies_from_browser` in `.scrollvault/config.toml` (`SCROLLVAULT_COOKIES_BROWSER`).
- **Windows:** Chromium browsers (Chrome, Brave, Edge) lock their cookie DB while running and use App-Bound Encryption — use **Firefox** (`--cookies firefox`) or export a Netscape `.scrollvault/cookies.txt`.
- Batch `scrollvault sync` defaults to `--delay 2.0`s with `+0–40%` jitter, marks 404s `unavailable`, and marks transient errors `failed` (`scrollvault sync --retry-failed`).

</details>

<details>
<summary><strong>YouTube, Reddit, X threads &amp; web article extraction</strong></summary>

- **YouTube:** Long-form videos extract metadata, chapters, thumbnail, and cleaned VTT/SRT transcripts (`--skip-download`) in seconds; Shorts and uncaptioned clips (`<= 3 min`) fall back to full video analysis.
- **Reddit:** Fetches post text, top non-bot comments, outbound links, and preview images (plus `v.redd.it` videos via `yt-dlp`).
- **X / Twitter:** Multi-tweet author self-threads are stitched chronologically (`[1/N] ...`) via `gallery-dl`, with `t.co` links expanded into `## Tools, Libraries & Links Mentioned`.
- **Web articles:** Stdlib `HTMLParser` strips nav/scripts/footers, prefers `<article>`/`<main>`, preserves headings and `<pre>` blocks, and reads raw `text/markdown` directly.

</details>

<details>
<summary><strong>Models, embeddings, auto-linking &amp; cloud-synced vaults</strong></summary>

- **Models:** Defaults to `gemini-3.5-flash-lite` + `gemini-embedding-001` (768 dims as float32 BLOBs in `index.db`). Also supports OpenAI-compatible vision endpoints (`--analyzer openai`) and local Ollama (`--analyzer ollama`). Transient `429`/`5xx` errors retry with exponential backoff (`2s -> 5s -> 10s`), and uploaded remote videos are deleted immediately after analysis.
- **Auto-linking:** `scrollvault reindex --link` reuses local `item_embeddings` (0 extra API calls) to populate `## Related Saves` (`--min-similarity 0.82`) and flag near-duplicates (`--duplicate-threshold 0.93`).
- **Cloud-synced vaults (Google Drive / OneDrive / iCloud):** Set `local_state_dir = "auto"` in `.scrollvault/config.toml` (or `SCROLLVAULT_LOCAL_STATE_DIR=auto`) to keep `index.db` and `cache/` on local disk while Markdown notes and `Assets/` sync normally.

</details>

---

## Extending & Development

```bash
uv run pytest
```

- **Custom Analyzers:** Implement the `Analyzer` protocol in [`src/scrollvault/core/analyzer.py`](src/scrollvault/core/analyzer.py) alongside `gemini`, `openai`, `ollama`, and `stub`.
- **Custom Capture Channels:** Point an iOS Shortcut, browser extension, or webhook at `ScrollVault/inbox.txt` or `scrollvault add --queue-only <url>`.
- **Packaging:** Run `uv build` to generate sdist + wheel in `dist/`, then `uv publish`.

## Privacy & License

- **Local-First & Zero Telemetry:** No analytics, no tracking, no developer servers. Cookies are read locally in memory only, temporary MP4s are deleted after analysis, and `--analyzer ollama` / `stub` run 100% offline. See [`PRIVACY.md`](PRIVACY.md).
- **License:** [MIT](LICENSE)
