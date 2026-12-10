import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import yt


# ---------- Configuration Loading & Saving ----------
def test_load_config_creates_default_file(isolated_config):
    cfg_dir, cfg_file = isolated_config
    cfg = yt.load_config()

    assert cfg_dir.is_dir()
    assert cfg_file.is_file()
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert set(saved.keys()) == {"video_dir", "music_dir", "cookies_from_browser", "cookies_file"}
    assert cfg["cookies_from_browser"] == ""
    assert cfg["cookies_file"] == ""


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

    cfg = yt.load_config()
    assert cfg["video_dir"] == tmp_path / "vids"
    assert cfg["music_dir"] == tmp_path / "music"
    assert cfg["cookies_from_browser"] == "firefox"
    assert cfg["cookies_file"] == str(tmp_path / "cookies.txt")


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

    cfg = yt.load_config()
    assert cfg["video_dir"] == tmp_path / "env_vids"
    assert cfg["music_dir"] == tmp_path / "env_music"
    assert cfg["cookies_from_browser"] == "brave"
    assert cfg["cookies_file"] == str(tmp_path / "env_cookies.txt")


@pytest.mark.parametrize("bad_content", ["{invalid json", '["not", "a", "dict"]'])
def test_load_config_handles_corrupt_or_non_dict_json(isolated_config, capsys, bad_content):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(bad_content, encoding="utf-8")

    cfg = yt.load_config()
    out = capsys.readouterr().out
    assert "WARNING:" in out
    assert cfg["cookies_from_browser"] == ""


def test_save_cookie_browser_preserves_existing_keys(isolated_config, tmp_path):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text(json.dumps({"video_dir": str(tmp_path / "keep_me")}), encoding="utf-8")

    yt.save_cookie_browser("firefox")
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["video_dir"] == str(tmp_path / "keep_me")
    assert saved["cookies_from_browser"] == "firefox"


def test_save_cookie_browser_recovers_from_corrupt_file(isolated_config):
    cfg_dir, cfg_file = isolated_config
    cfg_dir.mkdir()
    cfg_file.write_text("not-json", encoding="utf-8")

    yt.save_cookie_browser("edge")
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved == {"cookies_from_browser": "edge"}


# ---------- Cookie Arguments ----------
def test_get_cookie_args_prefers_existing_file(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    assert yt.get_cookie_args("firefox", str(cookie_file)) == ["--cookies", str(cookie_file)]


def test_get_cookie_args_warns_missing_file_and_falls_back_to_browser(tmp_path, capsys):
    missing = tmp_path / "missing.txt"
    assert yt.get_cookie_args("firefox", str(missing)) == ["--cookies-from-browser", "firefox"]
    assert "WARNING: Configured cookies_file not found" in capsys.readouterr().out


def test_get_cookie_args_empty_when_unconfigured():
    assert yt.get_cookie_args("", "") == []


# ---------- Bundled Tool Discovery & PATH Fallback ----------
def test_get_app_dir_frozen_vs_unfrozen(tmp_path, monkeypatch):
    fake_exe = tmp_path / "dist" / "yt" / "yt.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    assert yt.get_app_dir() == fake_exe.parent.resolve()

    monkeypatch.delattr(sys, "frozen", raising=False)
    assert yt.get_app_dir() == Path(yt.__file__).resolve().parent


def test_find_tool_prefers_bundled_binary(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled = bin_dir / exe_name
    bundled.write_text("stub", encoding="utf-8")
    if os.name != "nt":
        bundled.chmod(bundled.stat().st_mode | stat.S_IXUSR)

    monkeypatch.setattr(yt, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda _name: "/usr/bin/ffmpeg")

    assert yt.find_tool("ffmpeg") == str(bundled)


@pytest.mark.skipif(os.name == "nt", reason="POSIX execute-bit check only applies outside Windows")
def test_find_tool_skips_non_executable_bundled_file_on_posix(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bundled = bin_dir / "deno"
    bundled.write_text("stub", encoding="utf-8")
    bundled.chmod(0o644)

    monkeypatch.setattr(yt, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda _name: "/usr/local/bin/deno")

    assert yt.find_tool("deno") == "/usr/local/bin/deno"


def test_find_tool_falls_back_to_path_or_none(tmp_path, monkeypatch):
    monkeypatch.setattr(yt, "get_app_dir", lambda: tmp_path)
    monkeypatch.setattr(yt.shutil, "which", lambda name: f"/sys/bin/{name}" if name == "yt-dlp" else None)

    assert yt.find_tool("yt-dlp") == "/sys/bin/yt-dlp"
    assert yt.find_tool("deno") is None


def test_get_js_runtime_args():
    assert yt.get_js_runtime_args("/app/bin/deno") == ["--js-runtimes", "deno:/app/bin/deno"]
    assert yt.get_js_runtime_args(None) == []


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
