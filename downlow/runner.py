"""Cancellable subprocess execution. Only the calling thread invokes callbacks."""
import os
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import TextIO

from .diagnostics import redact_cookie_line
from .events import EventSink, ProgressEvent, Stage, StageEvent
from .progress import parse_line

if os.name == "nt":
    from ._windows import WindowsJob

GRACE_SECONDS = 3.0
_CAPTURE_LIMIT = 64 * 1024
_POLL = 0.05


class Cancelled(Exception):
    """The caller requested cancellation before or during a child process."""


def _read(pipe: TextIO, stderr: bool, queue: Queue, stop: Event) -> None:
    def send(value) -> None:
        while not stop.is_set():
            try:
                queue.put((stderr, value), timeout=_POLL)
                return
            except Full:
                continue

    try:
        continuation = False
        while not stop.is_set():
            line = pipe.readline(_CAPTURE_LIMIT)
            if not line:
                break
            # A malformed export warning can include the entire offending
            # record. Filter before both the diagnostic tail and live output.
            if stderr:
                split = len(line) == _CAPTURE_LIMIT and not line.endswith("\n")
                if continuation or split:
                    continuation = split
                    if not split:
                        send("[oversized diagnostic omitted]\n")
                    continue
                line = redact_cookie_line(line)
            send(line)
    except OSError as exc:
        send(exc)
    finally:
        send(None)


def _terminate(proc: subprocess.Popen, job) -> None:
    if os.name == "nt":
        # Console groups can shut down cleanly. Job termination in finally
        # also covers GUI processes without an attached console.
        with suppress(OSError):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            job.wait_empty(GRACE_SECONDS)
        return

    try:
        os.killpg(proc.pid, signal.SIGTERM)
        deadline = time.monotonic() + GRACE_SECONDS
        while time.monotonic() < deadline:
            proc.poll()  # Reap the leader but wait for the entire group.
            os.killpg(proc.pid, 0)
            time.sleep(_POLL)
    except ProcessLookupError:
        return


def run_process(
    cmd: list[str],
    *,
    cancel: Event | None = None,
    timeout: float | None = None,
    on_line: Callable[[str, bool], None] | None = None,
) -> subprocess.CompletedProcess:
    """Drain both pipes concurrently and retain only their diagnostic tails."""
    if cancel is not None and cancel.is_set():
        raise Cancelled
    deadline = time.monotonic() + timeout if timeout is not None else None
    queue = Queue(maxsize=128)
    stop = Event()
    readers = []
    captured = ["", ""]
    proc = None
    job = WindowsJob() if os.name == "nt" else None
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", start_new_session=job is None,
            creationflags=job.flags if job else 0,
        )
        if job:
            job.attach(proc.pid)
        for stderr, pipe in enumerate((proc.stdout, proc.stderr)):
            reader = Thread(target=_read, args=(pipe, bool(stderr), queue, stop))
            reader.start()
            readers.append(reader)

        open_pipes = 2
        while open_pipes or proc.poll() is None:
            if cancel is not None and cancel.is_set():
                raise Cancelled
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                stderr, line = queue.get(timeout=_POLL)
            except Empty:
                continue
            if line is None:
                open_pipes -= 1
            elif isinstance(line, OSError):
                raise line
            else:
                captured[stderr] = (captured[stderr] + line)[-_CAPTURE_LIMIT:]
                if on_line:
                    on_line(line, stderr)
        return subprocess.CompletedProcess(cmd, proc.returncode, *captured)
    except BaseException:
        if proc is not None:
            _terminate(proc, job)
        raise
    finally:
        stop.set()
        try:
            if job:
                job.close()
            elif proc is not None:
                # The leader can exit before a stubborn child. Always target
                # the isolated group, even when poll() has returned an exit code.
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
        finally:
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()  # Also covers a failed Windows job assignment.
                proc.wait()
                for reader in readers:
                    reader.join()
                proc.stdout.close()
                proc.stderr.close()


def run_download(
    cmd: list[str], *, job_id: str, emit: EventSink, cancel: Event | None = None,
) -> tuple[int, str]:
    """Run one attempt. Completion belongs to the job, which may retry."""
    stage = Stage.DOWNLOADING
    emit(StageEvent(job_id, stage))

    def receive(line: str, stderr: bool) -> None:
        nonlocal stage
        event = parse_line(job_id, line, stderr)
        if event is None:
            return
        if isinstance(event, StageEvent):
            if event.stage is stage:
                return
            stage = event.stage
        elif isinstance(event, ProgressEvent) and stage is not Stage.DOWNLOADING:
            stage = Stage.DOWNLOADING
            emit(StageEvent(job_id, stage))
        emit(event)

    result = run_process(cmd, cancel=cancel, on_line=receive)
    return result.returncode, result.stderr
