"""Immutable values shared by the engine and its callers."""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

DEFAULT_UI_SCALE = "150"


@dataclass(frozen=True, slots=True)
class CookieSettings:
    browser: str = ""
    file: str = ""


@dataclass(frozen=True, slots=True)
class Settings:
    video_dir: Path
    music_dir: Path
    cookies: CookieSettings
    rate_limit: str = ""
    container: str = "mkv"
    default_mode: str = "video"
    default_quality: int | None = None
    default_subtitles: str = "off"
    default_sponsorblock: str = "none"
    ui_scale: str = DEFAULT_UI_SCALE


@dataclass(frozen=True, slots=True)
class ToolSet:
    yt_dlp: str | None
    ffmpeg: str | None = None
    ffprobe: str | None = None
    deno: str | None = None


class DownloadMode(Enum):
    VIDEO = "video"
    AUDIO_ORIGINAL = "audio_original"
    AUDIO_MP3 = "audio_mp3"
    AUDIO_BOTH = "audio_both"


class SponsorBlock(Enum):
    NONE = "none"
    MARK = "clean"
    SKIP = "skip-sponsors"
    DEEP = "deep-clean"


@dataclass(frozen=True, slots=True)
class SubtitleTrack:
    code: str
    is_auto: bool = False
    name: str = ""


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    targets: tuple[str, ...]
    destination: Path
    mode: DownloadMode = DownloadMode.VIDEO
    playlist: bool = False
    quality: int | None = None
    subtitles: tuple[SubtitleTrack, ...] = ()
    sponsorblock: SponsorBlock = SponsorBlock.NONE
    cookies: CookieSettings = CookieSettings()
    rate_limit: str = ""
    container: str = "mkv"
    subtitle_preset: str = "off"  # Use either a preset or exact tracks in subtitles.

    @property
    def single(self) -> bool:
        return not self.playlist and len(self.targets) == 1


@dataclass(frozen=True, slots=True)
class Resolution:
    height: int
    label: str | None
    estimated_bytes: int | None


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    resolutions: tuple[Resolution, ...]
    subtitles: tuple[SubtitleTrack, ...] = ()  # Original, numbered CLI menu.
    title: str = ""
    subtitle_tracks: tuple[SubtitleTrack, ...] = ()

    def preferred_subtitle(self, preset: str) -> SubtitleTrack | None:
        """Resolve a default to one available English track, including regional and SDH variants."""
        if preset == "off":
            return None
        automatic = None
        for track in self.subtitle_tracks:
            language = track.code.lower().replace("_", "-").partition("-")[0]
            if language not in ("en", "eng"):
                continue
            if not track.is_auto and preset in ("en_manual", "en_auto_fallback"):
                return track
            if track.is_auto and automatic is None:
                automatic = track
        return automatic if preset in ("en_auto", "en_auto_fallback") else None

    def resolve_height(self, height: int | None) -> int | None:
        """Prefer an exact stream height over a YouTube display label."""
        if height is None or any(item.height == height for item in self.resolutions):
            return height
        labels = {item.label: item.height for item in self.resolutions}
        return labels.get(f"{height}p", height)


class DownloadStatus(Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ErrorCode(Enum):
    INVALID_TARGET = "invalid_target"
    MISSING_TOOL = "missing_tool"
    INVALID_OPTIONS = "invalid_options"
    DESTINATION_ERROR = "destination_error"
    METADATA_ERROR = "metadata_error"
    TIMEOUT = "timeout"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"
    PROCESS_ERROR = "process_error"
    DOWNLOAD_FAILED = "download_failed"


@dataclass(frozen=True, slots=True)
class DownloadError:
    code: ErrorCode
    message: str
    exit_code: int | None = None
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class DownloadResult:
    status: DownloadStatus
    exit_code: int
    error: DownloadError | None = None
    output_files: tuple[Path, ...] = ()
