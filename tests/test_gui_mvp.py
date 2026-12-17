"""Headless tests using Qt's actual event queue and deterministic engine calls."""
import json
import threading
import time
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6", reason="optional desktop dependencies are not installed")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, Slot
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QPushButton

from downlow import (
    Cancelled, CompletedEvent, CookieSettings, DiagnosticEvent, DownloadEngine,
    DownloadError, DownloadMode, DownloadRequest, DownloadResult, DownloadStatus,
    ErrorCode, ErrorEvent, Inspection, InspectionError, ProgressEvent, SponsorBlock,
    Stage, StageEvent, StartedEvent, SubtitleTrack, ToolSet, VideoMetadata, WarningEvent,
)
from downlow.gui.controller import JobState, QueueController
from downlow.gui.dialogs import CookieDialog, SubtitleDialog
from downlow.gui.main_window import MainWindow
from downlow.gui.worker import JobWorker
from downlow.metadata import MetadataError
from downlow.models import Resolution

URL = "https://youtu.be/example"
OTHER = "https://youtu.be/other"
TOOLS = ToolSet("yt-dlp", "ffmpeg", "ffprobe", "deno")
SUCCESS = DownloadResult(DownloadStatus.SUCCESS, 0)
CANCELLED = DownloadResult(DownloadStatus.CANCELLED, 130)
TRACKS = (SubtitleTrack("fr", False, "French"), SubtitleTrack("en-orig", True, "English"))
METADATA = VideoMetadata((Resolution(800, "1080p", 1000), Resolution(360, None, None)), TRACKS)


@pytest.fixture(scope="module")
def app():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("QT_QPA_PLATFORM", "offscreen")
        application = QApplication.instance() or QApplication([])
        application.setStyle("Fusion")
        application.setQuitOnLastWindowClosed(False)
        assert application.platformName() == "offscreen"
        yield application


