import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock

import pytest

from downlow import (
    Cancelled, CompletedEvent, CookieSettings, DownloadEngine, DownloadMode,
    DownloadRequest, DownloadStatus, ErrorCode, ErrorEvent, FileEvent, InspectionError,
    ProgressEvent, Stage, StageEvent, StartedEvent, ToolSet, WarningEvent,
)

URL = "https://youtu.be/x"
ENGINE = DownloadEngine(ToolSet("yt-dlp", "bin/ffmpeg", "bin/ffprobe", "bin/deno"))


@pytest.fixture
def job(tmp_path):
    return DownloadRequest((URL,), tmp_path / "output")


def assert_completion(events, result):
    assert isinstance(events[0], StartedEvent)
    assert all(event.job_id == events[0].job_id for event in events)
    assert events[-1] == CompletedEvent(events[0].job_id, result)
    assert sum(isinstance(e, CompletedEvent) for e in events) == 1


@pytest.mark.parametrize("mode", list(DownloadMode))
def test_headless_download(job, monkeypatch, capsys, mode):
    def run(cmd, *, job_id, emit, cancel):
        assert cmd[-1] == URL and "deno:bin/deno" in cmd
        assert "--ffmpeg-location" in cmd
        emit(ProgressEvent(job_id, 5, 10, 1, 5, None, None))
        emit(FileEvent(job_id, job.destination / "confirmed.ext"))
        return 0, ""

    monkeypatch.setattr("downlow.engine.run_download", run)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("engine prompted"))
    events = []
    result = ENGINE.download(replace(job, mode=mode), emit=events.append)
    assert job.destination.is_dir()
    assert result.status is DownloadStatus.SUCCESS and result.exit_code == 0
    assert result.output_files == (job.destination / "confirmed.ext",)
    assert isinstance(events[1], ProgressEvent)
    assert_completion(events, result)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("changes,code", [
    ({"targets": ("--exec",)}, ErrorCode.INVALID_TARGET),
    ({"quality": -1}, ErrorCode.INVALID_OPTIONS),
])
def test_invalid_requests_fail_before_creation(job, changes, code):
    events = []
    result = ENGINE.download(replace(job, **changes), emit=events.append)
    assert not job.destination.exists()
    assert result.error.code is code and result.exit_code == 1
    assert events[1] == ErrorEvent(events[0].job_id, result.error)
    assert_completion(events, result)


def test_tool_and_destination_errors(job):
    result = DownloadEngine(ToolSet(None)).download(job)
    assert result.error.code is ErrorCode.MISSING_TOOL
    job.destination.touch()
    assert ENGINE.download(job).error.code is ErrorCode.DESTINATION_ERROR


@pytest.mark.parametrize("changes", [{"playlist": True}, {"targets": (URL, "https://two")}])
def test_partial_exit_no_retry(job, monkeypatch, changes):
    retry = Mock()
    monkeypatch.setattr("downlow.engine.run_download", Mock(return_value=(8, "Too many requests")))
    events = []
    result = ENGINE.download(replace(job, **changes), emit=events.append, retry_browser=retry)
    retry.assert_not_called()
    assert result.status is DownloadStatus.PARTIAL and result.exit_code == 8
    assert not result.error.retryable
    assert_completion(events, result)


def fetch_info(cmd, **kwargs):
    path = Path(cmd[cmd.index("-o") + 1] + ".info.json")
    path.write_text("{}", encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, "", "")


def test_retry_once_discards_cache_and_keeps_one_result(job, monkeypatch):
    job = replace(job, container="mp4", rate_limit="2M")
    monkeypatch.setattr("downlow.metadata.run_process", fetch_info)
    run = Mock(return_value=(3, "HTTP Error 429"))
    monkeypatch.setattr("downlow.engine.run_download", run)
    retry = Mock(return_value="firefox")
    events = []
    with ENGINE.inspect(URL) as inspection:
        result = ENGINE.download(job, inspection=inspection, retry_browser=retry, emit=events.append)
    assert not inspection.path.exists()
    assert str(inspection.path) in run.call_args_list[0].args[0]
    assert "--load-info-json" not in run.call_args.args[0]
    assert run.call_args.args[0][-3:] == ["--cookies-from-browser", "firefox", URL]
    assert run.call_count == 2 and retry.call_count == 1
    for call in run.call_args_list:
        command = call.args[0]
        assert command[command.index("--limit-rate") + 1] == "2M"
        assert command[command.index("--merge-output-format") + 1] == "mp4"
        assert "--continue" in command and "--fragment-retries" in command
    assert retry.call_args.args[0].retryable
    assert result.error.code is ErrorCode.RATE_LIMITED and not result.error.retryable
    assert_completion(events, result)


