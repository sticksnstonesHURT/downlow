"""Public synchronous API for terminal and worker-thread clients."""
from .config import load_settings, save_cookie_browser, save_settings
from .engine import DownloadEngine, InspectionError
from .events import (
    CompletedEvent, DiagnosticEvent, DownloadEvent, ErrorEvent, FileEvent,
    ProgressEvent, Stage, StageEvent, StartedEvent, WarningEvent,
)
from .metadata import Inspection
from .models import (
    CookieSettings, DownloadError, DownloadMode, DownloadRequest, DownloadResult,
    DownloadStatus, ErrorCode, Settings, SponsorBlock, SubtitleTrack, ToolSet, VideoMetadata,
)
from .runner import Cancelled
from .targets import TargetKind, classify, parse_targets
from .tools import discover_tools

__all__ = [
    "Cancelled", "CompletedEvent", "CookieSettings", "DiagnosticEvent", "DownloadEngine",
    "DownloadError", "DownloadEvent", "DownloadMode", "DownloadRequest", "DownloadResult",
    "DownloadStatus", "ErrorCode", "ErrorEvent", "FileEvent", "Inspection", "InspectionError",
    "ProgressEvent", "Settings", "SponsorBlock", "Stage", "StageEvent", "StartedEvent",
    "SubtitleTrack", "TargetKind", "ToolSet", "VideoMetadata", "WarningEvent", "classify",
    "discover_tools", "load_settings", "parse_targets", "save_cookie_browser", "save_settings",
]
