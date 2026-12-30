"""Configuration and Obsidian vault path management for ScrollVault."""

from __future__ import annotations

import hashlib
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GLOBAL_CONFIG_DIR = Path.home() / ".config" / "scrollvault"
GLOBAL_CONFIG_FILE = GLOBAL_CONFIG_DIR / "config.toml"
VAULT_META_DIRNAME = ".scrollvault"


def _default_local_cache_base() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "scrollvault"
    return Path.home() / ".cache" / "scrollvault"


def _escape_toml_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _find_vault_upwards(start: Path) -> Path | None:
    current = start.resolve()
    for candidate in (current, *current.parents):
        if (candidate / VAULT_META_DIRNAME).is_dir():
            return candidate
    return None


@dataclass
class ScrollVaultConfig:
    """Resolved runtime configuration bound to an Obsidian vault."""

    vault_path: Path
    root_folder: str = "ScrollVault"
    analyzer: str = "gemini"
    gemini_model: str = "gemini-3.5-flash-lite"
    max_video_height: int = 720
    keep_carousel_assets: bool = True
    keep_thumbnails: bool = True
    update_topic_mocs: bool = True
    cookies_from_browser: str = ""
    local_state_dir: str = ""
    embedding_model: str = "gemini-embedding-001"
    embedding_dims: int = 768
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "gemma3"
    telegram_allowed_users: str = ""
    pull_url: str = ""

    @property
    def meta_dir(self) -> Path:
        return self.vault_path / VAULT_META_DIRNAME

    @property
    def state_dir(self) -> Path:
        """Local directory for SQLite index.db and transient cache (avoids cloud-sync locks)."""
        spec = self.local_state_dir.strip()
        if not spec:
            return self.meta_dir
        if spec.lower() == "auto":
            digest = hashlib.sha256(str(self.vault_path.resolve()).encode("utf-8")).hexdigest()[:12]
            return _default_local_cache_base() / digest
        return Path(spec).expanduser().resolve()

    @property
    def vault_config_path(self) -> Path:
        return self.meta_dir / "config.toml"

    @property
    def index_db_path(self) -> Path:
        return self.state_dir / "index.db"

    @property
    def queue_path(self) -> Path:
        return self.meta_dir / "queue.json"

    @property
    def cache_dir(self) -> Path:
        return self.state_dir / "cache"

    @property
    def kb_root(self) -> Path:
        return self.vault_path / self.root_folder

    @property
    def items_dir(self) -> Path:
        return self.kb_root / "Items"

    @property
    def assets_dir(self) -> Path:
        return self.kb_root / "Assets"

    @property
    def topics_dir(self) -> Path:
        return self.kb_root / "Topics"

    @property
    def inbox_path(self) -> Path:
        return self.kb_root / "inbox.txt"

    def ensure_dirs(self) -> None:
        for directory in (
            self.meta_dir,
            self.state_dir,
            self.cache_dir,
            self.items_dir,
            self.assets_dir,
            self.topics_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def resolve_vault_path(
    explicit_vault: str | Path | None = None,
    cwd: Path | None = None,
) -> Path:
    """Resolve the Obsidian vault path from CLI arg, env var, global config, or CWD."""
    if explicit_vault:
        return Path(explicit_vault).expanduser().resolve()

    env_vault = os.environ.get("SCROLLVAULT_VAULT_PATH", "").strip()
    if env_vault:
        return Path(env_vault).expanduser().resolve()

    detected = _find_vault_upwards(cwd or Path.cwd())
    if detected is not None:
        return detected

    global_cfg = _load_toml(GLOBAL_CONFIG_FILE)
    if global_cfg.get("vault_path"):
        return Path(str(global_cfg["vault_path"])).expanduser().resolve()

    raise FileNotFoundError(
        "Could not locate a ScrollVault Obsidian vault. Run `scrollvault init --vault <path>` "
        "or set the SCROLLVAULT_VAULT_PATH environment variable."
    )


def load_config(
    explicit_vault: str | Path | None = None,
    cwd: Path | None = None,
) -> ScrollVaultConfig:
    """Load ScrollVaultConfig by merging global config, vault config, and env vars."""
    vault_path = resolve_vault_path(explicit_vault=explicit_vault, cwd=cwd)
    global_cfg = _load_toml(GLOBAL_CONFIG_FILE)
    vault_cfg = _load_toml(vault_path / VAULT_META_DIRNAME / "config.toml")

    merged: dict[str, Any] = {**global_cfg, **vault_cfg}

    return ScrollVaultConfig(
        vault_path=vault_path,
        root_folder=os.environ.get("SCROLLVAULT_ROOT_FOLDER")
        or str(merged.get("root_folder", "ScrollVault")),
        analyzer=os.environ.get("SCROLLVAULT_ANALYZER")
        or str(merged.get("analyzer", "gemini")),
        gemini_model=os.environ.get("SCROLLVAULT_GEMINI_MODEL")
        or str(merged.get("gemini_model", "gemini-3.5-flash-lite")),
        max_video_height=int(merged.get("max_video_height", 720)),
        keep_carousel_assets=bool(merged.get("keep_carousel_assets", True)),
        keep_thumbnails=bool(merged.get("keep_thumbnails", True)),
        update_topic_mocs=bool(merged.get("update_topic_mocs", True)),
        cookies_from_browser=os.environ.get("SCROLLVAULT_COOKIES_BROWSER")
        or str(merged.get("cookies_from_browser", "")),
        local_state_dir=os.environ.get("SCROLLVAULT_LOCAL_STATE_DIR")
        or str(merged.get("local_state_dir", "")),
        embedding_model=os.environ.get("SCROLLVAULT_EMBEDDING_MODEL")
        or str(merged.get("embedding_model", "gemini-embedding-001")),
        embedding_dims=int(
            os.environ.get("SCROLLVAULT_EMBEDDING_DIMS")
            or merged.get("embedding_dims", 768)
        ),
        openai_base_url=os.environ.get("SCROLLVAULT_OPENAI_BASE_URL")
        or str(merged.get("openai_base_url", "https://api.openai.com/v1")),
        openai_model=os.environ.get("SCROLLVAULT_OPENAI_MODEL")
        or str(merged.get("openai_model", "gpt-4o-mini")),
        ollama_base_url=os.environ.get("SCROLLVAULT_OLLAMA_BASE_URL")
        or str(merged.get("ollama_base_url", "http://localhost:11434/v1")),
        ollama_model=os.environ.get("SCROLLVAULT_OLLAMA_MODEL")
        or str(merged.get("ollama_model", "gemma3")),
        telegram_allowed_users=os.environ.get("TELEGRAM_ALLOWED_USERS")
        or str(merged.get("telegram_allowed_users", "")),
        pull_url=os.environ.get("SCROLLVAULT_PULL_URL")
        or str(merged.get("pull_url", "")),
    )


def save_global_default_vault(vault_path: Path) -> None:
    """Persist default vault_path to ~/.config/scrollvault/config.toml."""
    GLOBAL_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    escaped = _escape_toml_string(str(vault_path.resolve()))
    GLOBAL_CONFIG_FILE.write_text(
        f'# ScrollVault global defaults\nvault_path = "{escaped}"\n',
        encoding="utf-8",
    )


def init_vault(
    vault_path: str | Path,
    *,
    root_folder: str = "ScrollVault",
    analyzer: str = "gemini",
    gemini_model: str = "gemini-3.5-flash-lite",
    set_global_default: bool = True,
) -> ScrollVaultConfig:
    """Initialize a ScrollVault directory layout inside an Obsidian vault."""
    resolved = Path(vault_path).expanduser().resolve()
    config = ScrollVaultConfig(
        vault_path=resolved,
        root_folder=root_folder,
        analyzer=analyzer,
        gemini_model=gemini_model,
    )
    config.ensure_dirs()

    if not config.vault_config_path.exists():
        config.vault_config_path.write_text(
            "\n".join(
                [
                    "# ScrollVault vault configuration",
                    f'root_folder = "{_escape_toml_string(root_folder)}"',
                    f'analyzer = "{_escape_toml_string(analyzer)}"',
                    f'gemini_model = "{_escape_toml_string(gemini_model)}"',
                    f"max_video_height = {config.max_video_height}",
                    f"keep_carousel_assets = {'true' if config.keep_carousel_assets else 'false'}",
                    f"keep_thumbnails = {'true' if config.keep_thumbnails else 'false'}",
                    f"update_topic_mocs = {'true' if config.update_topic_mocs else 'false'}",
                    'cookies_from_browser = ""',
                    'local_state_dir = ""',
                    f'embedding_model = "{_escape_toml_string(config.embedding_model)}"',
                    f"embedding_dims = {config.embedding_dims}",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    gitignore = config.meta_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(
            "# Derived local index & transient media downloads (rebuild with `scrollvault reindex`)\n"
            "index.db\n"
            "index.db-shm\n"
            "index.db-wal\n"
            "cache/\n"
            "cookies.txt\n",
            encoding="utf-8",
        )

    if not config.queue_path.exists():
        config.queue_path.write_text("[]\n", encoding="utf-8")

    if set_global_default:
        save_global_default_vault(resolved)

    return config
