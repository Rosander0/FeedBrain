# ScrollVault

Turn your saved scroll—**Instagram Reels**, **photo posts & multi-slide carousels**, **X / Twitter videos & self-threads**, **YouTube long-form videos (transcripts & chapters)**, **Reddit threads**, and **web articles**—into an **Obsidian-native, hybrid-searchable knowledge base** that both you and your AI agents can query and apply.

## Why ScrollVault? (vs. AI Web Search)

Most saved Reels, carousels, and X posts sit trapped as unsearchable videos and screenshots you never revisit. Normal AI web search cannot replace them:

| | Standard AI Web Search | ScrollVault |
| --- | --- | --- |
| **Access to visual social media** | Cannot watch Instagram Reels, read multi-slide carousels, or inspect X videos behind logins | Downloads media via `yt-dlp` / `gallery-dl` and analyzes audio, video, and every slide with multimodal Gemini |
| **Signal & taste** | Returns generic SEO-ranked blog posts and boilerplate | Retrieves *your* curated saves plus your `## My Notes` overrides |
| **Speed & token cost** | Slow multi-page fetches and noisy HTML every session | Distills each post once into a scored Markdown playbook searchable offline via SQLite FTS5 in ~40–60ms |
| **Ownership** | Ephemeral chat context | Permanent, plain-Markdown Obsidian vault shared by you and any AI coding agent |

## See It in Action

### 1. Ingest a Reel or carousel

```bash
scrollvault add "https://www.instagram.com/reel/C8xYz123/" --tags frontend,css
```

### 2. Generated Obsidian note (`ScrollVault/Items/ig-C8xYz123-magnetic-hover-card-in-pure-css.md`)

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

### 3. Query from your AI agent

You ask your agent: *"Build a pricing card using that magnetic hover reel I saved."*

With [skill/SKILL.md](skill/SKILL.md) installed, the agent runs fast offline lookups before writing code:

```bash
scrollvault search "magnetic hover card" --min-score 3 --json
scrollvault show ig_C8xYz123
```

It pulls the exact CSS snippet, playbook steps, and your `## My Notes` preference—without re-watching the video or guessing from web search.

## Architecture ("One Core Engine, Multiple Thin Adapters")

- **`src/scrollvault/core/`**: Interface-agnostic engine (`ingest`, `fetcher`, `analyzer`, `embeddings`, `distill`, `vault`, `search`, `inbox`, `pipeline`).
- **`src/scrollvault/interfaces/`**: Thin adapters — `cli.py` (lazy-imported for ~40–60ms offline search startup), `mcp_server.py` (native MCP tools), and `telegram_bot.py` (private mobile capture bot).
- **`skill/SKILL.md`**: Portable agent skill (works in Antigravity, Claude Code, Cursor, etc.).
- **Obsidian Vault = Source of Truth**: Clean Markdown notes with 2-space YAML Properties, embedded thumbnails/slides, auto-updated Topic MOCs, auto-linked `## Related Saves` wikilinks + near-duplicate flags, and preserved `## My Notes` / custom tags on `--force` re-analysis. The SQLite FTS5 + vector index (`index.db`) is purely derived and rebuildable anytime via `scrollvault reindex --embed --link`.

## Quickstart

### 1. Clone & Install

