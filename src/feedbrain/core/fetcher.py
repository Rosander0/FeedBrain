"""Media router and fetcher: yt-dlp (video), gallery-dl (images/carousels), and ffmpeg prep."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from feedbrain.config import FeedBrainConfig
from feedbrain.models import MediaBundle, MediaType, QueueItem

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}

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
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def compress_video(src: Path, dst: Path, *, max_height: int = 720) -> Path:
    """Downscale video to save multimodal upload bandwidth and tokens."""
    if not has_ffmpeg():
        return src
    scale_filter = f"scale=-2:'min({max_height},ih)'"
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
        timeout=180,
    )
    if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
        return dst
    return src


def extract_thumbnail(video_path: Path, out_path: Path) -> Path | None:
    """Extract a representative JPEG thumbnail from a video."""
    if not has_ffmpeg():
        return None
    proc = _run_cmd(
        [
            "ffmpeg",
            "-y",
            "-ss",
            "00:00:00.5",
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
    if proc.returncode == 0 and out_path.is_file():
        return out_path
    # Retry at frame 0 for ultra-short clips
    proc = _run_cmd(
        [
            "ffmpeg",
            "-y",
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
    return out_path if proc.returncode == 0 and out_path.is_file() else None


def inspect_video_slides(
    video_path: Path,
    work_dir: Path,
    *,
    duration_seconds: float | None = None,
    max_slides: int = 12,
) -> tuple[bool, list[Path]]:
    """Detect static-image or fast-cut slideshow reels and extract crisp slide frames.

    Returns (is_slideshow_or_static, extracted_slide_paths).
    """
    if not has_ffmpeg():
        return False, []

    slides_dir = work_dir / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)

    # Probe scene-change timestamps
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
        timeout=60,
    )
    scene_timestamps = [
        float(m) for m in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr)
    ]

    duration = duration_seconds or get_video_duration(video_path) or 0.0

    # Case 1: Static-image reel (0 scene cuts across clip > 2s -> check 1s vs mid-frame difference)
    if len(scene_timestamps) == 0 and duration >= 2.0:
        static_frame = slides_dir / "slide_01.jpg"
        thumb = extract_thumbnail(video_path, static_frame)
        if thumb is not None:
            # Verify near-zero motion using lower scene threshold (0.05)
            low_proc = _run_cmd(
                [
                    "ffmpeg",
                    "-i",
                    str(video_path),
                    "-filter:v",
                    "select='gt(scene,0.05)',showinfo",
                    "-f",
                    "null",
                    "-",
                ],
                timeout=45,
            )
            minor_cuts = re.findall(r"pts_time:", low_proc.stderr)
            if len(minor_cuts) == 0:
                return True, [thumb]

    # Case 2: Rapid-cut slideshow reel (>= 3 cuts and >= 0.4 cuts/sec)
    if len(scene_timestamps) >= 3 and duration > 0 and (len(scene_timestamps) / duration) >= 0.4:
        # Extract first frame + scene-change frames (capped at max_slides)
        out_pattern = str(slides_dir / "slide_%02d.jpg")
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
            timeout=60,
        )
        if extract_proc.returncode == 0:
            frames = sorted(slides_dir.glob("slide_*.jpg"))
            if len(frames) >= 2:
                return True, frames

    return False, []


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


def _fetch_local(item: QueueItem, work_dir: Path, config: FeedBrainConfig) -> MediaBundle:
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


def _cookie_args(cookies_source: str, config: FeedBrainConfig) -> list[str]:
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
    config: FeedBrainConfig,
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
    cmd.extend(_cookie_args(cookies_browser, config))
    cmd.append(item.source_url)

    try:
        proc = _run_cmd(cmd, timeout=120)
    except FileNotFoundError:
        return None

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if _is_unavailable_error(err):
            raise MediaUnavailableError(err or "Content unavailable")
        if _is_auth_error(err):
            hint = (
                "Chrome on Windows locks its Cookies DB while open — close Chrome, use Firefox, "
                "or export Instagram cookies to .feedbrain/cookies.txt."
                if "permission denied" in err.lower()
                else "Pass --cookies <browser|cookies.txt>, place .feedbrain/cookies.txt, or set "
                "cookies_from_browser in .feedbrain/config.toml."
            )
            raise MediaFetchError(
                f"Authentication required by {item.platform} ({err.splitlines()[-1]}). {hint}"
            )

    files = sorted(p for p in gdl_dir.rglob("*") if p.is_file())
    meta_files = [p for p in files if p.suffix.lower() == ".json"]
    images = [p for p in files if p.suffix.lower() in IMAGE_EXTENSIONS]
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]

    if not images and not videos:
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise MediaFetchError(err or "gallery-dl failed to download media.")
        return None

    merged_meta: dict[str, Any] = {}
    for mf in meta_files:
        try:
            merged_meta.update(json.loads(mf.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass

    caption = _extract_caption_from_meta(merged_meta)
    creator = _extract_creator_from_meta(merged_meta)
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
            mtype: MediaType = "x_video"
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
            raw_metadata=merged_meta,
        )

    # Photo post, carousel, or X image thread (possibly with embedded video too)
    video_path: Path | None = None
    duration = None
    if videos:
        duration = get_video_duration(videos[0])
        video_path = compress_video(
            videos[0], work_dir / "compressed.mp4", max_height=config.max_video_height
        )

    if item.platform == "x":
        mtype = "x_thread" if len(images) > 1 or len(caption) > 280 else "image"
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
        raw_metadata=merged_meta,
    )


def _fetch_with_yt_dlp(
    item: QueueItem,
    work_dir: Path,
    config: FeedBrainConfig,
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

    return MediaBundle(
        item_id=item.id,
        source_url=item.source_url,
        platform=item.platform,
        media_type=mtype,
        creator=_extract_creator_from_meta(meta),
        caption=_extract_caption_from_meta(meta),
        title_hint=str(meta.get("title") or item.id).strip(),
        duration_seconds=float(duration) if duration else None,
        video_path=compressed,
        image_paths=slides,
        thumbnail_path=thumb,
        collections=list(item.collections),
        tags=list(item.tags),
        user_note=item.user_note,
        raw_metadata=meta,
    )


def fetch_media(
    item: QueueItem,
    config: FeedBrainConfig,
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


def cleanup_cache(item_id: str, config: FeedBrainConfig) -> None:
    """Remove temporary downloaded media for an item after vault assets are copied."""
    work_dir = config.cache_dir / item_id
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
