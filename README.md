# FeedBrain

Turn your saved **Instagram Reels**, **photo posts & multi-slide carousels**, and **X / Twitter videos & image posts** into an **Obsidian-native, searchable knowledge base** that both you and your AI agents can query and apply.

## Why FeedBrain? (vs. AI Web Search)

Most saved Reels, carousels, and X posts sit trapped as unsearchable videos and screenshots you never revisit. Normal AI web search cannot replace them:

| | Standard AI Web Search | FeedBrain |
| --- | --- | --- |
| **Access to visual social media** | Cannot watch Instagram Reels, read multi-slide carousels, or inspect X videos behind logins | Downloads media via `yt-dlp` / `gallery-dl` and analyzes audio, video, and every slide with multimodal Gemini |
| **Signal & taste** | Returns generic SEO-ranked blog posts and boilerplate | Retrieves *your* curated saves plus your `## My Notes` overrides |
| **Speed & token cost** | Slow multi-page fetches and noisy HTML every session | Distills each post once into a scored Markdown playbook searchable offline via SQLite FTS5 in ~40–60ms |
| **Ownership** | Ephemeral chat context | Permanent, plain-Markdown Obsidian vault shared by you and any AI coding agent |

## See It in Action

### 1. Ingest a Reel or carousel

```bash
feedbrain add "https://www.instagram.com/reel/C8xYz123/" --tags frontend,css
```

### 2. Generated Obsidian note (`FeedBrain/Items/ig-C8xYz123-magnetic-hover-card-in-pure-css.md`)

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
  - feedbrain
  - frontend
  - css
  - micro-interactions
domain: frontend
signal_score: 5
watched_at: '2026-12-29'
analyzer: gemini-3.5-flash-lite
---

# Magnetic Hover Card in Pure CSS

![[FeedBrain/Assets/ig_C8xYz123/thumb.jpg|320]]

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
feedbrain search "magnetic hover card" --min-score 3 --json
feedbrain show ig_C8xYz123
```

It pulls the exact CSS snippet, playbook steps, and your `## My Notes` preference—without re-watching the video or guessing from web search.

## Architecture ("One Core Engine, Multiple Thin Adapters")

- **`src/feedbrain/core/`**: Interface-agnostic engine (`ingest`, `fetcher`, `analyzer`, `vault`, `search`, `pipeline`).
- **`src/feedbrain/interfaces/cli.py`**: Thin CLI with lazy imports (~40–60ms search startup; heavy deps are only imported on `add`/`sync`).
- **`skill/SKILL.md`**: Portable agent skill (works in Antigravity, Claude Code, Cursor, etc.).
- **Obsidian Vault = Source of Truth**: Clean Markdown notes with 2-space YAML Properties, embedded thumbnails/slides, auto-updated Topic MOCs, and preserved `## My Notes` / custom tags on `--force` re-analysis. The SQLite FTS5 index (`index.db`) is purely derived and rebuildable anytime via `feedbrain reindex`.

## Quickstart

### 1. Clone & Install

