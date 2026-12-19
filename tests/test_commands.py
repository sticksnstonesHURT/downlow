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


@pytest.mark.parametrize("preset,tracks,manual,automatic,languages", [
    ("off", (), False, False, None),
    ("en_auto_fallback", (), True, True, "en.*,-live_chat"),
    ("en_manual", (), True, False, "en.*,-live_chat"),
    ("en_auto", (), False, True, "en.*,-live_chat"),
    ("off", (SubtitleTrack("en-US"),), True, False, "en-US"),
    ("off", (SubtitleTrack("ja", True),), False, True, "ja"),
])
def test_subtitle_choices(preset, tracks, manual, automatic, languages):
    cmd = download_command(replace(REQUEST, subtitle_preset=preset, subtitles=tracks), TOOLS, [])
    assert ("--write-subs" in cmd) == manual
    assert ("--write-auto-subs" in cmd) == automatic
    if languages is None:
        assert "--sub-langs" not in cmd and "--embed-subs" not in cmd
    else:
        assert cmd[cmd.index("--sub-langs") + 1] == languages
        assert "--embed-subs" in cmd and cmd[cmd.index("--compat-options") + 1] == "no-keep-subs"


@pytest.mark.parametrize("mode", list(DownloadMode))
@pytest.mark.parametrize("limit", ["", "500K", "1.5M"])
def test_transfer_options_for_all_modes(mode, limit):
    job = replace(REQUEST, mode=mode, rate_limit=limit, container="mp4")
    cmd = download_command(job, TOOLS, [])
    assert cmd.count("--continue") == 1
    for flag in ("--retries", "--fragment-retries"):
        assert cmd.count(flag) == 1 and cmd[cmd.index(flag) + 1] == "10"
    assert cmd.count("--limit-rate") == int(bool(limit))
    if limit:
        assert cmd[cmd.index("--limit-rate") + 1] == limit
    if mode is DownloadMode.VIDEO:
        assert cmd[cmd.index("--merge-output-format") + 1] == "mp4"
    else:
        assert "--merge-output-format" not in cmd
    assert cmd[-1] == REQUEST.targets[0]


@pytest.mark.parametrize("request_changes", [
    {"subtitle_preset": "en_manual", "subtitles": (SubtitleTrack("es"),)},
    {"mode": DownloadMode.AUDIO_MP3, "subtitle_preset": "en_auto"},
    {"subtitles": (SubtitleTrack("live_chat"),)},
    {"mode": DownloadMode.AUDIO_MP3, "quality": 720},
    {"mode": DownloadMode.AUDIO_BOTH, "sponsorblock": SponsorBlock.MARK},
    {"quality": 0},
    {"playlist": True, "targets": ("https://1", "https://2")},
    {"container": "avi"}, {"rate_limit": "0K"}, {"rate_limit": "-2M"},
    {"rate_limit": "500 KB/s"}, {"rate_limit": "--help"},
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
