"""Build on the target OS and CPU with python -m downlow_frost.build."""
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
NAME = "Downlow-Frost"


def _run(command, **options) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(command, check=True, creationflags=flags, **options)


def check_windows_gui(exe: Path) -> None:
    """Reject a console bootloader even if its startup check succeeds."""
    with exe.open("rb") as stream:
        dos = stream.read(64)
        stream.seek(int.from_bytes(dos[60:64], "little"))
        header = stream.read(24 + 70)
    # The subsystem field is 68 bytes into either PE optional header.
    if (not dos.startswith(b"MZ") or not header.startswith(b"PE\0\0")
            or header[24:26] not in (b"\x0b\x01", b"\x0b\x02") or header[92:94] != b"\x02\x00"):
        raise RuntimeError(f"{exe.name} must use the Windows GUI subsystem (2)")


def check_linux_plugins(app: Path) -> None:
    """An offscreen check alone cannot detect missing X11 or Wayland libraries."""
    internal = app / "_internal"
    for name in ("libqxcb.so", "libqwayland.so"):
        plugin = next(internal.rglob(name), None)
        if not plugin:
            raise RuntimeError(f"Missing Qt platform plugin {name}")
        result = _run(["ldd", str(plugin)], capture_output=True, text=True,
                      env={**os.environ, "LD_LIBRARY_PATH": str(internal), "LC_ALL": "C"})
        missing = [line.strip() for line in result.stdout.splitlines() if "not found" in line]
        if missing:
            raise RuntimeError(f"{name} has unresolved libraries: {', '.join(missing)}")


def target_name() -> str:
    system = {"win32": "windows", "linux": "linux"}.get(sys.platform)
    cpu = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower()
    )
    if not system or not cpu:
        raise SystemExit("Build on Windows or Linux using x64 or ARM64 Python.")
    return f"{system}-{cpu}"


def _windows_icon(path: Path) -> None:
    from PySide6.QtWidgets import QApplication
    from downlow_frost.theme import prepare_application

    app = QApplication(["Downlow Frost", "-platform", "offscreen"])
    prepare_application(app)
    if not app.windowIcon().pixmap(128).save(str(path), "ICO"):
        raise RuntimeError("Could not create the Windows icon")


def freeze(output: Path) -> Path:
    """Make a relocatable Qt application. Tool verification is a separate build step."""
    with TemporaryDirectory(prefix="frost-build-") as temp:
        work = Path(temp)
        args = [
            sys.executable, "-B", "-m", "PyInstaller", "--onedir", "--noupx",
            "--name", NAME, "--distpath", str(output), "--workpath", str(work / "work"),
            "--specpath", temp, "--paths", str(ROOT), "--log-level", "WARN",
            "--add-data", f"{PACKAGE / 'fonts'}:downlow_frost/fonts",
        ]
        if sys.platform == "win32":
            icon = work / "frost.ico"
            _windows_icon(icon)
            # FileManager1 is Linux-only. Windows uses Explorer directly.
            args.extend(["--windowed", "--icon", str(icon), "--exclude-module", "PySide6.QtDBus"])
        _run(
            [*args, str(PACKAGE / "__main__.py")], cwd=ROOT,
            env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache")},
        )
    app = output / NAME
    shutil.copyfile(PACKAGE / "START-HERE.txt", app / "START-HERE.txt")
    for path in (Path(os.__file__).parent / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt"):
        if path.is_file():
            shutil.copyfile(path, app / "Python-LICENSE.txt")
            break
    return app


def archive(app: Path, target: str, output: Path) -> Path:
    """Check the packaged entry point, then archive the entire folder."""
    exe = app / (NAME + ".exe" if target.startswith("windows-") else NAME)
    if target.startswith("windows-"):
        check_windows_gui(exe)
    else:
        check_linux_plugins(app)
    with TemporaryDirectory(prefix="frost-check-") as temp:
        report = Path(temp) / "desktop.json"
        _run([str(exe), "--check-desktop", "--check-output", str(report)], cwd=app, timeout=45,
             env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        if not json.loads(report.read_text(encoding="utf-8"))["ok"]:
            raise RuntimeError("Packaged desktop check failed")
    fmt = "zip" if target.startswith("windows-") else "gztar"
    return Path(shutil.make_archive(str(output / f"{NAME}-{target}"), fmt, app.parent, app.name))


def main() -> None:
    target = target_name()
    output = PACKAGE / "dist"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="frost-stage-") as temp:
        app = freeze(Path(temp))
        _run([
            sys.executable, "-B", "scripts/fetch_tools.py", "--target", target,
            "--output-dir", str(app / "bin"), "--versions-out", str(app / "VERSIONS.txt"),
            "--release-version", "frost-preview",
        ], cwd=ROOT)
        print(archive(app, target, output))


if __name__ == "__main__":
    main()
