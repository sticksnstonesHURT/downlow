"""Video inspection and scoped ownership of yt-dlp's info JSON."""
import json
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .config import get_cookie_args
from .models import CookieSettings, Resolution, SubtitleTrack, ToolSet, VideoMetadata
from .runner import run_process
from .targets import classify
from .tools import get_js_runtime_args


class MetadataError(Exception):
    def __init__(self, message: str, diagnostics: str = ""):
        super().__init__(message)
        self.diagnostics = diagnostics


@dataclass(frozen=True, slots=True)
class Inspection:
    url: str
    cookies: CookieSettings
    metadata: VideoMetadata
    path: Path


def _number(value: object) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _resolutions(raw: object) -> tuple[Resolution, ...]:
    if not isinstance(raw, list):
        return ()
    audio = 0
    largest = {}
    labels = {}
    for stream in raw:
        if not isinstance(stream, dict):
            continue
        size = _number(stream.get("filesize") or stream.get("filesize_approx"))
        if stream.get("vcodec") == "none":
            if stream.get("acodec") != "none":
                audio = max(audio, size)
            continue
        height = _number(stream.get("height"))
        if height < 144:
            continue
        if height not in largest or size > largest[height][0]:
            largest[height] = size, stream.get("acodec") == "none"
        label = re.search(r"\d+p", str(stream.get("format_note", "")))
        if label:
            labels.setdefault(height, label.group())

    result = []
    for height in sorted(largest, reverse=True):
        size, separate = largest[height]
        total = size + (audio if separate else 0) if size else None
        result.append(Resolution(height, labels.get(height), total))
    return tuple(result)


def _track(code: str, tracks: object, auto: bool) -> SubtitleTrack:
    name = code
    if isinstance(tracks, list) and tracks and isinstance(tracks[0], dict):
        name = str(tracks[0].get("name", code))
    return SubtitleTrack(code, auto, name)


def parse_metadata(info: object) -> VideoMetadata:
    if not isinstance(info, dict):
        raise MetadataError("Unexpected video metadata format.")
    manual = info.get("subtitles")
    auto = info.get("automatic_captions")
    manual = manual if isinstance(manual, dict) else {}
    tracks = [_track(code, values, False) for code, values in manual.items() if code != "live_chat"]
    if isinstance(auto, dict):
        for code, values in auto.items():
            if code.endswith("-orig") or (code == "en" and "en-orig" not in auto and "en" not in manual):
                tracks.append(_track(code, values, True))
    title = info.get("title")
    return VideoMetadata(
        _resolutions(info.get("formats")), tuple(tracks), title.strip() if isinstance(title, str) else "",
    )


@contextmanager
def inspect_video(
    url: str, tools: ToolSet, cookies: CookieSettings, *, cancel: Event | None = None,
) -> Iterator[Inspection]:
    classify((url,))
    if not tools.yt_dlp:
        raise FileNotFoundError("yt-dlp not found.")
    with tempfile.TemporaryDirectory(prefix="yt_cli_info_") as folder:
        base = Path(folder) / "video"
        path = base.with_suffix(".info.json")
        command = [
            tools.yt_dlp, "--no-playlist", "--write-info-json", "--skip-download",
            "--socket-timeout", "30", "-o", str(base),
            *get_js_runtime_args(tools.deno), *get_cookie_args(cookies), url,
        ]
        fetch = run_process(command, timeout=60, cancel=cancel)
        if fetch.returncode or not path.is_file():
            raise MetadataError("Could not fetch video info:", fetch.stdout + "\n" + fetch.stderr)
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MetadataError(f"Could not parse video metadata: {exc}") from exc
        yield Inspection(url, cookies, parse_metadata(info), path)
