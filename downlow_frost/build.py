"""Build on the target OS and CPU with python -m downlow_frost.build."""
import argparse
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
NAME = "Downlow-Frost"
PE_MACHINES = {"x64": 0x8664, "arm64": 0xAA64}
ELF_MACHINES = {"x64": 62, "arm64": 183}


def _run(command, **options) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(command, check=True, creationflags=flags, **options)


def check_binary(exe: Path, target: str, *, gui: bool = False) -> None:
    """Reject emulated, 32-bit or mislabeled binaries before running the app."""
    system, cpu = target.split("-")
    with exe.open("rb") as stream:
        start = stream.read(64)
        if system == "linux":
            if (not start.startswith(b"\x7fELF\x02\x01")
                    or int.from_bytes(start[18:20], "little") != ELF_MACHINES[cpu]):
                raise RuntimeError(f"{exe.name} is not a {target} ELF64 binary")
            return
        stream.seek(int.from_bytes(start[60:64], "little"))
        header = stream.read(24 + 70)
    if (system != "windows" or not start.startswith(b"MZ") or len(header) != 94
            or not header.startswith(b"PE\0\0") or header[24:26] != b"\x0b\x02"
            or int.from_bytes(header[4:6], "little") != PE_MACHINES[cpu]):
        raise RuntimeError(f"{exe.name} is not a {target} PE32+ binary")
    # The app must be windowed. The bundled tools use the console subsystem.
    if gui and header[92:94] != b"\x02\x00":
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
    if not system or not cpu or struct.calcsize("P") != 8:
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
    for notice in ("LICENSE", "THIRD_PARTY_LICENSES.md"):
        shutil.copyfile(ROOT / notice, app / notice)
    shutil.copytree(ROOT / "licenses", app / "licenses")
    for path in (Path(os.__file__).parent / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt"):
        if path.is_file():
            shutil.copyfile(path, app / "Python-LICENSE.txt")
            break
    return app


def check_bundle(app: Path, target: str, *, run_tools: bool = False) -> None:
    """Apply the same native checks to the staging tree and the extracted app."""
    if target != target_name():
        raise RuntimeError(f"Cannot build {target} on a {target_name()} host")
    suffix = ".exe" if target.startswith("windows-") else ""
    exe = app / (NAME + suffix)
    check_binary(exe, target, gui=True)
    for tool in ("yt-dlp", "ffmpeg", "ffprobe", "deno"):
        binary = app / "bin" / (tool + suffix)
        check_binary(binary, target)
        if run_tools:
            flag = "-version" if tool in ("ffmpeg", "ffprobe") else "--version"
            _run([str(binary), flag], cwd=app, timeout=30, capture_output=True)
    if target.startswith("linux-"):
        check_linux_plugins(app)
    with TemporaryDirectory(prefix="frost-check-") as temp:
        report = Path(temp) / "desktop.json"
        _run([str(exe), "--check-desktop", "--check-output", str(report)], cwd=app, timeout=45,
             env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        result = json.loads(report.read_text(encoding="utf-8"))
        if not result["ok"] or result["platform"] != "offscreen" or result["windows_console"]:
            raise RuntimeError(f"Packaged desktop check failed: {result}")


def archive(app: Path, target: str, output: Path) -> Path:
    """Check the packaged entry point, then archive the entire folder."""
    check_bundle(app, target)
    fmt = "zip" if target.startswith("windows-") else "gztar"
    return Path(shutil.make_archive(str(output / f"{NAME}-{target}"), fmt, app.parent, app.name))


def check_archive(path: Path, target: str) -> None:
    """Smoke-test the actual deliverable after relocating it outside the build tree."""
    with TemporaryDirectory(prefix="frost-extracted-") as temp:
        shutil.unpack_archive(path, temp, filter="data" if target.startswith("linux-") else None)
        check_bundle(Path(temp) / NAME, target, run_tools=True)
    print(f"Verified extracted {path.name} and all four bundled tools")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-version", default="frost-preview", help="Version label in VERSIONS.txt")
    parser.add_argument("--verify-archive", action="store_true", help="Extract and smoke-test the finished archive")
    args = parser.parse_args()
    target = target_name()
    output = PACKAGE / "dist"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="frost-stage-") as temp:
        app = freeze(Path(temp))
        _run([
            sys.executable, "-B", "scripts/fetch_tools.py", "--target", target,
            "--output-dir", str(app / "bin"), "--versions-out", str(app / "VERSIONS.txt"),
            "--release-version", args.release_version,
        ], cwd=ROOT)
        path = archive(app, target, output)
    if args.verify_archive:
        check_archive(path, target)
    print(path)


if __name__ == "__main__":
    main()
