import json
import os
import stat
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import yt
from downlow import config, tools
from downlow.models import CookieSettings, Settings


# ---------- Configuration Loading & Saving ----------
def test_load_config_creates_default_file(isolated_config):
    cfg_dir, cfg_file = isolated_config
    cfg = config.load_settings()

    assert cfg_dir.is_dir()
    assert cfg_file.is_file()
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert set(saved.keys()) == {"video_dir", "music_dir", "cookies_from_browser", "cookies_file"}
    assert cfg.cookies.browser == ""
    assert cfg.cookies.file == ""


def test_load_config_reads_file_values(isolated_config, tmp_path):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(
        json.dumps({
            "video_dir": str(tmp_path / "vids"),
            "music_dir": str(tmp_path / "music"),
            "cookies_from_browser": "Firefox",
            "cookies_file": str(tmp_path / "cookies.txt"),
        }),
        encoding="utf-8",
    )

    cfg = config.load_settings()
    assert cfg.video_dir == tmp_path / "vids"
    assert cfg.music_dir == tmp_path / "music"
    assert cfg.cookies.browser == "firefox"
    assert cfg.cookies.file == str(tmp_path / "cookies.txt")


def test_load_config_env_vars_override_file(isolated_config, tmp_path, monkeypatch):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(
        json.dumps({
            "video_dir": str(tmp_path / "file_vids"),
            "music_dir": str(tmp_path / "file_music"),
            "cookies_from_browser": "chrome",
            "cookies_file": str(tmp_path / "file_cookies.txt"),
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("YT_VIDEO_DIR", str(tmp_path / "env_vids"))
    monkeypatch.setenv("YT_MUSIC_DIR", str(tmp_path / "env_music"))
    monkeypatch.setenv("YT_COOKIES_BROWSER", "  Brave ")
    monkeypatch.setenv("YT_COOKIES_FILE", str(tmp_path / "env_cookies.txt"))

    cfg = config.load_settings()
    assert cfg.video_dir == tmp_path / "env_vids"
    assert cfg.music_dir == tmp_path / "env_music"
    assert cfg.cookies.browser == "brave"
    assert cfg.cookies.file == str(tmp_path / "env_cookies.txt")


@pytest.mark.parametrize("bad_content", ["{invalid json", '["not", "a", "dict"]'])
def test_load_config_handles_corrupt_or_non_dict_json(isolated_config, capsys, bad_content):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(bad_content, encoding="utf-8")

    warnings = []
    cfg = config.load_settings(warn=warnings.append)
    assert warnings and not capsys.readouterr().out
    assert cfg.cookies.browser == ""


def test_save_cookie_browser_preserves_existing_keys(isolated_config, tmp_path):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(json.dumps({"video_dir": str(tmp_path / "keep_me")}), encoding="utf-8")

    config.save_cookie_browser("firefox")
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["video_dir"] == str(tmp_path / "keep_me")
    assert saved["cookies_from_browser"] == "firefox"


def test_save_cookie_browser_recovers_from_corrupt_file(isolated_config):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text("not-json", encoding="utf-8")

    config.save_cookie_browser("edge")
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved == {"cookies_from_browser": "edge"}


def test_extended_preferences_round_trip_without_migrating_legacy_files(isolated_config, tmp_path):
    folder, path = isolated_config
    folder.mkdir()
    legacy = {
        "video_dir": str(tmp_path / "video"), "music_dir": str(tmp_path / "music"),
        "cookies_from_browser": "edge", "cookies_file": "", "other": {"nested": [True, 4]},
        "default_subtitles": "en",
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    original = path.read_bytes()
    initial = config.load_settings()
    assert initial == Settings(tmp_path / "video", tmp_path / "music", CookieSettings("edge"),
                               default_subtitles="en_auto_fallback")
    assert path.read_bytes() == original
    changed = replace(
        initial, video_dir=tmp_path / "映画", music_dir=tmp_path / "音楽",
        cookies=CookieSettings("brave", "my cookies.txt"), rate_limit="1.5M", container="mp4",
        default_mode="audio_both", default_quality=720, default_subtitles="en_manual",
        default_sponsorblock="skip-sponsors", ui_scale="150",
    )
    config.save_settings(changed)
    assert config.load_settings() == changed
    assert json.loads(path.read_text(encoding="utf-8"))["ui_scale"] == "150"
    config.save_cookie_browser("firefox")
    assert config.load_settings() == replace(changed, cookies=CookieSettings("firefox", "my cookies.txt"))
    assert json.loads(path.read_text(encoding="utf-8"))["other"] == legacy["other"]
    config.save_settings(initial)
    assert json.loads(path.read_text(encoding="utf-8"))["default_quality"] is None
    assert json.loads(path.read_text(encoding="utf-8"))["default_subtitles"] == "en_auto_fallback"
    assert config.load_settings() == initial


@pytest.mark.parametrize("scale", ["auto", "100", "125", "150", "175", "200", "bad", "0", 150, None])
def test_ui_scale_validation_and_startup_environment(isolated_config, monkeypatch, scale):
    import downlow_gui

    folder, path = isolated_config
    folder.mkdir()
    path.write_text(json.dumps({"ui_scale": scale}), encoding="utf-8")
    expected = scale if scale in ("100", "125", "150", "175", "200") else "auto"
    assert config.load_settings().ui_scale == expected
    monkeypatch.setattr(downlow_gui.os, "environ", os.environ.copy())
    os.environ.pop("QT_SCALE_FACTOR", None)
    downlow_gui._apply_ui_scale()
    assert os.environ.get("QT_SCALE_FACTOR") == (None if expected == "auto" else str(int(expected) / 100))


def test_external_ui_scale_takes_precedence(monkeypatch):
    import downlow_gui

    monkeypatch.setenv("QT_SCALE_FACTOR", "1.3")
    load = MagicMock()
    monkeypatch.setattr(downlow_gui, "load_settings", load)
    downlow_gui._apply_ui_scale()
    load.assert_not_called()
    assert os.environ["QT_SCALE_FACTOR"] == "1.3"


@pytest.mark.parametrize("quality", [True, "1080", -1, 0, {}, 720.5])
def test_invalid_optional_preferences_fall_back_independently(tmp_path, quality):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "rate_limit": "bogus", "container": ["mp4"], "default_mode": "music",
        "default_quality": quality, "default_subtitles": None, "default_sponsorblock": 123,
        "video_dir": str(tmp_path), "cookies_from_browser": "Chrome",
    }), encoding="utf-8")
    settings = config.load_settings(path, {"YT_MUSIC_DIR": "override"})
    assert settings == Settings(tmp_path, Path("override"), CookieSettings("chrome"))


# ---------- Cookie Arguments ----------
def test_get_cookie_args_prefers_existing_file(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    cookies = config.resolve_cookies(CookieSettings("firefox", str(cookie_file)))
    assert config.get_cookie_args(cookies) == ["--cookies", str(cookie_file)]


def test_get_cookie_args_warns_missing_file_and_falls_back_to_browser(tmp_path, capsys):
    missing = tmp_path / "missing.txt"
    warnings = []
    cookies = config.resolve_cookies(CookieSettings("firefox", str(missing)), warnings.append)
    assert config.get_cookie_args(cookies) == ["--cookies-from-browser", "firefox"]
    assert "Configured cookies_file not found" in warnings[0]
    assert not capsys.readouterr().out


def test_get_cookie_args_empty_when_unconfigured():
    assert config.get_cookie_args(CookieSettings()) == []


# ---------- Bundled Tool Discovery & PATH Fallback ----------
def test_get_app_dir_frozen_vs_unfrozen(tmp_path, monkeypatch):
    fake_exe = tmp_path / "dist" / "yt" / "yt.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    assert tools.get_app_dir() == fake_exe.parent.resolve()

    monkeypatch.delattr(sys, "frozen", raising=False)
    assert tools.get_app_dir() == Path(yt.__file__).resolve().parent


def test_find_tool_prefers_bundled_binary(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled = bin_dir / exe_name
    bundled.write_text("stub", encoding="utf-8")
    if os.name != "nt":
        bundled.chmod(bundled.stat().st_mode | stat.S_IXUSR)

    monkeypatch.setattr(tools, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda _name: "/usr/bin/ffmpeg")

    assert tools.find_tool("ffmpeg") == str(bundled)


@pytest.mark.skipif(os.name == "nt", reason="POSIX execute-bit check only applies outside Windows")
def test_find_tool_skips_non_executable_bundled_file_on_posix(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bundled = bin_dir / "deno"
    bundled.write_text("stub", encoding="utf-8")
    bundled.chmod(0o644)

    monkeypatch.setattr(tools, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda _name: "/usr/local/bin/deno")

    assert tools.find_tool("deno") == "/usr/local/bin/deno"


def test_find_tool_falls_back_to_path_or_none(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda name: f"/sys/bin/{name}" if name == "yt-dlp" else None)

    assert tools.find_tool("yt-dlp") == "/sys/bin/yt-dlp"
    assert tools.find_tool("deno") is None


def test_get_js_runtime_args():
    assert tools.get_js_runtime_args("/app/bin/deno") == ["--js-runtimes", "deno:/app/bin/deno"]
    assert tools.get_js_runtime_args(None) == []


# ---------- Clipboard Handling ----------
def test_get_clipboard_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(yt.shutil, "which", lambda cmd: "C:\\powershell.exe" if cmd == "powershell" else None)
    monkeypatch.setattr(
        yt.subprocess,
        "run",
        lambda cmd, **kw: MagicMock(returncode=0, stdout="  https://youtu.be/abc  \n"),
    )
    assert yt.get_clipboard() == "https://youtu.be/abc"


def test_get_clipboard_linux_fallback_chain(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(yt.shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("wl-paste", "xclip") else None)

    def fake_run(cmd, **kw):
        if cmd[0] == "wl-paste":
            raise subprocess.TimeoutExpired(cmd, 2)
        return MagicMock(returncode=0, stdout="https://youtu.be/xyz")

    monkeypatch.setattr(yt.subprocess, "run", fake_run)
    assert yt.get_clipboard() == "https://youtu.be/xyz"


def test_get_clipboard_returns_empty_when_no_tools(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(yt.shutil, "which", lambda _cmd: None)
    assert yt.get_clipboard() == ""


def test_discovery_reports_optional_ffprobe(tmp_path, monkeypatch):
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    assert tools.discover_tools(tmp_path).ffprobe is None
    probe = tmp_path / "bin" / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    probe.parent.mkdir()
    probe.touch(mode=0o755)
    found = tools.discover_tools(tmp_path)
    assert found.ffprobe == str(probe)
    assert found.ffmpeg is None and found.yt_dlp is None and found.deno is None


def test_explicit_settings_are_independent_of_global_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("YT_VIDEO_DIR", "ignored")
    path = tmp_path / "config.json"
    cfg = config.load_settings(path, {"YT_VIDEO_DIR": "custom"})
    assert cfg.video_dir == Path("custom")
    assert config.load_settings(path, {}).video_dir == Path.home() / "Downloads" / "Youtube videos"


@pytest.mark.parametrize("all_preferences", [False, True])
def test_failed_replacement_preserves_config(isolated_config, monkeypatch, all_preferences):
    folder, path = isolated_config
    settings = config.load_settings()
    original = path.read_bytes()
    monkeypatch.setattr(Path, "replace", MagicMock(side_effect=PermissionError("busy")))
    with pytest.raises(PermissionError):
        if all_preferences:
            config.save_settings(replace(settings, rate_limit="1M"))
        else:
            config.save_cookie_browser("edge")
    assert path.read_bytes() == original
    assert list(folder.iterdir()) == [path]
