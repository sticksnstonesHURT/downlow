"""Frost-only stream metadata and per-item progress, upstream of Qt painting."""
from dataclasses import dataclass

from downlow import FileEvent, ProgressEvent, Stage, StageEvent
from downlow.events import EventSink
from downlow.progress import parse_line


# Prefix the shared record with tab-separated fields. JSON escaping keeps a
# filename containing tabs, quotes or pipes from changing the record layout.
_HEADER = "__FROST__"
_FIELDS = "%(progress.filename)j\t%(info.vcodec)j\t%(info.n_entries)s\t"
_POST = "__DOWNLOW__postprocess|"
_SUBS = {"vtt", "srt", "ass", "ssa", "lrc", "ttml", "srv1", "srv2", "srv3", "json3", "smi"}
_IMAGES = {"jpg", "jpeg", "webp", "png", "avif", "gif", "bmp"}


def extend_progress_template(args: list[str]) -> None:
    for i, arg in enumerate(args):
        if arg.startswith("download:__DOWNLOW__"):
            args[i] = "download:" + _HEADER + _FIELDS + arg.removeprefix("download:")
            break


@dataclass(frozen=True, slots=True)
class StreamProgress(ProgressEvent):
    stream: str = "media"
    processor: str = ""


class ProgressReader:
    """Preserve the shared event protocol and tag streams before Qt coalesces them."""

    def __init__(self, job_id: str, emit: EventSink, *, multiple: bool):
        self.job_id, self.emit, self.multiple = job_id, emit, multiple
        self.index = self.count = None
        self.media = self.moved = self.post = False
        self.emit(StageEvent(job_id, Stage.DOWNLOADING))

    def receive(self, line: str, stderr: bool) -> None:
        filename = codec = count = ""
        if line.startswith(_HEADER):
            fields = line[len(_HEADER):].split("\t", 3)
            if len(fields) != 4:
                return
            filename, codec, count, line = fields
        event = parse_line(self.job_id, line, stderr)
        if isinstance(event, ProgressEvent):
            # A single URL can carry playlist metadata, even under --no-playlist.
            index = event.playlist_index if self.multiple else None
            if self.multiple and not index:
                index = (self.index or 1) + int(self.moved)
            if index != self.index or self.moved:
                self.media = self.moved = False
                self.index = index
            self.count = event.playlist_count or (int(count) if count.isdecimal() and len(count) < 10 else self.count)
            if self.post:
                self.post = False
                self.emit(StageEvent(self.job_id, Stage.DOWNLOADING))
            suffix = filename.rstrip('"').removesuffix(".part").rsplit(".", 1)[-1].lower()
            if suffix in _SUBS or suffix in _IMAGES:
                if not self.media:
                    self.emit(StreamProgress(
                        self.job_id, None, None, None, None, index, self.count,
                        stream="subtitles" if suffix in _SUBS else "preparing",
                    ))
                return
            self.media = True
            self.emit(StreamProgress(
                event.job_id, event.downloaded_bytes, event.total_bytes, event.speed_bps, event.eta_seconds,
                index, self.count, event.finished, event.estimated, event.title,
                stream="audio" if codec.strip('"') == "none" else "media",
            ))
        elif line.startswith(_POST):
            status, _, rest = line[len(_POST):].partition("|")
            processor = rest.partition("|")[0]
            # SponsorBlock and thumbnail conversion can run before media starts.
            if not self.media and processor not in ("Merger", "ExtractAudio", "MoveFiles"):
                return
            if not self.post:
                self.post = True
                self.emit(StageEvent(self.job_id, Stage.POSTPROCESSING))
            self.emit(StreamProgress(
                self.job_id, None, None, None, None, self.index, self.count,
                finished=status == "finished", processor=processor,
            ))
            if isinstance(event, FileEvent):
                self.moved = True
                self.emit(event)
        elif event is not None:
            self.emit(event)


class TransferMeter:
    """One forward-only 0–100 scale per item, independent of stream byte totals."""

    def __init__(self, video: bool):
        self.video = video
        self.index = None
        self.percent = 0.
        self.label = "Preparing…"
        self._first_done = self._audio = False
        self._last = None

    def sample(self, progress: ProgressEvent | None, processing: bool) -> None:
        if progress and progress.playlist_index and progress.playlist_index != self.index:
            if self.index is not None:
                self.percent = 0.
                self._first_done = self._audio = False
            self.index = progress.playlist_index
        if processing:
            processor = getattr(progress, "processor", "")
            if processor == "MoveFiles":
                value, self.label = 99, "Finalizing…"
            elif processor in ("", "Merger", "ExtractAudio"):
                value = 95 if self.video else 90
                self.label = "Merging…" if self.video else "Converting…"
                if processor and progress.finished:
                    value = 96 if self.video else 98
            else:
                value = {"EmbedSubtitle": 96, "Metadata": 97, "EmbedThumbnail": 98}.get(processor, 96)
                self.label = "Processing…"
        elif not progress or getattr(progress, "stream", "") in ("preparing", "subtitles"):
            value = 2
            self.label = "Subtitles…" if getattr(progress, "stream", "") == "subtitles" else "Preparing…"
        elif progress is self._last:
            return
        else:
            self._last = progress
            self._audio |= not self.video or self._first_done or getattr(progress, "stream", "") == "audio"
            self.label = "Downloading audio" if self._audio else "Downloading video"
            start, end = (2, 90) if not self.video else (85, 95) if self._audio else (2, 85)
            fraction = (progress.downloaded_bytes or 0) / progress.total_bytes if progress.total_bytes else 0.
            value = end if progress.finished else start + (end - start) * min(1., fraction)
            self._first_done |= progress.finished
        self.percent = max(self.percent, value)
