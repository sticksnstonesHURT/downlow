import sys
from pathlib import Path

import pytest

from downlow import tools as discovery


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Redirect Path.home() and yt-cli config paths to tmp_path and clear YT_* env vars."""
    cfg_dir = tmp_path / ".yt-cli"
    cfg_file = cfg_dir / "config.json"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for var in ("YT_VIDEO_DIR", "YT_MUSIC_DIR", "YT_COOKIES_BROWSER", "YT_COOKIES_FILE", "YT_CONTAINER"):
        monkeypatch.delenv(var, raising=False)
    return cfg_dir, cfg_file


@pytest.fixture
def fake_tools(tmp_path, monkeypatch):
    """Mock find_tool() to return deterministic paths for yt-dlp, ffmpeg, and deno."""
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    suffix = ".exe" if sys.platform == "win32" else ""
    tools = {
        "yt-dlp": str(bin_dir / f"yt-dlp{suffix}"),
        "ffmpeg": str(bin_dir / f"ffmpeg{suffix}"),
        "deno": str(bin_dir / f"deno{suffix}"),
    }
    monkeypatch.setattr(discovery, "find_tool", lambda name, app_dir=None: tools.get(name))
    return tools


@pytest.fixture
def feed_inputs(monkeypatch):
    """Feed a sequence of responses to builtins.input()."""
    def _feed(responses):
        iterator = iter(responses)
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(iterator))
    return _feed
