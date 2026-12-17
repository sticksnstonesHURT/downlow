"""Shared, synchronous download policy. All mutable work belongs to one call."""
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from uuid import uuid4

from .commands import download_command
from .config import VALID_BROWSERS, get_cookie_args, resolve_cookies
from .events import (
    CompletedEvent, DownloadEvent, ErrorEvent, EventSink, FileEvent, Stage,
    StageEvent, StartedEvent, WarningEvent,
)
from .metadata import Inspection, MetadataError, inspect_video
from .models import (
    CookieSettings, DownloadError, DownloadMode, DownloadRequest,
    DownloadResult, DownloadStatus, ErrorCode, ToolSet,
)
from .runner import Cancelled, run_download
from .targets import InvalidTarget

BrowserPrompt = Callable[[DownloadError], str | None]


def _ignore(event: DownloadEvent) -> None:
    pass


def _check_cancel(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled


def prepare_destination(path: Path) -> None:
    """Also used by the CLI to detect unwritable paths before further prompts."""
    path.mkdir(parents=True, exist_ok=True)


def authentication_error(output: str) -> ErrorCode | None:
    text = output.lower()
    if "http error 429" in text or "too many requests" in text:
        return ErrorCode.RATE_LIMITED
    if "sign in to confirm" in text:
        return ErrorCode.AUTH_REQUIRED
    return None


def _retry_cookies(
    error: DownloadError, prompt: BrowserPrompt | None, cancel: Event | None,
) -> CookieSettings | None:
    _check_cancel(cancel)
    if not error.retryable or not prompt:
        return None
    browser = prompt(error)
    _check_cancel(cancel)
    if browser not in VALID_BROWSERS:
        return None
    return CookieSettings(browser=browser)


class InspectionError(Exception):
    """A structured inspection failure with optional yt-dlp diagnostics."""

    def __init__(self, error: DownloadError, diagnostics: str = ""):
        super().__init__(error.message)
        self.error = error
        self.diagnostics = diagnostics


@dataclass(frozen=True, slots=True)
class DownloadEngine:
    tools: ToolSet

    @contextmanager
    def inspect(
        self, url: str, *, cookies: CookieSettings = CookieSettings(),
        emit: EventSink = _ignore, cancel: Event | None = None,
        retry_browser: BrowserPrompt | None = None, job_id: str | None = None,
    ) -> Iterator[Inspection]:
        """Keep the inspected file alive only inside the caller's with block."""
        job_id = job_id or uuid4().hex
        _check_cancel(cancel)
        emit(StageEvent(job_id, Stage.INSPECTING))
        effective = resolve_cookies(cookies, lambda text: emit(WarningEvent(job_id, text)))
        with ExitStack() as stack:
            while True:
                _check_cancel(cancel)
                diagnostics = ""
                try:
                    inspection = stack.enter_context(inspect_video(url, self.tools, effective, cancel=cancel))
                    break
                except MetadataError as exc:
                    diagnostics = exc.diagnostics
                    auth = authentication_error(diagnostics)
                    error = DownloadError(
                        auth or ErrorCode.METADATA_ERROR, str(exc),
                        retryable=bool(auth and effective == CookieSettings()),
                    )
                except subprocess.TimeoutExpired:
                    error = DownloadError(ErrorCode.TIMEOUT, "Fetching video metadata timed out after 60 seconds.")
                except InvalidTarget as exc:
                    error = DownloadError(ErrorCode.INVALID_TARGET, str(exc))
                except FileNotFoundError as exc:
                    error = DownloadError(ErrorCode.MISSING_TOOL, str(exc))
                except OSError as exc:
                    error = DownloadError(ErrorCode.PROCESS_ERROR, f"Could not run yt-dlp: {exc}")
                effective = _retry_cookies(error, retry_browser, cancel)
                if effective is None:
                    emit(ErrorEvent(job_id, error))
                    raise InspectionError(error, diagnostics)
            _check_cancel(cancel)
            yield inspection

    def download(
        self, request: DownloadRequest, *, inspection: Inspection | None = None,
        emit: EventSink = _ignore, cancel: Event | None = None,
        retry_browser: BrowserPrompt | None = None, job_id: str | None = None,
    ) -> DownloadResult:
        """Run a complete job. Callbacks run on this thread and must return promptly."""
        job_id = job_id or uuid4().hex
        files = []

        def forward(event: DownloadEvent) -> None:
            if isinstance(event, FileEvent):
                files.append(event.path)
            emit(event)

        emit(StartedEvent(job_id))
        try:
            status, code, error = self._run(request, inspection, job_id, forward, cancel, retry_browser)
        except (Cancelled, KeyboardInterrupt, EOFError):
            status, code, error = DownloadStatus.CANCELLED, 130, None
        result = DownloadResult(status, code, error, tuple(files))
        if error:
            emit(ErrorEvent(job_id, error))
        emit(CompletedEvent(job_id, result))
        return result

    def _run(
        self, request: DownloadRequest, inspection: Inspection | None, job_id: str,
        emit: EventSink, cancel: Event | None, retry_browser: BrowserPrompt | None,
    ) -> tuple[DownloadStatus, int, DownloadError | None]:
        _check_cancel(cancel)
        effective = resolve_cookies(request.cookies, lambda text: emit(WarningEvent(job_id, text)))
        info_file = None
        if (inspection and request.single and request.mode is DownloadMode.VIDEO
                and request.targets == (inspection.url,) and effective == inspection.cookies
                and inspection.path.is_file()):
            info_file = inspection.path

        try:
            cmd = download_command(request, self.tools, get_cookie_args(effective), info_file)
        except InvalidTarget as exc:
            return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.INVALID_TARGET, str(exc))
        except ValueError as exc:
            return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.INVALID_OPTIONS, str(exc))
        except FileNotFoundError as exc:
            return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.MISSING_TOOL, str(exc))
        try:
            prepare_destination(request.destination)
        except OSError as exc:
            message = f"Could not create download folder: {exc}"
            return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.DESTINATION_ERROR, message)

        while True:
            _check_cancel(cancel)
            try:
                code, stderr = run_download(cmd, job_id=job_id, emit=emit, cancel=cancel)
            except OSError as exc:
                return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.PROCESS_ERROR, f"Could not run yt-dlp: {exc}")
            _check_cancel(cancel)
            if not code:
                return DownloadStatus.SUCCESS, 0, None
            auth = authentication_error(stderr)
            error = DownloadError(
                auth or ErrorCode.DOWNLOAD_FAILED, f"Download failed (Exit code: {code})", code,
                retryable=bool(auth and request.single and effective == CookieSettings()),
            )
            effective = _retry_cookies(error, retry_browser, cancel)
            if effective is None:
                status = DownloadStatus.FAILED if request.single else DownloadStatus.PARTIAL
                return status, code, error
            # A change in authentication invalidates all inspected URLs.
            cmd = download_command(request, self.tools, get_cookie_args(effective))
