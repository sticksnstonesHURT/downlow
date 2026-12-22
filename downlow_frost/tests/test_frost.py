"""Focused native tests for the Frost desktop app, without network access."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QMimeData, QObject, QPoint, QPointF, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from downlow import (
    Cancelled, CompletedEvent, DiagnosticEvent, DownloadEngine, DownloadError, DownloadMode, DownloadRequest,
    DownloadResult, DownloadStatus, FileEvent,
    ErrorCode, Inspection, ProgressEvent, SponsorBlock, StartedEvent, SubtitleTrack, ToolSet, VideoMetadata,
)
from downlow.commands import download_command
from downlow.gui.controller import Job, JobState, QueueController
from downlow.models import CookieSettings, Resolution
from downlow_frost import __main__ as entry
from downlow_frost import build, native
from downlow_frost.dialogs import DetailsDialog
from downlow_frost.progress import ProgressReader, StreamProgress, TransferMeter
from downlow_frost.theme import Appearance, grain_tile, prepare_application
from downlow_frost.window import FrostWindow


def wait_for(condition):
    end = monotonic() + 5
    while not condition():
        assert monotonic() < end, "Qt worker did not reach the expected state"
        QApplication.processEvents()
        sleep(.005)
    QApplication.processEvents()


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    prepare_application(application)
    application.setQuitOnLastWindowClosed(False)
    return application


@pytest.fixture
def window(tmp_path, monkeypatch, app):
    for key in ("YT_VIDEO_DIR", "YT_MUSIC_DIR", "YT_COOKIES_BROWSER", "YT_COOKIES_FILE"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"default_subtitles": "en", "ui_scale": "175", "other": 123}))
    engine = Mock(spec=DownloadEngine)
    engine.tools = ToolSet("yt-dlp", "ffmpeg", "ffprobe", "deno")
    engine.download.return_value = DownloadResult(DownloadStatus.SUCCESS, 0)
    controller = QueueController(engine, config_file=config)
    win = FrostWindow(controller)
    win.show()
    app.processEvents()
    yield win
    win.close()
    wait_for(lambda: not controller.busy and not win.settings.saving)
    controller.shutdown()
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_live_appearance_discard_and_save(window, tmp_path):
    w, s = window, window.settings
    assert {"Roboto", "Oswald", "JetBrains Mono"} <= set(QFontDatabase.families())
    assert w.appearance == Appearance()
    assert w.appearance.identity == "quartz-glass" and not hasattr(w, "switcher")
    assert w.canvas.shell.y() == 0
    w.rail.settings.click()
    assert not s.save.isEnabled() and not s.discard.isEnabled()
    s.scale.setCurrentIndex(s.scale.findData(125))
    assert s.save.isEnabled() and s.discard.isEnabled()
    s.frost.setValue(87)
    QApplication.processEvents()
    assert w.appearance == Appearance(frost=87, scale=125)
    assert s.scale.geometry().right() < s.frost.x()
    assert s.frost.value() == 87 and Appearance.read(w.prefs).frost == 65
    s.discard.click()
    assert w.appearance == Appearance()
    assert not s.save.isEnabled() and not s.discard.isEnabled()
    s.music.setText(f"  {tmp_path / 'Music'}  ")
    s.mode.setCurrentIndex(1)
    s.audio.setCurrentIndex(1)
    assert not s.sponsor.model().item(s.sponsor.findData(SponsorBlock.MARK.value)).isEnabled()
    s.scale.setCurrentIndex(s.scale.findData(150))
    s.frost.setValue(23)
    s.rate.setEditText("1.5M")
    s.save.click()
    wait_for(lambda: not s.saving)
    assert w.pages.currentWidget() is s
    assert not s.save.isEnabled() and not s.discard.isEnabled()
    assert s.confirmation.isVisible() and s.confirmation.text() == "Saved"
    assert s._dismiss.isActive()
    assert w.downloads._mode() is DownloadMode.AUDIO_ORIGINAL
    assert w.downloads.folder.text() == str(tmp_path / "Music")
    assert Appearance.read(w.prefs) == w.appearance == Appearance(frost=23, scale=150)
    data = json.loads(w.controller.config_file.read_text())
    assert (data["other"], data["ui_scale"], data["rate_limit"]) == (123, "175", "1.5M")
    assert data["default_mode"] == "audio_original"
    assert "frost" not in data


def test_preferences_track_edits_reversions_and_unlimited(window):
    s = window.settings
    window.rail.settings.click()
    for combo in (s.mode, s.audio, s.subtitles, s.quality, s.container, s.sponsor, s.browser):
        initial = combo.currentIndex()
        combo.setCurrentIndex(0 if initial else 1)
        assert s.save.isEnabled() and s.discard.isEnabled()
        combo.setCurrentIndex(initial)
        assert not s.save.isEnabled() and not s.discard.isEnabled()
    for field in (s.video, s.music, s.file):
        initial = field.text()
        field.setText(initial + "edited")
        assert s.save.isEnabled() and s.discard.isEnabled()
        field.setText(initial)
        assert not s.save.isEnabled() and not s.discard.isEnabled()
    s.frost.setValue(12)
    assert s.save.isEnabled() and s.discard.isEnabled()
    s.discard.click()
    s.rate.setEditText("250K")
    s.save.click()
    wait_for(lambda: not s.saving)
    assert window.controller.settings.rate_limit == "250K"
    s.rate.setCurrentIndex(0)
    assert s.save.isEnabled() and not s.confirmation.isVisible()
    s.save.click()
    wait_for(lambda: not s.saving)
    assert window.controller.settings.rate_limit == ""
    assert window.pages.currentWidget() is s and not s.save.isEnabled()


@pytest.mark.parametrize(("legacy", "expected"), [("subtle", 25), ("balanced", 65), ("deep", 100)])
def test_frost_ini_migration(tmp_path, legacy, expected):
    path = tmp_path / "frost.ini"
    path.write_text(f"[General]\nidentity=frosted-amber\nglass={legacy}\nscale=125\naudio_format=audio_original\n")
    prefs = QSettings(str(path), QSettings.Format.IniFormat)
    assert Appearance.read(prefs) == Appearance(frost=expected, scale=125)
    prefs.sync()
    assert f"frost={expected}" in path.read_text() and "glass=" not in path.read_text()
    assert "identity=quartz-glass" in path.read_text()
    assert prefs.value("audio_format") == "audio_original"
    for value, level in (("invalid", 65), ("-8", 0), ("130", 100), ("0", 0)):
        prefs.setValue("frost", value)
        assert Appearance.read(prefs).frost == level


def test_drag_frost_is_live_cached_and_waits_for_save(window, app):
    w = window
    w.rail.settings.click()
    w.resize(1180, 740)
    app.processEvents()
    slider = w.settings.frost
    assert slider.isVisible() and slider.value() == w.appearance.frost == 65
    assert (slider.minimum(), slider.maximum()) == (0, 100)
    initial = w.canvas.grab().toImage()
    keys = (w.canvas._matte.cacheKey(), w.canvas._glass.cacheKey(), grain_tile().cacheKey())
    left, span = slider._track()
    y = slider.height() // 2
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(left, y))
    assert w.appearance.frost == slider.value() == 0
    QTest.mouseMove(slider, QPoint(left + span // 2, y))
    assert 49 <= w.appearance.frost <= 51
    assert w.saved.frost == Appearance.read(w.prefs).frost == 65
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(left + span, y))
    assert w.appearance.frost == 100 and w.saved.frost == Appearance.read(w.prefs).frost == 65
    assert w.canvas.grab().toImage() != initial
    assert (w.canvas._matte.cacheKey(), w.canvas._glass.cacheKey(), grain_tile().cacheKey()) == keys
    QTest.keyClick(slider, Qt.Key.Key_Home)
    assert w.appearance.frost == 0 and Appearance.read(w.prefs).frost == 65
    QTest.keyClick(slider, Qt.Key.Key_Right)
    assert w.appearance.frost == 1 and not slider.findChildren(QTimer)


def test_quartz_workspace_and_responsive_settings(window, app):
    w, page = window, window.settings
    w.resize(1150, 700)
    w.rail.settings.click()
    app.processEvents()
    assert w.appearance.colors.label == "Smoked Quartz Glass"
    assert page.frost.isVisible() and page.frost.accent == w.appearance.colors.button
    assert w.canvas.shell.geometry() == w.canvas.rect()
    assert not w.findChild(QObject, "switcher")
    w.resize(w.minimumSize())
    app.processEvents()
    assert page.scale.geometry().right() < page.frost_label.x() < page.frost.x()
    assert page.frost.parentWidget().rect().contains(page.frost.geometry())
    page.frost.setValue(12)
    page.discard.click()
    assert w.saved.frost == w.appearance.frost == page.frost.value() == 65


def test_check_output_needs_no_console(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "sys", SimpleNamespace(stdout=None, stderr=None))
    report = tmp_path / "check.json"
    for success in (True, False):
        data = {"platform": "windows", "ok": success}
        assert entry._report(data, report) == int(not success)
        assert json.loads(report.read_text()) == data
    assert entry._report({"ok": True}, tmp_path / "missing" / "check.json") == 1


@pytest.mark.parametrize("platform,reported,cpu", [
    ("linux", "x86_64", "x64"), ("linux", "aarch64", "arm64"),
    ("win32", "AMD64", "x64"), ("win32", "ARM64", "arm64"),
])
def test_native_architecture_and_mismatched_tools(tmp_path, monkeypatch, platform, reported, cpu):
    monkeypatch.setattr(build, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(build.platform, "machine", lambda: reported)
    system = "windows" if platform == "win32" else "linux"
    target = build.target_name()
    assert target == f"{system}-{cpu}"
    exe = tmp_path / "tool"
    data = bytearray(256)
    if system == "linux":
        data[:6] = b"\x7fELF\x02\x01"
        data[18:20] = (62 if cpu == "x64" else 183).to_bytes(2, "little")
    else:
        data[:2], data[60], data[128:132], data[152:154] = b"MZ", 128, b"PE\0\0", b"\x0b\x02"
        data[132:134] = (0x8664 if cpu == "x64" else 0xAA64).to_bytes(2, "little")
        data[220] = 3
    exe.write_bytes(data)
    build.check_binary(exe, target)
    with pytest.raises(RuntimeError, match="tool"):
        build.check_binary(exe, system + ("-arm64" if cpu == "x64" else "-x64"))


def test_windows_gui_subsystem_required(tmp_path):
    exe = tmp_path / "Downlow-Frost.exe"
    data = bytearray(256)
    data[:2], data[60], data[128:132], data[152:154] = b"MZ", 128, b"PE\0\0", b"\x0b\x02"
    data[132:134] = (0x8664).to_bytes(2, "little")
    data[128 + 24 + 68] = 3
    exe.write_bytes(data)
    with pytest.raises(RuntimeError, match="GUI subsystem"):
        build.check_binary(exe, "windows-x64", gui=True)
    data[128 + 24 + 68] = 2
    exe.write_bytes(data)
    build.check_binary(exe, "windows-x64", gui=True)


def test_linux_build_checks_both_native_backends(tmp_path, monkeypatch):
    plugins = tmp_path / "_internal" / "platforms"
    plugins.mkdir(parents=True)
    for name in ("libqxcb.so", "libqwayland.so"):
        (plugins / name).touch()
    run = Mock(return_value=SimpleNamespace(stdout="libQt6Core.so.6 => /path/to/libQt6Core.so.6"))
    monkeypatch.setattr(build, "_run", run)
    build.check_linux_plugins(tmp_path)
    assert run.call_count == 2
    run.return_value.stdout = "libxcb-cursor.so.0 => not found"
    with pytest.raises(RuntimeError, match="libxcb-cursor"):
        build.check_linux_plugins(tmp_path)


@pytest.mark.parametrize("system", ["win32", "linux"])
def test_freeze_uses_native_bootloader(system, tmp_path, monkeypatch):
    monkeypatch.setattr(build, "sys", SimpleNamespace(platform=system, executable="python", base_prefix=tmp_path))
    monkeypatch.setattr(build, "_windows_icon", Mock())
    run = Mock()
    monkeypatch.setattr(build, "_run", run)
    (tmp_path / build.NAME).mkdir()
    build.freeze(tmp_path)
    args = run.call_args.args[0]
    assert ("--windowed" in args) == (system == "win32")
    assert "--hide-console" not in args


def test_frost_engine_does_not_change_cli_defaults(monkeypatch):
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32"))
    tools = ToolSet("yt-dlp", "ffmpeg")
    frost = native.create_engine(tools)
    assert frost.download_runner is native.run_staged_download
    assert frost.inspection_options == ("--ignore-config", "--file-access-retries", "10")
    assert DownloadEngine(tools).download_runner is None
    assert DownloadEngine(tools).inspection_options == ()


def test_fragment_concurrency_only_when_unlimited(tmp_path):
    tools = ToolSet("yt-dlp", "ffmpeg")
    for rate in ("", "250K"):
        request = DownloadRequest(("https://example.org/clip",), tmp_path, rate_limit=rate)
        base = download_command(request, tools, [])
        args, _ = native.staged_command(base, tmp_path / "stage")
        assert ("--limit-rate" in args) == bool(rate)
        assert ("--concurrent-fragments" in args) == (not rate)
        flag = "--limit-rate" if rate else "--concurrent-fragments"
        assert args[args.index(flag) + 1] == (rate or "4")
        assert any(arg.startswith("download:__FROST__") for arg in args)
    for explicit in (["-N", "2"], ["-N6"], ["--concurrent-fragments=3"], ["--concurrent-fragments", "5"],
                     ["-r", "1M"], ["--limit-rate=1M"]):
        args, _ = native.staged_command(["yt-dlp", *explicit, "-o", str(tmp_path / "a")], tmp_path)
        assert args.count("--concurrent-fragments") == explicit.count("--concurrent-fragments")


def test_watch_later_failure_and_partial_file_count(window, tmp_path, monkeypatch):
    req = DownloadRequest(("https://www.youtube.com/playlist?list=WL",), tmp_path, playlist=True)

    def run(cmd, *, job_id, emit, **kwargs):
        if job_id == "some":
            emit(FileEvent(job_id, tmp_path / "done.mp4"))
        return 1, "ERROR: This playlist does not exist."

    monkeypatch.setattr("downlow.engine.run_download", run)
    controller = window.controller
    queue = window.downloads.queue
    for key, state in (("empty", "Failed"), ("some", "Partial")):
        controller.jobs[key] = Job(key, req)
        DownloadEngine(controller.tools).download(req, job_id=key, emit=controller._on_event)
        text = queue.rows[key].telemetry.accessibleName()
        assert state in text and "sign-in" in text.lower()
        assert ("1 file saved" in text) == (key == "some")
    assert queue.summary.text() == "2 TASKS · 1 PARTIAL · 1 FAILED"


def test_windows_paths_retries_and_relative_playlist_template(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    stage = native.staging_root() / "job"
    assert stage == tmp_path / "Downlow-Frost" / "staging" / "job"
    output = tmp_path / "My Videos"
    template = Path("%(playlist_title)s") / "%(playlist_index)02d - %(title).150B.%(ext)s"
    original = ["yt-dlp", "--yes-playlist", "-o", str(output / template), "https://example.org/list"]
    cmd, home = native.staged_command(original, stage)
    assert home == output and original[3] == str(output / template)
    idx = cmd.index("-o")
    assert cmd[idx - 4:idx + 2] == ["-P", f"home:{output}", "-P", f"temp:{stage}", "-o", str(template)]
    assert cmd[1:3] == ["--file-access-retries", "10"]
    assert native._file_retries(cmd) == cmd
    assert native._file_retries(["yt-dlp", "--file-access-retries=4"]) == ["yt-dlp", "--file-access-retries=4"]


@pytest.mark.parametrize("outcome", ["cancel", "failed", "finished", "playlist-cancel"])
def test_staged_engine_cleanup_and_final_paths(tmp_path, monkeypatch, outcome):
    cache, output = tmp_path / "staging", tmp_path / "Videos"
    monkeypatch.setattr(native, "staging_root", lambda: cache)
    playlist = outcome == "playlist-cancel"
    relative = Path("Set/01 - Clip.mkv" if playlist else "Clip.mkv")
    final = output / relative
    events = []

    def process(cmd, *, cancel, on_line):
        paths = dict(cmd[i + 1].split(":", 1) for i, arg in enumerate(cmd) if arg == "-P")
        stage = Path(paths["temp"])
        assert stage.parent == cache and Path(paths["home"]) == output
        assert not Path(cmd[cmd.index("-o") + 1]).is_absolute()
        assert paths["subtitle"] == paths["thumbnail"] == str(stage)
        for suffix in (".part", ".f137.mp4", ".webm", ".vtt", ".webp", ".temp.mkv"):
            (stage / ("active" + suffix)).touch()
        stale = cache / "abandoned"
        stale.mkdir()
        (stale / "old.part").touch()
        native.sweep_staging()
        assert not stale.exists() and (stage / "active.part").exists()
        assert not list(output.iterdir())
        if outcome in ("finished", "playlist-cancel"):
            final.parent.mkdir(exist_ok=True)
            final.write_bytes(b"complete")
            # yt-dlp still reports the old filepath after moving the file.
            on_line("__DOWNLOW__postprocess|finished|MoveFiles|" + json.dumps(str(stage / relative)), False)
        if "cancel" in outcome:
            cancel.set()
            raise Cancelled
        return SimpleNamespace(returncode=int(outcome == "failed"), stderr="")

    monkeypatch.setattr(native.runner, "run_process", process)
    request = DownloadRequest(("https://example.org/media",), output, playlist=playlist)
    engine = native.create_engine(ToolSet("yt-dlp", "ffmpeg"))
    result = engine.download(request, emit=events.append, cancel=Event())
    status = {"finished": DownloadStatus.SUCCESS, "failed": DownloadStatus.FAILED}
    assert result.status is status.get(outcome, DownloadStatus.CANCELLED)
    assert not list(cache.iterdir())
    expected = (final,) if outcome in ("finished", "playlist-cancel") else ()
    assert result.output_files == expected == tuple(e.path for e in events if isinstance(e, FileEvent))
    assert tuple(p for p in output.rglob("*") if p.is_file()) == expected


def test_protected_handoff_and_interrupted_cross_volume_copy(tmp_path, monkeypatch):
    source = tmp_path / "staged.mkv"
    source.write_bytes(b"complete")
    target = tmp_path / "media" / "final.mkv"
    target.parent.mkdir()
    target.write_bytes(b"earlier item")
    assert native._needs_handoff(target.parent, tmp_path)
    native._publish(source, target, None)
    assert target.read_bytes() == b"earlier item"
    monkeypatch.setattr(native.os, "link", Mock(side_effect=OSError("another drive")))
    fresh = target.with_name("new.mkv")
    token = Mock()
    token.is_set.side_effect = [False, True]
    with pytest.raises(Cancelled):
        native._publish(source, fresh, token)
    assert not fresh.exists()
    native._publish(source, fresh, None)
    assert fresh.read_bytes() == b"complete" and not source.exists()


def test_cleanup_retries_transient_locks(tmp_path, monkeypatch):
    stage = tmp_path / "staging"
    stage.mkdir()
    delete = native.shutil.rmtree
    attempts = []

    def remove(path):
        attempts.append(path)
        if len(attempts) < 5:
            raise PermissionError("file still held")
        delete(path)

    monkeypatch.setattr(native.shutil, "rmtree", remove)
    monkeypatch.setattr(native, "sleep", lambda delay: None)
    native._remove_stage(stage)
    assert attempts == [stage] * 5 and not stage.exists()


def drop_links(field, urls):
    data = QMimeData()
    data.setUrls(urls)
    args = (Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    for event in (QDragEnterEvent(QPointF(4, 4), *args), QDropEvent(QPointF(4, 4), *args)):
        QApplication.sendEvent(field, event)
        assert event.isAccepted()


@pytest.mark.parametrize("entry_method", ["file", "paste", "drop"])
def test_batches_are_serial_independent_rows(window, tmp_path, monkeypatch, entry_method):
    d, controller = window.downloads, window.controller
    controller.engine = native.create_engine(controller.tools)
    root, out = tmp_path / "stage", tmp_path / "output"
    urls = [f"https://example.org/{key}" for key in ("first", "missing", "third")]
    calls, stages = [], []
    monkeypatch.setattr(native, "staging_root", lambda: root)

    def run(args, *, cancel, on_line):
        paths = dict(args[i + 1].split(":", 1) for i, arg in enumerate(args) if arg == "-P")
        stage = Path(paths["temp"])
        assert [p for p in root.iterdir() if p.is_dir()] == [stage]
        assert "--no-playlist" in args and "--no-abort-on-error" not in args
        stages.append(stage)
        url = args[-1]
        calls.append(url)
        (stage / "download.part").touch()
        if url == urls[1] and calls.count(url) == 1:
            return SimpleNamespace(returncode=1, stderr="ERROR: Video unavailable")
        path = Path(paths["home"]) / (url.split("/")[-1] + ".mp4")
        path.write_bytes(b"finished")
        on_line("__DOWNLOW__postprocess|finished|MoveFiles|" + json.dumps(str(path)), False)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(native.runner, "run_process", run)
    d.folder.setText(str(out))
    d.quality.setCurrentIndex(d.quality.findData(720))
    lines = "\r\n".join(["# ignore https://example.org/comment", "", *[f"  {u}  " for u in urls]])
    if entry_method == "file":
        batch = tmp_path / "Batch with spaces.txt"
        batch.write_text(lines, encoding="utf-8", newline="")
        drop_links(d.source, [QUrl.fromLocalFile(str(batch))])
    elif entry_method == "paste":
        clipboard = SimpleNamespace(text=lambda: lines)
        monkeypatch.setattr("downlow_frost.downloads.QGuiApplication", SimpleNamespace(clipboard=lambda: clipboard))
        d.source.paste.click()
    else:
        drop_links(d.source, [QUrl(url) for url in urls])
    wait_for(lambda: d.hint.text() == "3 links detected")
    d.download.click()
    wait_for(lambda: len(d.queue.rows) == 3 and not controller.busy)
    rows = list(d.queue.rows.values())
    assert calls == urls and len(set(stages)) == 3
    assert [r.job.request.targets for r in rows] == [(url,) for url in urls]
    assert all(r.job.request.destination == out and r.job.request.quality == 720 for r in rows)
    assert [r.job.state for r in rows] == [JobState.COMPLETED, JobState.FAILED, JobState.COMPLETED]
    assert d.queue.summary.text() == "3 TASKS · 2 COMPLETED · 1 FAILED"
    assert sorted(p.name for p in out.iterdir()) == ["first.mp4", "third.mp4"]
    assert not list(root.iterdir())
    first, failed, last = rows
    previous = first.job, last.job
    failed.retry.click()
    wait_for(lambda: not controller.busy)
    assert calls == [*urls, urls[1]]
    assert list(d.queue.rows.values()) == rows and list(controller.jobs.values()) == [r.job for r in rows]
    assert first.job is previous[0] and last.job is previous[1]
    assert all(r.job.state is JobState.COMPLETED and r.meter.percent == 100 for r in rows)
    assert sorted(p.name for p in out.iterdir()) == ["first.mp4", "missing.mp4", "third.mp4"]
    assert not list(root.iterdir())


@pytest.mark.parametrize("unreadable", [False, True])
def test_empty_or_unreadable_batch_notifies_without_queuing(window, tmp_path, unreadable):
    d = window.downloads
    batch = tmp_path / "empty.txt"
    batch.write_bytes(b"\xff\xfe" if unreadable else b"# https://example.org/comment\n\n invalid\nhttps://\n")
    drop_links(d.source, [QUrl.fromLocalFile(str(batch))])
    d.download.click()
    wait_for(window.toast.isVisible)
    expected = "Could not read" if unreadable else "no valid HTTP"
    assert expected in window.toast.message.text()
    assert not d.queue.rows and not window.controller.jobs


@pytest.mark.parametrize("count", [1, 2])
def test_each_playlist_stays_in_one_row(window, count):
    d = window.downloads
    urls = [f"https://www.youtube.com/playlist?list=PL{i}" for i in range(count)]
    d.source.setText(" ".join(urls))
    d.playlist.setChecked(True)
    d.download.click()
    wait_for(lambda: len(d.queue.rows) == count and not window.controller.busy)
    requests = [row.job.request for row in d.queue.rows.values()]
    assert [request.targets for request in requests] == [(url,) for url in urls]
    assert all(request.playlist for request in requests)
    assert window.controller.engine.download.call_count == count


def test_quick_subtitles_apply_to_direct_download(window):
    d, controller = window.downloads, window.controller
    assert d.subtitles.isEnabled() and not d.reset.isEnabled()
    assert [d.subtitles.itemText(i) for i in range(d.subtitles.count())] == [
        "Off", "English (Auto fallback)", "English (Manual / SDH)", "English (Auto-generated)",
    ]
    for preset in ("en_manual", "en_auto", "off", "en_auto_fallback"):
        d.subtitles.setCurrentIndex(d.subtitles.findData(preset))
        assert d.reset.isEnabled() == (preset != "en_auto_fallback")
        d.source.setText("https://example.org/direct")
        d.download.click()
        wait_for(lambda: not controller.busy)
        request = controller.engine.download.call_args.args[0]
        assert request.subtitle_preset == preset and not request.subtitles
    controller.engine.inspect.assert_not_called()


def test_fetch_exact_track_and_mode_switch(window, tmp_path):
    d, controller = window.downloads, window.controller
    tracks = (SubtitleTrack("fr", name="French"), SubtitleTrack("en-US", name="English SDH"),
              SubtitleTrack("ja", True, "Japanese"), SubtitleTrack("en", True, "English"))
    release = Event()

    @contextmanager
    def inspect(url, *, cookies, **kwargs):
        assert release.wait(4)
        metadata = VideoMetadata((Resolution(720, None, None),), title="A & B", subtitle_tracks=tracks)
        yield Inspection(url, cookies, metadata, tmp_path / "meta.json")

    controller.engine.inspect.side_effect = inspect
    d.source.setText("https://example.org/a https://example.org/b")
    assert not d.fetch.isEnabled()
    d.source.setText("https://example.org/a")
    assert d.fetch.isEnabled() and d.subtitles.isEnabled()
    d.quality.setCurrentIndex(d.quality.findData(720))
    d.fetch.click()
    assert d.subtitles.isEnabled()
    d.subtitles.setCurrentIndex(d.subtitles.findData("en_auto"))
    release.set()
    wait_for(lambda: not controller.busy)
    assert not d.queue.rows and not d.source.scan.isActive()
    assert d.subtitles.isEnabled() and d.subtitles.currentData() == tracks[3]
    assert [d.subtitles.itemData(i) for i in range(d.subtitles.count())] == [None, *tracks]
    assert d.quality.currentData() == 720 and d.reset.isEnabled()
    d.reset.click()
    assert d.subtitles.currentData() == tracks[1] and not d.reset.isEnabled()
    assert d.quality.count() == 2 and d.quality.currentData() is None
    d.subtitles.setCurrentIndex(3)
    d.sponsor.setCurrentIndex(d.sponsor.findData(SponsorBlock.MARK.value))
    d.mode.items["audio"].click()
    assert not d.subtitles.isEnabled() and d.sponsor.currentData() == "none"
    d.mode.items["video"].click()
    d.quality.setCurrentIndex(1)
    d.download.click()
    wait_for(lambda: not controller.busy)
    request = controller.engine.download.call_args.args[0]
    assert request.subtitles == (tracks[2],) and request.quality == 720
    assert next(iter(d.queue.rows.values())).title.text() == "A & B"
    assert d.subtitles.isEnabled() and not d.fetch.isEnabled()
    assert d.subtitles.currentData() == "en_auto_fallback"


def test_folder_typing_survives_background_save_and_reset(window, tmp_path):
    d, s = window.downloads, window.settings
    folder = d.folder
    QTest.mouseClick(folder, Qt.MouseButton.LeftButton)
    folder.selectAll()
    QTest.keyClicks(folder, "session")
    assert d.reset.isEnabled()
    QTest.mouseClick(window.rail.settings, Qt.MouseButton.LeftButton)
    s.video.setText(str(tmp_path / "New"))
    s.save.click()
    wait_for(lambda: not s.saving)
    assert folder.text() == "session" and folder.isEnabled() and not folder.isReadOnly()
    window.rail.downloads.click()
    QTest.mouseClick(folder, Qt.MouseButton.LeftButton)
    QTest.keyClicks(folder, "-edited")
    assert folder.hasFocus() and "-edited" in folder.text()

    # Navigate back before the queued save result is delivered.
    window.rail.settings.click()
    s.video.setText(str(tmp_path / "Saved"))
    s.save.click()
    window.rail.downloads.click()
    folder.setFocus()
    folder.selectAll()
    QApplication.clipboard().setText("pasted path")
    folder.paste()
    wait_for(lambda: not s.saving)
    assert folder.hasFocus() and folder.text() == "pasted path"
    QTest.keyClicks(folder, " more")
    d.source.setText("https://example.org/override")
    d.download.click()
    wait_for(lambda: not window.controller.busy)
    request = window.controller.engine.download.call_args.args[0]
    assert str(request.destination) == "pasted path more"
    d.reset.click()
    assert folder.text() == str(tmp_path / "Saved") and not d.reset.isEnabled()
    assert str(request.destination) == "pasted path more"


def test_reset_restores_all_saved_values_without_writing_config(window, tmp_path):
    d, s, controller = window.downloads, window.settings, window.controller
    window.rail.settings.click()
    s.video.setText(str(tmp_path / "Movies"))
    s.music.setText(str(tmp_path / "Audio"))
    s.audio.setCurrentIndex(1)
    s.quality.setCurrentIndex(s.quality.findData(720))
    s.sponsor.setCurrentIndex(s.sponsor.findData(SponsorBlock.SKIP.value))
    s.save.click()
    wait_for(lambda: not s.saving)
    window.rail.downloads.click()
    before = controller.config_file.read_bytes()
    assert not d.reset.isEnabled()
    d.source.setText("https://example.org/a")
    d.quality.setCurrentIndex(0)
    assert d.reset.isEnabled()
    d.subtitles.setCurrentIndex(0)
    d.playlist.setChecked(True)
    d.sponsor.setCurrentIndex(0)
    d.folder.setText(str(tmp_path / "Session video"))
    d.folder.editingFinished.emit()
    d.mode.items["audio"].click()
    d.audio.setCurrentIndex(0)
    d.folder.setText(str(tmp_path / "Session audio"))
    d.folder.editingFinished.emit()
    d.reset.click()
    assert d._mode() is DownloadMode.VIDEO and not d.playlist.isChecked()
    assert d.audio.currentData() == "audio_original" and d.quality.currentData() == 720
    assert d.subtitles.currentData() == "en_auto_fallback"
    assert d.sponsor.currentData() == SponsorBlock.SKIP.value
    assert d.folder.text() == str(tmp_path / "Movies") and not d.reset.isEnabled()
    assert d.source.text() == "https://example.org/a"
    d.mode.items["audio"].click()
    assert d.folder.text() == str(tmp_path / "Audio") and d.reset.isEnabled()
    assert controller.config_file.read_bytes() == before


def test_monotone_row_from_subtitles_to_completion(window, tmp_path, monkeypatch):
    clock = [0.]
    monkeypatch.setattr("downlow_frost.activity.monotonic", lambda: clock[0])
    controller = window.controller
    controller.jobs["job"] = Job("job", DownloadRequest(("https://example.org/media",), tmp_path))
    reader = ProgressReader("job", controller._on_event, multiple=False)
    row = window.downloads.queue.rows["job"]
    values, widths = [], []

    def capture():
        clock[0] += .1
        values.append(int(row.telemetry.parts[0][0].rstrip("%")))
        widths.append(row.fraction())
        assert values == sorted(values) and widths == sorted(widths)

    def stream(ext, done, estimate, status="downloading", codec="av1"):
        reader.receive(
            f'__FROST__"clip.{ext}"\t"{codec}"\tNA\t__DOWNLOW__download|'
            f'{status}|{done}|NA|{estimate}|2000|5|NA|NA|"Name | with pipes"', False,
        )
        capture()

    for suffix in ("vtt", "srt", "webp", "jpg", "vtt.part"):
        stream(suffix, 80, 80, "finished")
        assert values[-1] == 2 and row.job.progress.downloaded_bytes is None
    stream("f137.mp4", 50, 100)
    stream("f137.mp4", 55, 210)
    assert values[-1] == values[-2]
    reader.receive("__DOWNLOW__download|downloading|60|NA|250|2000|5|1|4", False)
    capture()
    assert values[-1] == values[-2] and row.meter.index is None
    stream("f137.mp4", 210, 210, "finished")
    assert values[-1] == 85
    stream("webm", 1, 100, codec="none")
    assert "Downloading audio" in row.telemetry.accessibleName()
    stream("webm", 100, 100, "finished", "none")
    assert values[-1] == 95
    for name in ("Merger", "EmbedSubtitle", "Metadata", "MoveFiles"):
        reader.receive(f'__DOWNLOW__postprocess|started|{name}|"clip.mkv"', False)
        capture()
    assert values[-1] == 99 and max(values) < 100
    controller._on_event(CompletedEvent("job", DownloadResult(DownloadStatus.SUCCESS, 0)))
    capture()
    assert values[-1] == 100 and widths[-1] == 1


def test_audio_combined_and_playlist_boundaries(window, tmp_path):
    finished = ProgressEvent("id", 50, 50, None, None, None, None, finished=True)
    for video, media, processing in ((False, 90, 90), (True, 85, 95)):
        meter = TransferMeter(video)
        meter.sample(finished, False)
        assert meter.percent == media
        meter.sample(finished, True)
        assert meter.percent == processing
        meter.sample(StreamProgress("id", None, None, None, None, None, None, processor="MoveFiles"), True)
        assert meter.percent == 99
    controller = window.controller
    controller.jobs["p"] = Job("p", DownloadRequest(("https://example.org/list",), tmp_path, playlist=True))
    reader = ProgressReader("p", controller._on_event, multiple=True)
    row = window.downloads.queue.rows["p"]
    reader.receive("__DOWNLOW__download|finished|100|100|NA|NA|NA|1|3", False)
    assert row.meter.percent == 85
    reader.receive("__DOWNLOW__download|downloading|1|100|NA|NA|NA|2|NA", False)
    assert 2 < row.meter.percent < 3 and "Item 2/3" in row.telemetry.accessibleName()
    reader.receive('__DOWNLOW__postprocess|finished|MoveFiles|"done.mp4"', False)
    assert row.meter.percent == 99
    between_items = []
    controller.job_changed.connect(lambda job: between_items.append((row.meter.percent, row.telemetry.accessibleName())))
    reader.receive("__DOWNLOW__download|downloading|2|100|NA|NA|NA|3|3", False)
    assert between_items[0][0] == 2 and "Item 2/" not in between_items[0][1]
    assert "Item 3/3" in row.telemetry.accessibleName() and window.downloads.queue.speed.text() == "IDLE"


def test_animated_row_cancels_retries_and_opens_real_output(window, tmp_path, monkeypatch):
    d, controller = window.downloads, window.controller
    output = tmp_path / "media.mp4"
    output.write_bytes(b"x" * 4096)
    tokens = []

    def run(request, *, emit, job_id, cancel, **kwargs):
        tokens.append(cancel)
        emit(StartedEvent(job_id))
        emit(ProgressEvent(job_id, 42, 100, 1024, 9, None, None, title="Media"))
        if len(tokens) == 1:
            assert cancel.wait(5)
            return DownloadResult(DownloadStatus.CANCELLED, 130)
        return DownloadResult(DownloadStatus.SUCCESS, 0, output_files=(output,))

    controller.engine.download.side_effect = run
    d.source.setText("https://example.org/clip")
    d.download.click()
    row = next(iter(d.queue.rows.values()))
    wait_for(lambda: row.fraction() > .1)
    assert "37%" in row.telemetry.accessibleName() and d.queue.motion.isActive()
    window.rail.settings.click()
    assert not any(t.isActive() for t in d.queue.findChildren(QTimer))
    window.rail.downloads.click()
    second = d.queue.rows[controller.enqueue(row.job.request, title="Later task")]
    second.cancel.click()
    row.cancel.click()
    assert tokens[0].is_set()
    wait_for(lambda: not controller.busy)
    assert row.job.state is JobState.CANCELLED and row.retry.isVisible()
    row.retry.click()
    assert row.fraction() == 0 and not row.job.result and not row.job.progress
    wait_for(lambda: not controller.busy)
    assert list(d.queue.rows.values()) == [row, second] and len(controller.jobs) == 2
    assert d.queue.summary.text() == "2 TASKS · 1 COMPLETED · 1 CANCELLED"
    wait_for(lambda: row.final_size == "4.0 KiB")
    assert not any(t.isActive() for t in d.queue.findChildren(QTimer))
    opened, revealed = [], []
    monkeypatch.setattr(d, "_open", opened.append)
    monkeypatch.setattr(native, "reveal_file", lambda path: revealed.append(path) or True)
    row.open.click()
    wait_for(lambda: opened == [output])
    assert row.cursor().shape() == Qt.CursorShape.PointingHandCursor
    QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=row.open.geometry().center())
    QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
    wait_for(lambda: revealed == [output])
    row.folder.click()
    wait_for(lambda: revealed == [output, output])
    monkeypatch.setattr(native, "reveal_file", lambda path: False)
    row.folder.click()
    wait_for(lambda: opened == [output, tmp_path])
    d.queue.clear.click()
    assert not d.queue.rows and not d.queue.motion.isActive()


def test_windows_explorer_select_quotes_path(monkeypatch):
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32"))
    select_item = Mock(return_value=True)
    monkeypatch.setattr(native, "_select_in_explorer", select_item)
    process = Mock()
    monkeypatch.setattr(native, "QProcess", lambda: process)
    path = Path("C:/Film Library/Set/../One, Two.mp4")
    assert native.reveal_file(path)
    select_item.assert_called_once_with(r"C:\Film Library\One, Two.mp4")
    process.startDetached.assert_not_called()
    select_item.return_value = False
    for response, started in ((True, True), ((True, 10), True), (False, False), ((False, 0), False)):
        process.startDetached.return_value = response
        assert native.reveal_file(path) is started
        process.setNativeArguments.assert_called_with(r'/select,"C:\Film Library\One, Two.mp4"')


def test_missing_media_notice_stays_inside_workspace(window, tmp_path, monkeypatch):
    d, toast = window.downloads, window.toast
    monkeypatch.setattr(d, "_open", Mock())
    monkeypatch.setattr(native, "reveal_file", Mock())
    result = DownloadResult(DownloadStatus.SUCCESS, 0, output_files=(tmp_path / "gone.mkv",))
    d.queue.refresh(Job("gone", DownloadRequest(("https://example.org/video",), tmp_path),
                        JobState.COMPLETED, result=result))
    row = d.queue.rows["gone"]
    window.resize(window.minimumSize())
    QApplication.processEvents()
    for click in (row.open.click, row.folder.click, lambda: QTest.mouseDClick(row, Qt.MouseButton.LeftButton)):
        click()
        wait_for(toast.isVisible)
        assert toast.message.text() == "File no longer exists — it may have been moved or deleted."
        assert toast.parentWidget() is window.pages and window.pages.rect().contains(toast.geometry())
        assert toast.mapTo(window.canvas, QPoint()).x() >= window.canvas.rail.width()
        assert toast.timeout.isActive()
        toast.dismiss.click()
        assert not toast.isVisible()
    native.reveal_file.assert_not_called()
    d._open.assert_not_called()
    d.folder.setText(str(tmp_path / "not-created"))
    d.open_folder.click()
    wait_for(toast.isVisible)
    assert "New folders are created on download." in toast.message.text()


@pytest.mark.parametrize("field", ["sponsor", "quality", "subtitles"])
def test_in_window_list_commits_on_release(window, field):
    combo, folder = getattr(window.downloads, field), window.downloads.folder
    combo.setCurrentIndex(0)
    received = []

    class Recorder(QObject):
        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.FocusIn):
                received.append(event.type())
            return False

    recorder = Recorder(folder)
    folder.installEventFilter(recorder)
    for i in range(2):
        QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
        view = combo.view()
        assert view.isVisible() and view.window() is window
        origin = combo.mapTo(window, combo.rect().topLeft())
        assert view.x() == origin.x() and view.width() == combo.width()
        assert view.y() in (origin.y() + combo.height(), origin.y() - view.height())
        index = combo.model().index(1, 0)
        point = view.visualRect(index).center()
        viewport = view.viewport()
        QTest.mouseMove(viewport, point)
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=point)
        assert view.isVisible() and combo.currentIndex() == i
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=point)
        wait_for(lambda: not view.isVisible())
        assert combo.currentIndex() == 1 and combo.hasFocus()
        assert not folder.hasFocus() and not received
    combo.showPopup()
    QTest.keyClick(combo.view(), Qt.Key.Key_Escape)
    assert not combo.view().isVisible()


def test_cookie_consent_failure_details_and_shutdown(window):
    d, controller = window.downloads, window.controller
    answers = []

    def run(request, *, job_id, retry_browser, emit, **kwargs):
        error = DownloadError(ErrorCode.AUTH_REQUIRED, "Sign-in required")
        answers.append(retry_browser(error))
        emit(DiagnosticEvent(job_id, "Cookie: secret", True))
        return DownloadResult(DownloadStatus.FAILED, 1, error)

    controller.engine.download.side_effect = run
    d.source.setText("https://example.org/test")
    d.download.click()
    wait_for(lambda: window._prompt is not None)
    window._prompt[1].accept()
    wait_for(lambda: not controller.busy)
    assert answers == ["firefox"]
    row = next(iter(d.queue.rows.values()))
    row.details.click()
    details = window.findChild(DetailsDialog)
    report = details.report.toPlainText()
    assert "Sign-in required" in report and "secret" not in report
    details.close()
    row.retry.click()
    wait_for(lambda: window._prompt is not None)
    assert list(d.queue.rows.values()) == [row] and len(controller.jobs) == 1
    assert not row.job.error and not row.job.diagnostics and not row.job.progress
    assert not row.details.isVisible() and row.cancel.isVisible() and row.fraction() == 0
    assert d.queue.summary.text().startswith("1 TASK · ")
    window.close()
    wait_for(lambda: not window.isVisible())
    assert answers[-1] is None and not controller.busy