Requires **Python >= 3.12** and **[uv](https://docs.astral.sh/uv/)**.

```bash
git clone https://github.com/Rosander0/ScrollVault.git && cd ScrollVault
uv sync --extra dev

# Optional: expose `scrollvault` globally on your PATH so agents can call it directly
uv tool install --editable .
```

### 2. Initialize inside your Obsidian Vault

```bash
uv run scrollvault init --vault /path/to/YourObsidianVault
```

This writes your default vault path to `~/.config/scrollvault/config.toml` (override anytime via `--vault` or `SCROLLVAULT_VAULT_PATH`) and creates:
- `YourObsidianVault/ScrollVault/Items/` — canonical Markdown notes
- `YourObsidianVault/ScrollVault/Assets/` — thumbnails & carousel slide images
- `YourObsidianVault/ScrollVault/Topics/` — auto-generated Topic MOCs
- `YourObsidianVault/.scrollvault/` — `config.toml`, `queue.json`, `.gitignore`, and derived `index.db`

### 3. Set your Gemini API key

```bash
# macOS / Linux
export GEMINI_API_KEY="your-api-key"

# Windows (PowerShell, persistent)
setx GEMINI_API_KEY "your-api-key"
```

*(You can also test the full pipeline offline with zero API calls by passing `--analyzer stub`.)*

### 4. Ingest & Search

```bash
# Watch a single Instagram Reel, Carousel (/p/), X post, YouTube video, Reddit thread, web article, or local file/folder
scrollvault add "https://www.instagram.com/reel/EXAMPLE/" --tags frontend,css
scrollvault add "https://www.youtube.com/watch?v=EXAMPLE"
scrollvault add "https://www.reddit.com/r/webdev/comments/EXAMPLE/post/"
scrollvault add "https://example.com/blog/great-article"

# Pass browser cookies or a Netscape cookies.txt for login-gated Instagram /p/ posts
scrollvault add "https://www.instagram.com/p/EXAMPLE/" --cookies firefox

# Import from Meta's official Instagram Data Export (filter by collection!)
scrollvault import ~/Downloads/saved_collections.json --collection "AI & Dev" --dry-run
scrollvault import ~/Downloads/saved_collections.json --collection "AI & Dev"
scrollvault sync --limit 10 --delay 3

# Search (fast offline FTS5 by default + automatic semantic fallback; supports uppercase OR)
scrollvault search "magnetic hover card" --min-score 3 --json
scrollvault search "tailwind OR glassmorphism" --domain frontend --json
scrollvault search "make my UI look less generic" --hybrid --json
scrollvault show ig_EXAMPLE
scrollvault status

# Backfill semantic embeddings + auto-link ## Related Saves & detect near-duplicates
scrollvault reindex --embed --link

# Distill a domain or collection into a Master Playbook, portable SKILL.md, or project rules
scrollvault distill --domain frontend --format playbook
scrollvault distill --collection gym --format skill --output ./SKILL.md
scrollvault distill --domain ai-agents --format rules --stdout

# Zero-friction pull straight from Instagram Saved, X Bookmarks, Reddit Saved, or YouTube Playlists
# Stops automatically at posts already in your vault; auto-tags collection/playlist names
scrollvault pull --dry-run
scrollvault pull --limit 5
scrollvault pull "https://www.instagram.com/YOUR_USER/saved/scrollvault/COLLECTION_ID/" --limit 5
scrollvault pull x --limit 5
scrollvault pull reddit --limit 5
scrollvault pull "https://www.youtube.com/playlist?list=PLAYLIST_ID" --limit 5

# Zero-friction capture inbox (paste links from phone into ScrollVault/inbox.txt)
scrollvault inbox
scrollvault inbox --watch --interval 15

# Private Telegram bot for forwarding Reels/X links from mobile (strict user allowlist)
export TELEGRAM_BOT_TOKEN="your-botfather-token"
export TELEGRAM_ALLOWED_USERS="123456789"
scrollvault bot

# Native MCP server (Claude Desktop, Cursor, Antigravity, Windsurf, etc.)
uv sync --extra mcp
scrollvault mcp
```

### 5. Connect to AI Agents (Skill or Native MCP Server)

**Option A — Portable Agent Skill** (zero extra deps, ~40–60ms CLI lookup):

```bash
mkdir -p ~/.gemini/config/skills/scrollvault
cp skill/SKILL.md ~/.gemini/config/skills/scrollvault/SKILL.md
```

**Option B — Native MCP Server** (exposes `search`, `show`, `add`, `pull`, `distill`, and `status`):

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

*(Offline FTS `search`, `show`, and `status` work with zero `env` keys; pass `GEMINI_API_KEY` inside `env` when your MCP client sanitizes child environment variables so `add`, `distill`, and `--hybrid` semantic search work seamlessly.)*

## FAQ & Practical Notes

- **Instagram, X, Reddit & YouTube authentication & rate limits**:
  - Public Instagram Reels, public X videos, and public YouTube videos usually work via `yt-dlp` without cookies.
  - Login-gated content—Instagram `/p/` carousels, `scrollvault pull` (Instagram Saved / Collections), X Bookmarks (`scrollvault pull x`), Reddit posts/videos (`v.redd.it`) & `scrollvault pull reddit`, and private YouTube playlists/Watch Later—uses browser cookies. Pass `--cookies <browser>` (e.g. `--cookies firefox`), `--cookies /path/to/cookies.txt`, drop a gitignored `cookies.txt` into `.scrollvault/cookies.txt` (auto-detected), or persist `cookies_from_browser` in `.scrollvault/config.toml` (or `SCROLLVAULT_COOKIES_BROWSER`).
  - *Windows note*: Chromium browsers (Chrome, Brave, Edge) lock their cookie database while running and use App-Bound Encryption on Windows—use **Firefox** (`--cookies firefox` or `firefox:<profile-dir>`) or export a Netscape `.scrollvault/cookies.txt` file instead.
  - For batch runs, `scrollvault sync` defaults to `--delay 2.0` seconds with random jitter (`+0–40%`), marks deleted/404 posts `unavailable`, and marks transient failures `failed` so you can resume cleanly with `scrollvault sync --retry-failed`.
- **YouTube long-form, Reddit & web articles**:
  - **YouTube**: Long-form videos extract metadata, chapters, thumbnail, and cleaned English VTT/SRT transcripts (`--skip-download`) in seconds without downloading huge MP4s; YouTube Shorts and short uncaptioned clips (`<= 3 min`) automatically fall back to full video analysis. `scrollvault pull "<playlist-url>"` syncs playlists and auto-tags the playlist title.
  - **Reddit**: Fetches post title, body, top non-bot comments, outbound links, and preview image (and downloads + analyzes `v.redd.it` videos via `yt-dlp` when `is_video` is true) using your signed-in Firefox cookies when needed.
  - **Web articles**: Stdlib `HTMLParser` strips navigation/scripts/footers, prefers `<article>`/`<main>`, preserves headings and `<pre>` code blocks, and reads raw `text/markdown` / `text/plain` directly with zero extra dependencies.
- **Auto-linked Obsidian graph (`## Related Saves`) & duplicate detection**:
  - `scrollvault reindex --link` (and automatic post-ingest linking) reuses your local `item_embeddings` with zero extra API calls to populate `## Related Saves` wikilinks. Defaults are empirically calibrated for `gemini-embedding-001` (`--min-similarity 0.82`, `--duplicate-threshold 0.93`) to eliminate cross-topic noise while catching true overlapping saves.
- **Analyzers & embeddings**:
  - Defaults to **`gemini-3.5-flash-lite`** for multimodal analysis and **`gemini-embedding-001`** (`768` dims, stored as compact float32 BLOBs inside `index.db`) for hybrid BM25 + cosine RRF search. Configure via `SCROLLVAULT_GEMINI_MODEL`, `SCROLLVAULT_EMBEDDING_MODEL`, or `.scrollvault/config.toml` (also honors `GOOGLE_API_KEY`).
  - **Pluggable backends**: Also supports **OpenAI / OpenAI-compatible vision APIs** (`--analyzer openai`, `OPENAI_API_KEY`, `SCROLLVAULT_OPENAI_BASE_URL`, `SCROLLVAULT_OPENAI_MODEL`) and **local Ollama** (`--analyzer ollama`, `SCROLLVAULT_OLLAMA_BASE_URL`, `SCROLLVAULT_OLLAMA_MODEL`), using `ffmpeg` keyframe extraction for videos.
  - Works on the Gemini API free tier and is low-cost on paid tiers. Temporary `429`/`500`/`503`/`504` and socket-reset errors automatically retry with exponential backoff (`2s → 5s → 10s`), and uploaded remote video files are deleted right after analysis.
- **X / Twitter threads & outbound links**:
  - Multi-tweet author self-threads are stitched in chronological order (`[1/N] ...`) via `gallery-dl`, and shortened `t.co` / caption URLs are expanded into real outbound links merged into `## Tools, Libraries & Links Mentioned`.
- **Prerequisites (`Python`, `uv`, `ffmpeg`)**:
  - **Python >= 3.12** and **`uv`** are required (`yt-dlp`, `gallery-dl`, `pyyaml`, and `google-genai` are installed automatically into the virtualenv).
  - **`ffmpeg`** (+ `ffprobe`) is strongly recommended: ScrollVault skips re-encoding MP4s already `<= 15 MB` and uses `ffmpeg` to downscale larger videos (`max_video_height = 720`), extract video thumbnails, and pull keyframe slides from fast-cut slideshow Reels. Temporary MP4s are deleted from `cache/` after each run.
- **Cloud-synced vaults (Google Drive / OneDrive / iCloud)**:
  - Set `local_state_dir = "auto"` in `.scrollvault/config.toml` (or `SCROLLVAULT_LOCAL_STATE_DIR=auto`) to keep `index.db` and transient `cache/` on local disk (`%LOCALAPPDATA%/scrollvault` or `~/.cache/scrollvault`) while your Markdown notes and `Assets/` stay in your cloud-synced Obsidian vault.

## Privacy & License

- **Local-First & Zero Telemetry**: ScrollVault has no analytics, no tracking, and no developer servers. Browser cookies are read locally in memory only, API keys stay in environment variables, temporary videos are auto-deleted after analysis, and `--analyzer ollama` / `stub` run 100% offline. See [PRIVACY.md](PRIVACY.md) for the full data-handling breakdown.
- **License**: [MIT](LICENSE)

## Extending & Publishing

- **Build & Publish to PyPI**: Run `uv build` to generate sdist + wheel in `dist/`, then `uv publish` (or install globally via `uv tool install scrollvault` once published).
- **Add Capture Channels**: Point an iOS Shortcut, browser extension, or webhook at `ScrollVault/inbox.txt`, `QueueStore.enqueue()`, or `scrollvault add --queue-only <url>`.
- **Add Custom Analyzers**: Implement the `Analyzer` protocol in `src/scrollvault/core/analyzer.py` alongside the built-in `gemini`, `openai`, `ollama`, and `stub` backends.
