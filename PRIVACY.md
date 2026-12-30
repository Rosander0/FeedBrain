# ScrollVault Privacy Policy & Data Handling

**Effective Date:** December 30, 2026

ScrollVault is a **local-first, open-source CLI and MCP server**. There are no ScrollVault developer servers, no user accounts, no analytics, no crash reporting, and no telemetry of any kind.

## 1. Data Minimization & Local Storage

Everything ScrollVault generates stays on your own machine (or inside the cloud-synced folder you explicitly choose, such as Google Drive, iCloud, or OneDrive):

- **Canonical Obsidian Vault (`<Vault>/ScrollVault/`)**: Markdown notes (`Items/`), lightweight thumbnails/carousel slides (`Assets/`), Topic MOCs & distilled playbooks (`Topics/`), and optional `inbox.txt`.
- **Vault Metadata (`<Vault>/.scrollvault/`)**: `config.toml`, `queue.json`, and `.gitignore` (which excludes `cookies.txt`, `index.db`, and `cache/` from git by default).
- **Derived Local Index & Cache**: `index.db` (SQLite FTS5 + float32 embeddings) and temporary downloads in `cache/`. When `local_state_dir = "auto"` is configured, both stay strictly on local disk (`%LOCALAPPDATA%/scrollvault` or `~/.cache/scrollvault`) and never sync to cloud storage.
- **Automatic Cleanup**: Temporary downloaded videos and frames in `cache/` are deleted automatically after each item finishes processing.

## 2. What Leaves Your Machine (Only When You Run Commands)

ScrollVault only makes outbound network requests when you explicitly invoke commands that require them:

| Action | Destination | Data Sent |
| --- | --- | --- |
| `scrollvault add` / `sync` / `pull` / `inbox` / `bot` | Target content platform (Instagram, X, YouTube, Reddit, or web URL) | Direct HTTP/`yt-dlp`/`gallery-dl` request from your machine to fetch the URL(s) you requested. |
| Analysis & Distillation (`--analyzer gemini`, default) | Google Gemini API (using *your* `GEMINI_API_KEY`) | Media, transcripts, captions, or selected notes for structured extraction/distillation. Uploaded remote Gemini video files are deleted immediately via `client.files.delete()` in a `finally` block. |
| Embeddings (`reindex --embed`, `--hybrid`, `--semantic`) | Google Gemini / OpenAI-compatible embedding endpoint | Note summary text or your search query string. |
| Alternative Analyzers (`--analyzer openai`) | Your configured `openai_base_url` | Extracted keyframes and text context. |
| Local / Offline Analyzers (`--analyzer ollama` or `stub`) | **Localhost only / None** | **Zero** content leaves your machine. |
| Offline FTS5 Search (`scrollvault search`, `show`, `list`, `status`) | **None** | 100% local SQLite FTS5 query (unless semantic fallback triggers when 0 FTS hits exist and embeddings are configured). |
| Native MCP Server (`scrollvault mcp`) | Local `stdio` pipe to your AI client | Runs locally on your machine; only calls external APIs if the AI client invokes `add`, `pull`, `distill`, or hybrid/semantic `search`. |
| Optional Telegram Bot (`scrollvault bot`) | Telegram Bot API (using *your* `TELEGRAM_BOT_TOKEN`) | Long-polling updates for messages strictly matching numeric IDs in `TELEGRAM_ALLOWED_USERS`; all other users are silently ignored. |

## 3. Browser Cookies & Credentials

- **API Keys**: Read exclusively from environment variables (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `SCROLLVAULT_OPENAI_API_KEY`, `TELEGRAM_BOT_TOKEN`). ScrollVault never writes API keys to `config.toml` or Markdown notes.
- **Browser Cookies**: When you configure `--cookies <browser>`, `cookies_from_browser`, or `.scrollvault/cookies.txt`, cookies are read **locally in memory** solely to authenticate requests to the originating platform (Instagram, X, Reddit, or YouTube) on your behalf. Cookies are **never** logged, written to Obsidian notes, shared with LLMs, or sent to any third party.

## 4. Third-Party Services & Acceptable Use

- When using third-party AI providers (Google Gemini, OpenAI) or cloud storage (Google Drive, OneDrive, iCloud), your data sent to those services is governed by their respective privacy policies and terms.
- You are responsible for complying with the terms of service and rate limits of the platforms whose content you save and archive for personal knowledge management, and for respecting copyright on saved materials.
- ScrollVault is provided "as is" under the [MIT License](LICENSE) without warranty.
