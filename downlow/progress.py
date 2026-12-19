"""The private yt-dlp line protocol. Never forward its records as diagnostics."""
import json
import math
from pathlib import Path

from .events import DiagnosticEvent, DownloadEvent, FileEvent, ProgressEvent, Stage, StageEvent

_PREFIX = "__DOWNLOW__"
_DOWNLOAD = _PREFIX + "download|"
_POST = _PREFIX + "postprocess|"
_FIELDS = (
    "progress.status", "progress.downloaded_bytes", "progress.total_bytes",
    "progress.total_bytes_estimate", "progress.speed", "progress.eta",
    "info.playlist_index", "info.playlist_count",
)
PROGRESS_ARGS = (
    "--newline", "--progress",
    "--progress-template", "download:" + _DOWNLOAD + "|".join(f"%({key})s" for key in _FIELDS) + "|%(info.title)j",
    "--progress-template", "postprocess:" + _POST + "%(progress.status)s|%(progress.postprocessor)s|%(info.filepath)j",
)


def _integer(text: str) -> int | None:
    return int(text) if len(text) <= 20 and text.isdecimal() else None


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def parse_line(job_id: str, line: str, stderr: bool) -> DownloadEvent | None:
    if _PREFIX not in line:
        return DiagnosticEvent(job_id, line, stderr)
    record = line.strip()
    if record.startswith(_POST):
        parts = record.removeprefix(_POST).split("|", 2)
        if parts[0] == "started":
            return StageEvent(job_id, Stage.POSTPROCESSING)
        if len(parts) == 3 and parts[:2] == ["finished", "MoveFiles"]:
            try:
                path = json.loads(parts[2])
            except (ValueError, RecursionError):
                return None
            if isinstance(path, str) and path:
                return FileEvent(job_id, Path(path))
        return None
    if not record.startswith(_DOWNLOAD):
        return None
    # Keep the optional JSON title intact even if the video name contains pipes.
    fields = record.removeprefix(_DOWNLOAD).split("|", len(_FIELDS))
    title = ""
    if len(fields) > len(_FIELDS):
        try:
            value = json.loads(fields.pop())
        except (ValueError, RecursionError):
            value = None
        if isinstance(value, str):
            title = value.strip()
    if len(fields) != len(_FIELDS) or fields[0] not in ("downloading", "finished"):
        return None
    status, done, exact, estimate, speed, eta, index, count = fields
    total = _integer(exact)
    approx = _number(estimate)
    estimated = total is None and approx is not None
    if estimated:
        total = int(approx)
    return ProgressEvent(
        job_id, _integer(done), total, _number(speed), _number(eta),
        _integer(index), _integer(count), status == "finished", estimated, title,
    )
