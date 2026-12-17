"""Immutable values shared by the engine and its callers."""
from dataclasses import dataclass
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
