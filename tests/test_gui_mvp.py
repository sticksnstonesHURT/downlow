"""Headless tests using Qt's actual event queue and deterministic engine calls."""
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6", reason="optional desktop dependencies are not installed")

from PySide6.QtCore import (
    QAbstractAnimation, QCoreApplication, QEvent, QMimeData, QObject, QPointF,
    QRect, Qt, QTimer, QUrl, Slot,
)
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QFrame, QPushButton, QSizePolicy

from downlow import (
    Cancelled, CompletedEvent, CookieSettings, DiagnosticEvent, DownloadEngine,
    DownloadError, DownloadMode, DownloadRequest, DownloadResult, DownloadStatus,
    ErrorCode, ErrorEvent, Inspection, InspectionError, ProgressEvent, SponsorBlock,
    Stage, StageEvent, StartedEvent, SubtitleTrack, ToolSet, VideoMetadata, WarningEvent, load_settings,
)
from downlow.gui.controller import Job, JobState, QueueController
from downlow.gui.dialogs import CookieDialog, DetailsDialog, SubtitleDialog
from downlow.gui.job_card import JobCard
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
    assert not window.activity.cards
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
    card, = window.activity.cards.values()
    assert card.stage.text() == "Completed"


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
    assert not window.activity.cards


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
    card = window.activity.cards[job.job_id]
    assert card.message.text() == "Limited resolution"
    assert card.index.text() == "2/4"
    assert card.percent.text() == "25%"
    assert card.speed.text() == "1.0 MiB/s"
    assert card.eta.text() == "ETA 01:05"
    cancel = card.cancel
    assert cancel.isVisible()
    cancel.click()
    wait_for(lambda: not controller.busy)
    assert job.state is JobState.CANCELLED and not cancel.isVisible()


