"""Offline monitor -> artifact -> PR workspace regression tests."""

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import check_upstream_deps as monitor
from scripts import dependency_handoff as h
from scripts import validate_manifest as vm

ROOT = Path(__file__).resolve().parents[1]


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _release(tool, cfg, step, body, same_revision):
    tag = cfg["release_tag"]
    names = [a["filename"] for a in cfg["assets"].values()]
    if tool == "deno":
        prefix, patch = tag.rsplit(".", 1)
        tag = f"{prefix}.{int(patch) + step}"
        names += [name + ".sha256sum" for name in names]
    elif tool == "yt-dlp":
        date = datetime.strptime(tag[:10], "%Y.%m.%d")
        tag = (date + timedelta(days=step)).strftime("%Y.%m.%d")
        names += ["SHA2-256SUMS", "SHA2-256SUMS.sig"]
    else:
        fmt = "autobuild-%Y-%m-%d-%H-%M"
        tag = (datetime.strptime(tag, fmt) + timedelta(minutes=step)).strftime(fmt)
        if not same_revision:
            names = [n.replace(cfg["build_id"], "ffmpeg-N-999999-g123456789a") for n in names]
        names += ["checksums.sha256"]
    return {
        "tag_name": tag,
        "body": body,
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": name,
                "browser_download_url": monitor.expected_download_url(cfg["upstream_repo"], tag, name),
            }
            for name in names
        ],
    }


@pytest.fixture
def make_case(tmp_path, monkeypatch):
    """Exercise the real writer and renderer with synthetic releases and bytes."""

    def make(
        tool="deno",
        step=1,
        status="written",
        body="Thanks @alice <b>for testing</b>",
        same_revision=False,
    ):
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        folder.mkdir()
        live, candidate = folder / "live.yml", folder / "monitor.yml"
        report, result = folder / "report.md", folder / "result.json"
        stage = folder / "artifact"
        original = (ROOT / "config/tool-versions.yml").read_bytes()
        live.write_bytes(original)
        candidate.write_bytes(original)
        cfg = vm.load_manifest(live)["tools"][tool]
        release = _release(tool, cfg, step, body, same_revision)
        if status == "pending_assets":
            release["assets"].pop()
        if status == "up_to_date":
            release["tag_name"] = cfg["release_tag"]

        def resolve(data, **kwargs):
            assert kwargs["tool_names"] == [tool]
            return {
                (tool, target): _digest(asset["filename"].encode())
                for target, asset in data["tools"][tool]["assets"].items()
            }

        def download(url, dest):
            dest.write_bytes(url.rsplit("/", 1)[-1].encode())
            return dest

        monkeypatch.setattr(monitor, "resolve_upstream_checksums", resolve)
        update = monitor.check_tool_update(
            tool,
            candidate,
            write=True,
            report_out=report,
            json_out=result,
            api_fetcher=lambda *_: ([release], {}),
            asset_downloader=download,
        )
        assert update.status == status
        if status != "written":
            _write(result, update.to_dict())
        stage_args = {
            "tool": tool,
            "base_branch": "stable",
            "manifest_path": candidate,
            "report_in": report,
            "json_in": result,
            "stage_dir": stage,
            "base_sha": "a" * 40,
            "base_manifest_sha256": _digest(original),
            "manifest_changed": status == "written",
            "github_output": folder / "stage.out",
            "step_summary": folder / "summary",
        }
        apply_args = {
            "tool": tool,
            "base_branch": "stable",
            "download_dir": stage,
            "manifest_path": live,
            "repo_root": ROOT,
            "github_output": folder / "pr.out",
        }
        return SimpleNamespace(
            stage=stage_args,
            apply=apply_args,
            live=live,
            original=original,
            candidate=candidate,
            artifact=stage,
            update=update,
        )

    return make


def _reject(case, error=h.DependencyHandoffError):
    before = case.live.read_bytes()
    with pytest.raises(error):
        h.validate_and_apply_handoff(**case.apply)
    assert case.live.read_bytes() == before
    assert not list(case.live.parent.glob("*.tmp"))


