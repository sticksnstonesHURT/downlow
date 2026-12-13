#!/usr/bin/env python3
"""Upstream dependency release monitor for Downlow (Batch 3, Task 2).

Transaction note for callers (including GitHub Actions):
- In --write mode, report (--report-out) and JSON (--json-out) files are written
  BEFORE the final atomic replacement of config/tool-versions.yml.
- Therefore, report/JSON files may exist on disk after a failed run. Workflows
  must use fresh output paths per run and consume them only on exit code 0.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.request
from urllib.parse import urlparse

from packaging.version import InvalidVersion, Version as PackagingVersion

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.fetch_tools import ToolFetchError, download_file, verify_sha256
from scripts.sync_checksums import (
    ChecksumSyncError,
    apply_checksums_to_manifest,
    fetch_bytes,
    resolve_upstream_checksums,
)
from scripts.validate_manifest import (
    GPG_FINGERPRINT_RE,
    SUPPORTED_TARGETS,
    TOOL_TAG_PATTERNS,
    dump_manifest_yaml,
    load_manifest,
    validate_manifest_data,
)

USER_AGENT = "Downlow-UpstreamMonitor/1.0 (+https://github.com/sticksnstonesHURT/downlow)"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_API_HOST = "api.github.com"
DEFAULT_PER_PAGE = 100
DEFAULT_MAX_PAGES = 10
DEFAULT_API_TIMEOUT = 15
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RATE_LIMIT_WAIT_SECONDS = 60
MAX_RATE_LIMIT_WAIT_SECONDS = 60
MAX_CHANGELOG_CHARS = 1500
MAX_CHANGELOG_LINES = 30

LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HTML_TAG_RE = re.compile(r"<[^>]+>")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))")
MULTI_BLANK_RE = re.compile(r"\n{3,}")

FFMPEG_TAG_RE = re.compile(r"autobuild-(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})")
FFMPEG_ASSET_PATTERNS: dict[str, tuple[re.Pattern[str], str]] = {
    "windows-x64": (re.compile(r"ffmpeg-(N-\d+-g[0-9a-f]{7,})-win64-gpl\.zip"), ".zip"),
    "windows-arm64": (re.compile(r"ffmpeg-(N-\d+-g[0-9a-f]{7,})-winarm64-gpl\.zip"), ".zip"),
    "linux-x64": (re.compile(r"ffmpeg-(N-\d+-g[0-9a-f]{7,})-linux64-gpl\.tar\.xz"), ".tar.xz"),
    "linux-arm64": (re.compile(r"ffmpeg-(N-\d+-g[0-9a-f]{7,})-linuxarm64-gpl\.tar\.xz"), ".tar.xz"),
}

SUPPORTED_MONITOR_TOOLS: tuple[str, ...] = ("yt-dlp", "ffmpeg", "deno")
DEFERRED_TOOLS: tuple[str, ...] = ()
ALL_TOOL_CHOICES: tuple[str, ...] = ("yt-dlp", "ffmpeg", "deno", "all")

EXPECTED_WRITE_VERIFICATION_SUMMARY = "4/4 downloaded assets verified"
EXPECTED_PREVIEW_VERIFICATION_SUMMARY = "checksums retrieved (asset downloads skipped in preview)"
EXPECTED_MANIFEST_VALIDATION = "PASSED (strict)"

class UpstreamMonitorError(RuntimeError):
    """Raised on API, pagination, verification, or transactional write failures."""


@dataclass
class ToolCheckResult:
    tool: str
    status: str  # up_to_date | pending_assets | update_available | written | deferred
    old_version: str | None = None
    new_version: str | None = None
    old_release_tag: str | None = None
    new_release_tag: str | None = None
    old_build_id: str | None = None
    new_build_id: str | None = None
    release_url: str | None = None
    branch: str | None = None
    pr_title: str | None = None
    verification_summary: str | None = None
    gpg_status: str | None = None
    manifest_validation: str | None = None
    missing_assets: list[str] = field(default_factory=list)
    asset_changes: list[dict[str, str | None]] = field(default_factory=list)
    changelog_excerpt: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "status": self.status,
            "updated": self.status in ("update_available", "written"),
            "old_version": self.old_version,
            "new_version": self.new_version,
            "old_release_tag": self.old_release_tag,
            "new_release_tag": self.new_release_tag,
            "old_build_id": self.old_build_id,
            "new_build_id": self.new_build_id,
            "release_url": self.release_url,
            "branch": self.branch,
            "pr_title": self.pr_title,
            "verification_summary": self.verification_summary,
            "gpg_status": self.gpg_status,
            "manifest_validation": self.manifest_validation,
            "missing_assets": list(self.missing_assets),
            "asset_changes": list(self.asset_changes),
            "changelog_excerpt": self.changelog_excerpt,
            "detail": self.detail,
        }

# ---------- Path Safety & HTTP / GitHub Releases API ----------
def validate_output_paths(
    manifest_path: Path,
    *,
    report_out: Path | None = None,
    json_out: Path | None = None,
) -> None:
    """Reject any output path that aliases the manifest or another output path."""
    resolved_manifest = manifest_path.resolve()
    resolved_report = report_out.resolve() if report_out is not None else None
    resolved_json = json_out.resolve() if json_out is not None else None

    if resolved_report is not None and resolved_report == resolved_manifest:
        raise UpstreamMonitorError("--report-out must not alias --manifest")
    if resolved_json is not None and resolved_json == resolved_manifest:
        raise UpstreamMonitorError("--json-out must not alias --manifest")
    if (
        resolved_report is not None
        and resolved_json is not None
        and resolved_report == resolved_json
    ):
        raise UpstreamMonitorError("--report-out and --json-out must not alias the same file")


def validate_github_api_url(url: str) -> str:
    """Restrict GitHub API requests, pagination links, and redirects to HTTPS on api.github.com."""
    parsed = urlparse(url) if isinstance(url, str) else None
    if (
        parsed is None
        or parsed.scheme != "https"
        or (parsed.hostname or "").lower() != GITHUB_API_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise UpstreamMonitorError(
            f"Refusing non-GitHub-API or non-HTTPS URL: {url!r} "
            f"(expected https://{GITHUB_API_HOST}/...)"
        )
    return url


class _GitHubApiRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Ensure HTTP redirects stay on HTTPS api.github.com so bearer tokens cannot leak."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_github_api_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _header_get(headers: Any, key: str) -> str | None:
    if headers is None:
        return None
    if hasattr(headers, "get"):
        val = headers.get(key)
        if val is not None:
            return str(val)
    target = key.lower()
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == target:
                return str(v)
    return None


def _parse_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    match = LINK_NEXT_RE.search(link_header)
    return match.group(1) if match else None


def _parse_retry_after_seconds(raw_value: str, *, now: float) -> int:
    """Parse a Retry-After header (non-negative integer seconds or HTTP-date).

    Raises UpstreamMonitorError if the header is malformed so it can never turn
    into an immediate retry.
    """
    stripped = raw_value.strip()
    if not stripped:
        raise UpstreamMonitorError("GitHub API rate limit response contained empty Retry-After header")

    if re.fullmatch(r"\d+", stripped):
        return int(stripped)

    if re.fullmatch(r"-\d+", stripped):
        raise UpstreamMonitorError(
            f"GitHub API rate limit response contained negative Retry-After={raw_value!r}"
        )

    try:
        dt = parsedate_to_datetime(stripped)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise UpstreamMonitorError(
            f"GitHub API rate limit response contained malformed Retry-After={raw_value!r}"
        ) from exc

    if dt is None or dt.tzinfo is None:
        raise UpstreamMonitorError(
            f"GitHub API rate limit response contained malformed Retry-After={raw_value!r}"
        )

    return max(0, int(dt.timestamp() - now))


def _compute_rate_limit_delay(
    headers: Any,
    *,
    now: float,
    attempt: int = 0,
    max_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS,
) -> int:
    """Compute required wait time in seconds for HTTP 429 or rate-limit HTTP 403.

    Precedence:
    1. Valid Retry-After header (malformed Retry-After fails explicitly).
    2. X-RateLimit-Reset when X-RateLimit-Remaining == "0" (malformed fails explicitly).
    3. Fallback wait of at least 60s (scaled by attempt) when no usable wait info
       is provided. Fails explicitly if the required wait exceeds max_wait.
    """
    retry_after = _header_get(headers, "Retry-After")
    if retry_after is not None:
        delay = _parse_retry_after_seconds(retry_after, now=now)
        if delay > max_wait:
            raise UpstreamMonitorError(
                f"GitHub API rate limit Retry-After ({delay}s) exceeds max wait ({max_wait}s)"
            )
        return delay

    remaining = _header_get(headers, "X-RateLimit-Remaining")
    reset_raw = _header_get(headers, "X-RateLimit-Reset")
    if remaining is not None and remaining.strip() == "0" and reset_raw is not None:
        reset_stripped = reset_raw.strip()
        if not re.fullmatch(r"\d+", reset_stripped):
            raise UpstreamMonitorError(
                f"GitHub API rate limit exhausted with malformed X-RateLimit-Reset={reset_raw!r}"
            )
        reset_ts = int(reset_stripped)
        delay = max(0, int(reset_ts - now))
        if delay > max_wait:
            raise UpstreamMonitorError(
                f"GitHub API primary rate limit exhausted; resets at epoch {reset_ts} "
                f"({delay}s exceeds max wait {max_wait}s)"
            )
        return delay

    fallback_delay = DEFAULT_RATE_LIMIT_WAIT_SECONDS * (2 ** attempt)
    if fallback_delay > max_wait:
        raise UpstreamMonitorError(
            f"GitHub API rate limit exceeded with no usable retry headers; "
            f"required wait ({fallback_delay}s) exceeds max wait ({max_wait}s)"
        )
    return fallback_delay


def default_api_fetcher(
    url: str,
    headers: dict[str, str],
    timeout: int,
) -> tuple[Any, dict[str, str]]:
    validate_github_api_url(url)
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_GitHubApiRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        validate_github_api_url(resp.geturl())
        raw = resp.read().decode("utf-8", errors="replace")
        resp_headers = {k: v for k, v in resp.headers.items()}
        return json.loads(raw), resp_headers


def _fetch_api_page(
    url: str,
    headers: dict[str, str],
    *,
    timeout: int = DEFAULT_API_TIMEOUT,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    max_rate_limit_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS,
    api_fetcher: Callable[[str, dict[str, str], int], tuple[Any, dict[str, str]]] = default_api_fetcher,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.time,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    validate_github_api_url(url)
    retryable_5xx = {500, 502, 503, 504}
    last_error: Exception | None = None

    for attempt in range(max_attempts):
        try:
            payload, resp_headers = api_fetcher(url, headers, timeout)
            if not isinstance(payload, list):
                raise UpstreamMonitorError(
                    f"Expected JSON list from GitHub Releases API at {url}, got {type(payload).__name__}"
                )
            return payload, resp_headers
        except urllib.error.HTTPError as exc:
            is_rate_limit_403 = exc.code == 403 and (
                (_header_get(exc.headers, "X-RateLimit-Remaining") or "").strip() == "0"
                or _header_get(exc.headers, "Retry-After") is not None
            )
            is_rate_limit = exc.code == 429 or is_rate_limit_403

            if is_rate_limit:
                delay = _compute_rate_limit_delay(
                    exc.headers,
                    now=clock_fn(),
                    attempt=attempt,
                    max_wait=max_rate_limit_wait,
                )
                last_error = exc
                if attempt == max_attempts - 1:
                    raise UpstreamMonitorError(
                        f"GitHub API rate-limited after {max_attempts} attempts (HTTP {exc.code}): {url}"
                    ) from exc
                sleep_fn(delay)
                continue

            if exc.code not in retryable_5xx:
                raise UpstreamMonitorError(
                    f"GitHub API request failed with HTTP {exc.code}: {url}"
                ) from exc

            last_error = exc
            if attempt == max_attempts - 1:
                raise UpstreamMonitorError(
                    f"GitHub API request failed after {max_attempts} attempts (HTTP {exc.code}): {url}"
                ) from exc
            sleep_fn(2 ** attempt)
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            json.JSONDecodeError,
        ) as exc:
            last_error = exc
            if attempt == max_attempts - 1:
                raise UpstreamMonitorError(
                    f"GitHub API request failed after {max_attempts} attempts: {url}: {exc}"
                ) from exc
            sleep_fn(2 ** attempt)

    raise UpstreamMonitorError(f"GitHub API request failed: {url}: {last_error}")


def fetch_github_releases(
    upstream_repo: str,
    *,
    github_token: str | None = None,
    per_page: int = DEFAULT_PER_PAGE,
    max_pages: int = DEFAULT_MAX_PAGES,
    timeout: int = DEFAULT_API_TIMEOUT,
    max_rate_limit_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS,
    api_fetcher: Callable[[str, dict[str, str], int], tuple[Any, dict[str, str]]] = default_api_fetcher,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.time,
) -> list[dict[str, Any]]:
    """Fetch releases across bounded pagination.

    Default scan budget is 1,000 releases (per_page=100, max_pages=10). Never
    stops early on seeing the current tag or a newer tag; raises an explicit
    inconclusive error if max_pages is reached while rel="next" remains.
    """
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    next_url: str | None = (
        f"https://{GITHUB_API_HOST}/repos/{upstream_repo}/releases?per_page={per_page}"
    )
    releases: list[dict[str, Any]] = []
    pages_fetched = 0

    while next_url is not None and pages_fetched < max_pages:
        validate_github_api_url(next_url)
        page_items, resp_headers = _fetch_api_page(
            next_url,
            headers,
            timeout=timeout,
            max_rate_limit_wait=max_rate_limit_wait,
            api_fetcher=api_fetcher,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        releases.extend(item for item in page_items if isinstance(item, dict))
        pages_fetched += 1
        next_url = _parse_next_link(_header_get(resp_headers, "Link"))
        if next_url is not None:
            validate_github_api_url(next_url)

    if next_url is not None:
        raise UpstreamMonitorError(
            f"{upstream_repo}: pagination cap ({max_pages} pages, {len(releases)} releases) "
            "reached with additional pages remaining; cannot rule out a higher eligible version "
            "on a later page (inconclusive)"
        )

    return releases


# ---------- Release Filtering, Version Comparison & Asset Matching ----------
def _parse_version_key(tool_name: str, version_str: str) -> Any:
    if tool_name == "yt-dlp":
        parts = [int(p) for p in version_str.split(".")]
        while len(parts) < 4:
            parts.append(0)
        return tuple(parts)
    if tool_name == "deno":
        try:
            return PackagingVersion(version_str)
        except InvalidVersion as exc:
            raise UpstreamMonitorError(f"Invalid Deno version {version_str!r}") from exc
    if tool_name == "ffmpeg":
        match = FFMPEG_TAG_RE.fullmatch(version_str)
        if not match:
            raise UpstreamMonitorError(f"Invalid FFmpeg release tag {version_str!r}")
        return tuple(int(part) for part in match.groups())
    raise UpstreamMonitorError(f"Unsupported tool for version comparison: {tool_name!r}")


def _extract_version_from_tag(tool_name: str, tag_name: str) -> str | None:
    if tool_name == "yt-dlp":
        return tag_name
    if tool_name == "deno":
        return tag_name.removeprefix("v")
    if tool_name == "ffmpeg":
        return None
    raise UpstreamMonitorError(f"Unsupported tool for tag extraction: {tool_name!r}")


def select_highest_eligible_release(
    tool_name: str,
    releases: list[dict[str, Any]],
) -> tuple[dict[str, Any], str | None, str] | None:
    """Select the highest eligible release by version or dated FFmpeg tag."""
    tag_pattern = TOOL_TAG_PATTERNS[tool_name]
    best: tuple[Any, dict[str, Any], str | None, str] | None = None

    for rel in releases:
        if rel.get("draft") is True or rel.get("prerelease") is True:
            continue
        tag = rel.get("tag_name")
        if not isinstance(tag, str) or not tag_pattern.match(tag):
            continue
        version = _extract_version_from_tag(tool_name, tag)
        key = release_comparison_key(tool_name, version=version, release_tag=tag)
        if best is None or key > best[0]:
            best = (key, rel, version, tag)

    if best is None:
        return None
    return best[1], best[2], best[3]


def release_comparison_key(
    tool_name: str,
    *,
    version: str | None = None,
    release_tag: str | None = None,
) -> Any:
    """Return the canonical ordering key for comparing two releases of a tool.

    FFmpeg is ordered by its dated autobuild release_tag; yt-dlp and Deno are
    ordered by their manifest version.
    """
    if tool_name == "ffmpeg":
        if not isinstance(release_tag, str) or not release_tag:
            raise UpstreamMonitorError("FFmpeg comparison requires a non-empty release_tag")
        return _parse_version_key("ffmpeg", release_tag)
    if not isinstance(version, str) or not version:
        raise UpstreamMonitorError(f"{tool_name}: comparison requires a non-empty version")
    return _parse_version_key(tool_name, version)


def expected_release_url(upstream_repo: str, release_tag: str) -> str:
    return f"https://github.com/{upstream_repo}/releases/tag/{release_tag}"


def expected_download_url(upstream_repo: str, release_tag: str, filename: str) -> str:
    return f"https://github.com/{upstream_repo}/releases/download/{release_tag}/{filename}"


def expected_branch_name(tool_name: str) -> str:
    return f"deps/update-{tool_name}"


def expected_pr_title(
    tool_name: str,
    *,
    new_version: str,
    new_release_tag: str,
) -> str:
    label = new_release_tag if tool_name == "ffmpeg" else new_version
    return f"deps({tool_name}): update to {label}"


def expected_gpg_status(tool_name: str, *, fingerprint: str | None = None) -> str:
    if tool_name == "yt-dlp":
        if not isinstance(fingerprint, str) or not GPG_FINGERPRINT_RE.match(fingerprint):
            raise UpstreamMonitorError(f"yt-dlp: invalid pinned GPG fingerprint ({fingerprint!r})")
        return f"Verified (pinned fingerprint: {fingerprint})"
    return "N/A (not published by upstream)"


_expected_download_url = expected_download_url


def _validate_release_asset_url(
    actual_url: Any,
    *,
    upstream_repo: str,
    release_tag: str,
    filename: str,
    label: str,
) -> str:
    expected = expected_download_url(upstream_repo, release_tag, filename)
    if not isinstance(actual_url, str) or actual_url != expected:
        raise UpstreamMonitorError(
            f"{label}: download URL mismatch (expected {expected!r}, got {actual_url!r})"
        )
    return actual_url


def _index_release_assets(
    release: dict[str, Any],
    *,
    tool_name: str,
    release_tag: str,
) -> dict[str, str]:
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        raise UpstreamMonitorError(
            f"{tool_name}: release {release_tag!r} has missing or malformed 'assets' list "
            f"(got {type(raw_assets).__name__})"
        )

    indexed: dict[str, str] = {}
    for item in raw_assets:
        if not isinstance(item, dict):
            raise UpstreamMonitorError(
                f"{tool_name}: release {release_tag!r} contains malformed asset entry "
                f"(expected mapping, got {type(item).__name__})"
            )
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise UpstreamMonitorError(
                f"{tool_name}: release {release_tag!r} contains asset entry with missing or malformed 'name'"
            )
        url = item.get("browser_download_url")
        if not isinstance(url, str) or not url.strip():
            raise UpstreamMonitorError(
                f"{tool_name}: release {release_tag!r} contains asset entry {name!r} "
                "with missing or malformed 'browser_download_url'"
            )
        if tool_name == "ffmpeg" and name in indexed and (
            name == "checksums.sha256"
            or any(pattern.fullmatch(name) for pattern, _ in FFMPEG_ASSET_PATTERNS.values())
        ):
            raise UpstreamMonitorError(
                f"ffmpeg: release {release_tag!r} contains duplicate asset name {name!r}"
            )
        indexed[name] = url
    return indexed


def _require_yt_dlp_gpg_config(tool_cfg: dict[str, Any]) -> tuple[str, str]:
    """Explicitly enforce pinned yt-dlp GPG verification config (fail-closed)."""
    gpg_cfg = tool_cfg.get("gpg_verification")
    if not isinstance(gpg_cfg, dict) or gpg_cfg.get("enabled") is not True:
        raise UpstreamMonitorError(
            "yt-dlp: gpg_verification must be present and enabled=true in manifest (fail-closed)"
        )
    pub_url = gpg_cfg.get("public_key_url")
    parsed = urlparse(pub_url) if isinstance(pub_url, str) else None
    if not parsed or parsed.scheme != "https" or not parsed.netloc:
        raise UpstreamMonitorError(
            f"yt-dlp: invalid gpg_verification.public_key_url ({pub_url!r})"
        )
    fpr = gpg_cfg.get("fingerprint")
    if not isinstance(fpr, str) or not GPG_FINGERPRINT_RE.match(fpr):
        raise UpstreamMonitorError(
            f"yt-dlp: invalid or missing pinned gpg_verification.fingerprint ({fpr!r})"
        )
    return pub_url, fpr


def _build_ffmpeg_candidate(
    original_data: dict[str, Any],
    assets_by_name: dict[str, str],
    new_tag: str,
) -> tuple[dict[str, Any] | None, list[str]]:
    tool_cfg = original_data["tools"]["ffmpeg"]
    upstream_repo = tool_cfg["upstream_repo"]
    matched_by_target: dict[str, tuple[str, str, str]] = {}
    missing: list[str] = []

    for target in SUPPORTED_TARGETS:
        pattern, extension = FFMPEG_ASSET_PATTERNS[target]
        matches: list[tuple[str, str]] = []
        for filename in assets_by_name:
            match = pattern.fullmatch(filename)
            if match:
                matches.append((filename, match.group(1)))

        if len(matches) > 1:
            filenames = sorted(filename for filename, _ in matches)
            raise UpstreamMonitorError(
                f"ffmpeg: release {new_tag!r} has multiple matching archives "
                f"for {target}: {filenames}"
            )
        if not matches:
            missing.append(f"{target} archive")
        else:
            filename, revision = matches[0]
            matched_by_target[target] = (filename, revision, extension)

    if "checksums.sha256" not in assets_by_name:
        missing.append("checksums.sha256")
    if missing:
        return None, missing

    revisions = {
        target: revision
        for target, (_, revision, _) in matched_by_target.items()
    }
    if len(set(revisions.values())) != 1:
        raise UpstreamMonitorError(
            f"ffmpeg: release {new_tag!r} has conflicting build revisions "
            f"across targets: {revisions}"
        )

    new_version = next(iter(revisions.values()))
    candidate = copy.deepcopy(original_data)
    ffmpeg = candidate["tools"]["ffmpeg"]
    ffmpeg["version"] = new_version
    ffmpeg["build_id"] = f"ffmpeg-{new_version}"
    ffmpeg["release_tag"] = new_tag
    ffmpeg["release_url"] = expected_release_url(upstream_repo, new_tag)
    ffmpeg["checksum_source_url"] = _validate_release_asset_url(
        assets_by_name["checksums.sha256"],
        upstream_repo=upstream_repo,
        release_tag=new_tag,
        filename="checksums.sha256",
        label="ffmpeg.checksum_source_url",
    )

    for target, (filename, _, extension) in matched_by_target.items():
        archive_root = filename.removesuffix(extension)
        executable_extension = ".exe" if target.startswith("windows-") else ""
        asset = ffmpeg["assets"][target]
        asset["filename"] = filename
        asset["url"] = _validate_release_asset_url(
            assets_by_name[filename],
            upstream_repo=upstream_repo,
            release_tag=new_tag,
            filename=filename,
            label=f"ffmpeg.{target}.url",
        )
        asset["archive_type"] = extension.removeprefix(".")
        asset["extract_paths"] = {
            "ffmpeg": f"{archive_root}/bin/ffmpeg{executable_extension}",
            "ffprobe": f"{archive_root}/bin/ffprobe{executable_extension}",
        }
        asset["sha256"] = None

    return candidate, []


def _check_required_assets_and_build_candidate(
    tool_name: str,
    original_data: dict[str, Any],
    release: dict[str, Any],
    new_version: str | None,
    new_tag: str,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Verify required uploads and return the candidate or missing assets."""
    assets_by_name = _index_release_assets(
        release,
        tool_name=tool_name,
        release_tag=new_tag,
    )

    if tool_name == "ffmpeg":
        return _build_ffmpeg_candidate(original_data, assets_by_name, new_tag)

    tool_cfg = original_data["tools"][tool_name]
    upstream_repo = tool_cfg["upstream_repo"]

    missing: list[str] = []
    for target in SUPPORTED_TARGETS:
        fname = tool_cfg["assets"][target]["filename"]
        if fname not in assets_by_name:
            missing.append(fname)

    if tool_name == "yt-dlp":
        for extra in ("SHA2-256SUMS", "SHA2-256SUMS.sig"):
            if extra not in assets_by_name:
                missing.append(extra)
    elif tool_name == "deno":
        for target in SUPPORTED_TARGETS:
            fname = tool_cfg["assets"][target]["filename"]
            sum_name = f"{fname}.sha256sum"
            if sum_name not in assets_by_name:
                missing.append(sum_name)

    if missing:
        return None, missing

    candidate = copy.deepcopy(original_data)
    c_tool = candidate["tools"][tool_name]
    c_tool["version"] = new_version
    c_tool["release_tag"] = new_tag
    c_tool["release_url"] = expected_release_url(upstream_repo, new_tag)

    if tool_name == "yt-dlp":
        _require_yt_dlp_gpg_config(c_tool)
        c_tool["checksum_source_url"] = _validate_release_asset_url(
            assets_by_name["SHA2-256SUMS"],
            upstream_repo=upstream_repo,
            release_tag=new_tag,
            filename="SHA2-256SUMS",
            label="yt-dlp.checksum_source_url",
        )
        c_tool["signature_source_url"] = _validate_release_asset_url(
            assets_by_name["SHA2-256SUMS.sig"],
            upstream_repo=upstream_repo,
            release_tag=new_tag,
            filename="SHA2-256SUMS.sig",
            label="yt-dlp.signature_source_url",
        )

    for target in SUPPORTED_TARGETS:
        c_asset = c_tool["assets"][target]
        fname = c_asset["filename"]
        c_asset["url"] = _validate_release_asset_url(
            assets_by_name[fname],
            upstream_repo=upstream_repo,
            release_tag=new_tag,
            filename=fname,
            label=f"{tool_name}.{target}.url",
        )
        if tool_name == "deno":
            sum_name = f"{fname}.sha256sum"
            c_asset["checksum_url"] = _validate_release_asset_url(
                assets_by_name[sum_name],
                upstream_repo=upstream_repo,
                release_tag=new_tag,
                filename=sum_name,
                label=f"{tool_name}.{target}.checksum_url",
            )
        c_asset["sha256"] = None

    return candidate, []


