"""Media router and fetcher: yt-dlp (video), gallery-dl (images/carousels), and ffmpeg prep."""

from __future__ import annotations

import html as html_lib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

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
    """Route a QueueItem to the optimal fetcher: local, reddit, youtube, article, gallery_first, or video_first."""
    if item.platform == "local":
        return "local"
    url_lower = item.source_url.lower()
    if item.platform == "reddit":
        return "reddit"
    if item.platform == "youtube" and "/shorts/" not in url_lower:
        return "youtube"
    if item.platform == "web":
        return "article"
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


def _load_cookie_jar(cookies_source: str, config: ScrollVaultConfig) -> Any:
    """Load an HTTP CookieJar from cookies.txt or browser profile (via yt-dlp.cookies)."""
    import http.cookiejar

    spec = (cookies_source or config.cookies_from_browser).strip()
    candidate = Path(spec).expanduser() if spec else (config.meta_dir / "cookies.txt")
    if candidate.is_file():
        jar = http.cookiejar.MozillaCookieJar(str(candidate.resolve()))
        jar.load(ignore_discard=True, ignore_expires=True)
        return jar
    if not spec:
        return None
    browser, _, profile = spec.partition(":")
    try:
        from yt_dlp.cookies import extract_cookies_from_browser

        return extract_cookies_from_browser(browser.strip().lower(), profile.strip() or None)
    except Exception:
        return None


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


_HTTP_UA = "ScrollVault/0.2 (+https://github.com/Rosander0/ScrollVault)"
_SUB_TIME_RE = re.compile(r"^\d{2}:\d{2}[:.,]\d{2,3}.*-->")
_SUB_TAG_RE = re.compile(r"<[^>]+>")


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_subtitle_text(raw: str) -> str:
    """Clean VTT/SRT subtitle text, stripping timestamps/tags and deduplicating rolling captions."""
    lines: list[str] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE")):
            continue
        if line.isdigit() or _SUB_TIME_RE.match(line):
            continue
        cleaned = html_lib.unescape(_SUB_TAG_RE.sub("", line))
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue
        if lines:
            prev = lines[-1]
            if cleaned == prev or prev.endswith(cleaned):
                continue
            if cleaned.startswith(prev):
                lines[-1] = cleaned
                continue
        lines.append(cleaned)
    return "\n".join(lines)


def _download_image_best_effort(url: str, dest: Path, *, timeout: int = 15) -> Path | None:
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _HTTP_UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if not any(t in ctype for t in ("image/", "octet-stream")):
                return None
            data = resp.read(6 * 1024 * 1024)
            if not data:
                return None
            ext = ".png" if "png" in ctype else (".webp" if "webp" in ctype else ".jpg")
            out = dest.with_suffix(ext)
            out.write_bytes(data)
            return out
    except Exception:
        return None


def _fetch_youtube(
    item: QueueItem,
    work_dir: Path,
    config: ScrollVaultConfig,
    *,
    cookies_browser: str = "",
) -> MediaBundle:
    """Fetch YouTube video metadata, chapters, thumbnail, and transcript via yt-dlp (no huge MP4 download)."""
    yt_dir = work_dir / "ytmeta"
    yt_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(yt_dir / "media.%(ext)s")

    cmd = [
        _resolve_tool("yt-dlp"),
        "--no-playlist",
        "--skip-download",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs",
        "en",
        "--sub-format",
        "vtt/srt/best",
        "--ignore-errors",
        "-o",
        out_tpl,
    ]
    cmd.extend(_cookie_args(cookies_browser, config))
    cmd.append(item.source_url)

    try:
        proc = _run_cmd(cmd, timeout=90)
    except FileNotFoundError as exc:
        raise MediaFetchError("`yt-dlp` is not installed or not on PATH.") from exc

    if proc.returncode != 0 and not list(yt_dir.glob("*.info.json")):
        err = (proc.stderr or proc.stdout).strip()
        if _is_unavailable_error(err):
            raise MediaUnavailableError(err)
        raise MediaFetchError(err or "yt-dlp failed to fetch YouTube metadata/transcript.")

    files = sorted(p for p in yt_dir.iterdir() if p.is_file())
    info_files = [p for p in files if p.name.endswith(".info.json")]
    thumbs = [p for p in files if p.suffix.lower() in IMAGE_EXTENSIONS]
    subs = [p for p in files if p.suffix.lower() in {".vtt", ".srt"}]

    meta: dict[str, Any] = {}
    if info_files:
        try:
            meta = json.loads(info_files[0].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    duration = float(meta["duration"]) if meta.get("duration") else None
    transcript = ""
    if subs:
        # Prefer shorter language suffix (manual en.vtt over auto if both exist) else longest text
        parsed_subs = [parse_subtitle_text(p.read_text(encoding="utf-8", errors="ignore")) for p in subs]
        transcript = max(parsed_subs, key=len, default="")

    # Short clips without captions benefit from full multimodal video watching
    if not transcript and duration is not None and duration <= 180:
        return _fetch_with_yt_dlp(item, work_dir, config, cookies_browser=cookies_browser)

    sections: list[str] = []
    desc = str(meta.get("description") or "").strip()
    if desc:
        sections.append(f"Description:\n{desc[:2500]}")

    chapters = meta.get("chapters") or []
    if isinstance(chapters, list) and chapters:
        chap_lines = [
            f"- [{_format_timestamp(float(c.get('start_time', 0)))}] {str(c.get('title') or '').strip()}"
            for c in chapters
            if isinstance(c, dict) and c.get("title")
        ]
        if chap_lines:
            sections.append("Chapters:\n" + "\n".join(chap_lines))

    if transcript:
        sections.append("Transcript:\n" + transcript[:24000])

    caption = "\n\n".join(sections).strip()
    outbound_links = extract_outbound_links(desc, [meta], source_url=item.source_url)
    thumb = thumbs[0] if thumbs else None

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform="youtube",
        media_type="youtube_video",
        creator=_extract_creator_from_meta(meta),
        caption=caption,
        title_hint=str(meta.get("title") or item.id).strip(),
        duration_seconds=duration,
        video_path=None,
        image_paths=[thumb] if thumb else [],
        thumbnail_path=thumb,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        outbound_links=outbound_links,
        raw_metadata=meta,
    )


