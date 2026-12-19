"""URL entry, drag and drop, and background parsing of potential list files."""
from PySide6.QtCore import QMimeData, QObject, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtWidgets import QLineEdit

from downlow import TargetKind, classify, parse_targets
from downlow.targets import URL_PATTERN


class _Reader(QObject):
    resolved = Signal(int, tuple, bool, str)

    def read(self, token: int, raw: str) -> None:
        try:
            urls, path = parse_targets(raw)
        except (OSError, ValueError, RuntimeError) as exc:
            self.resolved.emit(token, (), False, str(exc))
        else:
            self.resolved.emit(token, urls, path is not None, "")


class SourceInput(QLineEdit):
    feedback = Signal(str)
    failed = Signal(str)
    submitted = Signal(tuple)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self._token = 0
        self._submitting = False
        self._reader = _Reader()
        self._reader.resolved.connect(self._resolved, Qt.ConnectionType.QueuedConnection)
        self._preview = QTimer(self)
        self._preview.setSingleShot(True)
        self._preview.setInterval(200)
        self._preview.timeout.connect(self._read)
        self.textChanged.connect(self._changed)

    def invalidate(self) -> None:
        self._preview.stop()
        self._token += 1

    def cancel_submission(self) -> None:
        # A pending read can still populate the count after an options change.
        self._submitting = False

    def video_url(self) -> str | None:
        """Only direct HTTP(S) links can be fetched. Never probe a path while typing."""
        text = self.text().strip()
        if not URL_PATTERN.fullmatch(text):
            return None
        url = QUrl(text, QUrl.ParsingMode.StrictMode)
        if not url.isValid() or not url.host() or classify((text,)) is TargetKind.PLAYLIST:
            return None
        return text

    @Slot(str)
    def _changed(self, raw: str) -> None:
        self.invalidate()
        self.feedback.emit("")
        if raw.strip() and not URL_PATTERN.fullmatch(raw.strip()):
            self._preview.start()

    def submit(self) -> None:
        self._read(submit=True)

    def _read(self, submit: bool = False) -> None:
        # Re-read on submit. A links file can change after preview.
        self.invalidate()
        self._submitting = submit
        raw = self.text().strip()
        if not raw or URL_PATTERN.fullmatch(raw):
            self._resolved(self._token, parse_targets(raw)[0], False, "")
            return
        reader, token = self._reader, self._token
        QThreadPool.globalInstance().start(lambda: reader.read(token, raw))

    @Slot(int, tuple, bool, str)
    def _resolved(self, token: int, urls: tuple[str, ...], from_file: bool, error: str) -> None:
        if token != self._token:
            return
        if from_file or len(urls) > 1:
            self.feedback.emit(f"{len(urls)} {'link' if len(urls) == 1 else 'links'} detected")
        if not self._submitting:
            return
        self._submitting = False
        if error:
            self.failed.emit(f"Could not read the links file. {error}")
        elif not urls:
            self.failed.emit("Enter a valid HTTP or HTTPS URL, or choose a file containing links.")
            self.setFocus()
        else:
            self.submitted.emit(urls)

    @staticmethod
    def _drop_text(data: QMimeData) -> str:
        if data.hasUrls():
            urls = data.urls()
            if len(urls) == 1 and urls[0].isLocalFile():
                path = urls[0].toLocalFile()
                return path if path.lower().endswith(".txt") else ""
            if all(url.scheme() in ("http", "https") for url in urls):
                return " ".join(url.toString(QUrl.ComponentFormattingOption.FullyEncoded) for url in urls)
            return ""
        text = " ".join(data.text().strip().splitlines())
        return text if text.lower().endswith(".txt") or all(URL_PATTERN.fullmatch(s) for s in text.split()) else ""

    def dragEnterEvent(self, event) -> None:
        if self._drop_text(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        text = self._drop_text(event.mimeData())
        if text:
            self.setText(text)
            event.acceptProposedAction()
        else:
            event.ignore()
