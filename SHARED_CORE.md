# Using the Downlow engine

The CLI entrypoint remains `yt.py` (packaged as `yt`). Python clients import
`downlow`. The runtime uses the standard library and the same external binaries
as the CLI. Run `python -m downlow.gui` or `python -m downlow_frost` for
[Downlow Frost](downlow_frost/README.md). Its views live in `downlow_frost`.
The Qt controller and worker live in `downlow.gui`. Importing
`downlow` or running `yt.py` does not require Qt.

## Single video

Run this code on a worker thread. The caller owns its cancellation event.

```python
from threading import Event
from downlow import DownloadEngine, DownloadRequest, discover_tools, load_settings

settings = load_settings()
engine = DownloadEngine(discover_tools())
cancel = Event()


def download_video(url, emit):
    with engine.inspect(url, cookies=settings.cookies, cancel=cancel, emit=emit) as info:
        request = DownloadRequest(
            (url,), settings.video_dir, quality=info.metadata.resolve_height(1080),
            cookies=info.cookies, rate_limit=settings.rate_limit, container=settings.container,
        )
        return engine.download(request, inspection=info, cancel=cancel, emit=emit)
```

Inspection is optional. It exposes the title, resolutions, estimated sizes and subtitle
tracks. Keep its context open while using the cached file. A different URL,
changed credentials or a closed context triggers a fresh URL download.
Inspection raises `InspectionError` with a structured `error`, or `Cancelled`.

For audio, use `settings.music_dir` and a `DownloadMode` of `AUDIO_MP3`,
`AUDIO_ORIGINAL` or `AUDIO_BOTH`. Pass multiple targets as one tuple for a
batch. For a playlist, pass one target and set `playlist=True`. Use
`parse_targets` and `classify` to distinguish list files, playlists and watch
links that need a user choice. A request always specifies the destination.
Frost queues a separate request for each link in a batch. CLI batches stay
in a single request. A failed multi-item request is partial only when a
final file was reported.

## Events and cancellation

- The engine is synchronous. A single immutable engine can serve independent
  jobs. Give each job its own `threading.Event`, destination or noncolliding
  filenames, and optional `job_id`. Pass the same ID to inspection and download
  to correlate them.
- `emit` runs on the calling thread. Return promptly and avoid raising.
  A Qt worker can forward events through a queued signal. Update widgets on
  the UI thread. Call `cancel.set()` directly from the controlling thread.
- Each download sends a `StartedEvent` and one terminal `CompletedEvent`
  containing the returned `DownloadResult`. Inspection is a separate scoped
  operation. Use `StageEvent`, `ProgressEvent`, `WarningEvent` and `ErrorEvent`
  for state. A finished transfer can still have post-processing left.
- Progress fields can be absent. Totals may be estimates. A `FileEvent` and
  `result.output_files` report paths confirmed at the final move. They can
  omit retained originals, skipped files and sidecars. Avoid logging raw
  `DiagnosticEvent` text, which can contain private paths and URLs.
- Browser retries require consent. Without a `retry_browser(error)` callback,
  callers receive a structured error and can submit a new request with
  explicit cookies. A callback can select a supported browser or decline
  with `None`. It runs synchronously. Only eligible single-item operations
  retry, once. Preference persistence is separate via `save_cookie_browser`.
- For each inspection and download, yt-dlp receives a disposable copy of the
  configured cookie file. The original export stays unchanged.
- POSIX downloads run in a separate session and cancellation targets the
  process group. Windows uses a Job Object assigned before execution.
  Cancellation gives processes a grace period, then forces termination.
  The CLI keeps partial media for resume. Frost stages each job separately
  and removes interrupted fragments after the tools exit.

## CLI compatibility and validation

CLI flags, prompts, output templates and the original four keys in
`~/.yt-cli/config.json` remain compatible. `save_settings()` updates the file
atomically and preserves unknown keys. Both clients honor optional `rate_limit`
(empty for unlimited, or a value like `500K`) and `container` (`mkv` or `mp4`)
settings. The container applies to video merges. The GUI also reads
`default_mode`, `default_quality`, `default_subtitles` and `default_sponsorblock`.
The CLI keeps its interactive choices. Download commands explicitly request
`--continue --retries 10 --fragment-retries 10` for resumable transfers.
Downloads
add `--newline`, `--progress` and download/postprocess `--progress-template`
options. The CLI renders transfer statistics itself. Noninteractive output
uses one line per update. Invalid internal records are suppressed.
Both process streams are drained concurrently, so relative ordering of
stdout and stderr can vary. Diagnostic capture retains the last 64 Ki
characters per stream.

Build and release workflows still use the pinned manifest and PyInstaller
entrypoint. `scripts/validate_package.py` also serves a generated WAV file on
loopback and checks MP3 conversion in a relocated bundle with an isolated
PATH. This smoke test requires local TCP sockets and no YouTube credentials.