def wait_for(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail(f"Timed out waiting for {condition}")
        QApplication.processEvents()
        time.sleep(0.002)
    QApplication.processEvents()


@pytest.fixture
def engine():
    mock = Mock(spec=DownloadEngine)
    mock.tools = TOOLS
    mock.download.return_value = SUCCESS
    return mock


@pytest.fixture
def controller(app, engine, isolated_config):
    _, path = isolated_config
    queue = QueueController(engine, config_file=path)
    yield queue
    queue.cancel_all()
    wait_for(lambda: not queue.busy)
    queue.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def window(controller):
    view = MainWindow(controller)
    view.show()
    QApplication.processEvents()
    yield view
    view.close()
    wait_for(lambda: not controller.busy)
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class Receiver(QObject):
    def __init__(self):
        super().__init__()
        self.seen = []
        self.thread_ids = []

    @Slot(object)
    def receive(self, event):
        self.seen.append(event)
        self.thread_ids.append(threading.get_ident())


def test_worker_queued_signals_deliver_typed_events_once(app, engine, tmp_path):
    owner = threading.get_ident()
    receiver = Receiver()
    request = DownloadRequest((URL,), tmp_path)
    error = DownloadError(ErrorCode.DOWNLOAD_FAILED, "Unavailable", 7)
    result = DownloadResult(DownloadStatus.FAILED, 7, error)
    events = [
        StartedEvent("one"), StageEvent("one", Stage.DOWNLOADING),
        ProgressEvent("one", 200, 500, 100, 3, None, None),
        WarningEvent("one", "Warning"), ErrorEvent("one", error), CompletedEvent("one", result),
    ]

    def download(job, *, emit, job_id, **kwargs):
        assert job is request and job_id == "one"
        assert threading.get_ident() != owner
        emit(DiagnosticEvent(job_id, "private child output", False))
        for event in events:
            emit(event)
        return result

    engine.download.side_effect = download
    worker = JobWorker(engine, "one", request)
    for signal in (worker.job_started, worker.stage_changed, worker.progress, worker.warning,
                   worker.error, worker.completed):
        signal.connect(receiver.receive, Qt.ConnectionType.QueuedConnection)
    worker.start()
    assert worker.wait(5000)
    wait_for(lambda: len(receiver.seen) >= len(events))
    assert receiver.seen == events
    assert set(receiver.thread_ids) == {owner}


def test_live_cancel_and_fifo_order(controller, engine, tmp_path):
    tokens = []
    calls = []
    changes = []

    def run(request, *, job_id, emit, cancel, **kwargs):
        tokens.append(cancel)
        calls.append(job_id)
        emit(StartedEvent(job_id))
        if len(calls) == 1:
            emit(ProgressEvent(job_id, 40, 100, 512, 10, 1, 2))
            assert cancel.wait(4)
            return CANCELLED
        emit(StageEvent(job_id, Stage.POSTPROCESSING))
        return SUCCESS

    engine.download.side_effect = run
    controller.job_changed.connect(lambda job: changes.append((job.job_id, job.state)))
    first, middle, last = [
        controller.enqueue(DownloadRequest((URL,), tmp_path / str(i))) for i in range(3)
    ]
    wait_for(lambda: controller.jobs[first].progress is not None)
    assert controller.jobs[middle].state is JobState.QUEUED
    assert controller.jobs[first].progress.speed_bps == 512
    controller.cancel(middle)
    controller.cancel(first)
    assert tokens[0].is_set()  # No event-loop turn needed.
    wait_for(lambda: not controller.busy)
    assert calls == [first, last]
    assert tokens[1] is not tokens[0] and not tokens[1].is_set()
    assert [job.state for job in controller.jobs.values()] == [
        JobState.CANCELLED, JobState.CANCELLED, JobState.COMPLETED,
    ]
    assert [state for key, state in changes if key == last] == [
        JobState.QUEUED, JobState.DOWNLOADING, JobState.POSTPROCESSING, JobState.COMPLETED,
    ]


@pytest.mark.parametrize("outcome", ["failure", "exception", "partial"])
def test_errors_do_not_stall_next_job(controller, engine, tmp_path, outcome):
    error = DownloadError(ErrorCode.DOWNLOAD_FAILED, "Skipped", 1)
    problem = {
        "failure": DownloadResult(DownloadStatus.FAILED, 1, error),
        "exception": OSError("Unable to launch"),
        "partial": DownloadResult(DownloadStatus.PARTIAL, 1, error),
    }[outcome]
    engine.download.side_effect = [problem, SUCCESS]
    first, second = [controller.enqueue(DownloadRequest((URL,), tmp_path)) for _ in range(2)]
    wait_for(lambda: not controller.busy)
    job = controller.jobs[first]
    assert job.state is (JobState.PARTIAL if outcome == "partial" else JobState.FAILED)
    assert job.error.message == ("Unable to launch" if outcome == "exception" else "Skipped")
    assert controller.jobs[second].state is JobState.COMPLETED


def test_inspect_off_thread_and_submit_choices(window, controller, engine, app, tmp_path):
    owner = threading.get_ident()
    cache = tmp_path / "meta.json"

    @contextmanager
    def inspect(url, *, emit, job_id, **kwargs):
        assert threading.get_ident() != owner
        emit(StageEvent(job_id, Stage.INSPECTING))
        cache.touch()
        try:
            yield Inspection(url, CookieSettings("edge"), METADATA, cache)
        finally:
            cache.unlink()

    engine.inspect.side_effect = inspect
    app.clipboard().setText(URL)
    window.paste_button.click()
    assert window.source.text() == URL
    window.inspect_button.click()
    assert not window.add_button.isEnabled()
    wait_for(lambda: not controller.busy)
    assert not cache.exists()
    assert window.activity.table.rowCount() == 0
    assert window.input_hint.text() == "Video inspected"
    assert window.quality.currentText() == "Best"
    assert window.quality.count() == 3
    assert "1080p" in window.quality.itemText(1)
    window.quality.setCurrentIndex(1)

    def choose_subtitles():
        dialog = app.activeModalWidget()
        if isinstance(dialog, SubtitleDialog):
            dialog.options.item(1).setCheckState(Qt.CheckState.Checked)
            dialog.accept()

    QTimer.singleShot(0, choose_subtitles)
    window.subtitle_button.click()
    window.sponsor.setCurrentIndex(window.sponsor.findData(SponsorBlock.MARK))
    window.add_button.click()
    wait_for(lambda: not controller.busy)
    request = engine.download.call_args.args[0]
    assert request.targets == (URL,) and request.quality == 800
    assert request.subtitles == (TRACKS[1],)
    assert request.sponsorblock is SponsorBlock.MARK
    assert request.cookies == CookieSettings("edge")
    assert window.source.text() == ""
    assert window.subtitle_button.text() == "Off"
    assert window.activity.table.rowCount() == 1
    assert window.activity.table.item(0, 1).text() == "Completed"


def test_stale_inspection_cannot_change_new_target(window, engine, controller, tmp_path):
    @contextmanager
    def inspect(url, **kwargs):
        yield Inspection(url, CookieSettings("brave"), METADATA, tmp_path / "cache")

    engine.inspect.side_effect = inspect
    window.source.setText(URL)
    window.inspect_button.click()
    window.source.setText(OTHER)
    wait_for(lambda: not controller.busy)
    assert window.quality.findData(800) == -1
    window.add_button.click()
    wait_for(lambda: not controller.busy)
    request = engine.download.call_args.args[0]
    assert request.targets == (OTHER,)
    assert request.cookies == CookieSettings()


def test_inspection_failure_renders_and_reenables(window, controller, engine):
    error = DownloadError(ErrorCode.METADATA_ERROR, "Malformed metadata")
    engine.inspect.side_effect = InspectionError(error)
    window.source.setText(URL)
    window.inspect_button.click()
    wait_for(lambda: not controller.busy)
    assert window.message.text() == error.message and window.message.isVisible()
    assert window.inspect_button.isEnabled() and window.add_button.isEnabled()
    assert window.input_hint.text() == "Inspection failed"
    assert window.activity.table.rowCount() == 0


def test_cancel_inspection_before_context_returns(controller, engine):
    entered = threading.Event()

    def inspect(url, *, cancel, **kwargs):
        entered.set()
        if cancel.wait(4):
            raise Cancelled
        raise AssertionError("inspection was not cancelled")

    engine.inspect.side_effect = inspect
    job_id = controller.inspect(URL)
    wait_for(entered.is_set)
    controller.cancel(job_id)
    wait_for(lambda: not controller.busy)
    assert controller.jobs[job_id].state is JobState.CANCELLED
    engine.download.assert_not_called()


@pytest.mark.parametrize("mode", list(DownloadMode))
def test_mode_folder_and_playlist(window, controller, engine, tmp_path, monkeypatch, mode):
    folder = tmp_path / "New 音楽"
    video = mode is DownloadMode.VIDEO
    other = DownloadMode.AUDIO_MP3 if video else DownloadMode.VIDEO
    original = controller.output_dir(other)
    window.mode.setCurrentIndex(window.mode.findData(mode))
    assert window.quality.isEnabled() == video
    assert window.subtitle_button.isEnabled() == video
    assert (window.sponsor.findData(SponsorBlock.MARK) >= 0) == video
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(folder))
    window.browse_button.click()
    assert window.folder.text() == str(folder)
    assert controller.output_dir(other) == original
    window.source.setText("https://www.youtube.com/playlist?list=123")
    window.playlist.click()
    assert not window.inspect_button.isEnabled()
    window.add_button.click()
    controller.set_output_dir(mode, tmp_path / "Next")
    wait_for(lambda: not controller.busy)
    request = engine.download.call_args.args[0]
    assert request.playlist and request.mode is mode and request.destination == folder


