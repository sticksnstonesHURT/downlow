"""Exercise real child processes without a network connection or external tools."""
import os
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from downlow import runner
from downlow.metadata import inspect_video
from downlow.models import CookieSettings, ToolSet


def python(code: str) -> list[str]:
    return [sys.executable, "-u", "-c", code]


def test_windows_flags_follow_console_attachment(monkeypatch):
    # Exercise both launch modes on every host without loading a foreign DLL.
    kernel = Mock()
    monkeypatch.setattr("ctypes.WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    windows = runpy.run_path(str(Path(runner.__file__).with_name("_windows.py")))
    kernel.GetConsoleWindow.return_value = 123
    assert windows["WindowsJob"]().flags == 0x204
    kernel.GetConsoleWindow.return_value = None
    assert windows["WindowsJob"]().flags == 0x08000204


def test_bad_cookie_row_never_reaches_live_or_captured_stderr():
    lines = []
    code = "import sys; print('WARNING: skipping cookie file entry: OMITTED', file=sys.stderr)"
    result = runner.run_process(python(code), on_line=lambda line, _: lines.append(line))
    assert result.stderr == "".join(lines)
    assert "[redacted]" in result.stderr and "OMITTED" not in result.stderr


def test_drain_both_streams_and_bound_capture():
    messages = []
    owner = threading.get_ident()

    def collect(line, stderr):
        assert threading.get_ident() == owner
        messages.append((line, stderr))

    result = runner.run_process(python(
        "import sys\nfor i in range(2000):\n print('a'*128)\n print('b'*128, file=sys.stderr)\nsys.exit(6)"
    ), on_line=collect, timeout=15)
    assert result.returncode == 6
    assert len(messages) == 4000
    assert len(result.stdout) == len(result.stderr) == 65536
    assert result.stdout.endswith("a\n") and result.stderr.endswith("b\n")


def test_cancel_before_spawn_and_inspection():
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(runner.Cancelled):
        runner.run_process(["does-not-exist"], cancel=cancel)
    with pytest.raises(runner.Cancelled):
        with inspect_video("https://one", ToolSet("does-not-exist"), CookieSettings(), cancel=cancel):
            pytest.fail("inspection should not start")


def test_launch_error():
    with pytest.raises(OSError):
        runner.run_process(["downlow-no-such-command"])


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes.wintypes import HANDLE
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = HANDLE
        handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(HANDLE(handle), 0) == 258
        finally:
            kernel.CloseHandle(HANDLE(handle))
    try:
        os.kill(pid, 0)
        # PID 1 in some containers delays collecting dead grandchildren.
        state = Path(f"/proc/{pid}/stat")
        return not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (ProcessLookupError, FileNotFoundError):
        return False


def assert_stopped(pids):
    deadline = time.monotonic() + 3
    while any(map(_alive, pids)) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not any(map(_alive, pids)), pids


@pytest.mark.parametrize("interrupt", [False, True])
def test_stubborn_process_tree_is_killed(monkeypatch, interrupt):
    monkeypatch.setattr(runner, "GRACE_SECONDS", 0.25)
    # The parent exits on TERM, the child and grandchild ignore it. The
    # grandchild announces readiness only after installing its own handler.
    stubborn = """
import os, signal, subprocess, sys, time
signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN)
"""
    leaf = stubborn + "print(sys.argv[1], sys.argv[2], os.getpid(), flush=True); time.sleep(30)"
    child = stubborn + f"subprocess.Popen({python(leaf)!r} + [sys.argv[1], str(os.getpid())]); time.sleep(30)"
    root = f"import os, subprocess, time; subprocess.Popen({python(child)!r} + [str(os.getpid())]); time.sleep(30)"
    cancel = threading.Event()
    pids = []

    def ready(line, stderr):
        if not stderr:
            pids.extend(map(int, line.split()))
            if interrupt:
                raise KeyboardInterrupt
            cancel.set()

    with pytest.raises(KeyboardInterrupt if interrupt else runner.Cancelled):
        runner.run_process(python(root), cancel=cancel, on_line=ready, timeout=15)
    assert len(pids) == 3
    assert_stopped(pids)


def test_cancel_silent_child(monkeypatch):
    monkeypatch.setattr(runner, "GRACE_SECONDS", 0.25)
    cancel = threading.Event()
    timer = threading.Timer(0.25, cancel.set)
    timer.start()
    try:
        with pytest.raises(runner.Cancelled):
            runner.run_process(python("import time; time.sleep(30)"), cancel=cancel, timeout=5)
    finally:
        timer.join()


def test_timeout_reaps_process(monkeypatch):
    monkeypatch.setattr(runner, "GRACE_SECONDS", 0.25)
    pids = []
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run_process(
            python("import time, os; print(os.getpid()); time.sleep(30)"),
            timeout=2, on_line=lambda line, stderr: pids.append(int(line)),
        )
    assert pids
    assert_stopped(pids)


@pytest.mark.skipif(os.name == "nt", reason="SIGTERM handler on POSIX")
def test_graceful_exit_before_force(tmp_path):
    marker = tmp_path / "terminated"
    code = f"""
import signal, time
from pathlib import Path
def done(*_):
    Path({str(marker)!r}).touch()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, done)
print("ready")
time.sleep(30)
"""
    cancel = threading.Event()
    with pytest.raises(runner.Cancelled):
        runner.run_process(python(code), cancel=cancel, on_line=lambda *_: cancel.set(), timeout=5)
    assert marker.exists()


def test_cancellation_with_exited_leader(monkeypatch):
    monkeypatch.setattr(runner, "GRACE_SECONDS", 0.25)
    # The remaining process still owns the stdout pipe and must be collected.
    child = python("import os, time; time.sleep(0.3); print(os.getpid()); time.sleep(30)")
    cancel = threading.Event()
    pids = []

    def ready(line, stderr):
        pids.append(int(line))
        cancel.set()

    with pytest.raises(runner.Cancelled):
        runner.run_process(python(f"import subprocess; subprocess.Popen({child!r})"),
                           on_line=ready, cancel=cancel, timeout=10)
    assert len(pids) == 1
    assert_stopped(pids)