def test_atomic_writer_preserves_utf8_lf_bytes(tmp_path, monkeypatch):
    # Reproduce Windows text-mode defaults even on Linux.
    original_fdopen = monitor.os.fdopen

    def windows_fdopen(*args, **kwargs):
        if kwargs.get("newline") is None:
            kwargs["newline"] = "\r\n"
        return original_fdopen(*args, **kwargs)

    monkeypatch.setattr(monitor.os, "fdopen", windows_fdopen)
    path = tmp_path / "report.md"
    text = "## Update\n\nOld → new\n"
    monitor.write_text_atomically(path, text)
    assert path.read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize(
    "tool,same_revision",
    [
        ("deno", False),
        ("yt-dlp", False),
        ("ffmpeg", False),
        ("ffmpeg", True),
    ],
)
def test_stage_and_apply_monitor_output(make_case, tool, same_revision):
    case = make_case(tool, same_revision=same_revision)
    staged = h.stage_monitor_handoff(**case.stage)
    assert staged == {"status": "written", "updated": "true", "stage_dir": str(case.artifact)}
    assert {p.name for p in case.artifact.iterdir()} == {
        "report.md",
        "result.json",
        "tool-versions.yml",
        "handoff.json",
    }
    assert case.update.new_release_tag in case.stage["step_summary"].read_text(encoding="utf-8")
    out = h.validate_and_apply_handoff(**case.apply)
    assert out["branch"] == f"deps/update-{tool}"
    assert out["pr_title"] == case.update.pr_title
    assert Path(out["report_path"]).read_bytes() == case.stage["report_in"].read_bytes()
    assert out["base_sha"] == "a" * 40
    assert case.live.read_bytes() == case.candidate.read_bytes() != case.original
    assert (
        dict(line.split("=", 1) for line in case.apply["github_output"].read_text().splitlines()) == out
    )


@pytest.mark.parametrize("status", ["up_to_date", "pending_assets"])
@pytest.mark.parametrize("tool", ["deno", "ffmpeg", "yt-dlp"])
def test_idle_monitor_does_not_stage(make_case, status, tool):
    case = make_case(tool, status=status)
    assert h.stage_monitor_handoff(**case.stage) == {
        "status": status,
        "updated": "false",
        "stage_dir": "",
    }
    assert not case.artifact.exists()
    assert case.candidate.read_bytes() == case.original


@pytest.mark.parametrize("body", ["", "x" * 1497 + " @someone", "one\n" * 55])
def test_monitor_excerpt_round_trip(make_case, body):
    case = make_case(body=body)
    h.stage_monitor_handoff(**case.stage)
    h.validate_and_apply_handoff(**case.apply)


@pytest.mark.parametrize(
    "problem", ["dirty", "wrong_flag", "preview", "wrong_tool", "bad_sha", "output_error"]
)
def test_stage_rejects_inconsistent_inputs_and_cleans_up(make_case, problem):
    case = make_case()
    args = case.stage
    if problem == "dirty":
        case.artifact.mkdir()
        (case.artifact / "old").write_bytes(b"keep")
    elif problem == "wrong_flag":
        args["manifest_changed"] = False
    elif problem == "preview":
        _write(args["json_in"], dict(case.update.to_dict(), status="update_available"))
    elif problem == "wrong_tool":
        args["tool"] = "ffmpeg"
    elif problem == "bad_sha":
        args["base_sha"] = "wrong"
    else:
        args["github_output"] = case.live.parent / "missing" / "out"
    before = case.candidate.read_bytes()
    with pytest.raises((h.DependencyHandoffError, OSError)):
        h.stage_monitor_handoff(**args)
    assert case.candidate.read_bytes() == before
    if problem == "dirty":
        assert (case.artifact / "old").read_bytes() == b"keep"
    else:
        assert not case.artifact.exists() or not any(case.artifact.iterdir())


