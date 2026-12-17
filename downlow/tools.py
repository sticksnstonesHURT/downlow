"""Runtime discovery. Downloading and verifying tools stays in scripts/."""
import os
import shutil
import sys
from pathlib import Path

from .models import ToolSet


def get_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def find_tool(name: str, app_dir: Path | None = None) -> str | None:
    exe_name = f"{name}.exe" if os.name == "nt" else name
    bundled = (app_dir or get_app_dir()) / "bin" / exe_name
    if bundled.is_file() and (os.name == "nt" or os.access(bundled, os.X_OK)):
        return str(bundled)
    return shutil.which(name)


def discover_tools(app_dir: Path | None = None) -> ToolSet:
    return ToolSet(
        yt_dlp=find_tool("yt-dlp", app_dir),
        ffmpeg=find_tool("ffmpeg", app_dir),
        ffprobe=find_tool("ffprobe", app_dir),
        deno=find_tool("deno", app_dir),
    )


def get_js_runtime_args(deno_bin: str | None) -> list[str]:
    return ["--js-runtimes", f"deno:{deno_bin}"] if deno_bin else []
