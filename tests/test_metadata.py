import subprocess
from pathlib import Path

import pytest

from downlow.metadata import MetadataError, inspect_video, parse_metadata
from downlow.models import CookieSettings, Resolution, SubtitleTrack, ToolSet


def test_estimates_and_labels():
    data = parse_metadata({"formats": [
        None, {}, {"height": "unknown"}, {"height": 100}, {"height": 144, "filesize": "NA"},
        {"height": 800, "acodec": "none", "filesize_approx": 900, "format_note": "HD 1080p"},
        {"height": 800, "filesize": 500}, {"height": 360, "filesize": 100, "acodec": "aac"},
        {"vcodec": "none", "acodec": "opus", "filesize": "30"},
    ]})
    assert data.resolutions == (
        Resolution(800, "1080p", 930), Resolution(360, None, 100), Resolution(144, None, None),
    )
    assert data.resolve_height(1080) == 800
    assert data.resolve_height(480) == 480
    assert data.resolve_height(None) is None


def test_exact_height_overrides_label():
    data = parse_metadata({"formats": [{"height": 800, "format_note": "1080p"}, {"height": 1080}]})
    assert data.resolve_height(1080) == 1080


def test_title_is_optional_plain_text():
    assert parse_metadata({"title": "  Film · 東京  "}).title == "Film · 東京"
    for data in ({}, {"title": None}, {"title": ["bad"]}):
        assert parse_metadata(data).title == ""


@pytest.mark.parametrize("manual,automatic,expected", [
    ({"en": [{"name": "English"}]}, {"en": []}, (SubtitleTrack("en", False, "English"),)),
    ({"live_chat": []}, {"es": [], "en": []}, (SubtitleTrack("en", True, "en"),)),
    (None, {"en": [], "en-orig": None}, (SubtitleTrack("en-orig", True, "en-orig"),)),
    ([], [], ()),
])
def test_subtitle_priority(manual, automatic, expected):
    assert parse_metadata({"subtitles": manual, "automatic_captions": automatic}).subtitles == expected


def test_all_subtitle_languages_and_english_defaults():
    data = parse_metadata({
        "subtitles": {"live_chat": [], "es": [{"name": "Spanish"}],
                      "en-US": [{}, {"name": "English (SDH)"}, {"name": "English (SDH)"}]},
        "automatic_captions": {"en-US": [{"name": "English"}], "ja": [{"name": "Japanese"}],
                               "live_chat": [], "en-orig": []},
    })
    manual = SubtitleTrack("en-US", False, "English (SDH)")
    auto = SubtitleTrack("en-US", True, "English")
    assert data.subtitle_tracks == (
        SubtitleTrack("es", False, "Spanish"), manual, auto,
        SubtitleTrack("ja", True, "Japanese"), SubtitleTrack("en-orig", True, "en-orig"),
    )
    assert data.preferred_subtitle("off") is None
    assert data.preferred_subtitle("en_manual") == data.preferred_subtitle("en_auto_fallback") == manual
    assert data.preferred_subtitle("en_auto") == auto
    captions = parse_metadata({"automatic_captions": {"en-orig": []}})
    assert captions.preferred_subtitle("en_manual") is None
    assert captions.preferred_subtitle("en_auto_fallback").code == "en-orig"
    assert parse_metadata({"subtitles": {"es": []}}).preferred_subtitle("en_auto_fallback") is None


def test_inspection_context_owns_cache(monkeypatch):
    def fetch(cmd, **kwargs):
        assert cmd[-5:] == ["--js-runtimes", "deno:deno", "--cookies-from-browser", "firefox", "https://x"]
        Path(cmd[cmd.index("-o") + 1] + ".info.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("downlow.metadata.run_process", fetch)
    with inspect_video("https://x", ToolSet("yt-dlp", deno="deno"), CookieSettings("firefox")) as item:
        assert item.path.is_file() and item.metadata.resolutions == ()
    assert not item.path.parent.exists()


def test_metadata_requires_object():
    with pytest.raises(MetadataError):
        parse_metadata([])
