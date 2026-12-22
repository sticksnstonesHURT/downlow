"""Shared, synchronous download policy. All mutable work belongs to one call."""
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import KW_ONLY, dataclass
from pathlib import Path
from threading import Event
from uuid import uuid4

from .commands import download_command
from .config import VALID_BROWSERS, cookie_input, get_cookie_args, resolve_cookies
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


def _last_error(output: str) -> str:
    # A previous fragment or extractor can recover from a 429. Only the
    # terminal error should determine whether to prompt for credentials.
    lines = output.strip().lower().splitlines()
    return next((line for line in reversed(lines) if line.lstrip().startswith("error:")),
                lines[-1] if lines else "")


def authentication_error(output: str, url: str = "") -> ErrorCode | None:
    text = _last_error(output)
    if "http error 429" in text or "too many requests" in text:
        return ErrorCode.RATE_LIMITED
    if any(marker in text for marker in (
        "sign in", "sign-in", "login required", "log in to", "must be logged in",
        "private playlist", "playlist is private",
    )):
        return ErrorCode.AUTH_REQUIRED
    # YouTube also reports a signed-out Watch Later list as nonexistent.
    if re.search(r"[?&]list=WL(?:[&#]|$)", url) and any(
        phrase in text for phrase in ("does not exist", "unavailable", "not available", "not found")
    ):
        return ErrorCode.AUTH_REQUIRED
    return None


def _failure_message(output: str, cookies: CookieSettings, auth: ErrorCode | None, fallback: str) -> str:
    """Keep the error useful even when private diagnostics are withheld."""
    text = _last_error(output)
    if cookies.browser:
        if "could not copy" in text or "database is locked" in text or "being used" in text:
            return "Could not copy browser cookies. Close the browser or choose a cookies.txt file in Settings."
        if "decrypt" in text or "app-bound" in text or "dpapi" in text:
            return "The browser could not share its protected cookies. Choose a cookies.txt file."
        if ("could not find" in text or "no such file" in text) and "cookie" in text:
            return "No browser cookie database found. Check the browser profile or choose a cookies.txt file."
    if cookies.file and ("netscape" in text or "invalid cookie" in text):
        return "Could not read the cookie file. Choose a valid Netscape cookies.txt export."
    if auth is ErrorCode.RATE_LIMITED:
        return "The service is rate limiting requests. Wait before retrying."
    if auth is ErrorCode.AUTH_REQUIRED:
        return "Sign-in required. Check your browser or cookies.txt settings."
    if "incomplete youtube id" in text or "invalid url" in text:
        return "The video link is incomplete or invalid. Check the URL."
    if any(phrase in text for phrase in ("private video", "video unavailable", "video is unavailable")):
        return "A video is private or unavailable. Check the link and account access."
    return fallback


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
    _: KW_ONLY
    download_runner: Callable[..., tuple[int, str]] | None = None
    inspection_options: tuple[str, ...] = ()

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
                    inspection = stack.enter_context(inspect_video(
                        url, self.tools, effective, cancel=cancel, options=self.inspection_options,
                    ))
                    break
                except MetadataError as exc:
                    diagnostics = exc.diagnostics
                    auth = authentication_error(diagnostics, url)
                    error = DownloadError(
                        auth or ErrorCode.METADATA_ERROR, _failure_message(diagnostics, effective, auth, str(exc)),
                        retryable=bool(auth and effective == CookieSettings()),
                    )
                    if effective != CookieSettings():
                        diagnostics = ""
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
        if status is DownloadStatus.FAILED and not request.single and files:
            status = DownloadStatus.PARTIAL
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
                execute = self.download_runner or run_download
                with cookie_input(cmd) as command:
                    code, stderr = execute(command, job_id=job_id, emit=emit, cancel=cancel)
            except OSError as exc:
                return DownloadStatus.FAILED, 1, DownloadError(ErrorCode.PROCESS_ERROR, f"Could not run yt-dlp: {exc}")
            _check_cancel(cancel)
            if not code:
                return DownloadStatus.SUCCESS, 0, None
            auth = authentication_error(stderr, request.targets[0] if len(request.targets) == 1 else "")
            message = _failure_message(stderr, effective, auth, f"Download failed (Exit code: {code})")
            error = DownloadError(
                auth or ErrorCode.DOWNLOAD_FAILED, message, code,
                retryable=bool(auth and request.single and effective == CookieSettings()),
            )
            effective = _retry_cookies(error, retry_browser, cancel)
            if effective is None:
                return DownloadStatus.FAILED, code, error
            # A change in authentication invalidates all inspected URLs.
            cmd = download_command(request, self.tools, get_cookie_args(effective))