@pytest.mark.parametrize(
    "problem",
    [
        "stale",
        "extra",
        "missing",
        "symlink",
        "report",
        "hash",
        "tool",
        "branch",
        "duplicate_key",
        "old_hash",
        "new_hash",
        "duplicate_target",
        "output_alias",
        "missing_requirements",
    ],
)
def test_apply_rejects_inconsistent_handoff(make_case, problem):
    case = make_case()
    h.stage_monitor_handoff(**case.stage)
    folder = case.artifact
    report = folder / "report.md"
    if problem == "stale":
        case.live.write_bytes(case.original + b"\n")
    elif problem == "extra":
        (folder / "extra").touch()
    elif problem == "missing":
        report.unlink()
    elif problem == "symlink":
        report.unlink()
        report.symlink_to(case.stage["report_in"])
    elif problem == "report":
        report.write_bytes(report.read_bytes() + b"edited")
    elif problem == "hash":
        (folder / "tool-versions.yml").write_bytes(case.candidate.read_bytes() + b"\n")
    elif problem == "tool":
        case.apply["tool"] = "ffmpeg"
    elif problem == "branch":
        case.apply["base_branch"] = "other"
    elif problem == "duplicate_key":
        meta = folder / "handoff.json"
        meta.write_bytes(b'{"tool":"deno",' + meta.read_bytes()[1:])
    elif problem == "output_alias":
        case.apply["github_output"] = case.live
    elif problem == "missing_requirements":
        case.apply["repo_root"] = case.live.parent
    else:
        result = _read(folder / "result.json")
        changes = result["asset_changes"]
        if problem == "duplicate_target":
            changes[-1] = changes[0]
        else:
            changes[0]["old_sha256" if problem == "old_hash" else "new_sha256"] = "1" * 64
        _write(folder / "result.json", result)
    _reject(case)


def _replace_candidate(case, raw):
    (case.artifact / "tool-versions.yml").write_bytes(raw)
    meta = case.artifact / "handoff.json"
    _write(meta, dict(_read(meta), candidate_manifest_sha256=_digest(raw)))


@pytest.mark.parametrize(
    "problem",
    [
        "ffmpeg_path",
        "ffmpeg_name",
        "other_tool",
        "pin",
        "url",
        "duplicate_yaml",
        "format_only",
        "schema_type",
    ],
)
def test_recomputed_digest_does_not_authorize_unrelated_changes(make_case, problem):
    tool = "yt-dlp" if problem == "pin" else "ffmpeg"
    case = make_case(tool)
    h.stage_monitor_handoff(**case.stage)
    data = vm.load_manifest(case.candidate)
    cfg = data["tools"][tool]
    asset = cfg["assets"]["windows-x64"]
    if problem == "ffmpeg_path":
        asset["extract_paths"]["ffmpeg"] = asset["extract_paths"]["ffprobe"]
    elif problem == "ffmpeg_name":
        asset["filename"] = asset["filename"].replace("gpl.zip", "gpl-shared.zip")
        asset["url"] = monitor.expected_download_url(
            cfg["upstream_repo"], cfg["release_tag"], asset["filename"]
        )
        for change in case.update.asset_changes:
            if change["target"] == "windows-x64":
                change["filename"] = asset["filename"]
        _write(case.artifact / "result.json", case.update.to_dict())
        (case.artifact / "report.md").write_bytes(monitor.render_pr_report(case.update).encode("utf-8"))
    elif problem == "other_tool":
        data["tools"]["deno"]["assets"]["linux-x64"]["sha256"] = "1" * 64
    elif problem == "pin":
        cfg["gpg_verification"]["fingerprint"] = "A" * 40
    elif problem == "url":
        asset["url"] = asset["url"].replace("github.com", "example.org")
    elif problem == "schema_type":
        data["schema_version"] = True
    raw = vm.dump_manifest_yaml(data).encode()
    if problem == "duplicate_yaml":
        raw = b"schema_version: 1\n" + raw
    elif problem == "format_only":
        raw = case.original + b"\n"
    _replace_candidate(case, raw)
    _reject(case)


@pytest.mark.parametrize("relation", ["older", "same", "newer", "conflict"])
def test_open_pr_comparison_uses_dated_ffmpeg_tag(make_case, relation):
    case = make_case("ffmpeg", step=2, same_revision=True)
    h.stage_monitor_handoff(**case.stage)
    step = {"older": 1, "same": 2, "newer": 3, "conflict": 2}[relation]
    existing = make_case("ffmpeg", step=step, same_revision=True).candidate
    if relation == "conflict":
        data = vm.load_manifest(existing)
        data["tools"]["ffmpeg"]["assets"]["linux-arm64"]["sha256"] = "f" * 64
        existing.write_text(vm.dump_manifest_yaml(data), encoding="utf-8")
    case.apply["existing_pr_manifest"] = existing
    if relation in ("newer", "conflict"):
        _reject(case)
    else:
        h.validate_and_apply_handoff(**case.apply)
        assert case.live.read_bytes() == case.candidate.read_bytes()


