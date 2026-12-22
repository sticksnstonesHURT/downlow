"""Frost's process adapter and native window settings."""
import ctypes
import ntpath
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import sleep
from uuid import uuid4

from PySide6.QtCore import QLockFile, QProcess, QUrl

from downlow import Cancelled, DownloadEngine, FileEvent, ToolSet, WarningEvent, runner
from downlow.events import DownloadEvent, EventSink

from .progress import ProgressReader, extend_progress_template


def _select_in_explorer(filename: str) -> bool:
    """Select one absolute shell item without Explorer parsing commas as switches."""
    try:
        ole = ctypes.WinDLL("ole32.dll")
        shell = ctypes.WinDLL("shell32.dll")
        parse = shell.SHParseDisplayName
        select = shell.SHOpenFolderAndSelectItems
    except (AttributeError, OSError):
        return False
    item = ctypes.c_void_p()
    parse.argtypes = (ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.c_ulong, ctypes.c_void_p)
    select.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong)
    # A Qt pool thread needs its own COM initialization. Both S_OK and
    # S_FALSE must be paired with CoUninitialize on that same thread.
    init = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if init == -2147417850:  # RPC_E_CHANGED_MODE, worker already uses the MTA
        init = ole.CoInitializeEx(None, 0)
    if init < 0:
        return False
    try:
        if parse(filename, None, ctypes.byref(item), 0, None) < 0 or not item:
            return False
        # With zero children the absolute PIDL identifies the file to select.
        return select(item, 0, None, 0) == 0
    finally:
        if item:
            ole.CoTaskMemFree(item)
        ole.CoUninitialize()


