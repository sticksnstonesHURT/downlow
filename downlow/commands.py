"""Pure yt-dlp argument builders."""
import re
from pathlib import Path

from .config import SUBTITLE_PRESETS, VIDEO_CONTAINERS, valid_rate_limit
from .models import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack, ToolSet
from .progress import PROGRESS_ARGS
from .targets import TargetKind, classify
from .tools import get_js_runtime_args

ENGLISH_SUBTITLES = (SubtitleTrack("en"), SubtitleTrack("en-orig", True))


def parse_quality(text: str) -> int | None:
    value = text.lower().strip().rstrip("p")
    if value in ("", "best"):
        return None
    if value.isdecimal() and int(value) > 0:
        return int(value)
    raise ValueError("Invalid resolution.")


def validate_options(request: DownloadRequest, tools: ToolSet) -> None:
    kind = classify(request.targets)
    if not tools.yt_dlp:
        raise FileNotFoundError("yt-dlp not found (neither bundled in bin/ nor in PATH).")
    if kind is TargetKind.BATCH and request.playlist:
        raise ValueError("Playlist mode requires one URL.")
    if not isinstance(request.mode, DownloadMode) or not isinstance(request.sponsorblock, SponsorBlock):
        raise ValueError("Invalid download mode or SponsorBlock preset.")
    if not valid_rate_limit(request.rate_limit):
        raise ValueError("Invalid speed limit.")
    if request.container not in VIDEO_CONTAINERS:
        raise ValueError("Invalid video container.")
    if request.subtitle_preset not in SUBTITLE_PRESETS:
        raise ValueError("Invalid subtitle preset.")
    if request.subtitles and request.subtitle_preset != "off":
        raise ValueError("Choose a subtitle preset or exact tracks, not both.")
    if request.mode is DownloadMode.VIDEO:
        if not tools.ffmpeg:
            raise FileNotFoundError("FFmpeg is required for video merging and embedding.")
        if request.quality is not None and request.quality <= 0:
            raise ValueError("Invalid resolution.")
    else:
        if not tools.ffmpeg and request.mode is not DownloadMode.AUDIO_ORIGINAL:
            raise FileNotFoundError("FFmpeg is required for MP3 conversion.")
        if (request.subtitles or request.subtitle_preset != "off" or request.quality is not None
                or request.sponsorblock is SponsorBlock.MARK):
            raise ValueError("Video options are unavailable for audio downloads.")
    if request.sponsorblock is not SponsorBlock.NONE and not tools.ffmpeg:
        raise FileNotFoundError("FFmpeg is required for SponsorBlock.")


def _subtitle_args(request: DownloadRequest) -> list[str]:
    if request.subtitles:
        manual = any(not track.is_auto for track in request.subtitles)
        automatic = any(track.is_auto for track in request.subtitles)
        codes = dict.fromkeys(track.code for track in request.subtitles)
        # --sub-langs takes comma-separated regular expressions, even for one track.
        if any(not code or code in ("live_chat", "all") or code.startswith("-") or "," in code for code in codes):
            raise ValueError("Invalid subtitle language code.")
        languages = ",".join(re.escape(code).replace(r"\-", "-") for code in codes)
    elif request.subtitle_preset != "off":
        # With both sources enabled yt-dlp prefers manual subtitles for each language code.
        manual = request.subtitle_preset != "en_auto"
        automatic = request.subtitle_preset != "en_manual"
        languages = "en.*,-live_chat"
    else:
        return []
    args = []
    if manual:
        args.append("--write-subs")
    if automatic:
        args.append("--write-auto-subs")
    return args + ["--embed-subs", "--sub-langs", languages, "--compat-options", "no-keep-subs"]


def _media_args(request: DownloadRequest, tools: ToolSet) -> list[str]:
    if request.mode is DownloadMode.AUDIO_ORIGINAL:
        return ["-f", "bestaudio"] + (["-x"] if tools.ffmpeg else [])
    if request.mode is not DownloadMode.VIDEO:
        args = ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
        if request.mode is DownloadMode.AUDIO_BOTH:
            args.append("-k")
        return args

    limit = f"[height<={request.quality}]" if request.quality else ""
    selector = f"bestvideo{limit}+bestaudio/best{limit}"
    args = ["-f", selector, "--merge-output-format", request.container, "--embed-thumbnail", "--embed-metadata"]
    return args + _subtitle_args(request)


def download_command(
    request: DownloadRequest,
    tools: ToolSet,
    cookie_args: list[str],
    info_file: Path | None = None,
) -> list[str]:
    validate_options(request, tools)
    assert tools.yt_dlp
    args = [
        tools.yt_dlp, "--socket-timeout", "30", "--continue", "--retries", "10",
        "--fragment-retries", "10", *PROGRESS_ARGS,
    ]
    if request.rate_limit:
        args += ["--limit-rate", request.rate_limit]
    name = "%(title).150B.%(ext)s"
    if request.playlist:
        template = request.destination / "%(playlist_title)s" / ("%(playlist_index)02d - " + name)
        args += ["--yes-playlist", "--ignore-errors", "-o", str(template)]
    else:
        args += ["--no-playlist", "-o", str(request.destination / name)]
        if not request.single:
            args.append("--ignore-errors")
    if tools.ffmpeg:
        args += ["--ffmpeg-location", str(Path(tools.ffmpeg).parent)]
    args += get_js_runtime_args(tools.deno)
    if info_file is not None:
        if not request.single or request.mode is not DownloadMode.VIDEO:
            raise ValueError("Metadata reuse requires a single video.")
        args += ["--load-info-json", str(info_file)]
    args += _media_args(request, tools)
    if request.sponsorblock is SponsorBlock.MARK:
        args += ["--sponsorblock-mark", "sponsor"]
    elif request.sponsorblock is SponsorBlock.SKIP:
        args += ["--sponsorblock-remove", "sponsor"]
    elif request.sponsorblock is SponsorBlock.DEEP:
        args += ["--sponsorblock-remove", "sponsor,intro,outro,selfpromo,interaction,filler"]
    args += cookie_args
    if info_file is None:
        args.extend(request.targets)
    return args