def test_file_input_batch_and_invalid_selections(window, engine, controller, tmp_path):
    window.source.setText("invalid")
    window.add_button.click()
    wait_for(window.message.isVisible)
    assert "valid HTTP" in window.message.text()
    links = tmp_path / "input file.txt"
    links.write_text(f"# ignore\n{URL}\n{OTHER}\n", encoding="utf-8")
    window.source.setText(str(links))
    window.inspect_button.click()
    wait_for(lambda: "Inspect one video" in window.message.text())
    engine.inspect.assert_not_called()
    window.playlist.click()
    window.add_button.click()
    wait_for(lambda: "one link for a playlist" in window.message.text())
    assert not controller.jobs
    window.playlist.click()
    window.add_button.click()
    wait_for(lambda: engine.download.called and not controller.busy)
    assert engine.download.call_args.args[0].targets == (URL, OTHER)


@pytest.mark.parametrize("code,accept,remember,succeeds", [
    (ErrorCode.AUTH_REQUIRED, True, True, True),
    (ErrorCode.RATE_LIMITED, True, False, True),
    (ErrorCode.RATE_LIMITED, False, True, False),
    (ErrorCode.AUTH_REQUIRED, True, True, False),
])
def test_cookie_dialog_and_persistence(window, controller, engine, code, accept, remember, succeeds):
    error = DownloadError(code, "Blocked", 1, retryable=True)
    replies = []
    path = controller.config_file
    original = json.loads(path.read_text(encoding="utf-8"))
    original["custom"] = "keep"
    path.write_text(json.dumps(original), encoding="utf-8")

    def run(request, *, retry_browser, **kwargs):
        replies.append(retry_browser(error))
        return SUCCESS if succeeds else DownloadResult(DownloadStatus.FAILED, 1, error)

    engine.download.side_effect = run
    window.source.setText(URL)
    window.add_button.click()
    wait_for(lambda: window.findChild(CookieDialog) is not None)
    dialog = window.findChild(CookieDialog)
    assert dialog.isVisible() and dialog.thread() == window.thread()
    assert not dialog.remember.isChecked()
    dialog.browser.setCurrentText("edge")
    dialog.remember.setChecked(remember)
    buttons = dialog.findChild(QDialogButtonBox)
    action = QDialogButtonBox.StandardButton
    buttons.button(action.Retry if accept else action.Cancel).click()
    wait_for(lambda: not controller.busy)
    assert replies == ["edge" if accept else None]
    saved = json.loads(path.read_text(encoding="utf-8"))
    expected = "edge" if succeeds and accept and remember else ""
    assert saved == {**original, "cookies_from_browser": expected}
    assert controller.settings.cookies.browser == expected