def reveal_file(path: Path) -> bool:
    """Ask the desktop to select a file. Called on a worker with an absolute path."""
    if sys.platform == "win32":
        filename = ntpath.normpath(path)
        if '"' in filename:
            return False
        if _select_in_explorer(filename):
            return True
        explorer = QProcess()
        explorer.setProgram(ntpath.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe"))
        # Explorer parses /select, and its quoted path as a single native
        # switch. Do not route filenames through a command shell.
        explorer.setNativeArguments(f'/select,"{filename}"')
        # PySide6 on Windows ARM64 can return a bare bool despite its tuple stub.
        started = explorer.startDetached()
        return started[0] if isinstance(started, tuple) else started
    if sys.platform == "linux":
        try:
            from PySide6.QtDBus import QDBus, QDBusArgument, QDBusConnection, QDBusMessage
        except ImportError:
            return False
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return False
        service = "org.freedesktop.FileManager1"
        message = QDBusMessage.createMethodCall(service, "/org/freedesktop/FileManager1", service, "ShowItems")
        # ShowItems requires an array of strings (as), not variants (av).
        urls = QDBusArgument()
        uri = QUrl.fromLocalFile(str(path)).toString(QUrl.ComponentFormattingOption.FullyEncoded)
        urls << [uri]
        message.setArguments([urls, ""])
        reply = bus.call(message, QDBus.CallMode.Block, 1800)
        return reply.type() == QDBusMessage.MessageType.ReplyMessage
    return False


def staging_root() -> Path:
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(local) / "Downlow-Frost" / "staging"
    return Path.home() / ".cache" / "downlow-frost" / "staging"


def _remove_stage(folder: Path) -> None:
    for attempt in range(5):
        try:
            shutil.rmtree(folder)
            return
        except OSError as exc:
            if isinstance(exc, FileNotFoundError) and not folder.exists():
                return
            if attempt == 4:
                raise
        sleep(.05 * (attempt + 1))


@contextmanager
def _ownership(folder: Path):
    # Lock before mkdir and through cleanup. A second instance can reclaim
    # a dead owner's lock, but must never time out a long-running download.
    lock = QLockFile(str(folder) + ".lock")
    lock.setStaleLockTime(0)
    acquired = lock.tryLock(0)
    try:
        yield acquired
    finally:
        if acquired:
            lock.unlock()


def sweep_staging() -> None:
    """Run off the GUI thread. Never follow links or clean a user's output."""
    root = staging_root()
    if root.is_symlink() or root.is_junction():
        return
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for folder in entries:
        try:
            if folder.is_symlink() or folder.is_junction():
                continue
            if folder.is_dir():
                with _ownership(folder) as acquired:
                    if acquired:
                        _remove_stage(folder)
            elif folder.suffix == ".lock":
                # An abnormal exit can leave just the lock behind.
                with _ownership(folder.with_suffix("")):
                    pass
        except OSError:
            continue  # A transient lock must not prevent sweeping other jobs.


def _file_retries(cmd: list[str]) -> list[str]:
    if sys.platform == "win32" and not any(arg.partition("=")[0] == "--file-access-retries" for arg in cmd):
        return [cmd[0], "--file-access-retries", "10", *cmd[1:]]
    return cmd


def staged_command(cmd: list[str], folder: Path) -> tuple[list[str], Path]:
    """Keep template components relative, including the playlist directory."""
    pos = cmd.index("-o")
    output = Path(cmd[pos + 1])
    split = next((i for i, part in enumerate(output.parts) if part.startswith("%(")), len(output.parts) - 1)
    home = Path(*output.parts[:split]).absolute()
    template = Path(*output.parts[split:])
    if template.is_absolute() or ".." in template.parts:
        raise OSError("Invalid output template")
    # Personal yt-dlp configs can override paths or keep intermediate files.
    # Explicit sidecar paths also keep unsupported embed formats in staging.
    options = [
        "--ignore-config", "--no-overwrites",
        "-P", f"subtitle:{folder}", "-P", f"thumbnail:{folder}",
        "-P", f"home:{home}", "-P", f"temp:{folder}", "-o", str(template),
    ]
    args = [*cmd[:pos], *options, *cmd[pos + 2:]]
    # A rate cap applies to the entire job. Leave explicitly tuned commands
    # alone, including yt-dlp's short and --option=value spellings.
    if not any(arg.partition("=")[0] in ("--limit-rate", "--concurrent-fragments")
               or arg.startswith(("-r", "-N")) for arg in cmd[1:]):
        args[pos:pos] = ["--concurrent-fragments", "4"]
    extend_progress_template(args)
    # Continue playlists on a failed item without publishing failed postprocessing.
    args = ["--no-abort-on-error" if arg == "--ignore-errors" else arg for arg in args]
    return _file_retries(args), home


def _needs_handoff(home: Path, folder: Path) -> bool:
    # yt-dlp will postprocess an existing file *in home*, even with
    # --no-overwrites. Its cross-volume move can also leave a partial copy
    # if the process is killed. In either case let Frost publish each item.
    if home.is_dir():
        with os.scandir(home) as entries:
            if next(entries, None) is not None:
                return True
    parent = home
    while not parent.is_dir() and parent != parent.parent:
        parent = parent.parent
    return parent.stat().st_dev != folder.stat().st_dev


def _rollback_copy(target: Path, created: os.stat_result) -> None:
    for attempt in range(5):
        try:
            # Never unlink a different file put in its place during a copy.
            if os.path.samestat(created, target.lstat()):
                target.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 4:
                raise
            sleep(.05 * (attempt + 1))


def _publish(source: Path, target: Path, cancel: Event | None) -> None:
    """Publish a finished media file without replacing an earlier playlist item."""
    if cancel is not None and cancel.is_set():
        raise Cancelled
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except FileExistsError:
        return
    except OSError:
        # Cross-volume destinations and filesystems without hard links.
        # Exclusive creation gives us ownership of just this one file.
        try:
            output = target.open("xb")
        except FileExistsError:
            return
        created = os.fstat(output.fileno())
        try:
            with output, source.open("rb") as data:
                while chunk := data.read(1024 * 1024):
                    if cancel is not None and cancel.is_set():
                        raise Cancelled
                    output.write(chunk)
        except BaseException:
            _rollback_copy(target, created)
            raise
    source.unlink()


def run_staged_download(
    cmd: list[str], *, job_id: str, emit: EventSink, cancel: Event | None = None,
) -> tuple[int, str]:
    root = staging_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.is_junction():
        raise OSError("Unsafe Frost staging directory")
    # The queue uses hex UUIDs. Never interpret an arbitrary supplied id as a path.
    folder = root / (job_id if len(job_id) == 32 and job_id.isalnum() else uuid4().hex)
    args, home = staged_command(cmd, folder)
    destination = home.resolve()
    if destination.is_relative_to(root.resolve()):
        raise OSError("Choose an output folder outside the Frost staging cache")

    def forward(event: DownloadEvent) -> None:
        if isinstance(event, FileEvent):
            # MoveFiles can report the pre-move filepath even on success.
            path = event.path
            if ".." in path.parts:
                return
            if path.is_relative_to(folder):
                path = home / path.relative_to(folder)
            elif not path.is_absolute():
                path = home / path
            if not path.is_relative_to(home) or not path.resolve().is_relative_to(destination):
                return
            if handoff:
                source = folder / path.relative_to(home)
                if source.is_file() and source.resolve().is_relative_to(folder.resolve()):
                    _publish(source, path, cancel)
            if not path.is_file():
                return
            event = FileEvent(job_id, path)
        emit(event)

    with _ownership(folder) as acquired:
        if not acquired:
            raise OSError("Could not reserve a Frost staging directory")
        folder.mkdir(mode=0o700)
        try:
            handoff = _needs_handoff(home, folder)
            if handoff:
                args[args.index(f"home:{home}")] = f"home:{folder}"
            # The shared runner waits for the process tree and closes both
            # pipes before returning or propagating cancellation.
            progress = ProgressReader(job_id, forward, multiple="--no-abort-on-error" in args)
            process = runner.run_process(args, cancel=cancel, on_line=progress.receive)
            return process.returncode, process.stderr
        finally:
            try:
                _remove_stage(folder)
            except OSError as exc:
                emit(WarningEvent(job_id, f"Staging cleanup will retry at startup: {exc}"))


def create_engine(tools: ToolSet) -> DownloadEngine:
    """Scope staging and isolated yt-dlp options to this desktop instance."""
    options = ("--ignore-config",)
    if sys.platform == "win32":
        options += ("--file-access-retries", "10")
    return DownloadEngine(tools, download_runner=run_staged_download, inspection_options=options)


def has_windows_console() -> bool:
    if sys.platform != "win32":
        return False
    get_console = ctypes.WinDLL("kernel32.dll").GetConsoleWindow
    get_console.restype = ctypes.c_void_p
    return bool(get_console())


def set_backdrop(hwnd: int, enabled: bool) -> bool:
    """Request Windows 11's material behind the opaque, portable Qt surface."""
    if sys.platform != "win32" or sys.getwindowsversion().build < 22000:
        return False
    try:
        attribute = ctypes.WinDLL("dwmapi.dll").DwmSetWindowAttribute
        attribute.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)
        attribute.restype = ctypes.c_long
        dark = ctypes.c_int(1)
        attribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))  # Immersive dark title bar
        if sys.getwindowsversion().build < 22621:
            return False
        material = ctypes.c_int(3 if enabled else 1)  # DWMSBT_TRANSIENTWINDOW or DWMSBT_NONE
        result = attribute(hwnd, 38, ctypes.byref(material), ctypes.sizeof(material))
        return enabled and result == 0
    except (AttributeError, OSError):
        return False
