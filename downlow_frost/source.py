"""URL entry, drag and drop, and background parsing of potential list files."""
from PySide6.QtCore import QMimeData, QObject, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtWidgets import QLineEdit

from downlow import TargetKind, classify, parse_targets
from downlow.targets import URL_PATTERN


def compact_links(text: str) -> str:
    """Remove whole-line comments before a single-line edit loses the line breaks."""
    return " ".join(line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))


def _valid_url(text: str) -> bool:
    if not URL_PATTERN.fullmatch(text):
        return False
    url = QUrl(text, QUrl.ParsingMode.StrictMode)
    return url.isValid() and bool(url.host())


class _Reader(QObject):
    resolved = Signal(int, tuple, bool, str)

    def read(self, token: int, raw: str) -> None:
        is_list = raw.strip("\"'").lower().endswith(".txt") and not raw.startswith(("http://", "https://"))
        try:
            urls, path = parse_targets(compact_links(raw))
        except (OSError, ValueError, RuntimeError):
            self.resolved.emit(token, (), True, "Could not read the links file. Check its permissions and encoding.")
        else:
            if is_list and path is None:
                self.resolved.emit(token, (), True, "Could not read the links file. Check the file path.")
                return
            self.resolved.emit(token, tuple(url for url in urls if _valid_url(url)), path is not None, "")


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
        if not _valid_url(text) or classify((text,)) is TargetKind.PLAYLIST:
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
            self._resolved(self._token, (raw,) if _valid_url(raw) else (), False, "")
            return
        reader, token = self._reader, self._token
        QThreadPool.globalInstance().start(lambda: reader.read(token, raw))

    @Slot(int, tuple, bool, str)
    def _resolved(self, token: int, urls: tuple[str, ...], from_file: bool, error: str) -> None:
        if token != self._token:
            return
        if from_file and not urls:
            self._submitting = False
            self.feedback.emit("")
            self.failed.emit(error or "The links file contains no valid HTTP or HTTPS URLs.")
            return
        if from_file or len(urls) > 1:
            self.feedback.emit(f"{len(urls)} {'link' if len(urls) == 1 else 'links'} detected")
        if not self._submitting:
            return
        self._submitting = False
        if not urls:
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
        text = compact_links(data.text())
        return text if text.lower().endswith(".txt") or all(URL_PATTERN.fullmatch(s) for s in text.split()) else ""

    def dragEnterEvent(self, event) -> None:
        if self._drop_text(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            text = QGuiApplication.clipboard().text()
            if "\n" in text or "\r" in text:
                self.insert(compact_links(text))
                return
        super().keyPressEvent(event)

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        text = self._drop_text(event.mimeData())
        if text:
            self.setText(text)
            event.acceptProposedAction()
        else:
            event.ignore()
