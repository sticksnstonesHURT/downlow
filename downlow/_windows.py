"""Win32 Job Object for one download, including all inherited descendants."""
import ctypes as ct
import subprocess
import time
from ctypes.wintypes import BOOL, DWORD, HANDLE, LONG, LPCWSTR, LPVOID

_kernel = ct.WinDLL("kernel32", use_last_error=True)
_SUSPENDED = 0x00000004
_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100


def _api(name, result, *args):
    function = getattr(_kernel, name)
    function.restype = result
    function.argtypes = args
    return function


_create = _api("CreateJobObjectW", HANDLE, LPVOID, LPCWSTR)
_assign = _api("AssignProcessToJobObject", BOOL, HANDLE, HANDLE)
_terminate = _api("TerminateJobObject", BOOL, HANDLE, DWORD)
_query = _api("QueryInformationJobObject", BOOL, HANDLE, ct.c_int, LPVOID, DWORD, LPVOID)
_open_process = _api("OpenProcess", HANDLE, DWORD, BOOL, DWORD)
_snapshot = _api("CreateToolhelp32Snapshot", HANDLE, DWORD, DWORD)
_first = _api("Thread32First", BOOL, HANDLE, LPVOID)
_next = _api("Thread32Next", BOOL, HANDLE, LPVOID)
_open_thread = _api("OpenThread", HANDLE, DWORD, BOOL, DWORD)
_resume = _api("ResumeThread", DWORD, HANDLE)
_close = _api("CloseHandle", BOOL, HANDLE)
_console = _api("GetConsoleWindow", HANDLE)


def _creation_flags() -> int:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | _SUSPENDED
    # Preserve console control events for the CLI. A windowless process still
    # captures both pipes and owns the entire process tree via the Job Object.
    if not _console():
        flags |= subprocess.CREATE_NO_WINDOW
    return flags


class _Accounting(ct.Structure):
    # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = [
        ("times", ct.c_int64 * 4), ("faults", DWORD), ("total", DWORD),
        ("active", DWORD), ("terminated", DWORD),
    ]


class _ThreadEntry(ct.Structure):
    _fields_ = [
        ("size", DWORD), ("usage", DWORD), ("id", DWORD), ("owner", DWORD),
        ("priority", LONG), ("delta", LONG), ("flags", DWORD),
    ]


def _resume_primary(pid: int) -> None:
    # Popen closes the primary thread handle. The suspended process has not
    # executed user code yet, so we can reopen that thread by owner PID.
    snapshot = _snapshot(_SNAPTHREAD, 0)
    if snapshot == HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        entry = _ThreadEntry()
        entry.size = ct.sizeof(entry)
        found = _first(snapshot, ct.byref(entry))
        while found:
            if entry.owner == pid:
                thread = _open_thread(_THREAD_SUSPEND_RESUME, False, entry.id)
                if not thread:
                    raise ct.WinError(ct.get_last_error())
                try:
                    if _resume(thread) == 0xFFFFFFFF:
                        raise ct.WinError(ct.get_last_error())
                    return
                finally:
                    _close(thread)
            found = _next(snapshot, ct.byref(entry))
        raise OSError("Suspended download thread not found")
    finally:
        _close(snapshot)


class WindowsJob:
    def __init__(self):
        self.flags = _creation_flags()
        self.handle = _create(None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())

    def attach(self, pid: int) -> None:
        # Assign before resume so even an immediately spawned ffmpeg is contained.
        process = _open_process(_PROCESS_TERMINATE | _PROCESS_SET_QUOTA, False, pid)
        if not process:
            raise ct.WinError(ct.get_last_error())
        try:
            if not _assign(self.handle, process):
                raise ct.WinError(ct.get_last_error())
            _resume_primary(pid)
        finally:
            _close(process)

    def wait_empty(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        counts = _Accounting()
        while True:
            if not _query(self.handle, 1, ct.byref(counts), ct.sizeof(counts), None):
                raise ct.WinError(ct.get_last_error())
            if not counts.active:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def close(self) -> None:
        # The group leader may already have exited. Use the job, never its PID,
        # to dispose of remaining descendants, including non-console processes.
        try:
            if not _terminate(self.handle, 130):
                raise ct.WinError(ct.get_last_error())
            if not self.wait_empty(3):
                raise OSError("Download job did not terminate")
        finally:
            _close(self.handle)
