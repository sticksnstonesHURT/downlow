"""Immutable values shared by the engine and its callers."""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CookieSettings:
    browser: str = ""
    file: str = ""


@dataclass(frozen=True, slots=True)
class Settings:
    video_dir: Path
    music_dir: Path
    cookies: CookieSettings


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

    @property
    def single(self) -> bool:
        return not self.playlist and len(self.targets) == 1
