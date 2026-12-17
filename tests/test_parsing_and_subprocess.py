import os
import sys
from pathlib import Path

import pytest

import yt
from downlow.engine import authentication_error
from downlow.runner import run_download


# ---------- URL Parsing & Batch File Input ----------
def test_parse_targets_empty():
    assert yt.parse_targets("   ") == []


def test_parse_targets_single_and_multiple_urls():
    assert yt.parse_targets("https://youtu.be/abc") == ["https://youtu.be/abc"]
    raw = "https://youtu.be/111 not-a-url ftp://example.com https://www.youtube.com/watch?v=222"
    assert yt.parse_targets(raw) == [
        "https://youtu.be/111",
        "https://www.youtube.com/watch?v=222",
    ]


def test_parse_targets_txt_file_with_spaces_comments_and_quotes(tmp_path):
    batch_file = tmp_path / "my links.txt"
    batch_file.write_text(
        "# Playlist batch\n\nhttps://youtu.be/one\ninvalid line\nhttps://youtu.be/two\n",
        encoding="utf-8",
    )
    assert yt.parse_targets(f'"{batch_file}"') == [
        "https://youtu.be/one",
        "https://youtu.be/two",
    ]


def test_parse_targets_handles_unreadable_file(tmp_path, monkeypatch, capsys):
    batch_file = tmp_path / "links.txt"
    batch_file.write_text("https://youtu.be/one\n", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("denied")))

    assert yt.parse_targets(str(batch_file)) == []
    assert "ERROR: Could not read file" in capsys.readouterr().out


# ---------- Bot Detection & Cookie Retry Prompt ----------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("ERROR: Sign in to confirm you're not a bot", True),
        ("WARNING: HTTP Error 429: Too Many Requests", True),
        ("too many requests from this IP", True),
        ("ERROR: Private video", False),
        ("ERROR: Video unavailable", False),
    ],
)
def test_is_bot_or_rate_limit(text, expected):
    assert (authentication_error(text) is not None) is expected


def test_prompt_cookie_retry_cancel_and_invalid(feed_inputs, capsys):
    feed_inputs([""])
    assert yt.prompt_cookie_retry() is None

    feed_inputs(["netscape"])
    assert yt.prompt_cookie_retry() is None
    assert "ERROR: Unsupported browser" in capsys.readouterr().out


def test_prompt_cookie_retry_windows_chromium_lock_prompt(feed_inputs, monkeypatch, capsys):
    monkeypatch.setattr(os, "name", "nt")
    feed_inputs(["chrome", ""])
    assert yt.prompt_cookie_retry() == "chrome"
    assert "locks its cookies while open" in capsys.readouterr().out


# ---------- Live Subprocess Streaming ----------
def test_run_yt_dlp_live_streams_and_captures_stderr(capsys):
    code, stderr_text = run_download([
        sys.executable, "-c", "import sys; print('WARNING: HTTP Error 429', file=sys.stderr); sys.exit(1)"
    ], job_id="test", emit=yt.render_event)
    assert code == 1
    assert "HTTP Error 429" in stderr_text
    assert "WARNING: HTTP Error 429" in capsys.readouterr().err
