import json
import sys
from pathlib import Path

import pytest

import yt
from downlow.events import DiagnosticEvent, FileEvent, ProgressEvent, Stage, StageEvent
from downlow.progress import PROGRESS_ARGS, parse_line
from downlow.runner import run_download

RECORD = "__DOWNLOW__download|downloading|1024|2048|NA|512.5|2|1|4"
POST = "__DOWNLOW__postprocess|"


def test_progress_fields_and_missing_values():
    assert parse_line("x", RECORD, False) == ProgressEvent("x", 1024, 2048, 512.5, 2, 1, 4)
    title = 'Night | "雨"'
    assert parse_line("x", RECORD + "|" + json.dumps(title), False).title == title
    assert parse_line("x", RECORD + "|NA", False).title == ""
    assert parse_line("x", "__DOWNLOW__download|finished|500|NA|NA|NA|NA|NA|NA", True) == (
        ProgressEvent("x", 500, None, None, None, None, None, True)
    )
    event = parse_line("x", "__DOWNLOW__download|downloading|5|NA|62.5|inf|nan|NA|NA", False)
    assert event == ProgressEvent("x", 5, 62, None, None, None, None, estimated=True)


@pytest.mark.parametrize("line", [
    "__DOWNLOW__unknown", "__DOWNLOW__download|downloading|1", "ERROR: __DOWNLOW__malformed",
    POST + "finished|MoveFiles|NA", POST + "finished|MoveFiles|[1]", "__DOWNLOW__download|bad|||||||",
])
def test_never_forward_malformed_records(line):
    assert parse_line("job", line, True) is None


def test_postprocess_reports_final_paths_only():
    path = Path("folder") / "file with | and 音楽.mp3"
    assert parse_line("a", POST + "finished|MoveFiles|" + json.dumps(str(path)), False) == FileEvent("a", path)
    assert parse_line("a", POST + 'finished|ExtractAudio|"old.webm"', False) is None


def test_attempt_stage_order_and_interleaved_diagnostics():
    lines = [RECORD, "ordinary", POST + "started|ExtractAudio|NA", POST + "started|MoveFiles|NA", RECORD]
    events = []
    code, _ = run_download([sys.executable, "-c", f"for line in {lines!r}: print(line)"],
                           job_id="abc", emit=events.append)
    assert code == 0
    assert all(e.job_id == "abc" for e in events)
    assert [e.stage for e in events if isinstance(e, StageEvent)] == [
        Stage.DOWNLOADING, Stage.POSTPROCESSING, Stage.DOWNLOADING,
    ]
    assert events[2] == DiagnosticEvent("abc", "ordinary\n", False)


def test_cli_filters_protocol_on_both_streams(capsys):
    code = f"""
import sys
print({RECORD!r})
print('normal output')
print('__DOWNLOW__malformed', file=sys.stderr)
print({POST!r} + 'started|unknown|NA', file=sys.stderr)
print('WARNING: ordinary warning', file=sys.stderr)
"""
    assert run_download([sys.executable, "-c", code], job_id="test", emit=yt.render_event)[0] == 0
    out, err = capsys.readouterr()
    assert "50.0%" in out and "1/4" in out and "ETA 2s" in out
    assert "normal output" in out and "ordinary warning" in err
    assert "__DOWNLOW__" not in out + err and "Event(" not in out + err


def test_templates_request_progress_without_quiet_mode():
    assert PROGRESS_ARGS.count("--progress-template") == 2
    assert "%(info.title)j" in PROGRESS_ARGS[PROGRESS_ARGS.index("--progress-template") + 1]
    assert "--newline" in PROGRESS_ARGS and "--progress" in PROGRESS_ARGS
    assert "--quiet" not in PROGRESS_ARGS
