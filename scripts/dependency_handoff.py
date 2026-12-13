"""Stage a successful Downlow monitor result, or validate and apply it offline.

Run stage only after the monitor exits successfully. For validate-and-apply,
the caller must check for an open PR on this tool's branch and supply its
manifest if present. Abort the workflow if that lookup fails. Consume outputs
only on exit 0. The final atomic replace is the manifest commit point.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import check_upstream_deps as monitor
from scripts import validate_manifest as vm

GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")
EXPECTED_ARTIFACT_FILES = frozenset({"tool-versions.yml", "report.md", "result.json", "handoff.json"})
EXPECTED_HANDOFF_KEYS = frozenset(
    {
        "tool",
        "base_branch",
        "base_sha",
        "base_manifest_sha256",
        "candidate_manifest_sha256",
    }
)
TRUNCATION_MARKER = "\n\n_(Truncated — see official release link for full changelog.)_"
Data = dict[str, Any]


class DependencyHandoffError(RuntimeError):
    """A handoff could not be validated or applied."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise DependencyHandoffError(message)


def _line(name: str, value: Any) -> str:
    _require(
        isinstance(value, str) and bool(value.strip()) and value.isprintable(),
        f"{name} must be a non-empty, single-line string",
    )
    return value


def _hex(name: str, value: Any, pattern: re.Pattern[str] = vm.SHA256_RE) -> str:
    _require(bool(pattern.fullmatch(_line(name, value))), f"Invalid {name}")
    return value


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read(path: Path) -> bytes:
    _require(not path.is_symlink() and path.is_file(), f"Expected regular file: {path.name}")
    raw = path.read_bytes()
    _require(bool(raw.strip()), f"Empty file: {path.name}")
    return raw


def _unique(pairs: list[tuple[Any, Any]]) -> Data:
    result = {}
    for key, value in pairs:
        _require(isinstance(key, str) and key not in result, "Invalid or duplicate mapping key")
        result[key] = value
    return result


class _ManifestLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of accepting the last occurrence."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> Data:
        return _unique(self.construct_pairs(node, deep=deep))


def _json(raw: bytes, name: str) -> Data:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise DependencyHandoffError(f"Invalid JSON in {name}") from exc
    _require(isinstance(obj, dict), f"Expected an object in {name}")
    return obj


