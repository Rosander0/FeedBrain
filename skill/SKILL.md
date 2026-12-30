---
name: scrollvault
description: Query and update the user's ScrollVault Obsidian knowledge base of saved Instagram Reels, carousels, and X/Twitter posts. Use before designing UI, choosing tools/workflows, or solving tasks where the user may have saved relevant techniques — or whenever the user shares a Reel/post URL to watch and apply.
---

# ScrollVault Agent Skill

Use `scrollvault` to retrieve actionable playbooks, UI patterns, prompts, code snippets, and tools extracted from the user's saved Instagram Reels, photo carousels, and X/Twitter posts stored in their Obsidian vault.

## When to Activate

1. **Before building or designing**: When the user asks for UI/animation polish, frontend patterns, AI agent workflows, prompting techniques, or tool recommendations that might match their curated saves.
2. **When the user references a saved post**: Phrases like *"use that reel I saved about..."*, *"check my saved posts"*, or *"look in ScrollVault"*.
3. **When the user shares a new link**: If the user pastes an Instagram Reel (`/reel/`), Instagram Carousel (`/p/`), X/Twitter link, or local video/slide folder and asks you to watch/read and apply it.

## Token-Efficient Retrieval Workflow

Always search first and read only the most relevant 1–3 notes:

1. **Search the index (fast offline FTS5 + automatic semantic fallback, JSON output)**:
   ```bash
   scrollvault search "<concise topic keywords>" --min-score 3 --limit 5 --json
   ```
   For conceptual/vibe queries without exact keyword matches, pass `--hybrid` (or `--semantic`). Optional filters: `--domain <frontend|ai-agents|design|...>`, `--tag <tag>`, `--collection "<name>"`, `--media-type <reel|carousel|image|x_video|x_thread>`.

2. **Inspect only the top 1–3 relevant matches**:
   ```bash
   scrollvault show <item_id>
   ```
   Pay special attention to:
   - `## When an Agent Should Use This`
   - `## Actionable Playbook`
   - `## Extracted Code, Prompts & Commands`
   - `## My Notes` (the user's own annotations and preferences — treat these as highest priority!)

3. **Apply & cite concisely**: Apply the extracted technique to the user's task and mention which saved note (`id` / title) informed your approach.

## Watching a New Reel, Carousel, or X Post On Demand

When the user pastes a URL or local clip/slides folder to learn from right now:

```bash
scrollvault add "<url-or-path>" --tags "<optional,tags>" --json
```

Then read the newly created note with `scrollvault show <item_id>` and immediately apply its playbook to the task.

## Maintenance Commands (Only When Requested)

- Import an Instagram Data Export JSON (`saved_collections.json` / `saved_posts.json`) or URL list:
  ```bash
  scrollvault import "<path/to/saved_collections.json>" --collection "<Collection Name>" --dry-run
  scrollvault import "<path/to/saved_collections.json>" --collection "<Collection Name>"
  scrollvault sync --limit 10
  ```
- Rebuild the local SQLite FTS5 + semantic vector index after manual edits in Obsidian:
  ```bash
  scrollvault reindex --embed
  ```
- Pull newest saves directly from Instagram Saved (or X Bookmarks), stopping automatically at already-seen items:
  ```bash
  scrollvault pull --dry-run
  scrollvault pull --limit 5
  ```
- Drain new URLs pasted into `ScrollVault/inbox.txt`:
  ```bash
  scrollvault inbox
  ```
- Check vault & queue status:
  ```bash
  scrollvault status
  ```
