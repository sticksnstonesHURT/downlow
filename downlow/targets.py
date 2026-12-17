"""Target parsing shared by interactive and programmatic clients."""
import re
from collections.abc import Sequence
from enum import Enum
from pathlib import Path

URL_PATTERN = re.compile(r"^https?://\S+$")


class InvalidTarget(ValueError):
    """A request contained an invalid URL or no targets."""


class TargetKind(Enum):
    SINGLE = "single"
    PLAYLIST = "playlist"
    WATCH_WITH_LIST = "watch_with_list"
    BATCH = "batch"


def parse_targets(raw: str) -> tuple[tuple[str, ...], Path | None]:
    """Return URLs in input order and, for a list file, its source path."""
    text = raw.strip()
    cleaned = text.strip('"').strip("'")
    if cleaned and not URL_PATTERN.match(cleaned):
        path = Path(cleaned).expanduser()
        try:
            is_file = path.is_file()
        except OSError:
            is_file = False
        if is_file:
            lines = path.read_text(encoding="utf-8").splitlines()
            return tuple(line.strip() for line in lines if URL_PATTERN.match(line.strip())), path
    return tuple(token for token in text.split() if URL_PATTERN.match(token)), None


def classify(targets: Sequence[str]) -> TargetKind:
    if not targets or any(not URL_PATTERN.fullmatch(url) for url in targets):
        raise InvalidTarget("No valid URL(s) provided.")
    if len(targets) > 1:
        return TargetKind.BATCH
    if re.search(r"[?&]list=", targets[0]):
        if "/playlist?" in targets[0]:
            return TargetKind.PLAYLIST
        return TargetKind.WATCH_WITH_LIST
    return TargetKind.SINGLE