def _manifest(
    raw: bytes, label: str, *, repo_root: Path | None = None, baseline: Data | None = None
) -> Data:
    try:
        data = yaml.load(raw.decode("utf-8"), Loader=_ManifestLoader)
        _require(isinstance(data, dict), f"{label} must be a YAML mapping")
        if baseline is not None:
            # Check paths against the trusted checkout before opening requirements files.
            _require(
                data.get("python_toolchain") == baseline["python_toolchain"],
                "Unexpected Python toolchain change",
            )
        errors, _ = vm.validate_manifest_data(data, require_checksums=True, repo_root=repo_root)
        if errors:
            raise DependencyHandoffError(f"{label} failed strict validation: " + "; ".join(errors))
        for name, cfg in data["tools"].items():
            _line(f"{name} version", cfg["version"])
            _line(f"{name} release tag", cfg["release_tag"])
            for asset in cfg["assets"].values():
                _hex("asset sha256", asset["sha256"])
    except (yaml.YAMLError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise DependencyHandoffError(f"Malformed {label}") from exc
    return data


def _check_paths(protected: list[Path], *outputs: Path | None) -> None:
    """Keep append-only runner logs separate from each other and all inputs."""
    used = list(protected)
    for path in outputs:
        if path is None:
            continue
        _require(
            not path.is_symlink() and (not path.exists() or path.is_file()),
            f"Invalid workflow output file: {path.name}",
        )
        for other in used:
            same = path.resolve() == other.resolve()
            if not same and path.exists() and other.exists():
                same = path.samefile(other)
            _require(not same, f"Workflow output aliases {other.name}")
        used.append(path)


def _emit(path: Path | None, outputs: dict[str, str]) -> None:
    if path is None:
        return
    for key, value in outputs.items():
        if value:
            _line(key, value)
    with path.open("a", encoding="utf-8") as stream:
        stream.writelines(f"{key}={value}\n" for key, value in outputs.items())


def _order(tool: str, cfg: Data) -> Any:
    return monitor.release_comparison_key(tool, version=cfg["version"], release_tag=cfg["release_tag"])


def _check_excerpt(value: Any) -> str:
    """Check the monitor's bounded, already sanitized excerpt without escaping twice."""
    _require(isinstance(value, str), "Missing changelog_excerpt")
    body = value.removesuffix(TRUNCATION_MARKER)
    _require(
        len(body) <= monitor.MAX_CHANGELOG_CHARS
        and len(body.splitlines()) <= monitor.MAX_CHANGELOG_LINES,
        "Changelog exceeds monitor limits",
    )
    _require(
        not monitor.HTML_TAG_RE.search(body)
        and not monitor.HTML_COMMENT_RE.search(body)
        and all(c in "\n\t" or ord(c) >= 32 for c in body),
        "Unexpected markup or control characters in changelog",
    )
    # sanitize_changelog wraps mentions in backticks. A truncated last mention
    # can legitimately lose its closing backtick at the character limit.
    for match in monitor.MENTION_RE.finditer(body):
        clipped = (
            value.endswith(TRUNCATION_MARKER) and match.end() == len(body) == monitor.MAX_CHANGELOG_CHARS
        )
        _require(
            match.start() > 0
            and body[match.start() - 1] == "`"
            and (clipped or body[match.end() : match.end() + 1] == "`"),
            "Unescaped mention in changelog",
        )
    return value


def _validate_result(
    tool: str,
    result: Data,
    candidate: Data,
    report: bytes,
    baseline: Data | None = None,
) -> monitor.ToolCheckResult:
    """Rebuild every published field. At staging, only the old values come from JSON."""
    new = candidate["tools"][tool]
    tag = new["release_tag"]
    version = new["version"]
    old = baseline["tools"][tool] if baseline is not None else None
    old_version = _line("old_version", result.get("old_version"))
    old_tag = _line("old_release_tag", result.get("old_release_tag"))
    old_build = None
    if tool == "ffmpeg":
        old_build = _line("old_build_id", result.get("old_build_id"))
        _require(old_build == f"ffmpeg-{old_version}", "Incorrect previous FFmpeg build ID")
    if old is not None:
        _require(
            (old_version, old_tag, old_build)
            == (old["version"], old["release_tag"], old.get("build_id")),
            "Previous release does not match base manifest",
        )
    _require(
        vm.TOOL_VERSION_PATTERNS[tool].fullmatch(old_version) is not None
        and vm.TOOL_TAG_PATTERNS[tool].fullmatch(old_tag) is not None,
        "Invalid previous release",
    )
    if tool != "ffmpeg":
        _require(
            old_tag == ("v" if tool == "deno" else "") + old_version, "Previous version and tag disagree"
        )
    previous = {"version": old_version, "release_tag": old_tag}
    _require(
        _order(tool, new) > _order(tool, previous),
        "Candidate must be strictly newer than the base release",
    )

    raw_changes = result.get("asset_changes")
    _require(
        isinstance(raw_changes, list) and len(raw_changes) == len(vm.SUPPORTED_TARGETS),
        "Expected one asset change per supported target",
    )
    changes = []
    for target, change in zip(vm.SUPPORTED_TARGETS, raw_changes, strict=True):
        _require(
            isinstance(change, dict) and change.get("target") == target,
            f"Missing, duplicate or out-of-order asset: {target}",
        )
        asset = new["assets"][target]
        old_hash = _hex("old_sha256", change.get("old_sha256"))
        if old is not None:
            _require(
                old_hash == old["assets"][target]["sha256"], f"Previous checksum mismatch for {target}"
            )
        changes.append(
            {
                "target": target,
                "filename": asset["filename"],
                "old_sha256": old_hash,
                "new_sha256": asset["sha256"],
            }
        )

    fingerprint = None
    if tool == "yt-dlp":
        gpg = new.get("gpg_verification")
        _require(
            isinstance(gpg, dict) and gpg.get("enabled") is True,
            "Pinned yt-dlp verification must be enabled",
        )
        fingerprint = _hex("yt-dlp fingerprint", gpg.get("fingerprint"), vm.GPG_FINGERPRINT_RE)
    expected = monitor.ToolCheckResult(
        tool=tool,
        status="written",
        old_version=old_version,
        new_version=version,
        old_release_tag=old_tag,
        new_release_tag=tag,
        old_build_id=old_build,
        new_build_id=new.get("build_id"),
        release_url=monitor.expected_release_url(new["upstream_repo"], tag),
        branch=monitor.expected_branch_name(tool),
        pr_title=monitor.expected_pr_title(tool, new_version=version, new_release_tag=tag),
        verification_summary=monitor.EXPECTED_WRITE_VERIFICATION_SUMMARY,
        gpg_status=monitor.expected_gpg_status(tool, fingerprint=fingerprint),
        manifest_validation=monitor.EXPECTED_MANIFEST_VALIDATION,
        asset_changes=changes,
        changelog_excerpt=_check_excerpt(result.get("changelog_excerpt")),
    )
    fields = expected.to_dict()
    _require(set(result) == set(fields), "Unexpected or missing result.json fields")
    _require(result["updated"] is True, "Expected updated=true")
    for key, value in fields.items():
        _require(result[key] == value, f"Incorrect result.json field: {key}")
    _require(
        report == monitor.render_pr_report(expected).encode("utf-8"),
        "report.md does not match the verified update",
    )
    return expected


def _check_candidate(tool: str, base: Data, candidate: Data) -> None:
    """Replay only the monitor's local candidate builder against the trusted base.

    The four archive hashes are the monitor's verification evidence. No network
    calls are made here. The builder derives FFmpeg paths and checks exact URLs.
    """
    new = candidate["tools"][tool]
    original = base["tools"][tool]
    _require(new != original, "Selected dependency is unchanged")
    uploads = []

    def add(name: str, url: Any) -> None:
        uploads.append({"name": name, "browser_download_url": url})

    for asset in new["assets"].values():
        add(asset["filename"], asset["url"])
        if tool == "deno":
            add(asset["filename"] + ".sha256sum", asset.get("checksum_url"))
    if tool == "yt-dlp":
        add("SHA2-256SUMS", new.get("checksum_source_url"))
        add("SHA2-256SUMS.sig", new.get("signature_source_url"))
    elif tool == "ffmpeg":
        add("checksums.sha256", new.get("checksum_source_url"))

    try:
        expected, missing = monitor._check_required_assets_and_build_candidate(
            tool, base, {"assets": uploads}, new["version"], new["release_tag"]
        )
    except monitor.UpstreamMonitorError as exc:
        raise DependencyHandoffError(f"Invalid release assets: {exc}") from exc
    _require(expected is not None and not missing, f"Missing release assets: {missing}")
    for target in vm.SUPPORTED_TARGETS:
        rebuilt = expected["tools"][tool]["assets"][target]
        _require(
            rebuilt["archive_type"] == original["assets"][target]["archive_type"],
            f"Unexpected archive type change for {target}",
        )
        rebuilt["sha256"] = new["assets"][target]["sha256"]
    # Comparing the canonical structures also distinguishes true from 1.
    _require(
        _structural_key(expected) == _structural_key(candidate),
        "Candidate differs from the allowed single-tool update",
    )


def _structural_key(value: Data) -> str:
    try:
        return json.dumps(value, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise DependencyHandoffError("Unsupported manifest value") from exc


def _check_open_pr(tool: str, proposed: Data, path: Path) -> None:
    existing = _manifest(_read(path), "open PR manifest")["tools"][tool]
    new_key, old_key = _order(tool, proposed), _order(tool, existing)
    _require(new_key >= old_key, "A newer update is already proposed in the open PR")
    if new_key == old_key:
        _require(
            _structural_key(proposed) == _structural_key(existing),
            "Conflicting contents for the same open PR release",
        )


def _check_idle(tool: str, cfg: Data, result: Data) -> list[str]:
    _require(result.get("updated") is False, "Expected updated=false")
    _require(
        result.get("old_version") == cfg["version"]
        and result.get("old_release_tag") == cfg["release_tag"]
        and result.get("old_build_id") == cfg.get("build_id"),
        "Current release does not match manifest",
    )
    lines = [f"- Current version: `{cfg['version']}` (tag: `{cfg['release_tag']}`)"]
    if result["status"] == "pending_assets":
        tag = _line("new_release_tag", result.get("new_release_tag"))
        _require(vm.TOOL_TAG_PATTERNS[tool].fullmatch(tag) is not None, "Invalid pending tag")
        version = None if tool == "ffmpeg" else tag.removeprefix("v")
        _require(
            result.get("new_version") == version
            and monitor.release_comparison_key(tool, version=version, release_tag=tag)
            > _order(tool, cfg),
            "Expected a newer pending release",
        )
        missing = result.get("missing_assets")
        _require(isinstance(missing, list) and bool(missing), "Expected missing assets")
        names = ", ".join(_line("missing asset", item) for item in missing)
        lines.extend([f"- Pending tag: `{tag}`", f"- Missing assets: {names}"])
    if result.get("detail"):
        lines.append("- Detail: " + _line("detail", result["detail"]))
    return lines


def stage_monitor_handoff(
    *,
    tool: str,
    manifest_path: Path,
    report_in: Path,
    json_in: Path,
    stage_dir: Path,
    base_branch: str,
    base_sha: str,
    base_manifest_sha256: str,
    manifest_changed: bool,
    github_output: Path | None = None,
    step_summary: Path | None = None,
) -> dict[str, str]:
    """Stage only a written update, after the monitor has exited with code zero."""
    _require(tool in monitor.SUPPORTED_MONITOR_TOOLS, "Unsupported tool")
    _line("base_branch", base_branch)
    _hex("base_sha", base_sha, GIT_SHA_RE)
    _hex("base_manifest_sha256", base_manifest_sha256)
    _check_paths([manifest_path, report_in, json_in], github_output, step_summary)
    for log in (github_output, step_summary):
        if log is not None:
            _require(
                not log.resolve().is_relative_to(stage_dir.resolve()),
                "Workflow outputs must be outside the staging directory",
            )
    raw_json = _read(json_in)
    result = _json(raw_json, "monitor result")
    _require(result.get("tool") == tool, "Unexpected monitor tool")
    status = result.get("status")
    _require(status in ("written", "up_to_date", "pending_assets"), "Unexpected status")
    written = status == "written"
    raw = _read(manifest_path)
    digest = _digest(raw)
    _require(
        manifest_changed is written and (digest != base_manifest_sha256) == written,
        "Manifest changes do not agree with monitor status",
    )
    data = _manifest(raw, "monitor manifest")
    outputs = {"status": status, "updated": str(written).lower(), "stage_dir": ""}
    summary = [f"### Dependency Monitor: `{tool}`", "", f"- Status: `{status}`"]
    files: dict[str, bytes] = {}
    if written:
        report = _read(report_in)
        update = _validate_result(tool, result, data, report)
        handoff = {
            "tool": tool,
            "base_branch": base_branch,
            "base_sha": base_sha,
            "base_manifest_sha256": base_manifest_sha256,
            "candidate_manifest_sha256": digest,
        }
        files = {
            "tool-versions.yml": raw,
            "report.md": report,
            "result.json": raw_json,
            "handoff.json": (json.dumps(handoff, indent=2) + "\n").encode("utf-8"),
        }
        _require(not stage_dir.is_symlink(), "Invalid staging directory")
        stage_dir.mkdir(parents=True, exist_ok=True)
        _require(not any(stage_dir.iterdir()), "Staging directory must be empty")
        outputs["stage_dir"] = _line("stage_dir", str(stage_dir.resolve()))
        summary.extend(
            [
                f"- Version: `{update.old_version}` → `{update.new_version}`",
                f"- Tag: `{update.old_release_tag}` → `{update.new_release_tag}`",
                f"- Verification: {update.verification_summary}",
                f"- GPG: {update.gpg_status}",
                f"- Manifest validation: {update.manifest_validation}",
                f"- Target branch: `{update.branch}`",
                f"- Proposed PR title: {update.pr_title}",
            ]
        )
        if tool == "ffmpeg":
            summary.append(f"- Build ID: `{update.old_build_id}` → `{update.new_build_id}`")
    else:
        summary.extend(_check_idle(tool, data["tools"][tool], result))

    created = []
    try:
        for name, content in files.items():
            path = stage_dir / name
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
        if step_summary is not None:
            with step_summary.open("a", encoding="utf-8") as stream:
                stream.write("\n".join(summary) + "\n\n")
        _emit(github_output, outputs)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return outputs


def _commit(
    manifest: Path, original: bytes, candidate: bytes, output: Path | None, fields: dict[str, str]
) -> None:
    """Replace last. A failed step may have written outputs, which callers must ignore."""
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=manifest.parent, prefix=f".{manifest.name}.", suffix=".tmp", delete=False
        ) as stream:
            temp = Path(stream.name)
            stream.write(candidate)
            stream.flush()
            os.fsync(stream.fileno())
        temp.chmod(manifest.stat().st_mode & 0o777)
        _emit(output, fields)
        _require(_read(manifest) == original, "Local manifest changed during validation")
        os.replace(temp, manifest)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def validate_and_apply_handoff(
    *,
    tool: str,
    base_branch: str,
    download_dir: Path,
    manifest_path: Path,
    repo_root: Path | None = None,
    existing_pr_manifest: Path | None = None,
    github_output: Path | None = None,
) -> dict[str, str]:
    """Validate the artifact against a fresh checkout, then apply only its manifest.

    existing_pr_manifest=None means the caller confirmed there is no open PR.
    An identical open PR may be resubmitted to the idempotent PR action.
    """
    _require(tool in monitor.SUPPORTED_MONITOR_TOOLS, "Unsupported tool")
    _line("base_branch", base_branch)
    _require(not download_dir.is_symlink() and download_dir.is_dir(), "Invalid download directory")
    _require(
        {p.name for p in download_dir.iterdir()} == EXPECTED_ARTIFACT_FILES,
        "Unexpected or missing handoff files",
    )
    protected = [manifest_path, *(download_dir / f for f in EXPECTED_ARTIFACT_FILES)]
    if existing_pr_manifest is not None:
        protected.append(existing_pr_manifest)
    _check_paths(protected, github_output)
    if github_output is not None:
        _require(
            not github_output.resolve().is_relative_to(download_dir.resolve()),
            "Workflow outputs must be outside the download directory",
        )
    handoff = _json(_read(download_dir / "handoff.json"), "handoff.json")
    _require(set(handoff) == EXPECTED_HANDOFF_KEYS, "Invalid handoff fields")
    _require(
        handoff["tool"] == tool and handoff["base_branch"] == base_branch,
        "Handoff tool or base branch mismatch",
    )
    sha = _hex("base_sha", handoff["base_sha"], GIT_SHA_RE)
    original = _read(manifest_path)
    raw = _read(download_dir / "tool-versions.yml")
    _require(_digest(original) == handoff["base_manifest_sha256"], "Stale base manifest")
    _require(_digest(raw) == handoff["candidate_manifest_sha256"], "Candidate hash mismatch")
    _require(original != raw, "Unchanged manifest")
    result = _json(_read(download_dir / "result.json"), "result.json")
    report_path = download_dir / "report.md"
    report = _read(report_path)
    root = repo_root if repo_root is not None else manifest_path.resolve().parent.parent
    base = _manifest(original, "base manifest")
    candidate = _manifest(raw, "candidate manifest", repo_root=root, baseline=base)
    _check_candidate(tool, base, candidate)
    update = _validate_result(tool, result, candidate, report, base)
    if existing_pr_manifest is not None:
        _check_open_pr(tool, candidate["tools"][tool], existing_pr_manifest)
    outputs = {
        "branch": _line("branch", update.branch),
        "pr_title": _line("pr_title", update.pr_title),
        "report_path": _line("report_path", str(report_path.resolve())),
        "base_sha": sha,
    }
    _commit(manifest_path, original, raw, github_output, outputs)
    return outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage or apply a verified Downlow dependency handoff.")
    sub = parser.add_subparsers(dest="command", required=True)
    stage = sub.add_parser("stage", help="Stage an update after successful monitoring.")
    apply = sub.add_parser("validate-and-apply", help="Check the handoff and replace the manifest.")
    for command in (stage, apply):
        command.add_argument("--tool", required=True, choices=monitor.SUPPORTED_MONITOR_TOOLS)
        command.add_argument("--manifest", type=Path, default=Path("config/tool-versions.yml"))
        command.add_argument("--base-branch", required=True)
        command.add_argument("--github-output", type=Path, default=os.getenv("GITHUB_OUTPUT") or None)
    stage.add_argument("--report-in", type=Path, required=True)
    stage.add_argument("--json-in", type=Path, required=True)
    stage.add_argument("--stage-dir", type=Path, required=True)
    stage.add_argument("--base-sha", required=True)
    stage.add_argument("--base-manifest-sha256", required=True)
    stage.add_argument("--manifest-changed", required=True, choices=("true", "false"))
    stage.add_argument("--step-summary", type=Path, default=os.getenv("GITHUB_STEP_SUMMARY") or None)
    apply.add_argument("--download-dir", type=Path, required=True)
    apply.add_argument("--repo-root", type=Path)
    apply.add_argument(
        "--existing-pr-manifest",
        type=Path,
        help="Required when the selected tool already has an open update PR.",
    )
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    args["manifest_path"] = args.pop("manifest")
    try:
        if command == "stage":
            args["manifest_changed"] = args["manifest_changed"] == "true"
            stage_monitor_handoff(**args)
        else:
            validate_and_apply_handoff(**args)
    except (DependencyHandoffError, monitor.UpstreamMonitorError, OSError, ValueError) as exc:
        print("Handoff failed: " + " ".join(str(exc).splitlines()), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
