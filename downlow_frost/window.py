"""Native application shell and cross-page actions."""
from dataclasses import replace

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QSizePolicy, QStackedWidget

from downlow.config import VALID_BROWSERS, config_path
from downlow.gui.controller import Job, JobState, QueueController
from downlow.gui.dialogs import CookieDialog, DetailsDialog
from downlow.gui.worker import CookiePrompt

from .downloads import Downloads, FORMATS
from .native import set_backdrop
from .settings import Preferences
from .styles import stylesheet
from .theme import Appearance, Backdrop, font
from .widgets import Rail, Toast, box, choices


class FrostWindow(QMainWindow):
    def __init__(self, controller: QueueController):
        super().__init__()
        self.setWindowTitle("Downlow")
        self.controller = controller
        self._prompt = None
        self._closing = False
        self._layout_key = None
        self._material = None
        self.native_backdrop = False
        # Isolate the new presentation from the established desktop profile.
        path = (controller.config_file or config_path()).with_name("frost.ini")
        self.prefs = QSettings(str(path), QSettings.Format.IniFormat)
        self.saved = self.appearance = Appearance.read(self.prefs)
        self.canvas = Backdrop()
        self.setCentralWidget(self.canvas)
        self.outer = box(self.canvas, True)
        self.outer.addWidget(self.canvas.shell, 1)
        shell = box(self.canvas.shell)
        shell.setContentsMargins(1, 1, 1, 1)
        self.rail = Rail(self.canvas.rail)
        shell.addWidget(self.canvas.rail)
        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        shell.addWidget(self.pages, 1)
        audio = self.prefs.value("audio_format", "audio_mp3")
        audio = audio if isinstance(audio, str) and audio in FORMATS else "audio_mp3"
        self.downloads = Downloads(controller, audio)
        self.settings = Preferences(controller, audio, self.appearance)
        self.pages.addWidget(self.downloads)
        self.pages.addWidget(self.settings)
        self.toast = Toast(self.pages)

        self.rail.downloads.clicked.connect(self._downloads)
        self.rail.settings.clicked.connect(self._settings)
        self.settings.zoom_changed.connect(self._preview_scale)
        self.settings.frost.valueChanged.connect(self._preview_frost)
        self.settings.discarded.connect(self._discard)
        self.settings.saved.connect(self._save)
        self.downloads.queue.show_details.connect(self._details)
        for signal in (self.downloads.notice, self.settings.notice, controller.notice):
            signal.connect(self.toast.announce)
        controller.cookie_requested.connect(self._ask_cookies)
        controller.job_changed.connect(self._cancel_prompt)
        controller.idle.connect(self._idle)
        controller.preferences_saved.connect(self._idle)
        controller.tools_ready.connect(self._ready)
        for job in controller.jobs.values():
            self.downloads.queue.refresh(job)

        self.resize(self._preferred_size(self.appearance))
        self._apply(self.appearance)
        self.downloads.source.setFocus()
        if self.controller.engine is not None:
            self._ready()

    def _preferred_size(self, style: Appearance) -> QSize:
        usable = self.screen().availableGeometry().size() - QSize(32, 72)
        target = QSize(1200, 690) * style.zoom
        return target.boundedTo(usable)

    @Slot()
    def _ready(self) -> None:
        self.rail.update_tools(self.controller.tools, self.appearance)
        if self.controller.startup_warnings:
            self.toast.announce(self.controller.startup_warnings[0])
        elif not self.controller.tools.yt_dlp:
            self.toast.announce("yt-dlp is missing. Add it to bin or PATH and restart Downlow.")

    @Slot()
    def _downloads(self) -> None:
        self.rail.downloads.setChecked(True)
        self.pages.setCurrentWidget(self.downloads)

    @Slot()
    def _settings(self) -> None:
        self.pages.setCurrentWidget(self.settings)

    @Slot(int)
    def _preview_frost(self, value: int) -> None:
        # A drag must not repolish the entire widget tree or write settings
        # on every mouse move. Qt coalesces canvas updates before painting.
        if self.settings.saving:
            return
        self.appearance = replace(self.appearance, frost=value)
        self.canvas.appearance = self.appearance
        self.settings.appearance = self.downloads.appearance = self.appearance
        self.downloads.queue.appearance = self.appearance
        self._sync_backdrop()
        self.canvas.update()

    @Slot(int)
    def _preview_scale(self, scale: int) -> None:
        if not self.settings.saving and scale != self.appearance.scale:
            self._apply(replace(self.appearance, scale=scale))

    @Slot()
    def _discard(self) -> None:
        self._apply(self.saved)

    @Slot(str)
    def _save(self, audio: str) -> None:
        self.saved = self.appearance
        self.saved.store(self.prefs)
        self.prefs.setValue("audio_format", audio)
        self.downloads.set_audio_default(audio)

    def _apply(self, appearance: Appearance) -> None:
        self.setUpdatesEnabled(False)
        try:
            # Keep the layout proportions when zooming at the default window
            # size. A manually resized or maximized workspace reflows in place.
            resize = (appearance.scale != self.appearance.scale and not self.isMaximized()
                      and not self.isFullScreen() and self.size() == self._preferred_size(self.appearance))
            center = self.geometry().center()
            self.appearance = self.canvas.appearance = appearance
            self._sync_backdrop()
            QApplication.setFont(font(appearance.px(13)))
            self.setStyleSheet(stylesheet(appearance))
            self.downloads.fit(appearance)
            self.settings.fit(appearance)
            self._layout_key = None
            minimum = QSize(620, 352) * appearance.zoom
            self.setMinimumSize(minimum.expandedTo(QSize(680, 480)).boundedTo(
                self.screen().availableGeometry().size() - QSize(12, 52)
            ))
            if resize:
                self.resize(self._preferred_size(appearance))
                if not QApplication.platformName().startswith("wayland"):
                    bounds = self.screen().availableGeometry()
                    frame = self.frameGeometry()
                    frame.moveCenter(center)
                    self.move(
                        max(bounds.left(), min(frame.left(), bounds.right() - frame.width() + 1)),
                        max(bounds.top(), min(frame.top(), bounds.bottom() - frame.height() + 1)),
                    )
            self._fit()
            tools = self.controller.tools if self.controller.engine is not None else None
            self.rail.update_tools(tools, appearance)
        finally:
            self.setUpdatesEnabled(True)

    def _fit(self) -> None:
        a = self.appearance
        margin = max(0, (self.width() - a.px(1200)) // 2)
        collapsed = self.width() < a.px(948)
        if self._layout_key != (margin, collapsed):
            self._layout_key = (margin, collapsed)
            self.outer.setContentsMargins(margin, 0, margin, 0)
            self.rail.fit(a, collapsed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "toast"):
            self._fit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_backdrop()

    def _sync_backdrop(self) -> None:
        # Avoid DWM calls during a drag except when crossing zero. Never
        # request a transparent native surface on Wayland or X11.
        enabled = bool(self.appearance.frost)
        if self._material != enabled and self.isVisible() and QApplication.platformName() == "windows":
            self._material = enabled
            self.native_backdrop = set_backdrop(int(self.winId()), enabled)

    @Slot(object)
    def _details(self, job: Job) -> None:
        report = DetailsDialog(job, self)
        report.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        report.open()

    @Slot(CookiePrompt)
    def _ask_cookies(self, prompt: CookiePrompt) -> None:
        if self._closing:
            prompt.answer(None)
            return
        dialog = CookieDialog(prompt.error, self)
        original = dialog.browser
        dialog.browser = choices("Browser", {name: name for name in VALID_BROWSERS})
        dialog.layout().replaceWidget(original, dialog.browser)
        original.hide()
        original.deleteLater()
        self._prompt = (prompt.job_id, dialog)

        def answer(result: int) -> None:
            browser = dialog.browser.currentText() if result == QDialog.DialogCode.Accepted else None
            prompt.answer(browser, bool(browser and dialog.remember.isChecked()))
            self._prompt = None
            dialog.deleteLater()

        dialog.finished.connect(answer)
        dialog.show()

    @Slot(Job)
    def _cancel_prompt(self, job: Job) -> None:
        if self._prompt and self._prompt[0] == job.job_id and job.state is JobState.CANCELLING:
            self._prompt[1].reject()

    @Slot()
    def _idle(self) -> None:
        if self._closing:
            QTimer.singleShot(0, self, self.close)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = self.downloads.closing = True
        self.downloads.source.invalidate()
        self.controller.cancel_all()
        if self.controller.busy or self.settings.saving:
            self.setEnabled(False)
            self.toast.announce("Finishing background work…")
            event.ignore()
        else:
            super().closeEvent(event)