def parse_reddit_json(payload: Any, *, source_url: str = "") -> dict[str, Any]:
    """Parse Reddit's public post `.json` payload into structured title, body, top comments, and links."""
    if not isinstance(payload, list) or not payload:
        raise MediaFetchError("Unexpected Reddit JSON response format.")

    post_children = (payload[0].get("data") or {}).get("children") or []
    if not post_children or not isinstance(post_children[0], dict):
        raise MediaUnavailableError("Reddit post not found or unavailable.")
    post = post_children[0].get("data") or {}

    title = html_lib.unescape(str(post.get("title") or "").strip())
    subreddit = str(post.get("subreddit_name_prefixed") or "").strip()
    author = str(post.get("author") or "").strip()
    creator = f"u/{author}" if author and author != "[deleted]" else subreddit
    selftext = html_lib.unescape(str(post.get("selftext") or "").strip())
    score = post.get("score")

    parts: list[str] = []
    header = " | ".join(p for p in [subreddit, f"by {creator}" if creator else "", f"score={score}" if score is not None else ""] if p)
    if header:
        parts.append(header)
    if title:
        parts.append(f"Title: {title}")
    if selftext:
        parts.append(f"Post Body:\n{selftext[:8000]}")

    comments: list[str] = []
    if len(payload) > 1 and isinstance(payload[1], dict):
        for child in ((payload[1].get("data") or {}).get("children") or []):
            if not isinstance(child, dict) or child.get("kind") != "t1":
                continue
            cdata = child.get("data") or {}
            cauthor = str(cdata.get("author") or "").strip()
            cbody = html_lib.unescape(str(cdata.get("body") or "").strip())
            if not cbody or cbody in {"[deleted]", "[removed]"} or cauthor.lower() == "automoderator":
                continue
            cscore = cdata.get("score", 0)
            comments.append(f"- u/{cauthor} ({cscore} pts): {cbody[:900]}")
            if len(comments) >= 8:
                break
    if comments:
        parts.append("Top Comments:\n" + "\n".join(comments))

    combined = "\n\n".join(parts).strip()
    extra_urls: list[str] = []
    dest_url = str(post.get("url_overridden_by_dest") or "").strip()
    if dest_url and "reddit.com" not in dest_url.lower():
        extra_urls.append(dest_url)
    outbound = extract_outbound_links(
        combined, [{"urls": extra_urls}], source_url=source_url
    )

    image_url = ""
    if dest_url and any(dest_url.lower().endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
        image_url = dest_url
    elif isinstance(post.get("preview"), dict):
        imgs = post["preview"].get("images") or []
        if imgs and isinstance(imgs[0], dict):
            src_img = (imgs[0].get("source") or {}).get("url")
            if isinstance(src_img, str) and src_img:
                image_url = html_lib.unescape(src_img)

    return {
        "title": title,
        "creator": creator,
        "caption": combined,
        "outbound_links": outbound,
        "image_url": image_url,
        "subreddit": subreddit,
        "is_video": bool(post.get("is_video")),
    }


def _fetch_reddit(
    item: QueueItem,
    work_dir: Path,
    config: ScrollVaultConfig,
    *,
    cookies_browser: str = "",
) -> MediaBundle:
    """Fetch a Reddit post/video + top comments using browser cookies when available (stdlib + yt-dlp)."""
    parsed_url = urlparse(item.source_url)
    path = parsed_url.path.rstrip("/")
    jar = _load_cookie_jar(cookies_browser, config)
    host = "www.reddit.com" if jar is not None else "old.reddit.com"
    json_url = f"https://{host}{path}.json?limit=15&sort=top&raw_json=1"
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0"
        if jar is not None
        else "python:scrollvault:0.2.0 (by /u/scrollvault_cli)"
    )
    req = urllib.request.Request(json_url, headers={"User-Agent": ua, "Accept": "application/json"})
    opener = (
        urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        if jar is not None
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=20) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
            if "json" not in ctype and not body.lstrip().startswith(("[", "{")):
                raise MediaFetchError(
                    "Reddit blocked automated JSON access from this network (returned an HTML gate). "
                    "Sign into Reddit in Firefox (or pass --cookies firefox) so ScrollVault can read Reddit cleanly."
                )
            raw = json.loads(body)
    except urllib.error.HTTPError as exc:
        if exc.code in {404, 410}:
            raise MediaUnavailableError(f"Reddit post unavailable (HTTP {exc.code}).") from exc
        if exc.code in {403, 429}:
            raise MediaFetchError(
                f"Reddit blocked automated access (HTTP {exc.code}). "
                "Sign into Reddit in Firefox (or pass --cookies firefox) to authenticate."
            ) from exc
        raise MediaFetchError(f"Reddit HTTP {exc.code} while fetching {json_url}") from exc
    except MediaFetchError:
        raise
    except Exception as exc:
        raise MediaFetchError(f"Failed to fetch Reddit post: {exc}") from exc

    parsed = parse_reddit_json(raw, source_url=item.source_url)
    thumb = _download_image_best_effort(parsed["image_url"], work_dir / "thumb.jpg")
    video_path: Path | None = None
    duration: float | None = None
    image_paths: list[Path] = [thumb] if thumb else []

    if parsed.get("is_video"):
        try:
            vid_bundle = _fetch_with_yt_dlp(item, work_dir, config, cookies_browser=cookies_browser)
            video_path = vid_bundle.video_path
            duration = vid_bundle.duration_seconds
            if vid_bundle.thumbnail_path and thumb is None:
                thumb = vid_bundle.thumbnail_path
            if vid_bundle.image_paths:
                image_paths = vid_bundle.image_paths
        except Exception:
            pass

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform="reddit",
        media_type="reddit_post",
        creator=parsed["creator"],
        caption=parsed["caption"],
        title_hint=parsed["title"] or item.id,
        duration_seconds=duration,
        video_path=video_path,
        image_paths=image_paths,
        thumbnail_path=thumb,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        outbound_links=parsed["outbound_links"],
        raw_metadata={"subreddit": parsed["subreddit"], "is_video": parsed.get("is_video", False)},
    )


