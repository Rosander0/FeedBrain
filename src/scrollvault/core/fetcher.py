"""Media router and fetcher: yt-dlp (video), gallery-dl (images/carousels), and ffmpeg prep."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from scrollvault.config import ScrollVaultConfig
from scrollvault.models import MediaBundle, MediaType, QueueItem

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.IGNORECASE)
_INTERNAL_MEDIA_HOSTS = {
    "t.co",
    "pic.twitter.com",
    "pbs.twimg.com",
    "video.twimg.com",
    "cdninstagram.com",
    "fbcdn.net",
}

_UNAVAILABLE_PATTERNS = (
    "404",
    "not found",
    "private",
    "removed",
    "deleted",
    "unavailable",
    "requested content is not available",
    "status code 404",
)

_AUTH_REQUIRED_PATTERNS = (
    "401 unauthorized",
    "login required",
    "authentication required",
    "http error 401",
)


def _is_auth_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(pattern in lowered for pattern in _AUTH_REQUIRED_PATTERNS)


class MediaFetchError(RuntimeError):
    """Transient or unexpected download error."""


class MediaUnavailableError(MediaFetchError):
    """Content is permanently unavailable, deleted, or private."""


def _is_unavailable_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(pattern in lowered for pattern in _UNAVAILABLE_PATTERNS)


def choose_fetch_strategy(item: QueueItem) -> str:
    """Route a QueueItem to the optimal fetcher: local, gallery_first, or video_first."""
    if item.platform == "local":
        return "local"
    url_lower = item.source_url.lower()
    if item.platform == "instagram" and "/p/" in url_lower:
        return "gallery_first"
    if item.platform == "x":
        return "gallery_first"
    return "video_first"


def _resolve_tool(name: str) -> str:
    """Prefer binaries co-located with the current Python venv before falling back to PATH."""
    return (
        shutil.which(name, path=str(Path(sys.executable).parent))
        or shutil.which(name)
        or name
    )


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def has_ffprobe() -> bool:
    return shutil.which("ffprobe") is not None


def _run_cmd(cmd: list[str], *, cwd: Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_video_duration(video_path: Path) -> float | None:
    """Return video duration in seconds via ffprobe if available."""
    if not has_ffprobe():
        return None
    try:
        proc = _run_cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def compress_video(
    src: Path, dst: Path, *, max_height: int = 720, skip_under_bytes: int = 15 * 1024 * 1024
) -> Path:
    """Downscale large videos to save multimodal upload bandwidth and tokens."""
    if not has_ffmpeg():
        return src
    if src.suffix.lower() == ".mp4" and src.is_file() and src.stat().st_size <= skip_under_bytes:
        return src
    scale_filter = f"scale=-2:'min({max_height},ih)'"
    try:
        proc = _run_cmd(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src),
                "-vf",
                scale_filter,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return src
    if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
        return dst
    return src


def extract_thumbnail(video_path: Path, out_path: Path) -> Path | None:
    """Extract a representative JPEG thumbnail from a video."""
    if not has_ffmpeg():
        return None
    for extra in (["-ss", "00:00:00.5"], []):
        try:
            proc = _run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    *extra,
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(out_path),
                ],
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            continue
        if proc.returncode == 0 and out_path.is_file():
            return out_path
    return None


def inspect_video_slides(
    video_path: Path,
    work_dir: Path,
    *,
    duration_seconds: float | None = None,
    max_slides: int = 12,
) -> tuple[bool, list[Path]]:
    """Detect fast-cut slideshow reels and extract crisp slide frames.

    Returns (is_slideshow, extracted_slide_paths).
    """
    if not has_ffmpeg():
        return False, []

    slides_dir = work_dir / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)

    # Probe scene-change timestamps
    try:
        proc = _run_cmd(
            [
                "ffmpeg",
                "-i",
                str(video_path),
                "-filter:v",
                "select='gt(scene,0.35)',showinfo",
                "-f",
                "null",
                "-",
            ],
            timeout=45,
        )
    except subprocess.TimeoutExpired:
        return False, []
    scene_timestamps = [
        float(m) for m in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr)
    ]

    duration = duration_seconds or get_video_duration(video_path) or 0.0

    # Rapid-cut slideshow reel (>= 3 hard cuts and >= 0.4 cuts/sec)
    if len(scene_timestamps) >= 3 and duration > 0 and (len(scene_timestamps) / duration) >= 0.4:
        out_pattern = str(slides_dir / "slide_%02d.jpg")
        try:
            extract_proc = _run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(video_path),
                    "-vf",
                    "select='eq(n,0)+gt(scene,0.35)'",
                    "-vsync",
                    "vfr",
                    "-frames:v",
                    str(max_slides),
                    "-q:v",
                    "3",
                    out_pattern,
                ],
                timeout=45,
            )
        except subprocess.TimeoutExpired:
            return False, []
        if extract_proc.returncode == 0:
            frames = sorted(slides_dir.glob("slide_*.jpg"))
            if len(frames) >= 2:
                return True, frames

    return False, []


def extract_video_keyframes(
    video_path: Path,
    out_dir: Path,
    *,
    max_frames: int = 8,
    duration_seconds: float | None = None,
) -> list[Path]:
    """Sample evenly spaced JPEG keyframes from a video (used by vision-only LLM backends)."""
    if not has_ffmpeg() or not video_path.is_file():
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = duration_seconds or get_video_duration(video_path) or 0.0
    fps = max(0.1, max_frames / duration) if duration > 1.0 else 1.0
    out_pattern = str(out_dir / "keyframe_%02d.jpg")
    try:
        proc = _run_cmd(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(video_path),
                "-vf",
                f"fps={fps:.4f},scale='min(1024,iw)':-2",
                "-frames:v",
                str(max_frames),
                "-q:v",
                "3",
                out_pattern,
            ],
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return []
    if proc.returncode != 0:
        return []
    return sorted(out_dir.glob("keyframe_*.jpg"))


def _is_outbound_url(url: str, *, source_url: str = "") -> bool:
    cleaned = url.strip().rstrip(".,;:!?)]>")
    if not cleaned.lower().startswith(("http://", "https://")):
        return False
    if source_url and cleaned.rstrip("/") == source_url.rstrip("/"):
        return False
    host = urlparse(cleaned).netloc.lower().removeprefix("www.")
    if not host or any(host == bad or host.endswith(f".{bad}") for bad in _INTERNAL_MEDIA_HOSTS):
        return False
    # Ignore self-links pointing to Instagram/X media posts themselves
    if host in {"instagram.com", "instagr.am"} and any(
        seg in cleaned.lower() for seg in ("/reel/", "/reels/", "/p/", "/tv/")
    ):
        return False
    if host in {"x.com", "twitter.com"} and "/status/" in cleaned.lower():
        return False
    return True


def extract_outbound_links(
    text: str,
    metadata_list: list[dict[str, Any]] | None = None,
    *,
    source_url: str = "",
) -> list[str]:
    """Extract and deduplicate real outbound links from captions, threads, and tweet entities."""
    candidates: list[str] = []
    for meta in metadata_list or []:
        if not isinstance(meta, dict):
            continue
        # Tweet entities.urls / gallery-dl urls list (already expanded from t.co)
        entities = meta.get("entities")
        if isinstance(entities, dict):
            for u in entities.get("urls") or []:
                if isinstance(u, dict) and u.get("expanded_url"):
                    candidates.append(str(u["expanded_url"]))
        for key in ("urls", "links"):
            raw_urls = meta.get(key)
            if isinstance(raw_urls, list):
                for u in raw_urls:
                    if isinstance(u, str):
                        candidates.append(u)
                    elif isinstance(u, dict):
                        val = u.get("expanded_url") or u.get("url")
                        if val:
                            candidates.append(str(val))
        for text_key in ("content", "full_text", "description", "caption"):
            val = meta.get(text_key)
            if isinstance(val, str):
                candidates.extend(_URL_IN_TEXT_RE.findall(val))

    if text:
        candidates.extend(_URL_IN_TEXT_RE.findall(text))

    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        cleaned = raw.strip().rstrip(".,;:!?)]>")
        if not _is_outbound_url(cleaned, source_url=source_url):
            continue
        key = cleaned.lower().rstrip("/")
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def stitch_x_thread_metadata(
    meta_records: list[dict[str, Any]],
    *,
    source_url: str = "",
) -> tuple[str, str, list[str], int]:
    """Stitch chronologically ordered author self-thread tweets from gallery-dl metadata.

    Returns (stitched_text, creator, outbound_links, tweet_count).
    """
    if not meta_records:
        return "", "", [], 0

    # Deduplicate tweets by tweet_id (gallery-dl writes one JSON per image in a multi-image tweet)
    by_tweet: dict[str, dict[str, Any]] = {}
    for rec in meta_records:
        if not isinstance(rec, dict):
            continue
        tid = str(rec.get("tweet_id") or rec.get("id_str") or rec.get("rest_id") or len(by_tweet))
        if tid not in by_tweet:
            by_tweet[tid] = rec

    tweets = list(by_tweet.values())

    def _sort_key(rec: dict[str, Any]) -> tuple[int, str]:
        tid = str(rec.get("tweet_id") or rec.get("id_str") or rec.get("rest_id") or "0")
        return (int(tid) if tid.isdigit() else 0, str(rec.get("date") or ""))

    tweets.sort(key=_sort_key)

    # Identify root tweet author (matching status ID in source_url if available, else earliest tweet)
    root_tid_match = re.search(r"/status/(\d+)", source_url)
    root_rec = next(
        (r for r in tweets if root_tid_match and str(r.get("tweet_id") or r.get("id_str")) == root_tid_match.group(1)),
        tweets[0],
    )
    root_creator = _extract_creator_from_meta(root_rec)

    # Filter to author's own thread posts when creator is known
    author_tweets = [
        r for r in tweets if not root_creator or _extract_creator_from_meta(r).lower() == root_creator.lower()
    ] or tweets

    texts: list[str] = []
    for rec in author_tweets:
        body = _extract_caption_from_meta(rec)
        if body and (not texts or body != texts[-1]):
            texts.append(body)

    if len(texts) > 1:
        stitched = "\n\n".join(f"[{i}/{len(texts)}] {t}" for i, t in enumerate(texts, start=1))
    else:
        stitched = texts[0] if texts else ""

    outbound = extract_outbound_links(stitched, author_tweets, source_url=source_url)
    return stitched, root_creator, outbound, len(texts)


def _extract_caption_from_meta(meta: dict[str, Any]) -> str:
    for key in ("description", "caption", "content", "full_text", "title"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_creator_from_meta(meta: dict[str, Any]) -> str:
    fallback = ""
    for key in ("username", "uploader_id", "channel", "uploader", "author"):
        val = meta.get(key)
        handle = ""
        if isinstance(val, str) and val.strip():
            handle = val.strip()
        elif isinstance(val, dict):
            raw = val.get("name") or val.get("nick") or val.get("username")
            if isinstance(raw, str) and raw.strip():
                handle = raw.strip()
        if not handle:
            continue
        if key == "uploader_id" and handle.lstrip("@").isdigit():
            fallback = fallback or f"@{handle.lstrip('@')}"
            continue
        return handle if handle.startswith("@") else f"@{handle}"
    return fallback


def _fetch_local(item: QueueItem, work_dir: Path, config: ScrollVaultConfig) -> MediaBundle:
    path = Path(item.source_url).expanduser().resolve()
    if not path.exists():
        raise MediaUnavailableError(f"Local path does not exist: {path}")

    if path.is_dir():
        images = sorted(
            p for p in path.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        )
        videos = sorted(
            p for p in path.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        )
        if images:
            return MediaBundle(
                item_id=item.id,
                source_url=item.source_url,
                platform="local",
                media_type="carousel" if len(images) > 1 else "image",
                title_hint=path.name,
                image_paths=images,
                thumbnail_path=images[0],
                collections=list(item.collections),
                tags=list(item.tags),
                user_note=item.user_note,
            )
        if videos:
            path = videos[0]
        else:
            raise MediaUnavailableError(f"No supported media files found in directory: {path}")

    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return MediaBundle(
            item_id=item.id,
            source_url=item.source_url,
            platform="local",
            media_type="image",
            title_hint=path.stem,
            image_paths=[path],
            thumbnail_path=path,
            collections=list(item.collections),
            tags=list(item.tags),
            user_note=item.user_note,
        )

    if suffix in VIDEO_EXTENSIONS:
        duration = get_video_duration(path)
        compressed = compress_video(
            path, work_dir / "compressed.mp4", max_height=config.max_video_height
        )
        thumb = extract_thumbnail(compressed, work_dir / "thumb.jpg")
        is_slide, slides = inspect_video_slides(
            compressed, work_dir, duration_seconds=duration
        )
        media_type: MediaType = "slideshow_reel" if is_slide else "video"
        return MediaBundle(
            item_id=item.id,
            source_url=item.source_url,
            platform="local",
            media_type=media_type,
            title_hint=path.stem,
            duration_seconds=duration,
            video_path=compressed,
            image_paths=slides,
            thumbnail_path=thumb or (slides[0] if slides else None),
            collections=list(item.collections),
            tags=list(item.tags),
            user_note=item.user_note,
        )

    raise MediaUnavailableError(f"Unsupported local file format: {path.suffix}")


def _cookie_args(cookies_source: str, config: ScrollVaultConfig) -> list[str]:
    """Return yt-dlp/gallery-dl cookie CLI flags for a cookies.txt file or browser name."""
    spec = (cookies_source or config.cookies_from_browser).strip()
    if spec:
        candidate = Path(spec).expanduser()
        if candidate.is_file():
            return ["--cookies", str(candidate.resolve())]
        return ["--cookies-from-browser", spec]
    default_file = config.meta_dir / "cookies.txt"
    if default_file.is_file():
        return ["--cookies", str(default_file)]
    return []


def _fetch_with_gallery_dl(
    item: QueueItem,
    work_dir: Path,
    config: ScrollVaultConfig,
    *,
    cookies_browser: str = "",
) -> MediaBundle | None:
    """Download photo posts, carousels, or X image/video posts via gallery-dl."""
    gdl_dir = work_dir / "gallery"
    gdl_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        _resolve_tool("gallery-dl"),
        "--directory",
        str(gdl_dir),
        "--write-metadata",
        "--no-mtime",
    ]
    if item.platform == "x":
        # Expand author self-reply threads and capture text-only thread tweets
        cmd.extend(
            [
                "-o",
                "extractor.twitter.conversations=true",
                "-o",
                "extractor.twitter.replies=self",
                "-o",
                "extractor.twitter.text-tweets=true",
            ]
        )
    cmd.extend(_cookie_args(cookies_browser, config))
    cmd.append(item.source_url)

    try:
        proc = _run_cmd(cmd, timeout=120)
    except FileNotFoundError:
        return None

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        # On X without cookies, gallery-dl prints 'Unavailable' on auth-gated endpoints even when yt-dlp works
        if _is_unavailable_error(err) and not (item.platform == "x" and not _cookie_args(cookies_browser, config)):
            raise MediaUnavailableError(err or "Content unavailable")
        if _is_auth_error(err):
            hint = (
                "Chrome on Windows locks its Cookies DB while open — close Chrome, use Firefox, "
                "or export Instagram cookies to .scrollvault/cookies.txt."
                if "permission denied" in err.lower()
                else "Pass --cookies <browser|cookies.txt>, place .scrollvault/cookies.txt, or set "
                "cookies_from_browser in .scrollvault/config.toml."
            )
            raise MediaFetchError(
                f"Authentication required by {item.platform} ({err.splitlines()[-1]}). {hint}"
            )

    files = sorted(p for p in gdl_dir.rglob("*") if p.is_file())
    meta_files = [p for p in files if p.suffix.lower() == ".json"]
    images = [p for p in files if p.suffix.lower() in IMAGE_EXTENSIONS]
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]

    meta_records: list[dict[str, Any]] = []
    merged_meta: dict[str, Any] = {}
    for mf in meta_files:
        try:
            loaded = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta_records.append(loaded)
                merged_meta.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    tweet_count = 0
    if item.platform == "x" and meta_records:
        caption, creator, outbound_links, tweet_count = stitch_x_thread_metadata(
            meta_records, source_url=item.source_url
        )
    else:
        caption = _extract_caption_from_meta(merged_meta)
        creator = _extract_creator_from_meta(merged_meta)
        outbound_links = extract_outbound_links(caption, meta_records, source_url=item.source_url)

    # Allow text-only X threads/posts when caption text was successfully extracted
    if not images and not videos and not (item.platform == "x" and caption):
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise MediaFetchError(err or "gallery-dl failed to download media.")
        return None

    title_hint = str(merged_meta.get("title") or caption[:80] or item.id).strip()

    # If gallery-dl fetched video(s)
    if videos and not images:
        raw_video = videos[0]
        duration = get_video_duration(raw_video)
        compressed = compress_video(
            raw_video, work_dir / "compressed.mp4", max_height=config.max_video_height
        )
        thumb = extract_thumbnail(compressed, work_dir / "thumb.jpg")
        is_slide, slides = inspect_video_slides(
            compressed, work_dir, duration_seconds=duration
        )
        if item.platform == "x":
            mtype: MediaType = "x_thread" if tweet_count > 1 else "x_video"
        elif is_slide:
            mtype = "slideshow_reel"
        else:
            mtype = "reel" if item.platform == "instagram" else "video"
        return MediaBundle(
            item_id=item.id,
            source_url=item.source_url,
            platform=item.platform,
            media_type=mtype,
            creator=creator,
            caption=caption,
            title_hint=title_hint,
            duration_seconds=duration,
            video_path=compressed,
            image_paths=slides,
            thumbnail_path=thumb,
            collections=list(item.collections),
            tags=list(item.tags),
            user_note=item.user_note,
            outbound_links=outbound_links,
            raw_metadata=merged_meta,
        )

    # Photo post, carousel, or X image/text thread (possibly with embedded video too)
    video_path: Path | None = None
    duration = None
    if videos:
        duration = get_video_duration(videos[0])
        video_path = compress_video(
            videos[0], work_dir / "compressed.mp4", max_height=config.max_video_height
        )

    if item.platform == "x":
        mtype = "x_thread" if (tweet_count > 1 or len(images) > 1 or len(caption) > 280 or not images) else "image"
    else:
        mtype = "carousel" if len(images) > 1 else "image"

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform=item.platform,
        media_type=mtype,
        creator=creator,
        caption=caption,
        title_hint=title_hint,
        duration_seconds=duration,
        video_path=video_path,
        image_paths=images,
        thumbnail_path=images[0] if images else None,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        outbound_links=outbound_links,
        raw_metadata=merged_meta,
    )


def _fetch_with_yt_dlp(
    item: QueueItem,
    work_dir: Path,
    config: ScrollVaultConfig,
    *,
    cookies_browser: str = "",
) -> MediaBundle:
    """Download videos/reels and metadata via yt-dlp."""
    yt_dir = work_dir / "ytdlp"
    yt_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(yt_dir / "media.%(ext)s")

    cmd = [
        _resolve_tool("yt-dlp"),
        "--no-playlist",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "-f",
        f"bestvideo[height<={config.max_video_height}]+bestaudio/best[height<={config.max_video_height}]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        out_tpl,
    ]
    cmd.extend(_cookie_args(cookies_browser, config))
    cmd.append(item.source_url)

    try:
        proc = _run_cmd(cmd, timeout=180)
    except FileNotFoundError as exc:
        raise MediaFetchError("`yt-dlp` is not installed or not on PATH.") from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if _is_unavailable_error(err):
            raise MediaUnavailableError(err)
        raise MediaFetchError(err or "yt-dlp failed to download media.")

    files = sorted(p for p in yt_dir.iterdir() if p.is_file())
    info_files = [p for p in files if p.name.endswith(".info.json")]
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]
    thumbs = [p for p in files if p.suffix.lower() in IMAGE_EXTENSIONS]

    meta: dict[str, Any] = {}
    if info_files:
        try:
            meta = json.loads(info_files[0].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    if not videos:
        raise MediaFetchError("yt-dlp completed but no video file was produced.")

    raw_video = videos[0]
    duration = meta.get("duration") or get_video_duration(raw_video)
    compressed = compress_video(
        raw_video, work_dir / "compressed.mp4", max_height=config.max_video_height
    )
    thumb = thumbs[0] if thumbs else extract_thumbnail(compressed, work_dir / "thumb.jpg")
    is_slide, slides = inspect_video_slides(
        compressed, work_dir, duration_seconds=float(duration) if duration else None
    )

    if item.platform == "x":
        mtype: MediaType = "x_video"
    elif is_slide:
        mtype = "slideshow_reel"
    elif item.platform == "instagram":
        mtype = "reel"
    else:
        mtype = "video"

    caption = _extract_caption_from_meta(meta)
    outbound_links = extract_outbound_links(caption, [meta], source_url=item.source_url)

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform=item.platform,
        media_type=mtype,
        creator=_extract_creator_from_meta(meta),
        caption=caption,
        title_hint=str(meta.get("title") or item.id).strip(),
        duration_seconds=float(duration) if duration else None,
        video_path=compressed,
        image_paths=slides,
        thumbnail_path=thumb,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        outbound_links=outbound_links,
        raw_metadata=meta,
    )


def fetch_media(
    item: QueueItem,
    config: ScrollVaultConfig,
    *,
    cookies_browser: str = "",
) -> MediaBundle:
    """Fetch a QueueItem using the appropriate media router strategy."""
    work_dir = config.cache_dir / item.id
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    strategy = choose_fetch_strategy(item)

    if strategy == "local":
        return _fetch_local(item, work_dir, config)

    if strategy == "gallery_first":
        gdl_error: MediaFetchError | None = None
        try:
            bundle = _fetch_with_gallery_dl(item, work_dir, config, cookies_browser=cookies_browser)
        except MediaUnavailableError:
            raise
        except MediaFetchError as exc:
            gdl_error = exc
            bundle = None
        if bundle is not None:
            return bundle
        try:
            return _fetch_with_yt_dlp(item, work_dir, config, cookies_browser=cookies_browser)
        except MediaFetchError:
            if gdl_error is not None:
                raise gdl_error
            raise

    # video_first (Reels, YouTube, TikTok, generic video) with gallery-dl fallback for image posts
    try:
        return _fetch_with_yt_dlp(item, work_dir, config, cookies_browser=cookies_browser)
    except MediaUnavailableError:
        raise
    except MediaFetchError:
        fallback = _fetch_with_gallery_dl(item, work_dir, config, cookies_browser=cookies_browser)
        if fallback is not None:
            return fallback
        raise


def cleanup_cache(item_id: str, config: ScrollVaultConfig) -> None:
    """Remove temporary downloaded media for an item after vault assets are copied."""
    work_dir = config.cache_dir / item_id
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)


SAVED_SOURCE_PRESETS: dict[str, str] = {
    "instagram": "https://www.instagram.com/me/saved/all-posts/",
    "ig": "https://www.instagram.com/me/saved/all-posts/",
    "x": "https://x.com/i/bookmarks",
    "twitter": "https://x.com/i/bookmarks",
}


def parse_gallery_dl_saved_json(data: list[Any]) -> list[dict[str, str]]:
    """Extract ordered unique post entries from `gallery-dl -j` saved/bookmarks JSON output."""
    seen: set[str] = set()
    posts: list[dict[str, str]] = []
    for entry in data:
        if not isinstance(entry, list) or len(entry) < 3 or not isinstance(entry[2], dict):
            continue
        meta = entry[2]
        sc = meta.get("post_shortcode") or meta.get("shortcode")
        if sc:
            code = str(sc)
            if code in seen:
                continue
            seen.add(code)
            ext = str(meta.get("extension") or "").lower()
            default_seg = "reel" if ext in {"mp4", "mov", "webm"} else "p"
            url = str(meta.get("post_url") or f"https://www.instagram.com/{default_seg}/{code}/")
            posts.append(
                {
                    "url": url,
                    "creator": _extract_creator_from_meta(meta),
                    "preview": _extract_caption_from_meta(meta)[:90].replace("\n", " "),
                    "collection": str(meta.get("collection_name") or "").strip(),
                }
            )
            continue

        tid = meta.get("tweet_id") or meta.get("id_str")
        if tid:
            tid_s = str(tid)
            if tid_s in seen:
                continue
            seen.add(tid_s)
            creator = _extract_creator_from_meta(meta).lstrip("@") or "i"
            url = f"https://x.com/{creator}/status/{tid_s}"
            posts.append(
                {
                    "url": url,
                    "creator": f"@{creator}" if creator != "i" else "",
                    "preview": _extract_caption_from_meta(meta)[:90].replace("\n", " "),
                }
            )
    return posts


def fetch_saved_urls(
    source: str,
    config: ScrollVaultConfig,
    *,
    limit: int = 10,
    cookies_browser: str = "",
) -> list[dict[str, str]]:
    """Fetch recent saved/bookmarked post URLs via `gallery-dl -j` (metadata only, no media downloads)."""
    target_url = SAVED_SOURCE_PRESETS.get(source.strip().lower(), source.strip())
    cookie_flags = _cookie_args(cookies_browser, config)
    if not cookie_flags:
        raise MediaFetchError(
            "Pulling saved posts/bookmarks requires authentication cookies. "
            "Pass --cookies <browser|cookies.txt>, place .scrollvault/cookies.txt, "
            "or set cookies_from_browser in .scrollvault/config.toml."
        )

    # Multi-slide carousels count as multiple items in gallery-dl --range; buffer cleanly.
    range_cap = max(limit * 4, 25)
    cmd = [
        _resolve_tool("gallery-dl"),
        *cookie_flags,
        "-o",
        "extractor.instagram.sleep-request=1.5",
        "--range",
        f"1-{range_cap}",
        "-j",
        target_url,
    ]
    try:
        proc = _run_cmd(cmd, timeout=120)
    except FileNotFoundError as exc:
        raise MediaFetchError("`gallery-dl` is not installed or not on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaFetchError(f"Timed out fetching saved list from {target_url}") from exc

    if proc.returncode != 0 and not proc.stdout.strip():
        err = (proc.stderr or proc.stdout).strip()
        raise MediaFetchError(err or f"gallery-dl failed to list saved items from {target_url}")

    try:
        raw_data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MediaFetchError(
            f"Unexpected output from gallery-dl while reading {target_url}: {(proc.stderr or proc.stdout)[:200]}"
        ) from exc

    if not isinstance(raw_data, list):
        return []
    return parse_gallery_dl_saved_json(raw_data)
