# FeedBrain

Turn your saved **Instagram Reels**, **photo posts & multi-slide carousels**, and **X / Twitter videos & image threads** into an **Obsidian-native, searchable knowledge base** that your AI agents can query and apply.

## Architecture ("One Core Engine, Multiple Thin Adapters")

- **`src/feedbrain/core/`**: Interface-agnostic engine (`ingest`, `fetcher`, `analyzer`, `vault`, `search`, `pipeline`).
- **`src/feedbrain/interfaces/cli.py`**: Thin CLI with lazy imports (~40–60ms search latency).
- **`skill/SKILL.md`**: Portable agent skill (works in Antigravity, Claude Code, Cursor, etc.).
- **Obsidian Vault = Source of Truth**: Clean Markdown notes with YAML Properties, embedded thumbnails/carousel slides, auto-updated Topic MOCs, and preserved `## My Notes`. The SQLite FTS5 index lives hidden in `.feedbrain/index.db` and is always rebuildable via `feedbrain reindex`.

## Quickstart

### 1. Install

```bash
cd /home/antigravity/feedbrain
uv sync --extra dev
```

*(Recommended: install `ffmpeg` on your machine for video downscaling, thumbnail extraction, static-image reel optimization, and rapid-cut slideshow keyframe extraction.)*

### 2. Initialize inside your Obsidian Vault

```bash
uv run feedbrain init --vault /path/to/YourObsidianVault
```

This creates:
- `YourObsidianVault/FeedBrain/Items/` — canonical Markdown notes
- `YourObsidianVault/FeedBrain/Assets/` — thumbnails & carousel slide images
- `YourObsidianVault/FeedBrain/Topics/` — auto-generated Topic MOCs
- `YourObsidianVault/.feedbrain/` — hidden config, queue, and rebuildable `index.db` (with `.gitignore` preconfigured)

### 3. Configure your API key

```bash
export GEMINI_API_KEY="your-api-key"
```

### 4. Watch Reels, Carousels, X Posts, or Local Clips

```bash
# Watch a single Instagram Reel, Carousel (/p/), X post, or local MP4/image folder
uv run feedbrain add "https://www.instagram.com/reel/EXAMPLE/" --tags frontend,css

# Import from Meta's official Instagram Data Export (filtering to work-relevant collections!)
uv run feedbrain import ~/Downloads/saved_collections.json --collection "AI & Dev" --dry-run
uv run feedbrain import ~/Downloads/saved_collections.json --collection "AI & Dev"
uv run feedbrain sync --limit 10 --delay 3

# Search (fast offline SQLite FTS5)
uv run feedbrain search "magnetic hover card" --min-score 3 --json
uv run feedbrain show ig_EXAMPLE
```

### 5. Install the Agent Skill

Copy `skill/SKILL.md` to your global Antigravity skills folder (or any project's `.agents/skills/`):

```bash
mkdir -p ~/.gemini/config/skills/feedbrain
cp skill/SKILL.md ~/.gemini/config/skills/feedbrain/SKILL.md
```

## Upgrading Later (Zero Rewrite)

- **Add an MCP Server**: Install the optional extra (`uv sync --extra mcp`) and add a thin `src/feedbrain/interfaces/mcp_server.py` calling `feedbrain.core.search.SearchIndex` and `feedbrain.core.pipeline.add_and_process`.
- **Add Capture Channels**: Point an iOS Shortcut, Telegram bot, or browser extension at `QueueStore.enqueue()` or `feedbrain add --queue-only <url>`.
- **Add Local/Other Analyzers**: Implement the `Analyzer` protocol in `src/feedbrain/core/analyzer.py` and select it via `FEEDBRAIN_ANALYZER` or `.feedbrain/config.toml`.