def test_card_paints_progress_and_postprocessing_then_stops(window, app, tmp_path):
    job = Job("animated", DownloadRequest((URL,), tmp_path, quality=720), title="Evening rain")
    window.activity.refresh(job)
    app.processEvents()
    card = window.activity.cards[job.job_id]
    assert isinstance(card, JobCard) and card.isVisible() and card.cancel.isVisible()
    assert card.stage.text() == "Queued" and card.fill == 0
    assert card.appearance.startValue() == 0 and card.appearance.endValue() == 1
    card.appearance.setCurrentTime(card.appearance.duration())

    job.state = JobState.DOWNLOADING
    job.progress = ProgressEvent(job.job_id, 3 * 1024, 4 * 1024, 1024, 1, None, None)
    window.activity.refresh(job)
    animation = card.progress_animation
    assert animation.state() == QAbstractAnimation.State.Running
    animation.setCurrentTime(animation.duration() // 2)
    assert 0 < card.fill < 0.75
    animation.setCurrentTime(animation.duration())
    assert card.fill == 0.75 and card.percent.text() == "75%"
    assert card.size_text.text() == "3.0 KiB / 4.0 KiB"
    assert card.title.text() == "Evening rain" and card.url.text() == URL and "720p" in card.mode.text()
    for field in (card.percent, card.speed, card.eta, card.size_text, card.mode):
        assert field.fontMetrics().horizontalAdvance("iii") == field.fontMetrics().horizontalAdvance("888")

    # Sample inside the card padding, away from all text and controls.
    image = card.grab().toImage()
    x, y = round(image.width() * card.fill), round(5 * image.devicePixelRatio())
    for row in (y, image.height() - y):
        left = image.pixelColor(x // 2, row).green()
        edge = max(image.pixelColor(i, row).green() for i in range(x - 4, x + 1))
        right = image.pixelColor(image.width() - 25, row).green()
        assert edge > left > right

    job.state = JobState.POSTPROCESSING
    window.activity.refresh(job)
    assert card.shimmer.state() == QAbstractAnimation.State.Running and not card.stats.isVisible()
    card.shimmer.setCurrentTime(card.shimmer.duration() // 2)
    image = card.grab().toImage()
    assert image.pixelColor(image.width() // 2, y).green() > image.pixelColor(25, y).green()
    window.settings_button.click()
    assert card.shimmer.state() == QAbstractAnimation.State.Stopped
    window.downloads_button.click()
    assert card.shimmer.state() == QAbstractAnimation.State.Running

    job.state, job.result = JobState.COMPLETED, SUCCESS
    window.activity.refresh(job)
    assert card.fill == 1 and card.folder.isVisible() and not card.cancel.isVisible()
    assert animation.state() == card.shimmer.state() == QAbstractAnimation.State.Stopped


def test_unknown_estimated_and_final_progress_on_one_card(window, app, tmp_path):
    job = Job("stream", DownloadRequest((URL,), tmp_path, playlist=True), JobState.DOWNLOADING)
    job.progress = ProgressEvent(job.job_id, 29, None, None, None, 1, None)
    window.activity.refresh(job)
    app.processEvents()
    card = window.activity.cards[job.job_id]
    assert card.fill == 0 and card.percent.text() == card.speed.text() == "—"
    assert card.index.text() == "1/?" and card.size_text.text() == "29.0 B"
    job.progress = ProgressEvent(job.job_id, 29, 100, 2048, 3723, 1, 3, estimated=True)
    window.activity.refresh(job)
    assert card.percent.text() == "~29%" and card.eta.text() == "ETA 1:02:03"
    assert card.index.text() == "1/3" and card.speed.text() == "2.0 KiB/s"
    window.settings_button.click()
    assert card.progress_animation.state() == QAbstractAnimation.State.Stopped
    job.progress = ProgressEvent(job.job_id, 90, None, None, None, 3, 3, finished=True)
    window.activity.refresh(job)
    window.downloads_button.click()
    assert card.fill == 1 and card.percent.text() == "100%"
    assert card.index.text() == "3/3" and len(window.activity.cards) == 1
    job.state = JobState.PARTIAL
    job.result = DownloadResult(DownloadStatus.PARTIAL, 1)
    window.activity.refresh(job)
    assert card.retry.isVisible() and card.details.isVisible() and not card.cancel.isVisible()
    assert not card.stats.isVisible() and card.fill == 0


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
        next(iter(window.activity.cards.values())).cancel.click()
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


def test_settings_browse_save_and_apply_to_inspected_video(window, controller, engine, monkeypatch, tmp_path):
    video, music, cookies = tmp_path / "動画", tmp_path / "Music", tmp_path / "cookies.txt"
    browse = Mock(side_effect=[str(video), str(music)])
    pick_file = Mock(return_value=(str(cookies), "Text files (*.txt)"))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", browse)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", pick_file)
    window.settings_button.click()
    page = window.settings_page
    assert window.pages.currentWidget() is page and not page.isWindow()
    assert QApplication.activeModalWidget() is None and page.rate_limit.currentText() == "Unlimited"
    for button in page.findChildren(QPushButton):
        if button.text() == "Browse…":
            button.click()
    assert browse.call_count == 2
    assert all(len(call.args) == 3 and not call.kwargs for call in browse.call_args_list)
    assert len(pick_file.call_args.args) == 4 and not pick_file.call_args.kwargs
    page.rate_limit.setEditText("1.5M")
    page.container.setCurrentIndex(page.container.findData("mp4"))
    page.quality.setCurrentIndex(page.quality.findData(1080))
    page.subtitles.setCurrentIndex(page.subtitles.findData("en"))
    page.sponsor.setCurrentIndex(page.sponsor.findData(SponsorBlock.SKIP.value))
    page.browser.setCurrentIndex(page.browser.findData("edge"))
    page.ui_scale.setCurrentIndex(page.ui_scale.findData("150"))
    page.save_button.click()
    assert page.feedback.text() == "Settings saved"
    window.downloads_button.click()
    assert window.pages.currentWidget() is window.downloads_page
    settings = load_settings(controller.config_file)
    assert settings == controller.settings and settings.ui_scale == "150"
    assert (settings.video_dir, settings.music_dir) == (video, music)
    assert settings.cookies == CookieSettings("edge", str(cookies))
    assert not video.exists() and not music.exists()
    assert window.folder.text() == str(video)
    assert window.quality.currentData() == 1080 and window.subtitle_button.text() == "English"
    assert window.sponsor.currentData() is SponsorBlock.SKIP

    @contextmanager
    def inspect(url, **kwargs):
        metadata = replace(METADATA, title="The mountain • 雪")
        yield Inspection(url, settings.cookies, metadata, tmp_path / "expired")

    engine.inspect.side_effect = inspect
    window.source.setText(URL)
    window.inspect_button.click()
    wait_for(lambda: not controller.busy)
    assert window.quality.currentData() == 800  # The actual height for the 1080p label.
    assert window.input_hint.text() == "The mountain • 雪"
    window.add_button.click()
    wait_for(lambda: not controller.busy)
    request = engine.download.call_args.args[0]
    assert request.rate_limit == "1.5M" and request.container == "mp4"
    assert request.quality == 800 and request.subtitles == (TRACKS[1],)
    assert request.destination == video and request.cookies == settings.cookies
    card, = window.activity.cards.values()
    assert card.title.text() == "The mountain • 雪" and card.url.text() == URL
    assert "800p" in card.mode.text()


def test_settings_validation_and_failed_write_preserve_draft(window, controller, monkeypatch):
    initial = controller.settings
    original = controller.config_file.read_bytes()
    window.settings_button.click()
    page = window.settings_page
    page.rate_limit.setEditText("0M")
    page.save_button.click()
    assert page.isVisible() and "positive" in page.feedback.text()
    page.rate_limit.setCurrentText("500K")
    page.video_dir.clear()
    page.save_button.click()
    assert page.isVisible() and "folder" in page.feedback.text()
    page.video_dir.setText(str(initial.video_dir))
    monkeypatch.setattr("downlow.gui.controller.save_settings", Mock(side_effect=PermissionError("Read only")))
    page.save_button.click()
    assert page.isVisible() and "Read only" in page.feedback.text()
    page.discard_button.click()
    assert page.rate_limit.currentText() == "Unlimited"
    assert controller.settings == initial and controller.config_file.read_bytes() == original


def test_scale_draft_and_save_during_inspection(window, controller, engine, tmp_path, monkeypatch):
    entered, resume = threading.Event(), threading.Event()
    session = tmp_path / "Session"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(session))
    window.browse_button.click()
    factor = os.environ.get("QT_SCALE_FACTOR")

    @contextmanager
    def inspect(url, *, cancel, **kwargs):
        entered.set()
        assert resume.wait(5) and not cancel.is_set()
        yield Inspection(url, CookieSettings(), replace(METADATA, title="Still inspecting"), tmp_path / "info")

    engine.inspect.side_effect = inspect
    window.source.setText(URL)
    window.inspect_button.click()
    try:
        wait_for(entered.is_set)
        page = window.settings_page
        window.settings_button.click()
        assert window.pages.fade.state() == QAbstractAnimation.State.Running
        assert window.settings_button.isChecked() and window.pages.currentWidget() is page
        assert [page.ui_scale.itemData(i) for i in range(page.ui_scale.count())] == [
            "auto", "100", "125", "150", "175", "200",
        ]
        page.ui_scale.setCurrentText("175%")
        window.downloads_button.click()
        assert not window.add_button.isEnabled() and window.source.text() == URL
        window.settings_button.click()
        assert page.ui_scale.currentData() == "175" and controller.preferences().ui_scale == "auto"
        page.save_button.click()
        assert controller.preferences().ui_scale == controller.settings.ui_scale == "175"
        assert os.environ.get("QT_SCALE_FACTOR") == factor
        assert controller.settings.video_dir == session
        assert controller.preferences().video_dir != session
        window.downloads_button.click()
    finally:
        resume.set()
    wait_for(lambda: not controller.busy and window.pages.fade.state() == QAbstractAnimation.State.Stopped)
    assert window.input_hint.text() == "Still inspecting" and window.quality.count() == 3
    assert window.downloads_button.isChecked() and window.pages.currentWidget() is window.downloads_page
    assert window.folder.text() == str(session) and not window.activity.cards


@pytest.mark.parametrize("draft", ["", "brave"])
def test_cookie_retry_while_editing_settings(window, controller, engine, draft):
    def download(request, *, retry_browser, **kwargs):
        assert retry_browser(DownloadError(ErrorCode.AUTH_REQUIRED, "Sign in")) == "edge"
        return SUCCESS

    engine.download.side_effect = download
    window.source.setText(URL)
    window.add_button.click()
    window.settings_button.click()
    page = window.settings_page
    page.rate_limit.setEditText("2M")
    if draft:
        page.browser.setCurrentText(draft)
    wait_for(lambda: window.findChild(CookieDialog) is not None)
    dialog = window.findChild(CookieDialog)
    dialog.browser.setCurrentText("edge")
    dialog.remember.setChecked(True)
    dialog.accept()
    wait_for(lambda: not controller.busy)
    assert controller.preferences().cookies.browser == "edge"
    assert page.isVisible() and page.browser.currentData() == (draft or "edge")
    page.save_button.click()
    assert controller.preferences().cookies.browser == (draft or "edge")
    assert controller.settings.rate_limit == "2M"
    window.downloads_button.click()
    card, = window.activity.cards.values()
    assert card.folder.isVisible() and card.state is JobState.COMPLETED


def test_audio_defaults_and_temporary_environment_override(controller, engine, tmp_path, monkeypatch):
    override = tmp_path / "session"
    monkeypatch.setenv("YT_MUSIC_DIR", str(override))
    saved = replace(controller.settings, default_mode="audio_mp3", default_quality=720,
                    default_subtitles="en", default_sponsorblock="clean", rate_limit="250K")
    controller.save_preferences(saved)
    view = MainWindow(controller)
    try:
        assert view.mode.currentData() is DownloadMode.AUDIO_MP3
        assert view.folder.text() == str(override) and not view.quality.isEnabled()
        assert controller.preferences() == saved
        view.source.setText(URL)
        view.add_button.click()
        wait_for(lambda: not controller.busy)
        request = engine.download.call_args.args[0]
        assert request.destination == override and request.rate_limit == "250K"
        assert request.mode is DownloadMode.AUDIO_MP3 and request.sponsorblock is SponsorBlock.NONE
        assert request.quality is None and not request.subtitles
    finally:
        view.close()
        view.deleteLater()


def test_progress_burst_coalesces_and_flushes_before_stage(controller, engine, tmp_path):
    emitted = threading.Event()
    resume = threading.Event()
    updates = []

    def download(request, *, emit, job_id, **kwargs):
        emit(StartedEvent(job_id))
        for value in range(5000):
            emit(ProgressEvent(job_id, value, 6000, None, None, None, None))
        emitted.set()
        assert resume.wait(5)
        emit(ProgressEvent(job_id, 5500, 6000, None, None, None, None))
        emit(StageEvent(job_id, Stage.POSTPROCESSING))
        return SUCCESS

    engine.download.side_effect = download
    controller.job_changed.connect(lambda job: updates.append(
        (job.state, job.progress.downloaded_bytes if job.progress else None)
    ))
    key = controller.enqueue(DownloadRequest((URL,), tmp_path))
    try:
        # Don't pump Qt until all 5,000 samples have arrived on the worker.
        assert emitted.wait(5)
        wait_for(lambda: controller.jobs[key].progress is not None)
        assert updates == [(JobState.QUEUED, None), (JobState.DOWNLOADING, None), (JobState.DOWNLOADING, 4999)]
    finally:
        resume.set()
    wait_for(lambda: not controller.busy)
    assert updates[-3:] == [
        (JobState.DOWNLOADING, 5500), (JobState.POSTPROCESSING, 5500), (JobState.COMPLETED, 5500),
    ]


@pytest.mark.parametrize("width,scale,override,factor,font", [
    (1920, "auto", None, None, 15),
    (2560, "auto", None, None, 16),
    (3840, "auto", None, None, 18),
    (3840, "175", None, "1.75", 15),
    (2560, "200", "1.25", "1.25", 15),
])
def test_desktop_startup_on_virtual_screen(tmp_path, width, scale, override, factor, font):
    # Qt reads scaling once. Use a fresh process with a 1x virtual monitor and its own home.
    profile = tmp_path / ".yt-cli"
    profile.mkdir()
    (profile / "config.json").write_text(json.dumps({"ui_scale": scale}), encoding="utf-8")
    screen = {"width": width, "height": width * 9 // 16, "logicalDpi": 96, "logicalBaseDpi": 96}
    (tmp_path / "monitor.json").write_text(json.dumps({"screens": [screen]}), encoding="utf-8")
    env = dict(
        os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
        PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        QT_QPA_PLATFORM="offscreen:configfile=monitor.json",
    )
    for key in ("QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS", "QT_SCALE_FACTOR_ROUNDING_POLICY"):
        env.pop(key, None)
    if override:
        env["QT_SCALE_FACTOR"] = override
    probe = """
import json
import os
from PySide6 import QtWidgets
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
import downlow_gui

QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.Round)


class Application(QtWidgets.QApplication):
    def __init__(self, args):
        assert QGuiApplication.highDpiScaleFactorRoundingPolicy() == Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        factor = os.environ.get("QT_SCALE_FACTOR")
        super().__init__(args)
        self.factor = factor

    def exec(self):
        window = next(w for w in self.topLevelWidgets() if w.isVisible())
        print(json.dumps([self.factor, window.devicePixelRatioF(), window.source.font().pixelSize(),
                          window.width(), window.height()]))
        window.close()
        return 0


QtWidgets.QApplication = Application
raise SystemExit(downlow_gui.main())
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe], env=env, cwd=tmp_path,
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [factor, float(factor or 1), font, 1040, 700]


def test_rail_and_scrollable_settings_at_compact_and_maximized_sizes(window, app):
    pills = window.statusBar().findChildren(QFrame, "tool")
    assert [pill.accessibleName().split(" — ")[0] for pill in pills] == ["yt-dlp", "FFmpeg", "ffprobe", "Deno"]
    window.settings_button.click()
    page = window.settings_page
    # Limit the offscreen backing store to a physical 4K screen even at fractional scale.
    dpr = max(1.0, window.devicePixelRatioF())
    wide = (round(3840 / dpr), round(2160 / dpr))
    for width, height in (wide, (680, 458), (1440, 850), (720, 500)):
        window.resize(width, height)
        app.processEvents()
        assert window.rail.name.isVisible() == (width >= 960)
        assert window.settings_button.accessibleName() == "Settings"
        assert all(pill.isVisible() for pill in pills)
        left_gap = window.pages.x() - window.rail.width()
        right_gap = window.width() - window.pages.geometry().right() - 1
        assert abs(left_gap - right_gap) <= 1 and window.pages.width() <= 1120
        assert page.scroll.horizontalScrollBar().maximum() == 0
        assert page.ui_scale.isVisible() and page.save_button.isVisible()
        bar = page.scroll.verticalScrollBar()
        assert (bar.maximum() > 0) == (height < 700)
        bar.setValue(bar.maximum())
        app.processEvents()
        assert page.cookies_file.visibleRegion().boundingRect() == page.cookies_file.rect()
        bar.setValue(0)


@pytest.mark.parametrize("width,height", [(1920, 1080), (2560, 1440), (3840, 2160), (960, 540)])
def test_screen_sizing_and_minimum_layout(controller, app, monkeypatch, width, height):
    screen = Mock()
    screen.availableGeometry.return_value = QRect(0, 0, width, height)
    monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda: screen)
    view = MainWindow(controller)
    try:
        view.show()
        app.processEvents()
        assert view.width() == max(view.minimumWidth(), min(round(width * 0.85), 1040))
        assert view.height() == max(view.minimumHeight(), min(round(height * 0.85), 700))
        panel = view.findChild(QFrame, "panel")
        assert panel.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed
        initial = panel.height()
        view.resize(view.minimumSize())
        app.processEvents()
        assert panel.height() <= initial  # Compact spacing recovers room for the queue.
        view._notice("Long error message " * 100)
        app.processEvents()
        controls = (view.source, view.paste_button, view.inspect_button, view.add_button, view.mode,
                    view.quality, view.subtitle_button, view.sponsor, view.playlist, view.folder,
                    view.browse_button, view.message)
        assert all(panel.rect().contains(item.geometry()) for item in controls)
        assert all(not a.geometry().intersects(b.geometry()) for a, b in combinations(controls, 2))
        assert panel.geometry().bottom() < view.activity.geometry().top()
    finally:
        view.close()
        view.deleteLater()


def test_retry_details_open_and_clear(window, controller, engine, app, tmp_path, monkeypatch):
    output = tmp_path / "日本語" / "film.mp4"
    failed = DownloadError(ErrorCode.DOWNLOAD_FAILED, "Connection lost", 5)

    def download(request, *, job_id, emit, **kwargs):
        if engine.download.call_count == 1:
            for n in range(150):
                emit(DiagnosticEvent(job_id, f"attempt-{n} " + "x" * 800, True))
            emit(DiagnosticEvent(job_id, "Cookie: private-session", True))
            emit(DiagnosticEvent(job_id, "Error retrieving https://example.invalid/path?token=private", True))
            return DownloadResult(DownloadStatus.FAILED, 5, failed)
        return DownloadResult(DownloadStatus.SUCCESS, 0, output_files=(output,))

    engine.download.side_effect = download
    original = DownloadRequest((URL,), tmp_path, rate_limit="2M", container="mp4")
    key = controller.enqueue(original, title="Test film")
    wait_for(lambda: not controller.busy)
    cards = window.activity.cards
    actions = cards[key]
    assert actions.retry.isVisible() and actions.details.isVisible() and not actions.cancel.isVisible()
    assert len(controller.jobs[key].diagnostics) <= 16384
    actions.details.click()
    dialog = window.findChild(DetailsDialog)
    text = dialog.report.toPlainText()
    assert "Connection lost" in text and "Error retrieving" in text and "private" not in text
    next(b for b in dialog.findChildren(QPushButton) if b.text() == "Copy").click()
    assert app.clipboard().text() == text
    dialog.reject()
    controller.set_output_dir(DownloadMode.VIDEO, tmp_path / "new location")
    actions.retry.click()
    wait_for(lambda: not controller.busy)
    assert len(cards) == 2
    retry = cards[next(reversed(cards))]
    assert retry.title.text() == "Test film"
    assert engine.download.call_args.args[0] == original
    assert engine.download.call_args.kwargs["cancel"] is not engine.download.call_args_list[0].kwargs["cancel"]
    assert controller.jobs[key].state is JobState.FAILED
    opened = Mock(return_value=True)
    monkeypatch.setattr(QDesktopServices, "openUrl", opened)
    retry.open_file.click()
    retry.folder.click()
    assert [Path(call.args[0].toLocalFile()) for call in opened.call_args_list] == [output, output.parent]
    window.activity.clear_button.click()
    assert not controller.jobs and not window.activity.cards and window.activity.list_layout.count() == 0
    assert window.activity.stack.currentIndex() == 0 and not window.activity.clear_button.isEnabled()


def test_clear_keeps_active_and_queued_actions_bound_to_job_ids(window, controller, engine, tmp_path):
    running = threading.Event()

    def download(request, *, cancel, **kwargs):
        if engine.download.call_count == 2:
            running.set()
            assert cancel.wait(5)
            return CANCELLED
        return SUCCESS

    engine.download.side_effect = download
    first, active, pending = [
        controller.enqueue(DownloadRequest((URL,), tmp_path / str(i))) for i in range(3)
    ]
    wait_for(running.is_set)
    cards = window.activity.cards
    assert len(cards) == 3 and not cards[first].open_file.isVisible()
    window.activity.clear_button.click()
    assert first not in controller.jobs and list(cards) == [active, pending]
    cards[pending].cancel.click()
    assert controller.jobs[pending].state is JobState.CANCELLED
    cards[pending].retry.click()
    cards[active].cancel.click()
    wait_for(lambda: not controller.busy)
    assert [job.state for job in controller.jobs.values()] == [
        JobState.CANCELLED, JobState.CANCELLED, JobState.COMPLETED,
    ]
    assert engine.download.call_args.args[0] == controller.jobs[pending].request


def test_clear_on_completion_before_thread_finishes(window, controller, engine, tmp_path):
    completed = []

    def clear(job):
        if job.result:
            completed.append(job.job_id)
            window.activity.clear_button.click()

    controller.job_changed.connect(clear)
    keys = [controller.enqueue(DownloadRequest((url,), tmp_path)) for url in (URL, OTHER)]
    wait_for(lambda: not controller.busy)
    assert completed == keys and engine.download.call_count == 2
    assert not controller.jobs and not window.activity.cards


def test_cancel_inspection_from_input_bar(window, engine, controller):
    entered = threading.Event()

    def inspect(url, *, cancel, **kwargs):
        entered.set()
        assert cancel.wait(5)
        raise Cancelled

    engine.inspect.side_effect = inspect
    window.source.setText(URL)
    window.inspect_button.click()
    wait_for(entered.is_set)
    assert window.inspect_button.text() == "Cancel"
    window.inspect_button.click()
    wait_for(lambda: not controller.busy)
    assert not window.activity.cards
    assert window.input_hint.text() == "Inspection cancelled"
    assert window.add_button.isEnabled() and window.inspect_button.text() == "Inspect"


def drop_urls(app, source, urls):
    data = QMimeData()
    data.setUrls(urls)
    args = (QPointF(10, 10), Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
    enter = QDragEnterEvent(*args)
    app.sendEvent(source, enter)
    if not enter.isAccepted():
        return False
    drop = QDropEvent(*args)
    app.sendEvent(source, drop)
    return drop.isAccepted()


def test_drop_urls_and_list_file_then_recheck_on_submit(window, app, tmp_path, controller, engine):
    assert drop_urls(app, window.source, [QUrl(URL), QUrl(OTHER), QUrl(URL)])
    wait_for(lambda: window.input_hint.text() == "3 links detected")
    assert window.source.text() == f"{URL} {OTHER} {URL}"
    invalid = QUrl.fromLocalFile(str(tmp_path / "not-a-list.mp4"))
    assert not drop_urls(app, window.source, [invalid])
    links = tmp_path / "My links 音楽.txt"
    links.write_text(f"# note\n{URL}\ninvalid\n{OTHER}\n", encoding="utf-8")
    assert drop_urls(app, window.source, [QUrl.fromLocalFile(str(links))])
    wait_for(lambda: window.input_hint.text() == "2 links detected")
    links.write_text(OTHER, encoding="utf-8")
    window.add_button.click()
    wait_for(lambda: engine.download.called and not controller.busy)
    assert engine.download.call_args.args[0].targets == (OTHER,)
    assert window.input_hint.text() == ""


@pytest.mark.parametrize("action", ["edit", "close", "change_mode"])
def test_late_file_read_cannot_start_a_stale_job(window, controller, engine, monkeypatch, action):
    entered = threading.Event()
    release = threading.Event()
    owner = threading.get_ident()
    seen = []

    def parse(text):
        assert threading.get_ident() != owner
        entered.set()
        assert release.wait(5)
        return (URL,), None

    monkeypatch.setattr("downlow.gui.source.parse_targets", parse)
    window.source._reader.resolved.connect(lambda *args: seen.append(args), Qt.ConnectionType.QueuedConnection)
    window.source.setText("list.txt")
    window.inspect_button.click()
    try:
        wait_for(entered.is_set)
        if action == "edit":
            window.source.setText(OTHER)
        elif action == "change_mode":
            window.mode.setCurrentIndex(1)
        else:
            window.close()
    finally:
        release.set()
    wait_for(lambda: bool(seen))
    assert not controller.jobs
    engine.inspect.assert_not_called()