def test_inspection_credential_and_url_binding(job, monkeypatch):
    monkeypatch.setattr("downlow.metadata.run_process", fetch_info)
    run = Mock(return_value=(0, ""))
    monkeypatch.setattr("downlow.engine.run_download", run)
    with ENGINE.inspect(URL) as inspection:
        for changes in [dict(cookies=CookieSettings("firefox")), dict(targets=("https://other",))]:
            ENGINE.download(replace(job, **changes), inspection=inspection)
            assert "--load-info-json" not in run.call_args.args[0]
    ENGINE.download(job, inspection=inspection)
    assert "--load-info-json" not in run.call_args.args[0]


def test_inspection_reports_structured_error(monkeypatch):
    failure = subprocess.CompletedProcess([], 1, "Sign in to confirm", "")
    monkeypatch.setattr("downlow.metadata.run_process", Mock(return_value=failure))
    events = []
    with pytest.raises(InspectionError) as caught:
        with ENGINE.inspect(URL, emit=events.append, job_id="inspect"):
            pytest.fail("failed inspection yielded metadata")
    error = caught.value.error
    assert error.code is ErrorCode.AUTH_REQUIRED and error.retryable
    assert events == [StageEvent("inspect", Stage.INSPECTING), ErrorEvent("inspect", error)]


def test_inspection_timeout(monkeypatch):
    monkeypatch.setattr("downlow.metadata.run_process", Mock(side_effect=subprocess.TimeoutExpired([], 60)))
    with pytest.raises(InspectionError) as caught:
        with ENGINE.inspect(URL):
            pytest.fail("timed-out inspection yielded metadata")
    assert caught.value.error.code is ErrorCode.TIMEOUT


def test_cookie_warning_and_configured_browser_ineligible(job, monkeypatch):
    run = Mock(return_value=(1, "Sign in to confirm"))
    monkeypatch.setattr("downlow.engine.run_download", run)
    events = []
    settings = CookieSettings("firefox", str(job.destination / "missing"))
    result = ENGINE.download(replace(job, cookies=settings), emit=events.append)
    assert isinstance(events[1], WarningEvent)
    assert not result.error.retryable
    assert run.call_args.args[0][-3:] == ["--cookies-from-browser", "firefox", URL]


def test_pre_cancelled_inspection_and_download(job):
    cancel = Event()
    cancel.set()
    with pytest.raises(Cancelled):
        with ENGINE.inspect(URL, cancel=cancel):
            pytest.fail("cancelled inspection yielded metadata")
    events = []
    result = ENGINE.download(job, cancel=cancel, emit=events.append)
    assert result.status is DownloadStatus.CANCELLED and result.exit_code == 130
    assert not job.destination.exists()
    assert_completion(events, result)


def test_cancellation_during_retry_prompt(job, monkeypatch):
    run = Mock(return_value=(1, "Too many requests"))
    monkeypatch.setattr("downlow.engine.run_download", run)
    cancel = Event()

    def prompt(error):
        cancel.set()
        return "firefox"

    result = ENGINE.download(job, cancel=cancel, retry_browser=prompt)
    assert result.status is DownloadStatus.CANCELLED
    run.assert_called_once()


def test_concurrent_jobs_isolate_cancellation_and_events(job, monkeypatch):
    barrier = Barrier(2)

    def run(cmd, *, job_id, emit, cancel):
        barrier.wait(timeout=5)
        if job_id == "stop":
            cancel.set()
            raise Cancelled
        assert not cancel.is_set()
        emit(FileEvent(job_id, Path("done.mp4")))
        return 0, ""

    monkeypatch.setattr("downlow.engine.run_download", run)

    def download(name):
        events = []
        request = replace(job, destination=job.destination / name)
        result = ENGINE.download(request, job_id=name, cancel=Event(), emit=events.append)
        assert_completion(events, result)
        return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        stopped, done = pool.map(download, ["stop", "done"])
    assert stopped.status is DownloadStatus.CANCELLED and not stopped.output_files
    assert done.status is DownloadStatus.SUCCESS and done.output_files == (Path("done.mp4"),)
