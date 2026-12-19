"""Immutable worker-thread events. Callers marshal these to their own UI."""
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .models import DownloadError, DownloadResult


class Stage(Enum):
    INSPECTING = "inspecting"
    DOWNLOADING = "downloading"
    POSTPROCESSING = "postprocessing"


@dataclass(frozen=True, slots=True)
class StartedEvent:
    job_id: str


@dataclass(frozen=True, slots=True)
class StageEvent:
    job_id: str
    stage: Stage


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    job_id: str
    downloaded_bytes: int | None
    total_bytes: int | None
    speed_bps: float | None
    eta_seconds: float | None
    playlist_index: int | None
    playlist_count: int | None
    finished: bool = False
    estimated: bool = False
    title: str = ""


@dataclass(frozen=True, slots=True)
class FileEvent:
    job_id: str
    path: Path


@dataclass(frozen=True, slots=True)
class DiagnosticEvent:
    job_id: str
    text: str
    stderr: bool


@dataclass(frozen=True, slots=True)
class WarningEvent:
    job_id: str
    message: str


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    job_id: str
    error: DownloadError


@dataclass(frozen=True, slots=True)
class CompletedEvent:
    job_id: str
    result: DownloadResult


DownloadEvent = (
    StartedEvent | StageEvent | ProgressEvent | FileEvent | DiagnosticEvent
    | WarningEvent | ErrorEvent | CompletedEvent
)
EventSink = Callable[[DownloadEvent], None]