class _ArticleHTMLParser(HTMLParser):
    """Minimal stdlib HTML article extractor preserving headings, lists, and code blocks."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "form", "iframe"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "h1", "h2", "h3", "h4", "pre", "blockquote", "tr", "br"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self.og_title = ""
        self.description = ""
        self.author = ""
        self.og_image = ""
        self.links: list[str] = []
        self._in_title = False
        self._skip_depth = 0
        self._main_depth = 0
        self._in_pre = False
        self._all_chunks: list[str] = []
        self._main_chunks: list[str] = []

    def _emit(self, text: str) -> None:
        self._all_chunks.append(text)
        if self._main_depth > 0:
            self._main_chunks.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
            return
        if t == "meta":
            name = (amap.get("name") or amap.get("property") or "").lower()
            content = amap.get("content", "").strip()
            if content:
                if name == "og:title" and not self.og_title:
                    self.og_title = content
                elif name in {"description", "og:description"} and not self.description:
                    self.description = content
                elif name in {"author", "article:author"} and not self.author:
                    self.author = content
                elif name == "og:image" and not self.og_image:
                    self.og_image = urljoin(self.base_url, content)
            return
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in {"article", "main"}:
            self._main_depth += 1
        if t == "a" and amap.get("href"):
            href = urljoin(self.base_url, amap["href"].strip())
            if href.lower().startswith(("http://", "https://")):
                self.links.append(href)
        if t in {"h1", "h2", "h3", "h4"}:
            self._emit(f"\n{'#' * int(t[1])} ")
        elif t == "li":
            self._emit("\n- ")
        elif t == "pre":
            self._in_pre = True
            self._emit("\n```\n")
        elif t in self._BLOCK_TAGS:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            return
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "pre" and self._in_pre:
            self._in_pre = False
            self._emit("\n```\n")
        elif t in self._BLOCK_TAGS:
            self._emit("\n")
        if t in {"article", "main"} and self._main_depth > 0:
            self._main_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0:
            return
        text = data if self._in_pre else re.sub(r"\s+", " ", data)
        if text.strip() or (self._in_pre and text):
            self._emit(text)


def extract_html_article(raw_html: str, *, base_url: str = "") -> dict[str, Any]:
    """Extract clean article text, title, author, og:image, and outbound links from HTML."""
    parser = _ArticleHTMLParser(base_url)
    parser.feed(raw_html)
    parser.close()

    main_text = "".join(parser._main_chunks).strip()
    full_text = "".join(parser._all_chunks).strip()
    chosen = main_text if len(main_text) >= 200 else full_text
    cleaned = re.sub(r"\n{3,}", "\n\n", chosen).strip()

    title = (parser.og_title or parser.title).strip()
    parts: list[str] = []
    if parser.description:
        parts.append(f"Summary: {parser.description}")
    if cleaned:
        parts.append(cleaned[:24000])

    outbound = extract_outbound_links(
        cleaned, [{"urls": parser.links[:40]}], source_url=base_url
    )
    return {
        "title": title,
        "author": parser.author.strip(),
        "caption": "\n\n".join(parts).strip(),
        "og_image": parser.og_image,
        "outbound_links": outbound[:20],
    }


def _fetch_web_article(item: QueueItem, work_dir: Path, config: ScrollVaultConfig) -> MediaBundle | None:
    """Fetch and parse a web article or Markdown document using stdlib urllib + HTMLParser."""
    req = urllib.request.Request(
        item.source_url,
        headers={"User-Agent": _HTTP_UA, "Accept": "text/html,text/markdown,text/plain;q=0.9,*/*;q=0.5"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if not any(t in ctype for t in ("text/html", "application/xhtml", "text/plain", "text/markdown")):
                return None
            raw_bytes = resp.read(4 * 1024 * 1024)
            charset = resp.headers.get_content_charset() or "utf-8"
            raw_text = raw_bytes.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in {404, 410}:
            raise MediaUnavailableError(f"Page unavailable (HTTP {exc.code}): {item.source_url}") from exc
        raise MediaFetchError(f"HTTP {exc.code} fetching {item.source_url}") from exc
    except Exception as exc:
        raise MediaFetchError(f"Failed to fetch {item.source_url}: {exc}") from exc

    if "text/plain" in ctype or "text/markdown" in ctype:
        first_line = next((ln.lstrip("# ").strip() for ln in raw_text.splitlines() if ln.strip()), item.id)
        return MediaBundle(
            item_id=item.id,
            source_url=item.source_url,
            platform="web",
            media_type="article",
            caption=raw_text[:24000].strip(),
            title_hint=first_line[:100],
            collections=list(item.collections),
            tags=list(item.tags),
            user_note=item.user_note,
            outbound_links=extract_outbound_links(raw_text[:24000], source_url=item.source_url)[:20],
        )

    parsed = extract_html_article(raw_text, base_url=item.source_url)
    if not parsed["caption"]:
        return None
    thumb = _download_image_best_effort(parsed["og_image"], work_dir / "thumb.jpg")
    host = urlparse(item.source_url).netloc.removeprefix("www.")

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform="web",
        media_type="article",
        creator=parsed["author"] or host,
        caption=parsed["caption"],
        title_hint=parsed["title"] or host or item.id,
        image_paths=[thumb] if thumb else [],
        thumbnail_path=thumb,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        outbound_links=parsed["outbound_links"],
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

    if strategy == "youtube":
        return _fetch_youtube(item, work_dir, config, cookies_browser=cookies_browser)

    if strategy == "reddit":
        return _fetch_reddit(item, work_dir, config, cookies_browser=cookies_browser)

    if strategy == "article":
        bundle = _fetch_web_article(item, work_dir, config)
        if bundle is not None:
            return bundle
        return _fetch_with_yt_dlp(item, work_dir, config, cookies_browser=cookies_browser)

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
    "reddit": "reddit:saved",
}


def _fetch_reddit_saved_urls(
    config: ScrollVaultConfig,
    *,
    limit: int = 10,
    cookies_browser: str = "",
) -> list[dict[str, str]]:
    """Fetch newest saved Reddit posts for the signed-in browser session."""
    jar = _load_cookie_jar(cookies_browser, config)
    if jar is None:
        raise MediaFetchError(
            "Pulling Reddit Saved posts requires signed-in browser cookies. "
            "Pass --cookies firefox or set cookies_from_browser in .scrollvault/config.toml."
        )
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [
        ("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0"),
        ("Accept", "application/json"),
    ]
    try:
        with opener.open("https://www.reddit.com/api/me.json", timeout=20) as resp:
            me = json.loads(resp.read(1024 * 1024).decode("utf-8", errors="replace"))
        username = str((me.get("data") or {}).get("name") or me.get("name") or "").strip()
        if not username:
            raise MediaFetchError("Not signed into Reddit in the configured browser profile.")
        saved_url = f"https://www.reddit.com/user/{username}/saved.json?limit={max(limit * 2, 25)}&raw_json=1"
        with opener.open(saved_url, timeout=20) as resp:
            listing = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
    except MediaFetchError:
        raise
    except Exception as exc:
        raise MediaFetchError(f"Failed to read Reddit Saved posts: {exc}") from exc

    posts: list[dict[str, str]] = []
    seen: set[str] = set()
    for child in ((listing.get("data") or {}).get("children") or []):
        if not isinstance(child, dict):
            continue
        d = child.get("data") or {}
        permalink = str(d.get("permalink") or "").strip()
        if not permalink:
            continue
        url = f"https://www.reddit.com{permalink}"
        if url in seen:
            continue
        seen.add(url)
        author = str(d.get("author") or "").strip()
        sub = str(d.get("subreddit_name_prefixed") or "").strip()
        title = html_lib.unescape(str(d.get("title") or d.get("link_title") or "").strip())
        posts.append(
            {
                "url": url,
                "creator": f"u/{author}" if author else sub,
                "preview": title[:90].replace("\n", " "),
                "collection": "reddit-saved",
            }
        )
    return posts


def _fetch_youtube_playlist_urls(
    playlist_url: str,
    config: ScrollVaultConfig,
    *,
    limit: int = 10,
    cookies_browser: str = "",
) -> list[dict[str, str]]:
    """Fetch video URLs from a YouTube playlist (including Watch Later with cookies) via yt-dlp."""
    cmd = [
        _resolve_tool("yt-dlp"),
        "--flat-playlist",
        "--playlist-end",
        str(max(limit * 2, 25)),
        "-J",
        *_cookie_args(cookies_browser, config),
        playlist_url,
    ]
    try:
        proc = _run_cmd(cmd, timeout=90)
    except FileNotFoundError as exc:
        raise MediaFetchError("`yt-dlp` is not installed or not on PATH.") from exc
    if proc.returncode != 0 and not proc.stdout.strip():
        raise MediaFetchError((proc.stderr or proc.stdout).strip() or "yt-dlp failed to list playlist.")
    data = json.loads(proc.stdout)
    col_name = str(data.get("title") or "").strip()
    posts: list[dict[str, str]] = []
    for ent in data.get("entries") or []:
        if not isinstance(ent, dict) or not ent.get("id"):
            continue
        vid = str(ent["id"])
        creator = str(ent.get("uploader") or ent.get("channel") or "").strip()
        posts.append(
            {
                "url": f"https://www.youtube.com/watch?v={vid}",
                "creator": f"@{creator}" if creator and not creator.startswith("@") else creator,
                "preview": str(ent.get("title") or "")[:90].replace("\n", " "),
                "collection": col_name,
            }
        )
    return posts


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
    """Fetch recent saved/bookmarked post URLs (Instagram, X, Reddit Saved, or YouTube playlists)."""
    target_url = SAVED_SOURCE_PRESETS.get(source.strip().lower(), source.strip())
    if target_url == "reddit:saved" or ("reddit.com" in target_url.lower() and "/saved" in target_url.lower()):
        return _fetch_reddit_saved_urls(config, limit=limit, cookies_browser=cookies_browser)
    if ("youtube.com" in target_url.lower() or "youtu.be" in target_url.lower()) and (
        "/playlist" in target_url.lower() or "list=" in target_url.lower()
    ):
        return _fetch_youtube_playlist_urls(
            target_url, config, limit=limit, cookies_browser=cookies_browser
        )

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