Requires **Python >= 3.12** and **[uv](https://docs.astral.sh/uv/)**.

```bash
git clone https://github.com/Rosander0/FeedBrain.git && cd FeedBrain
uv sync --extra dev

# Optional: expose `feedbrain` globally on your PATH so agents can call it directly
uv tool install --editable .
```

### 2. Initialize inside your Obsidian Vault

```bash
uv run feedbrain init --vault /path/to/YourObsidianVault
```

This writes your default vault path to `~/.config/feedbrain/config.toml` (override anytime via `--vault` or `FEEDBRAIN_VAULT_PATH`) and creates:
- `YourObsidianVault/FeedBrain/Items/` — canonical Markdown notes
- `YourObsidianVault/FeedBrain/Assets/` — thumbnails & carousel slide images
- `YourObsidianVault/FeedBrain/Topics/` — auto-generated Topic MOCs
- `YourObsidianVault/.feedbrain/` — `config.toml`, `queue.json`, `.gitignore`, and derived `index.db`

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
# Watch a single Instagram Reel, Carousel (/p/), X post, or local MP4/image folder
feedbrain add "https://www.instagram.com/reel/EXAMPLE/" --tags frontend,css

# Pass browser cookies or a Netscape cookies.txt for login-gated Instagram /p/ posts
feedbrain add "https://www.instagram.com/p/EXAMPLE/" --cookies firefox

# Import from Meta's official Instagram Data Export (filter by collection!)
feedbrain import ~/Downloads/saved_collections.json --collection "AI & Dev" --dry-run
feedbrain import ~/Downloads/saved_collections.json --collection "AI & Dev"
feedbrain sync --limit 10 --delay 3

# Search (fast offline SQLite FTS5; supports uppercase OR)
feedbrain search "magnetic hover card" --min-score 3 --json
feedbrain search "tailwind OR glassmorphism" --domain frontend --json
feedbrain show ig_EXAMPLE
feedbrain status
```

### 5. Install the Agent Skill

Copy `skill/SKILL.md` to your global skills folder (or any repo's `.agents/skills/`):

```bash
mkdir -p ~/.gemini/config/skills/feedbrain
cp skill/SKILL.md ~/.gemini/config/skills/feedbrain/SKILL.md
```

## FAQ & Practical Notes

- **Instagram / X authentication & rate limits**:
  - Public Instagram Reels and public X videos usually download via `yt-dlp` without cookies.
  - Instagram `/p/` photo/carousel posts and login-gated posts require cookies (`gallery-dl` otherwise receives `401 Unauthorized`). You can pass `--cookies <browser>` (e.g. `--cookies firefox`), pass `--cookies /path/to/cookies.txt`, drop a gitignored `cookies.txt` into `.feedbrain/cookies.txt` (auto-detected), or persist `cookies_from_browser` in `.feedbrain/config.toml` (or `FEEDBRAIN_COOKIES_BROWSER`).
  - *Windows note*: Chromium browsers (Chrome, Brave, Edge) lock their cookie database while running and use App-Bound Encryption on Windows—use **Firefox** (`--cookies firefox` or `firefox:<profile-dir>`) or export a Netscape `.feedbrain/cookies.txt` file instead.
  - For batch runs, `feedbrain sync` defaults to `--delay 2.0` seconds with random jitter (`+0–40%`), marks deleted/404 posts `unavailable`, and marks transient failures `failed` so you can resume cleanly with `feedbrain sync --retry-failed`.
- **Gemini model & cost**:
  - Defaults to **`gemini-3.5-flash-lite`** (configurable via `FEEDBRAIN_GEMINI_MODEL`, `feedbrain init --gemini-model ...`, or `gemini_model` in `.feedbrain/config.toml`; also honors `GOOGLE_API_KEY`).
  - Works on the Gemini API free tier and is low-cost on paid tiers. Temporary `429`/`500`/`503`/`504` and socket-reset errors automatically retry with exponential backoff (`2s → 5s → 10s`), and uploaded remote video files are deleted right after analysis.
- **Prerequisites (`Python`, `uv`, `ffmpeg`)**:
  - **Python >= 3.12** and **`uv`** are required (`yt-dlp`, `gallery-dl`, `pyyaml`, and `google-genai` are installed automatically into the virtualenv).
  - **`ffmpeg`** (+ `ffprobe`) is strongly recommended: FeedBrain skips re-encoding MP4s already `<= 15 MB` and uses `ffmpeg` to downscale larger videos (`max_video_height = 720`), extract video thumbnails, and pull keyframe slides from fast-cut slideshow Reels. Temporary MP4s are deleted from `cache/` after each run.
- **Cloud-synced vaults (Google Drive / OneDrive / iCloud)**:
  - Set `local_state_dir = "auto"` in `.feedbrain/config.toml` (or `FEEDBRAIN_LOCAL_STATE_DIR=auto`) to keep `index.db` and transient `cache/` on local disk (`%LOCALAPPDATA%/feedbrain` or `~/.cache/feedbrain`) while your Markdown notes and `Assets/` stay in your cloud-synced Obsidian vault.

## Upgrading Later (Zero Rewrite)

- **Add an MCP Server**: Install the optional extra (`uv sync --extra mcp`) and add a thin `src/feedbrain/interfaces/mcp_server.py` calling `feedbrain.core.search.SearchIndex` and `feedbrain.core.pipeline.add_and_process`.
- **Add Capture Channels**: Point an iOS Shortcut, Telegram bot, or browser extension at `QueueStore.enqueue()` or `feedbrain add --queue-only <url>`.
- **Add Local/Other Analyzers**: Implement the `Analyzer` protocol in `src/feedbrain/core/analyzer.py` and select it via `FEEDBRAIN_ANALYZER` or `.feedbrain/config.toml`.