def test_inspection_cookie_retry_is_scoped_to_one_target(window, controller, monkeypatch, tmp_path):
    controller.engine = DownloadEngine(TOOLS)
    attempts = []

    @contextmanager
    def inspect_video(url, tools, cookies, **kwargs):
        attempts.append(cookies)
        if len(attempts) == 1:
            raise MetadataError("Blocked", "Sign in to confirm")
        yield Inspection(url, cookies, METADATA, tmp_path / "meta.json")

    run = Mock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.inspect_video", inspect_video)
    monkeypatch.setattr("downlow.engine.run_download", run)
    window.source.setText(URL)
    window.inspect_button.click()
    wait_for(lambda: window.findChild(CookieDialog) is not None)
    dialog = window.findChild(CookieDialog)
    dialog.browser.setCurrentText("firefox")
    dialog.accept()  # Leave Remember unchecked.
    wait_for(lambda: not controller.busy)
    assert attempts == [CookieSettings(), CookieSettings("firefox")]
    window.add_button.click()
    window.source.setText(OTHER)
    window.add_button.click()
    wait_for(lambda: not controller.busy)
    first, second = [call.args[0] for call in run.call_args_list]
    assert first[-3:] == ["--cookies-from-browser", "firefox", URL]
    assert "--cookies-from-browser" not in second and second[-1] == OTHER
    assert all(job.state is JobState.COMPLETED for job in controller.jobs.values())
    assert not controller.settings.cookies.browser


def test_cancel_while_waiting_for_browser_reply(controller, engine, tmp_path):
    prompts = []
    controller.cookie_requested.connect(prompts.append)

    def run(request, *, retry_browser, cancel, **kwargs):
        answer = retry_browser(DownloadError(ErrorCode.RATE_LIMITED, "Blocked", retryable=True))
        assert answer is None and cancel.is_set()
        return CANCELLED

    engine.download.side_effect = run
    job_id = controller.enqueue(DownloadRequest((URL,), tmp_path))
    wait_for(lambda: bool(prompts))
    controller.cancel(job_id)
    wait_for(lambda: not controller.busy)
    assert controller.jobs[job_id].state is JobState.CANCELLED
    assert not controller.settings.cookies.browser