# ---------- Sanitization, PR Report & Atomic IO ----------
def sanitize_changelog(raw_body: Any) -> str:
    if not isinstance(raw_body, str) or not raw_body.strip():
        return "_No release notes provided by upstream._"
    text = HTML_COMMENT_RE.sub("", raw_body)
    text = HTML_TAG_RE.sub("", text)
    text = MENTION_RE.sub(r"`@\1`", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    text = MULTI_BLANK_RE.sub("\n\n", text)

    lines = text.splitlines()
    truncated = False
    if len(lines) > MAX_CHANGELOG_LINES:
        lines = lines[:MAX_CHANGELOG_LINES]
        truncated = True
    excerpt = "\n".join(lines)
    if len(excerpt) > MAX_CHANGELOG_CHARS:
        excerpt = excerpt[:MAX_CHANGELOG_CHARS].rstrip()
        truncated = True
    if truncated:
        excerpt += "\n\n_(Truncated — see official release link for full changelog.)_"
    return excerpt


def render_pr_report(result: ToolCheckResult) -> str:
    lines = [
        f"## Dependency Update: `{result.tool}`",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| **Tool** | `{result.tool}` |",
        (
            f"| **Previous version** | `{result.old_version}` (tag: `{result.old_release_tag}`, build ID: `{result.old_build_id}`) |"
            if result.old_build_id
            else f"| **Previous version** | `{result.old_version}` (tag: `{result.old_release_tag}`) |"
        ),
        (
            f"| **Proposed version** | `{result.new_version}` (tag: `{result.new_release_tag}`, build ID: `{result.new_build_id}`) |"
            if result.new_build_id
            else f"| **Proposed version** | `{result.new_version}` (tag: `{result.new_release_tag}`) |"
        ),
        f"| **Official release** | {result.release_url} |",
        f"| **SHA-256 verification** | {result.verification_summary} |",
        f"| **GPG verification** | {result.gpg_status} |",
        f"| **Manifest validation** | {result.manifest_validation} |",
        "",
        "### Asset Changes",
        "",
        "| Target | Asset | Previous SHA-256 | Proposed SHA-256 |",
        "|---|---|---|---|",
    ]
    for item in result.asset_changes:
        lines.append(
            f"| `{item['target']}` | `{item['filename']}` | `{item['old_sha256']}` | `{item['new_sha256']}` |"
        )
    lines.extend([
        "",
        "### Upstream Changelog Excerpt",
        "",
        result.changelog_excerpt or "_No release notes provided by upstream._",
        "",
    ])
    return "\n".join(lines)


def write_text_atomically(dest: Path, content: str) -> None:
    """Write text to a temp file in dest.parent and atomically replace dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{dest.name}.",
            suffix=".tmp",
            dir=dest.parent,
        )
        tmp_path = Path(tmp_name)
        # The handoff compares serialized output byte for byte on every platform.
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# ---------- Core Orchestration ----------
def _verify_all_downloaded_assets(
    candidate: dict[str, Any],
    tool_name: str,
    *,
    asset_downloader: Callable[[str, Path], Path] = download_file,
) -> None:
    tool_cfg = candidate["tools"][tool_name]
    with tempfile.TemporaryDirectory(prefix=f"downlow_verify_{tool_name}_") as tmp:
        tmp_dir = Path(tmp)
        for target in SUPPORTED_TARGETS:
            asset = tool_cfg["assets"][target]
            dest = tmp_dir / f"{target}-{asset['filename']}"
            try:
                asset_downloader(asset["url"], dest)
                verify_sha256(
                    dest,
                    asset["sha256"],
                    label=f"{tool_name}/{target} ({asset['filename']})",
                )
            except ToolFetchError as exc:
                raise UpstreamMonitorError(str(exc)) from exc


def check_tool_update(
    tool_name: str,
    manifest_path: Path,
    *,
    write: bool = False,
    verify_downloads: bool = False,
    report_out: Path | None = None,
    json_out: Path | None = None,
    github_token: str | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_rate_limit_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS,
    api_fetcher: Callable[[str, dict[str, str], int], tuple[Any, dict[str, str]]] = default_api_fetcher,
    bytes_fetcher: Callable[[str], bytes] = fetch_bytes,
    asset_downloader: Callable[[str, Path], Path] = download_file,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.time,
) -> ToolCheckResult:
    validate_output_paths(manifest_path, report_out=report_out, json_out=json_out)

    if tool_name in DEFERRED_TOOLS:
        raise UpstreamMonitorError(
            f"Tool '{tool_name}' monitoring is deferred to Batch 3 Task 3 and is not yet supported."
        )
    if tool_name not in SUPPORTED_MONITOR_TOOLS:
        raise UpstreamMonitorError(f"Unsupported tool: {tool_name!r}")

    original_data = load_manifest(manifest_path)
    base_errors, _ = validate_manifest_data(original_data, require_checksums=False)
    if base_errors:
        raise UpstreamMonitorError(
            f"Baseline manifest validation failed: {'; '.join(base_errors)}"
        )

    tool_cfg = original_data["tools"][tool_name]
    if tool_name == "yt-dlp":
        _require_yt_dlp_gpg_config(tool_cfg)

    current_version = str(tool_cfg["version"])
    current_tag = str(tool_cfg["release_tag"])
    current_build_id = str(tool_cfg["build_id"]) if tool_name == "ffmpeg" else None
    upstream_repo = str(tool_cfg["upstream_repo"])

    releases = fetch_github_releases(
        upstream_repo,
        github_token=github_token,
        max_pages=max_pages,
        max_rate_limit_wait=max_rate_limit_wait,
        api_fetcher=api_fetcher,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    selected = select_highest_eligible_release(tool_name, releases)
    if selected is None:
        return ToolCheckResult(
            tool=tool_name,
            status="up_to_date",
            old_version=current_version,
            old_release_tag=current_tag,
            old_build_id=current_build_id,
            detail="No eligible upstream releases found.",
        )

    release, new_version, new_tag = selected
    current_order_value = current_tag if tool_name == "ffmpeg" else current_version
    if release_comparison_key(
        tool_name, version=new_version, release_tag=new_tag
    ) <= release_comparison_key(
        tool_name, version=current_version, release_tag=current_tag
    ):
        current_label = "release" if tool_name == "ffmpeg" else "version"
        return ToolCheckResult(
            tool=tool_name,
            status="up_to_date",
            old_version=current_version,
            old_release_tag=current_tag,
            old_build_id=current_build_id,
            detail=f"Already at latest eligible {current_label} ({current_order_value}).",
        )

    candidate, missing_assets = _check_required_assets_and_build_candidate(
        tool_name,
        original_data,
        release,
        new_version,
        new_tag,
    )
    if missing_assets or candidate is None:
        return ToolCheckResult(
            tool=tool_name,
            status="pending_assets",
            old_version=current_version,
            new_version=new_version,
            old_release_tag=current_tag,
            new_release_tag=new_tag,
            old_build_id=current_build_id,
            release_url=expected_release_url(upstream_repo, new_tag),
            missing_assets=missing_assets,
            detail=f"Newest eligible release {new_tag} is missing required uploads: {', '.join(missing_assets)}",
        )

    # Resolve authoritative upstream checksums (and pinned GPG verification for yt-dlp)
    try:
        resolved = resolve_upstream_checksums(
            candidate,
            fetcher=bytes_fetcher,
            verify_gpg=True if tool_name == "yt-dlp" else None,
            tool_names=[tool_name],
        )
    except ChecksumSyncError as exc:
        raise UpstreamMonitorError(str(exc)) from exc

    apply_checksums_to_manifest(candidate, resolved)
    cand_errors, _ = validate_manifest_data(candidate, require_checksums=True)
    if cand_errors:
        raise UpstreamMonitorError(
            f"Candidate manifest failed strict validation: {'; '.join(cand_errors)}"
        )

    must_verify_downloads = write or verify_downloads
    if must_verify_downloads:
        _verify_all_downloaded_assets(
            candidate,
            tool_name,
            asset_downloader=asset_downloader,
        )
        verification_summary = EXPECTED_WRITE_VERIFICATION_SUMMARY
    else:
        verification_summary = EXPECTED_PREVIEW_VERIFICATION_SUMMARY

    gpg_status = expected_gpg_status(
        tool_name,
        fingerprint=(
            candidate["tools"]["yt-dlp"]["gpg_verification"]["fingerprint"]
            if tool_name == "yt-dlp"
            else None
        ),
    )

    asset_changes = [
        {
            "target": target,
            "filename": candidate["tools"][tool_name]["assets"][target]["filename"],
            "old_sha256": tool_cfg["assets"][target].get("sha256"),
            "new_sha256": candidate["tools"][tool_name]["assets"][target].get("sha256"),
        }
        for target in SUPPORTED_TARGETS
    ]

    resolved_new_version = str(candidate["tools"][tool_name]["version"])
    resolved_new_build_id = (
        str(candidate["tools"][tool_name]["build_id"])
        if candidate["tools"][tool_name].get("build_id")
        else None
    )

    result = ToolCheckResult(
        tool=tool_name,
        status="written" if write else "update_available",
        old_version=current_version,
        new_version=resolved_new_version,
        old_release_tag=current_tag,
        new_release_tag=new_tag,
        old_build_id=current_build_id,
        new_build_id=resolved_new_build_id,
        release_url=candidate["tools"][tool_name]["release_url"],
        branch=expected_branch_name(tool_name),
        pr_title=expected_pr_title(
            tool_name,
            new_version=resolved_new_version,
            new_release_tag=new_tag,
        ),
        verification_summary=verification_summary,
        gpg_status=gpg_status,
        manifest_validation=EXPECTED_MANIFEST_VALIDATION,
        asset_changes=asset_changes,
        changelog_excerpt=sanitize_changelog(release.get("body")),
    )

    # Serialize candidate YAML in memory before touching disk
    candidate_yaml = dump_manifest_yaml(candidate) if write else None

    # Write report and JSON outputs BEFORE final manifest replacement
    if report_out is not None:
        write_text_atomically(report_out, render_pr_report(result))
    if json_out is not None:
        write_text_atomically(json_out, json.dumps(result.to_dict(), indent=2) + "\n")

    # Final commit step: replace manifest only in --write mode and only if changed
    if write and candidate_yaml is not None and candidate != original_data:
        write_text_atomically(manifest_path, candidate_yaml)

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check upstream GitHub releases for Downlow bundled dependencies."
    )
    parser.add_argument(
        "--manifest",
        default="config/tool-versions.yml",
        help="Path to tool-versions.yml (default: config/tool-versions.yml)",
    )
    parser.add_argument(
        "--tool",
        default="all",
        choices=ALL_TOOL_CHOICES,
        help="Tool to check (default: all; --write and --report-out require a single named tool)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Download and verify 4/4 assets and atomically update the manifest.",
    )
    parser.add_argument(
        "--verify-downloads",
        action="store_true",
        help="Download and verify 4/4 assets even in read-only preview mode.",
    )
    parser.add_argument(
        "--report-out",
        help="Optional path to write Markdown PR report (requires a single named --tool).",
    )
    parser.add_argument(
        "--json-out",
        help="Optional path to write machine-readable JSON status summary.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"Maximum GitHub API release pages to scan (default: {DEFAULT_MAX_PAGES}).",
    )
    args = parser.parse_args(argv)

    if args.write and args.tool == "all":
        parser.error("--write requires a single named --tool (cannot be used with --tool all)")
    if args.report_out and args.tool == "all":
        parser.error("--report-out requires a single named --tool (cannot be used with --tool all)")

    manifest_path = Path(args.manifest).resolve()
    report_path = Path(args.report_out).resolve() if args.report_out else None
    json_path = Path(args.json_out).resolve() if args.json_out else None

    try:
        validate_output_paths(manifest_path, report_out=report_path, json_out=json_path)
    except UpstreamMonitorError as exc:
        parser.error(str(exc))

    github_token = os.environ.get("GITHUB_TOKEN") or None

    try:
        if args.tool == "all":
            results: list[ToolCheckResult] = []
            for name in SUPPORTED_MONITOR_TOOLS:
                results.append(
                    check_tool_update(
                        name,
                        manifest_path,
                        write=False,
                        verify_downloads=args.verify_downloads,
                        github_token=github_token,
                        max_pages=args.max_pages,
                    )
                )
            for deferred in DEFERRED_TOOLS:
                results.append(
                    ToolCheckResult(
                        tool=deferred,
                        status="deferred",
                        detail=f"{deferred} monitoring is deferred to Batch 3 Task 3.",
                    )
                )
            if json_path is not None:
                write_text_atomically(
                    json_path,
                    json.dumps({"results": [r.to_dict() for r in results]}, indent=2) + "\n",
                )
            for r in results:
                print(f"[{r.tool}] {r.status}: {r.detail or r.new_version or ''}".strip())
            return 0

        res = check_tool_update(
            args.tool,
            manifest_path,
            write=args.write,
            verify_downloads=args.verify_downloads,
            report_out=report_path,
            json_out=json_path,
            github_token=github_token,
            max_pages=args.max_pages,
        )
        if json_path is not None and res.status in ("up_to_date", "pending_assets"):
            write_text_atomically(json_path, json.dumps(res.to_dict(), indent=2) + "\n")
        print(f"[{res.tool}] {res.status}: {res.detail or res.new_version or ''}".strip())
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
