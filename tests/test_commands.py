from dataclasses import replace
from pathlib import Path

import pytest

from downlow.commands import download_command, parse_quality
from downlow.progress import PROGRESS_ARGS
from downlow.models import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack, ToolSet

TOOLS = ToolSet("yt-dlp", "tools here/ffmpeg", deno="tools here/deno")
REQUEST = DownloadRequest(("https://youtu.be/x",), Path("My 视频"))


def test_metadata_reuse_and_uncached_retry():
    request = replace(REQUEST, quality=720, subtitles=(SubtitleTrack("es"), SubtitleTrack("es")))
    cmd = download_command(request, TOOLS, [], Path("a file.json"))
    assert cmd == [
        "yt-dlp", "--socket-timeout", "30", "--continue", "--retries", "10",
        "--fragment-retries", "10", *PROGRESS_ARGS, "--no-playlist", "-o",
        str(REQUEST.destination / "%(title).150B.%(ext)s"),
        "--ffmpeg-location", "tools here", "--js-runtimes", "deno:tools here/deno",
        "--load-info-json", "a file.json", "-f", "bestvideo[height<=720]+bestaudio/best[height<=720]",
        "--merge-output-format", "mkv", "--embed-thumbnail", "--embed-metadata",
        "--write-subs", "--embed-subs", "--sub-langs", "es", "--compat-options", "no-keep-subs",
    ]
    retry = download_command(request, TOOLS, ["--cookies", "my cookies"])
    assert retry[-3:] == ["--cookies", "my cookies", REQUEST.targets[0]]
    assert "--load-info-json" not in retry


def test_original_does_not_need_tools():
    request = replace(REQUEST, mode=DownloadMode.AUDIO_ORIGINAL)
    cmd = download_command(request, ToolSet("yt-dlp"), [])
    assert cmd[-3:] == ["-f", "bestaudio", REQUEST.targets[0]]
    assert "--js-runtimes" not in cmd and "--ffmpeg-location" not in cmd


@pytest.mark.parametrize("request_changes", [
    {"mode": DownloadMode.AUDIO_MP3, "quality": 720},
    {"mode": DownloadMode.AUDIO_BOTH, "sponsorblock": SponsorBlock.MARK},
    {"quality": 0},
    {"playlist": True, "targets": ("https://1", "https://2")},
])
def test_incompatible_options(request_changes):
    with pytest.raises(ValueError):
        download_command(replace(REQUEST, **request_changes), TOOLS, [])


@pytest.mark.parametrize("mode", [DownloadMode.VIDEO, DownloadMode.AUDIO_MP3, DownloadMode.AUDIO_BOTH])
def test_required_ffmpeg(mode):
    with pytest.raises(FileNotFoundError, match="FFmpeg"):
        download_command(replace(REQUEST, mode=mode), ToolSet("yt-dlp"), [])


def test_quality_choices():
    assert parse_quality("") is None
    assert parse_quality("BEST") is None
    assert parse_quality("1440P") == 1440
    with pytest.raises(ValueError):
        parse_quality("0")