def test_activity_updates_and_cancel_button(window, controller, engine):
    def run(request, *, job_id, emit, cancel, **kwargs):
        emit(StartedEvent(job_id))
        emit(WarningEvent(job_id, "Limited resolution"))
        emit(ProgressEvent(job_id, 125, 500, 1048576, 65, 2, 4))
        assert cancel.wait(4)
        return CANCELLED

    engine.download.side_effect = run
    window.source.setText(URL)
    window.add_button.click()
    job = next(iter(controller.jobs.values()))
    wait_for(lambda: job.progress is not None)
    table = window.activity.table
    assert "Limited resolution" in table.item(0, 0).text()
    assert "2/4" in table.item(0, 0).text()
    assert table.cellWidget(0, 2).bar.value() == 25
    assert table.item(0, 3).text() == "1.0 MiB/s"
    assert table.item(0, 4).text() == "01:05"
    cancel = table.cellWidget(0, 5).findChild(QPushButton)
    assert cancel.isVisible()
    cancel.click()
    wait_for(lambda: not controller.busy)
    assert job.state is JobState.CANCELLED and not cancel.isVisible()


def test_close_cancels_active_and_pending_without_blocking(window, controller, engine):
    running = threading.Event()
    finish = threading.Event()

    def run(request, *, cancel, **kwargs):
        running.set()
        assert cancel.wait(4) and finish.wait(4)
        return CANCELLED

    engine.download.side_effect = run
    for url in (URL, OTHER):
        window.source.setText(url)
        window.add_button.click()
    wait_for(running.is_set)
    try:
        assert not window.close()  # Closing is deferred until the worker exits.
        assert window.isVisible() and not window.isEnabled()
    finally:
        finish.set()
    wait_for(lambda: not window.isVisible())
    assert not controller.busy
    assert all(job.state is JobState.CANCELLED for job in controller.jobs.values())
    engine.download.assert_called_once()


def test_missing_tools_with_real_engine(app, isolated_config):
    _, path = isolated_config
    queue = QueueController(DownloadEngine(ToolSet(None)), config_file=path)
    view = MainWindow(queue)
    try:
        view.show()
        assert "yt-dlp is missing" in view.message.text()
        assert not view.sponsor.isEnabled()
        view.source.setText(URL)
        view.add_button.click()
        wait_for(lambda: not queue.busy)
        job = next(iter(queue.jobs.values()))
        assert job.error.code is ErrorCode.MISSING_TOOL
        assert job.state is JobState.FAILED
        assert view.message.text() == job.error.message
    finally:
        queue.shutdown()
        view.close()
        view.deleteLater()
        queue.deleteLater()


@pytest.mark.parametrize("action", ["button", "window_close", "shutdown"])
def test_stop_with_unanswered_cookie_dialog(window, controller, engine, action):
    """A worker awaiting consent must not depend on another UI event to stop."""
    replies = []
    stopped = threading.Event()

    def run(request, *, retry_browser, cancel, **kwargs):
        error = DownloadError(ErrorCode.AUTH_REQUIRED, "Sign in", retryable=True)
        replies.append(retry_browser(error))
        if cancel.is_set():
            stopped.set()
            return CANCELLED
        return DownloadResult(DownloadStatus.FAILED, 1, error)

    engine.download.side_effect = run
    window.source.setText(URL)
    window.add_button.click()
    wait_for(lambda: window.findChild(CookieDialog) is not None)
    dialog = window.findChild(CookieDialog)
    dialog.remember.setChecked(True)
    assert dialog.isVisible()
    if action == "button":
        window.activity.table.cellWidget(0, 5).findChild(QPushButton).click()
    elif action == "window_close":
        window.close()
    else:
        controller.shutdown()
        assert stopped.is_set()  # No UI event processing between shutdown and join.
    wait_for(lambda: not controller.busy)
    assert stopped.is_set() and replies == [None]
    assert not any(dialog.isVisible() for dialog in window.findChildren(CookieDialog))
    assert next(iter(controller.jobs.values())).state is JobState.CANCELLED
    assert not controller.settings.cookies.browser
    assert not json.loads(controller.config_file.read_text(encoding="utf-8"))["cookies_from_browser"]
    if action == "window_close":
        assert not window.isVisible()