@pytest.mark.parametrize("failure", ["output", "fsync", "replace"])
def test_failed_apply_preserves_manifest_and_cleans_temp(make_case, monkeypatch, failure):
    case = make_case()
    h.stage_monitor_handoff(**case.stage)

    def fail(*args):
        raise OSError("simulated failure")

    if failure == "output":
        case.apply["github_output"] = case.live.parent / "missing" / "pr.out"
    else:
        monkeypatch.setattr(h.os, failure, fail)
    _reject(case, OSError)


def test_cli_and_runner_output_files(make_case, monkeypatch):
    case = make_case()
    args = case.stage
    common = ["--tool", "deno", "--base-branch", "stable"]
    monkeypatch.setenv("GITHUB_OUTPUT", str(args["github_output"]))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(args["step_summary"]))
    assert (
        h.main(
            [
                "stage",
                *common,
                "--manifest",
                str(case.candidate),
                "--report-in",
                str(args["report_in"]),
                "--json-in",
                str(args["json_in"]),
                "--stage-dir",
                str(case.artifact),
                "--base-sha",
                args["base_sha"],
                "--base-manifest-sha256",
                args["base_manifest_sha256"],
                "--manifest-changed",
                "true",
            ]
        )
        == 0
    )
    assert "status=written" in args["github_output"].read_text()
    assert args["step_summary"].is_file()
    monkeypatch.setenv("GITHUB_OUTPUT", str(case.apply["github_output"]))
    apply = [
        "validate-and-apply",
        *common,
        "--manifest",
        str(case.live),
        "--download-dir",
        str(case.artifact),
        "--repo-root",
        str(ROOT),
    ]
    assert h.main(apply) == 0
    assert "branch=deps/update-deno" in case.apply["github_output"].read_text()
    assert h.main(apply) == 1  # old artifact is stale after applying
    assert case.live.read_bytes() == case.candidate.read_bytes()


@pytest.mark.parametrize("step", [1, 2])
def test_equal_or_older_candidate_rejected_even_with_matching_old_metadata(make_case, step):
    case = make_case(step=1)
    h.stage_monitor_handoff(**case.stage)
    newer = make_case(step=step)
    data = vm.load_manifest(newer.candidate)
    previous = data["tools"]["deno"]
    # Make a distinct valid base for the equal-version case too.
    previous["assets"]["linux-arm64"]["sha256"] = "2" * 64
    case.live.write_text(vm.dump_manifest_yaml(data), encoding="utf-8")
    meta = case.artifact / "handoff.json"
    _write(meta, dict(_read(meta), base_manifest_sha256=_digest(case.live.read_bytes())))
    update = case.update
    update.old_version = previous["version"]
    update.old_release_tag = previous["release_tag"]
    for change in update.asset_changes:
        change["old_sha256"] = previous["assets"][change["target"]]["sha256"]
    _write(case.artifact / "result.json", update.to_dict())
    (case.artifact / "report.md").write_bytes(monitor.render_pr_report(update).encode("utf-8"))
    before = case.live.read_bytes()
    with pytest.raises(h.DependencyHandoffError, match="strictly newer"):
        h.validate_and_apply_handoff(**case.apply)
    assert case.live.read_bytes() == before


def test_manifest_changed_during_validation_is_not_overwritten(make_case, monkeypatch):
    case = make_case()
    h.stage_monitor_handoff(**case.stage)
    refreshed = case.original + b"\n# concurrent edit\n"
    real_fsync = h.os.fsync

    def change_during_write(fd):
        real_fsync(fd)
        case.live.write_bytes(refreshed)

    monkeypatch.setattr(h.os, "fsync", change_during_write)
    with pytest.raises(h.DependencyHandoffError, match="changed during validation"):
        h.validate_and_apply_handoff(**case.apply)
    assert case.live.read_bytes() == refreshed
    assert not list(case.live.parent.glob("*.tmp"))
