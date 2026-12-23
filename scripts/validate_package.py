#!/usr/bin/env python3
"""Automated validation for packaged yt-cli (--onedir) artifacts."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


def _isolated_env(home_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    if os.name == "nt":
        drive, tail = os.path.splitdrive(str(home_dir))
        env["HOMEDRIVE"] = drive
        env["HOMEPATH"] = tail
    for var in ("YT_VIDEO_DIR", "YT_MUSIC_DIR", "YT_COOKIES_BROWSER", "YT_COOKIES_FILE"):
        env.pop(var, None)
    return env


def _validate_download(exe: Path, work_dir: Path) -> None:
    """Exercise the relocated CLI, its worker and bundled binaries without YouTube."""
    media = work_dir / "media"
    media.mkdir()
    with wave.open(str(media / "sample.wav"), "wb") as stream:
        stream.setparams((1, 2, 22050, 0, "NONE", ""))
        stream.writeframes(bytes(44100))

    home = work_dir / "isolated home"
    home.mkdir()
    music = home / "test music"
    env = _isolated_env(home)
    env.update({
        "PATH": str(work_dir), "YT_MUSIC_DIR": str(music),
        "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
        "XDG_CONFIG_HOME": str(home), "APPDATA": str(home),
    })
    handler = partial(SimpleHTTPRequestHandler, directory=str(media))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            result = subprocess.run(
                [str(exe), f"http://127.0.0.1:{server.server_port}/sample.wav"],
                input="2\n1\n0\n", cwd=work_dir, env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=90,
            )
        finally:
            server.shutdown()
            thread.join()
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"Packaged audio download failed: {output}"
    assert "__DOWNLOW__" not in output, f"Internal progress record leaked: {output}"
    assert "100.0%" in output and "Download completed successfully!" in output, output
    assert any(path.stat().st_size for path in music.glob("*.mp3")), output


def validate_bundle(dist_dir: Path) -> None:
    exe_name = "yt.exe" if os.name == "nt" else "yt"
    exe = dist_dir / exe_name
    bin_dir = dist_dir / "bin"

    assert exe.is_file(), f"Missing packaged executable: {exe}"
    assert bin_dir.is_dir(), f"Missing bundled bin/ directory: {bin_dir}"

    with tempfile.TemporaryDirectory(prefix="yt_cli_validate_") as tmp:
        tmp_path = Path(tmp)
        work_dir = tmp_path / "other working dir"
        work_dir.mkdir()
        fake_home = tmp_path / "fake home"
        fake_home.mkdir()
        env = _isolated_env(fake_home)

        # 1. Executable launches from a different working directory and --help works
        help_res = subprocess.run(
            [str(exe), "--help"],
            cwd=work_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        assert help_res.returncode == 0, f"--help failed ({help_res.returncode}): {help_res.stderr}"
        assert "Usage:" in help_res.stdout, f"Unexpected --help output: {help_res.stdout}"

        # 2. Bundled binaries exist, are executable, and respond to version checks
        suffix = ".exe" if os.name == "nt" else ""
        for tool, flag in (
            ("yt-dlp", "--version"),
            ("ffmpeg", "-version"),
            ("ffprobe", "-version"),
            ("deno", "--version"),
        ):
            tool_path = bin_dir / f"{tool}{suffix}"
            assert tool_path.is_file(), f"Missing bundled tool: {tool_path}"
            if os.name != "nt":
                assert os.access(tool_path, os.X_OK), f"Bundled tool is not executable: {tool_path}"
            t_res = subprocess.run(
                [str(tool_path), flag],
                cwd=work_dir,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            assert t_res.returncode == 0, f"{tool} {flag} failed: {t_res.stderr}"

        # 3. First-launch config initialization creates ~/.yt-cli/config.json cleanly
        init_res = subprocess.run(
            [str(exe), "not-a-valid-url"],
            cwd=work_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        assert init_res.returncode == 1, f"Expected exit code 1 for invalid URL, got {init_res.returncode}"
        cfg_file = fake_home / ".yt-cli" / "config.json"
        assert cfg_file.is_file(), f"Config file was not created at {cfg_file}"
        cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert set(cfg_data.keys()) == {"video_dir", "music_dir", "cookies_from_browser", "cookies_file", "container"}

        # 4. Existing user config is never overwritten on subsequent runs
        custom_cfg = {
            "video_dir": str(tmp_path / "custom_videos"),
            "music_dir": str(tmp_path / "custom_music"),
            "cookies_from_browser": "firefox",
            "cookies_file": "",
        }
        cfg_file.write_text(json.dumps(custom_cfg, indent=2), encoding="utf-8")
        subprocess.run(
            [str(exe), "not-a-valid-url"],
            cwd=work_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        assert json.loads(cfg_file.read_text(encoding="utf-8")) == custom_cfg

        # 5. Relocated bundle in a path containing spaces runs without hardcoded dev paths
        spaced_bundle = tmp_path / "folder with spaces" / "yt"
        shutil.copytree(dist_dir, spaced_bundle)
        spaced_res = subprocess.run(
            [str(spaced_bundle / exe_name), "--help"],
            cwd=work_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        assert spaced_res.returncode == 0, f"Spaced-path execution failed: {spaced_res.stderr}"
        assert "Usage:" in spaced_res.stdout

        _validate_download(spaced_bundle / exe_name, work_dir)

    print(f"All package validation checks passed for: {dist_dir}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python scripts/validate_package.py <path-to-dist/yt>")
        sys.exit(2)
    validate_bundle(Path(sys.argv[1]).resolve())
