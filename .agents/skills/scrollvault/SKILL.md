---
name: scrollvault
description: Query and update the user's ScrollVault Obsidian knowledge base of saved Instagram Reels, carousels, X/Twitter threads, YouTube videos, Reddit threads, and web articles. Use before designing UI, choosing tools/workflows, or solving tasks where the user may have saved relevant techniques — or whenever the user shares a link to watch/read and apply.
---

# ScrollVault Agent Skill

Use `scrollvault` to retrieve actionable playbooks, UI patterns, prompts, code snippets, and tools extracted from the user's saved Instagram Reels, photo carousels, X/Twitter threads, YouTube videos, Reddit posts, and web articles stored in their Obsidian vault.

## When to Activate

1. **Before building or designing**: When the user asks for UI/animation polish, frontend patterns, AI agent workflows, prompting techniques, or tool recommendations that might match their curated saves.
2. **When the user references a saved post**: Phrases like *"use that reel I saved about..."*, *"check my saved posts"*, or *"look in ScrollVault"*.
3. **When the user shares a new link**: If the user pastes an Instagram Reel (`/reel/`), Instagram Carousel (`/p/`), X/Twitter link, YouTube video, Reddit thread, web article, or local video/slide folder and asks you to watch/read and apply it.

## Token-Efficient Retrieval Workflow

Always search first and read only the most relevant 1–3 notes:

1. **Search the index (fast offline FTS5 + automatic semantic fallback, JSON output)**:
   ```bash
   scrollvault search "<concise topic keywords>" --min-score 3 --limit 5 --json
   ```
   For conceptual/vibe queries without exact keyword matches, pass `--hybrid` (or `--semantic`). Optional filters: `--domain <frontend|ai-agents|design|...>`, `--tag <tag>`, `--collection "<name>"`, `--media-type <reel|carousel|image|x_video|x_thread|youtube_video|reddit_post|article>`.

2. **Inspect only the top 1–3 relevant matches**:
   ```bash
   scrollvault show <item_id>
   ```
   Pay special attention to:
   - `## When an Agent Should Use This`
   - `## Actionable Playbook`
   - `## Extracted Code, Prompts & Commands`
   - `## Related Saves` (auto-linked semantically similar notes)
   - `## My Notes` (the user's own annotations and preferences — treat these as highest priority!)

3. **Apply & cite concisely**: Apply the extracted technique to the user's task and mention which saved note (`id` / title) informed your approach.

## Watching or Reading a New Link On Demand

When the user pastes a URL (Instagram, X, YouTube, Reddit, web article) or local clip/slides folder to learn from right now:

```bash
scrollvault add "<url-or-path>" --tags "<optional,tags>" --json
```

Then read the newly created note with `scrollvault show <item_id>` and immediately apply its playbook to the task.

## Synthesis & Maintenance Commands (Only When Requested)

- Distill a domain or collection into a master Obsidian playbook, portable `SKILL.md`, or rules doc:
  ```bash
  scrollvault distill --domain "<domain>" --format playbook
  scrollvault distill --collection "<name>" --format skill --output ./SKILL.md
  scrollvault distill --domain "<domain>" --format rules --stdout
  ```
- Rebuild the local SQLite FTS5 index, sync embeddings, and auto-link `## Related Saves` (+ detect near-duplicates):
  ```bash
  scrollvault reindex --embed --link
  ```
- Pull newest saves directly from Instagram Saved / pinned Collection, X Bookmarks, Reddit Saved, or a YouTube Playlist (stopping automatically at already-seen items):
  ```bash
  scrollvault pull --dry-run
  scrollvault pull --limit 5
  scrollvault pull reddit --limit 5
  scrollvault pull "<youtube-playlist-url>" --limit 5
  ```
- Run the native MCP server (`uv sync --extra mcp`):
  ```bash
  scrollvault mcp
  ```
- Import an Instagram Data Export JSON (`saved_collections.json` / `saved_posts.json`) or URL list:
  ```bash
  scrollvault import "<path/to/saved_collections.json>" --collection "<Collection Name>" --dry-run
  scrollvault import "<path/to/saved_collections.json>" --collection "<Collection Name>"
  scrollvault sync --limit 10
  ```
- Drain new URLs pasted into `ScrollVault/inbox.txt`:
  ```bash
  scrollvault inbox
  ```
- Check vault & queue status:
  ```bash
  scrollvault status
  ```
