import json
import os
import runpy
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import yt
from downlow import FileEvent, tools


# ---------- CLI Flags & Startup ----------
def test_help_flag_returns_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "--help"])
    assert yt.main() == 0
    assert "Usage:" in capsys.readouterr().out


def test_missing_yt_dlp_returns_one(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    monkeypatch.setattr(tools, "find_tool", lambda _name, app_dir=None: None)
    assert yt.main() == 1
    assert "yt-dlp not found" in capsys.readouterr().out


def test_update_flag_invokes_yt_dlp_and_handles_oserror(fake_tools, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "--update"])
    mock_run = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr(yt.subprocess, "run", mock_run)
    assert yt.main() == 0
    mock_run.assert_called_once_with(
        [fake_tools["yt-dlp"], "-U"],
        timeout=120,
    )
    monkeypatch.setattr(yt.subprocess, "run", MagicMock(side_effect=OSError("exec failed")))
    assert yt.main() == 1


def test_interactive_clipboard_fallback_and_empty_error(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt"])
    monkeypatch.setattr(yt, "get_clipboard", lambda: "")
    feed_inputs([""])
    assert yt.main() == 1
    assert "No valid URL(s) provided" in capsys.readouterr().out


def test_interactive_clipboard_success_runs_download(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt"])
    monkeypatch.setattr(yt, "get_clipboard", lambda: "https://youtu.be/clip123")
    # Enter for clipboard, type=2 (audio), format=2 (best original), sponsorblock=0
    feed_inputs(["", "2", "2", "0"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert "https://youtu.be/clip123" in cmd


# ---------- Audio-Only Workflows ----------
def test_audio_mp3_and_sponsorblock_deep_clean(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    # type=2 (audio), format=1 (mp3), sponsorblock=1 (invalid for audio), then 3 (deep-clean)
    feed_inputs(["2", "1", "1", "3"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert cmd[cmd.index("--audio-format") + 1] == "mp3"
    assert cmd[cmd.index("--audio-quality") + 1] == "0"
    assert cmd[cmd.index("--sponsorblock-remove") + 1] == "sponsor,intro,outro,selfpromo,interaction,filler"
    assert cmd[cmd.index("--js-runtimes") + 1] == f"deno:{fake_tools['deno']}"
    assert cmd[cmd.index("--ffmpeg-location") + 1] == str(Path(fake_tools["ffmpeg"]).parent)


def test_audio_keep_original_and_mp3_uses_k_flag(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    # type=2 (audio), format=3 (keep original + mp3), sponsorblock=0
    feed_inputs(["2", "3", "0"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert "-k" in cmd
    assert cmd[cmd.index("--audio-format") + 1] == "mp3"
    assert cmd[cmd.index("--audio-quality") + 1] == "0"


def test_audio_invalid_choice_returns_one(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    feed_inputs(["2", "9"])
    assert yt.main() == 1
    assert "ERROR: Invalid audio choice." in capsys.readouterr().out


def test_audio_best_original_without_ffmpeg_uses_strict_bestaudio(isolated_config, tmp_path, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    monkeypatch.setattr(tools, "find_tool", lambda name, app_dir=None: str(tmp_path / "yt-dlp") if name == "yt-dlp" else None)
    # type=2 (audio), format=2 (best original); no SponsorBlock prompt because ffmpeg is absent
    feed_inputs(["2", "2"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert cmd[cmd.index("-f") + 1] == "bestaudio"
    assert "-x" not in cmd


def test_audio_mp3_requires_ffmpeg(isolated_config, tmp_path, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    monkeypatch.setattr(tools, "find_tool", lambda name, app_dir=None: str(tmp_path / "yt-dlp") if name == "yt-dlp" else None)
    feed_inputs(["2", "1"])

    assert yt.main() == 1
    assert "FFmpeg is required for MP3 conversion" in capsys.readouterr().out


# ---------- Playlist & Batch Workflows ----------
def test_playlist_watch_url_choice_and_batch_subs(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://www.youtube.com/watch?v=abc&list=PL123"])
    # playlist choice=2 (whole playlist), type=1 (video), quality=720p, subs=y, sponsorblock=1 (clean)
    feed_inputs(["2", "1", "720p", "y", "1"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert "--yes-playlist" in cmd
    assert "--ignore-errors" in cmd
    assert cmd[cmd.index("-f") + 1] == "bestvideo[height<=720]+bestaudio/best[height<=720]"
    assert "--embed-subs" in cmd
    assert cmd[cmd.index("--sponsorblock-mark") + 1] == "sponsor"


def test_batch_multiple_urls_workflow(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/aaa", "https://youtu.be/bbb"])
    # type=1 (video), quality=1080p, subs=n, sponsorblock=0
    feed_inputs(["1", "1080p", "n", "0"])
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    cmd = mock_live.call_args[0][0]
    assert "--no-playlist" in cmd
    assert "--ignore-errors" in cmd
    assert cmd[cmd.index("-f") + 1] == "bestvideo[height<=1080]+bestaudio/best[height<=1080]"
    assert cmd[-2:] == ["https://youtu.be/aaa", "https://youtu.be/bbb"]


def test_video_invalid_resolution_returns_one(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/aaa", "https://youtu.be/bbb"])
    # type=1 (video), invalid quality="abc"
    feed_inputs(["1", "abc"])
    assert yt.main() == 1
    assert "ERROR: Invalid resolution." in capsys.readouterr().out


@pytest.mark.parametrize("saved", [False, True])
def test_playlist_failure_skips_cookie_retry(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys, saved):
    def download(cmd, *, job_id, emit, **kwargs):
        if saved:
            emit(FileEvent(job_id, Path("done.m4a")))
        return 1, "ERROR: HTTP Error 429"

    monkeypatch.setattr(sys, "argv", ["yt", "https://www.youtube.com/playlist?list=PL123"])
    feed_inputs(["2", "2", "0"])
    monkeypatch.setattr("downlow.engine.run_download", download)

    with patch.object(yt, "prompt_cookie_retry") as mock_retry:
        assert yt.main() == 1
        mock_retry.assert_not_called()
    output = capsys.readouterr().out
    assert ("skipped/unavailable items" in output) is saved
    if not saved:
        assert "rate limiting" in output


# ---------- Single-Video Inspector, Subtitles, Malformed JSON & Temp Cleanup ----------
def test_single_video_inspector_subtitles_and_temp_cleanup(isolated_config, fake_tools, feed_inputs, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    temp_root = tmp_path / "temps"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    info_payload = {
        "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": 1080, "filesize": 100_000_000, "format_note": "1080p"},
            {"vcodec": "none", "acodec": "opus", "filesize": 5_000_000},
        ],
        "subtitles": {
            "live_chat": [{"name": "Live chat"}],
            "en": [{"name": "English"}],
        },
        "automatic_captions": {
            "en-orig": [{"name": "English (Original)"}],
        },
    }

    def fake_fetch(cmd, **kw):
        out_base = Path(cmd[cmd.index("-o") + 1])
        Path(f"{out_base}.info.json").write_text(json.dumps(info_payload), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("downlow.metadata.run_process", fake_fetch)
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    # type=1 (video), quality=1080, check subs=y, invalid sub="99", valid sub="1,2", sponsorblock=0
    feed_inputs(["1", "1080", "y", "99", "1,2", "0"])
    assert yt.main() == 0

    cmd = mock_live.call_args[0][0]
    info_json_arg = cmd[cmd.index("--load-info-json") + 1]
    assert info_json_arg.endswith(".info.json")
    assert "https://youtu.be/abc" not in cmd
    assert "--write-subs" in cmd
    assert "--write-auto-subs" in cmd
    assert cmd[cmd.index("--sub-langs") + 1] == "en,en-orig"
    assert list(temp_root.iterdir()) == []


def test_playlist_watch_url_default_choice_uses_single_video_mode_and_label_map(
    isolated_config, fake_tools, feed_inputs, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "argv", ["yt", "https://www.youtube.com/watch?v=abc&list=PL123"])
    temp_root = tmp_path / "temps"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    info_payload = {
        "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": 800, "filesize": 50_000_000, "format_note": "1080p"},
            {"vcodec": "none", "acodec": "opus", "filesize": 3_000_000},
        ],
        "subtitles": {},
        "automatic_captions": {},
    }

    def fake_fetch(cmd, **kw):
        out_base = Path(cmd[cmd.index("-o") + 1])
        Path(f"{out_base}.info.json").write_text(json.dumps(info_payload), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("downlow.metadata.run_process", fake_fetch)
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    # playlist choice="" (default: just this video), type=1 (video), quality="1080" (maps to height 800), subs=n, sb=0
    feed_inputs(["", "1", "1080", "n", "0"])
    assert yt.main() == 0

    cmd = mock_live.call_args[0][0]
    assert "--no-playlist" in cmd
    assert cmd[cmd.index("-f") + 1] == "bestvideo[height<=800]+bestaudio/best[height<=800]"
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize("raw_bytes", [b"{corrupt json", b'["list-not-dict"]', b"\xff\xfe\x00"])
def test_single_video_malformed_metadata_cleans_up_temp_dir(
    isolated_config, fake_tools, feed_inputs, tmp_path, monkeypatch, capsys, raw_bytes
):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    temp_root = tmp_path / "temps"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    def fake_fetch(cmd, **kw):
        out_base = Path(cmd[cmd.index("-o") + 1])
        Path(f"{out_base}.info.json").write_bytes(raw_bytes)
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("downlow.metadata.run_process", fake_fetch)
    feed_inputs(["1"])

    assert yt.main() == 1
    assert "ERROR:" in capsys.readouterr().out
    assert list(temp_root.iterdir()) == []


# ---------- Bot-Detection / HTTP 429 Cookie Retry ----------
def test_single_video_metadata_fetch_retries_on_bot_error_and_saves_browser(
    isolated_config, fake_tools, feed_inputs, tmp_path, monkeypatch
):
    _, cfg_file = isolated_config
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    temp_root = tmp_path / "temps"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    info_payload = {
        "formats": [{"vcodec": "avc1", "acodec": "none", "height": 720, "filesize": 10_000_000}],
        "subtitles": {},
        "automatic_captions": {},
    }
    fetch_calls = []

    def fake_fetch(cmd, **kw):
        fetch_calls.append(cmd)
        if len(fetch_calls) == 1:
            return MagicMock(returncode=1, stdout="", stderr="ERROR: Sign in to confirm you're not a bot")
        out_base = Path(cmd[cmd.index("-o") + 1])
        Path(f"{out_base}.info.json").write_text(json.dumps(info_payload), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("downlow.metadata.run_process", fake_fetch)
    mock_live = MagicMock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    # type=1 (video), retry browser=firefox, quality=best, subs=n, sponsorblock=0, save browser=y
    feed_inputs(["1", "firefox", "", "n", "0", "y"])
    assert yt.main() == 0

    assert len(fetch_calls) == 2
    assert fetch_calls[1][fetch_calls[1].index("--cookies-from-browser") + 1] == "firefox"
    dl_cmd = mock_live.call_args[0][0]
    assert dl_cmd[dl_cmd.index("--cookies-from-browser") + 1] == "firefox"
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["cookies_from_browser"] == "firefox"
    assert list(temp_root.iterdir()) == []


def test_single_video_download_cookie_retry_removes_load_info_json(
    isolated_config, fake_tools, feed_inputs, tmp_path, monkeypatch
):
    _, cfg_file = isolated_config
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    temp_root = tmp_path / "temps"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    info_payload = {
        "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": 720, "filesize": 10_000_000}
        ],
        "subtitles": {},
        "automatic_captions": {},
    }

    def fake_fetch(cmd, **kw):
        out_base = Path(cmd[cmd.index("-o") + 1])
        Path(f"{out_base}.info.json").write_text(
            json.dumps(info_payload), encoding="utf-8"
        )
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("downlow.metadata.run_process", fake_fetch)

    mock_live = MagicMock(side_effect=[
        (1, "ERROR: HTTP Error 429: Too Many Requests"),
        (0, ""),
    ])
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    # type=1 (video), quality=best, subs=n, sponsorblock=0,
    # retry browser=firefox, save browser=y
    feed_inputs(["1", "", "n", "0", "firefox", "y"])

    assert yt.main() == 0
    assert mock_live.call_count == 2

    initial_cmd = mock_live.call_args_list[0][0][0]
    assert "--load-info-json" in initial_cmd
    info_json_path = initial_cmd[initial_cmd.index("--load-info-json") + 1]

    retry_cmd = mock_live.call_args_list[1][0][0]
    assert "--load-info-json" not in retry_cmd
    assert info_json_path not in retry_cmd
    assert "https://youtu.be/abc" in retry_cmd
    assert retry_cmd[retry_cmd.index("--cookies-from-browser") + 1] == "firefox"

    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["cookies_from_browser"] == "firefox"
    assert list(temp_root.iterdir()) == []


def test_single_video_download_retries_on_429_and_saves_browser(isolated_config, fake_tools, feed_inputs, monkeypatch):
    _, cfg_file = isolated_config
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    # type=2 (audio), format=2 (best original), sponsorblock=0, retry browser=firefox, save=y
    feed_inputs(["2", "2", "0", "firefox", "y"])

    mock_live = MagicMock(side_effect=[
        (1, "ERROR: HTTP Error 429: Too Many Requests"),
        (0, ""),
    ])
    monkeypatch.setattr("downlow.engine.run_download", mock_live)

    assert yt.main() == 0
    assert mock_live.call_count == 2
    retry_cmd = mock_live.call_args_list[1][0][0]
    assert retry_cmd[retry_cmd.index("--cookies-from-browser") + 1] == "firefox"
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["cookies_from_browser"] == "firefox"


def test_single_video_download_does_not_retry_on_unrelated_error(isolated_config, fake_tools, feed_inputs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    feed_inputs(["2", "2", "0"])
    monkeypatch.setattr("downlow.engine.run_download", MagicMock(return_value=(1, "ERROR: Video unavailable")))

    with patch.object(yt, "prompt_cookie_retry") as mock_retry:
        assert yt.main() == 1
        mock_retry.assert_not_called()


# ---------- Error Handling (OSError) ----------
def test_download_dir_creation_oserror_returns_one(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    feed_inputs(["2"])
    monkeypatch.setattr(Path, "mkdir", MagicMock(side_effect=PermissionError("access denied")))

    assert yt.main() == 1
    assert "ERROR: Could not create download folder:" in capsys.readouterr().out


def test_download_subprocess_oserror_returns_one(isolated_config, fake_tools, feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["yt", "https://youtu.be/abc"])
    feed_inputs(["2", "2", "0"])
    monkeypatch.setattr("downlow.engine.run_download", MagicMock(side_effect=OSError("exec failed")))

    assert yt.main() == 1
    assert "ERROR: Could not run yt-dlp:" in capsys.readouterr().out


# ---------- Top-Level KeyboardInterrupt & EOFError Handling ----------
@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, EOFError])
def test_entrypoint_handles_interrupt_and_eof(tmp_path, monkeypatch, capsys, exc_type):
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(Path, "is_file", lambda self: False if "bin" in self.parts else real_is_file(self))
    monkeypatch.setattr(os, "system", lambda _cmd: 0)
    monkeypatch.setattr(sys, "argv", ["yt.py"])
    monkeypatch.setattr("shutil.which", lambda name: "/fake/yt-dlp" if name == "yt-dlp" else None)
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=exc_type))

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(Path(yt.__file__).resolve()), run_name="__main__")

    assert exc_info.value.code == 130
    assert "Cancelled by user." in capsys.readouterr().out
