"""Characterize the interactive CLI at its input and child-command boundaries."""
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import yt

URL = "https://youtu.be/one"
PLAYLIST = "https://www.youtube.com/playlist?list=PL1"
TITLE = "%(title).150B.%(ext)s"


@pytest.fixture
def download(isolated_config, fake_tools, monkeypatch):
    live = Mock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", live)
    monkeypatch.setattr(sys, "argv", ["yt", URL])
    return live


def option(cmd, flag):
    return cmd[cmd.index(flag) + 1]


@pytest.mark.parametrize("flags,expected", [
    (["--container", "mp4"], "mp4"),
    (["--container=Mp4"], "mp4"),
    (["--mp4"], "mp4"),
    (["--mkv"], "mkv"),
])
def test_container_flag_overrides_env_and_config(download, isolated_config, monkeypatch, feed_inputs, flags, expected):
    folder, path = isolated_config
    folder.mkdir()
    default = "mkv" if expected == "mp4" else "mp4"
    path.write_text(json.dumps({"container": default}), encoding="utf-8")
    monkeypatch.setenv("YT_CONTAINER", default)
    batch = folder / "my links.txt"
    batch.write_text(f"{URL}\nhttps://youtu.be/two\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["yt", *flags, str(batch)])
    feed_inputs(["", "", "", ""])
    assert yt.main() == 0
    cmd = download.call_args.args[0]
    assert option(cmd, "--merge-output-format") == expected
    assert cmd[-2:] == [URL, "https://youtu.be/two"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"container": default}


@pytest.mark.parametrize("flags", [["--container", "avi"], ["--container"], ["--container="]])
def test_invalid_container_exits_before_download(download, monkeypatch, capsys, flags):
    monkeypatch.setattr(sys, "argv", ["yt", URL, *flags])
    assert yt.main() == 1
    message = capsys.readouterr().out
    assert yt.RED + "ERROR:" in message and "--container" in message and "mkv or mp4" in message
    download.assert_not_called()


def test_saved_transfer_options_keep_interactive_cli_choices(download, isolated_config, monkeypatch, feed_inputs):
    folder, path = isolated_config
    folder.mkdir()
    path.write_text(json.dumps({
        "container": "mp4", "rate_limit": "2M", "default_mode": "audio_mp3",
        "default_quality": 1080, "default_subtitles": "en", "default_sponsorblock": "deep-clean",
    }), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["yt", PLAYLIST])
    feed_inputs(["", "720", "n", "none"])
    assert yt.main() == 0
    cmd = download.call_args.args[0]
    assert option(cmd, "--limit-rate") == "2M"
    assert option(cmd, "--merge-output-format") == "mp4"
    assert option(cmd, "-f") == "bestvideo[height<=720]+bestaudio/best[height<=720]"
    assert "--yes-playlist" in cmd and "--continue" in cmd
    assert option(cmd, "--retries") == option(cmd, "--fragment-retries") == "10"
    assert "--embed-subs" not in cmd and "--sponsorblock-remove" not in cmd


@pytest.mark.parametrize("choice", ["", "1", "2", "3"])
def test_audio_destination_and_formats(download, tmp_path, monkeypatch, feed_inputs, choice):
    folder = tmp_path / "My 音楽"
    monkeypatch.setenv("YT_MUSIC_DIR", str(folder))
    feed_inputs(["2", choice, ""])
    assert yt.main() == 0
    cmd = download.call_args.args[0]
    assert folder.is_dir()
    assert option(cmd, "-o") == str(folder / TITLE)
    assert option(cmd, "--socket-timeout") == "30"
    assert "--no-playlist" in cmd and "--ignore-errors" not in cmd
    assert "-x" in cmd and cmd[-1] == URL
    assert ("-k" in cmd) == (choice == "3")
    if choice == "2":
        assert option(cmd, "-f") == "bestaudio"
        assert "--audio-format" not in cmd
    else:
        assert option(cmd, "-f") == "bestaudio/best"
        assert option(cmd, "--audio-format") == "mp3"
        assert option(cmd, "--audio-quality") == "0"


@pytest.mark.parametrize("playlist", [True, False])
@pytest.mark.parametrize("preset,flag,value", [
    ("none", None, None),
    ("clean", "--sponsorblock-mark", "sponsor"),
    ("skip-sponsors", "--sponsorblock-remove", "sponsor"),
    ("deep-clean", "--sponsorblock-remove", "sponsor,intro,outro,selfpromo,interaction,filler"),
])
def test_multi_video_contract(download, tmp_path, monkeypatch, feed_inputs, playlist, preset, flag, value):
    targets = [PLAYLIST] if playlist else [URL, URL]
    monkeypatch.setattr(sys, "argv", ["yt", *targets])
    feed_inputs(["", "", "yes", preset])
    assert yt.main() == 0
    cmd = download.call_args.args[0]
    folder = tmp_path / "Downloads" / "Youtube videos"
    template = folder / "%(playlist_title)s" / ("%(playlist_index)02d - " + TITLE) if playlist else folder / TITLE
    assert option(cmd, "-o") == str(template)
    assert cmd[-len(targets):] == targets
    assert ("--yes-playlist" if playlist else "--no-playlist") in cmd
    assert "--ignore-errors" in cmd
    assert option(cmd, "-f") == "bestvideo+bestaudio/best"
    assert option(cmd, "--merge-output-format") == "mkv"
    assert {"--embed-thumbnail", "--embed-metadata", "--write-subs", "--write-auto-subs", "--embed-subs"} <= set(cmd)
    assert option(cmd, "--sub-langs") == "en,en-orig"
    assert option(cmd, "--compat-options") == "no-keep-subs"
    if flag:
        assert option(cmd, flag) == value
    else:
        assert not any(arg.startswith("--sponsorblock") for arg in cmd)


@pytest.mark.parametrize("failure", ["timeout", "missing", "bad-quality", "cancel"])
def test_inspection_early_exit(download, monkeypatch, feed_inputs, failure):
    paths = []

    def fetch(cmd, **kwargs):
        path = Path(option(cmd, "-o") + ".info.json")
        paths.append(path)
        assert kwargs["timeout"] == 60
        assert option(cmd, "--socket-timeout") == "30"
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, 60)
        if failure != "missing":
            path.write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("downlow.metadata.run_process", fetch)
    feed_inputs(["1", "0"])
    if failure == "cancel":
        monkeypatch.setattr("builtins.input", Mock(side_effect=["1", KeyboardInterrupt]))
        with pytest.raises(KeyboardInterrupt):
            yt.main()
    else:
        assert yt.main() == 1
    assert len(paths) == 1 and not paths[0].parent.exists()
    download.assert_not_called()


