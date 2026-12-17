"""Load per-job settings and serialize preference updates within this process."""
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Lock

from .models import CookieSettings, Settings

VALID_BROWSERS = ("firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari")
_lock = Lock()


def config_path() -> Path:
    return Path.home() / ".yt-cli" / "config.json"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(data, indent=2).encode("utf-8"))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_settings(
    config_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    warn: Callable[[str], None] | None = None,
) -> Settings:
    path = config_file or config_path()
    env = os.environ if environ is None else environ
    defaults = {
        "video_dir": str(Path.home() / "Downloads" / "Youtube videos"),
        "music_dir": str(Path.home() / "Downloads" / "Youtube Music"),
        "cookies_from_browser": "",
        "cookies_file": "",
    }
    data = {}
    warning = None
    with _lock:
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
                else:
                    warning = f"Invalid format in {path}, using defaults."
            except (OSError, ValueError):
                warning = f"Could not read {path}, using defaults."
        else:
            try:
                _write(path, defaults)
            except OSError:
                pass  # First-run persistence is best effort.
    if warning and warn:
        warn(warning)

    def value(key: str, variable: str) -> str:
        return env.get(variable) or data.get(key) or defaults[key]

    return Settings(
        video_dir=Path(value("video_dir", "YT_VIDEO_DIR")).expanduser(),
        music_dir=Path(value("music_dir", "YT_MUSIC_DIR")).expanduser(),
        cookies=CookieSettings(
            str(value("cookies_from_browser", "YT_COOKIES_BROWSER")).strip().lower(),
            str(value("cookies_file", "YT_COOKIES_FILE")).strip(),
        ),
    )


def save_cookie_browser(browser: str, config_file: Path | None = None) -> None:
    path = config_file or config_path()
    with _lock:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            loaded = {}
        data = loaded if isinstance(loaded, dict) else {}
        data["cookies_from_browser"] = browser
        _write(path, data)


def resolve_cookies(
    cookies: CookieSettings, warn: Callable[[str], None] | None = None,
) -> CookieSettings:
    if cookies.file:
        path = Path(cookies.file).expanduser()
        if path.is_file():
            return CookieSettings(file=str(path))
        if warn:
            warn(f"Configured cookies_file not found: {path}")
    return CookieSettings(browser=cookies.browser)


def get_cookie_args(effective: CookieSettings) -> list[str]:
    """Serialize the result of resolve_cookies without repeating filesystem checks."""
    if effective.file:
        return ["--cookies", effective.file]
    return ["--cookies-from-browser", effective.browser] if effective.browser else []
