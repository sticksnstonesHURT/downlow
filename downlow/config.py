"""Load per-job settings and serialize preference updates within this process."""
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from .models import DEFAULT_UI_SCALE, CookieSettings, DownloadMode, Settings, SponsorBlock

VALID_BROWSERS = ("firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari")
VIDEO_CONTAINERS = ("mkv", "mp4")
UI_SCALES = ("auto", "100", "125", "150", "175", "200")
SUBTITLE_PRESETS = ("off", "en_auto_fallback", "en_manual", "en_auto")
_lock = Lock()


def _subtitle_preset(value: object) -> str:
    preset = value.strip().lower() if isinstance(value, str) else ""
    if preset == "en":
        return "en_auto_fallback"
    return preset if preset in SUBTITLE_PRESETS else "off"


def valid_rate_limit(value: str) -> bool:
    """Accept unlimited or a positive yt-dlp byte rate, including decimal units."""
    if value == "":
        return True
    if not isinstance(value, str) or len(value) > 32:
        return False
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([KMGTPEZY]?)", value, re.I | re.ASCII)
    if not match:
        return False
    units = ("", "K", "M", "G", "T", "P", "E", "Z", "Y")
    return float(match[1]) * 1024 ** units.index(match[2].upper()) >= 1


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
        "container": "mkv",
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
        raw = env.get(variable) or data.get(key)
        return raw if isinstance(raw, str) and raw else defaults[key]

    def choice(key: str, options: tuple[str, ...], default: str, variable: str | None = None) -> str:
        override = env.get(variable) if variable else None
        for raw in (override, data.get(key)):
            if isinstance(raw, str) and (name := raw.strip().lower()) in options:
                return name
        return default

    limit = data.get("rate_limit")
    limit = limit.strip() if isinstance(limit, str) else ""
    quality = data.get("default_quality")
    return Settings(
        video_dir=Path(value("video_dir", "YT_VIDEO_DIR")).expanduser(),
        music_dir=Path(value("music_dir", "YT_MUSIC_DIR")).expanduser(),
        cookies=CookieSettings(
            value("cookies_from_browser", "YT_COOKIES_BROWSER").strip().lower(),
            value("cookies_file", "YT_COOKIES_FILE").strip(),
        ),
        rate_limit=limit if valid_rate_limit(limit) else "",
        container=choice("container", VIDEO_CONTAINERS, "mkv", "YT_CONTAINER"),
        default_mode=choice("default_mode", tuple(mode.value for mode in DownloadMode), "video"),
        default_quality=quality if type(quality) is int and quality > 0 else None,
        default_subtitles=_subtitle_preset(data.get("default_subtitles")),
        default_sponsorblock=choice("default_sponsorblock", tuple(p.value for p in SponsorBlock), "none"),
        # Legacy and first-run profiles omit this key. Invalid overrides use Qt's automatic sizing.
        ui_scale=choice("ui_scale", UI_SCALES, "auto") if "ui_scale" in data else DEFAULT_UI_SCALE,
    )


def _update(config_file: Path | None, changes: dict) -> None:
    path = config_file or config_path()
    with _lock:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            loaded = {}
        data = loaded if isinstance(loaded, dict) else {}
        data.update(changes)
        _write(path, data)


def save_cookie_browser(browser: str, config_file: Path | None = None) -> None:
    _update(config_file, {"cookies_from_browser": browser})


def save_settings(settings: Settings, config_file: Path | None = None) -> None:
    """Replace known preferences atomically while keeping unrelated JSON keys."""
    _update(config_file, {
        "video_dir": str(settings.video_dir),
        "music_dir": str(settings.music_dir),
        "cookies_from_browser": settings.cookies.browser,
        "cookies_file": settings.cookies.file,
        "rate_limit": settings.rate_limit,
        "container": settings.container,
        "default_mode": settings.default_mode,
        "default_quality": settings.default_quality,
        "default_subtitles": _subtitle_preset(settings.default_subtitles),
        "default_sponsorblock": settings.default_sponsorblock,
        "ui_scale": settings.ui_scale if settings.ui_scale in UI_SCALES else "auto",
    })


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


@contextmanager
def cookie_input(command: list[str]) -> Iterator[list[str]]:
    """Give each yt-dlp invocation a private writable jar, including metadata probes."""
    if "--cookies" not in command:
        yield command
        return
    index = command.index("--cookies") + 1
    # yt-dlp saves session changes back to --cookies, even on failure. Keep the
    # original path in the request so an inspection can still match a download.
    with tempfile.TemporaryDirectory(prefix="downlow-session-") as directory:
        with open(command[index], "rb") as source, tempfile.NamedTemporaryFile(
            dir=directory, suffix=".txt", delete=False,
        ) as jar:
            shutil.copyfileobj(source, jar)
        yield [*command[:index], jar.name, *command[index + 1:]]