def test_single_video_subtitles_and_default_name(download, monkeypatch, feed_inputs, tmp_path):
    def fetch(cmd, **kwargs):
        data = {
            "subtitles": {"live_chat": [], "fr": []},
            "automatic_captions": {"de": [], "en": [], "en-orig": []},
        }
        Path(option(cmd, "-o") + ".info.json").write_text(json.dumps(data), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("downlow.metadata.run_process", fetch)
    feed_inputs(["", "", "y", "2,1,2", ""])
    assert yt.main() == 0
    cmd = download.call_args.args[0]
    assert option(cmd, "-o") == str(tmp_path / "Downloads" / "Youtube videos" / TITLE)
    assert option(cmd, "--sub-langs") == "en-orig,fr"
    assert "--write-subs" in cmd and "--write-auto-subs" in cmd


@pytest.mark.parametrize("configured", [True, False])
def test_cookie_retry_declined_or_ineligible(download, monkeypatch, feed_inputs, configured):
    if configured:
        monkeypatch.setenv("YT_COOKIES_BROWSER", "firefox")
    feed_inputs(["2", "2", ""] + ([] if configured else [""]))
    download.return_value = (7, "HTTP Error 429")
    assert yt.main() == 7
    download.assert_called_once()


def test_update_timeout_and_child_status(fake_tools, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yt", "-U"])
    run = Mock(side_effect=[subprocess.TimeoutExpired("yt-dlp", 120), Mock(returncode=9)])
    monkeypatch.setattr(yt.subprocess, "run", run)
    assert yt.main() == 1
    assert yt.main() == 9


def test_cookie_preference_preserves_unknown_keys_and_file_paths(download, isolated_config, monkeypatch, feed_inputs):
    folder, config = isolated_config
    folder.mkdir()
    saved = {"custom": [1], "music_dir": str(folder / "saved")}
    config.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setenv("YT_MUSIC_DIR", str(folder / "override"))
    download.side_effect = [(1, "too many requests"), (0, "")]
    feed_inputs(["2", "2", "", "firefox", "y"])
    assert yt.main() == 0
    assert json.loads(config.read_text(encoding="utf-8")) == {**saved, "cookies_from_browser": "firefox"}


def test_core_import_is_independent_of_cli_and_site_packages(tmp_path):
    root = Path(__file__).resolve().parents[1]
    code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import downlow
assert 'yt' not in sys.modules
assert not any(name.startswith("PySide") for name in sys.modules)
assert all(hasattr(downlow, name) for name in downlow.__all__)
assert downlow.tools.get_app_dir() == Path(sys.argv[1])
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", "-c", code, str(root)],
        cwd=tmp_path, text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""


def test_source_from_unrelated_cwd_help_without_tools(tmp_path):
    script = Path(yt.__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-B", str(script), "-h"],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0 and "Usage:" in result.stdout
    assert all(name in result.stdout for name in ("--container <mkv|mp4>", "--mp4", "--mkv", "YT_CONTAINER"))
    assert result.stderr == ""
