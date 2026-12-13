#!/usr/bin/env python3
"""Manifest-driven, fail-closed dependency downloader and extractor for Downlow."""
from __future__ import annotations
from email.utils import parsedate_to_datetime

import argparse
import hashlib
import hmac
import http.client
import os
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.validate_manifest import (
    SUPPORTED_TARGETS,
    get_release_archive,
    get_target_assets,
    load_manifest,
    render_versions_txt,
    validate_manifest_data,
)

CHUNK_SIZE = 1024 * 1024
USER_AGENT = "Downlow-Packager/1.0 (+https://github.com/sticksnstonesHURT/downlow)"


class ToolFetchError(RuntimeError):
    """Raised when downloading, verifying, or extracting a bundled tool fails."""


def compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected_sha256: str | None, *, label: str) -> str:
    """Verify file SHA-256 against expected manifest hash (fail-closed)."""
    if not expected_sha256 or not isinstance(expected_sha256, str):
        raise ToolFetchError(
            f"{label}: missing expected SHA-256 checksum in manifest (fail-closed)"
        )
    actual = compute_sha256(path)
    if not hmac.compare_digest(actual.lower(), expected_sha256.lower()):
        raise ToolFetchError(
            f"{label}: SHA-256 mismatch! expected={expected_sha256.lower()} actual={actual.lower()}"
        )
    return actual

def _get_retry_after(exc: urllib.error.HTTPError) -> int | None:
    if exc.code not in {429, 503}:
        return None

    value = exc.headers.get("Retry-After")
    if not value:
        return None

    try:
        delay = int(value)
    except ValueError:
        try:
            retry_time = parsedate_to_datetime(value)
            delay = retry_time.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            return None

    return min(10, max(0, int(delay)))


def download_file(url: str, dest: Path, *, timeout: int = 120) -> Path:
    """Download a file with retries and atomic destination replacement."""
    max_attempts = 3
    retryable_statuses = {429, 500, 502, 503, 504}

    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT},
    )

    dest.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(max_attempts):
        temp_path = None

        try:
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{dest.name}.",
                suffix=".part",
                dir=dest.parent,
            )
            temp_path = Path(temp_name)

            with os.fdopen(fd, "wb") as out:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    shutil.copyfileobj(resp, out, length=CHUNK_SIZE)

            os.replace(temp_path, dest)
            return dest

        except urllib.error.HTTPError as exc:
            if exc.code not in retryable_statuses:
                raise ToolFetchError(
                    f"Download failed with HTTP {exc.code}: {url}"
                ) from exc
            error = exc

        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
        ) as exc:
            error = exc

        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

        if attempt == max_attempts - 1:
            raise ToolFetchError(
                f"Download failed after {max_attempts} attempts: {url}: {error}"
            ) from error

        delay = 2 ** attempt

        if isinstance(error, urllib.error.HTTPError):
            retry_after = _get_retry_after(error)
            if retry_after is not None:
                delay = retry_after

        print(
            f"Download attempt {attempt + 1}/{max_attempts} failed; "
            f"retrying in {delay}s: {error}",
            file=sys.stderr,
        )
        time.sleep(delay)

    raise ToolFetchError(f"Download failed: {url}")


def _validate_member_path(member_path: str) -> str:
    norm = member_path.replace("\\", "/")
    if not norm or norm.startswith("/") or norm.startswith("../"):
        raise ToolFetchError(f"Unsafe archive member path: {member_path!r}")
    parts = Path(norm).parts
    if any(part in ("..", "") for part in parts):
        raise ToolFetchError(f"Unsafe archive member path: {member_path!r}")
    if ":" in parts[0]:
        raise ToolFetchError(f"Unsafe archive member path (drive prefix): {member_path!r}")
    return norm


def _output_binary_name(binary_name: str, target: str) -> str:
    if target.startswith("windows-") and not binary_name.endswith(".exe"):
        return f"{binary_name}.exe"
    return binary_name


def _write_executable(src_stream, dest_path: Path, *, target: str) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with dest_path.open("wb") as out:
        shutil.copyfileobj(src_stream, out, length=CHUNK_SIZE)
    if not target.startswith("windows-"):
        dest_path.chmod(0o755)


def extract_verified_asset(
    archive_path: Path,
    *,
    archive_type: str,
    extract_paths: dict[str, str] | None,
    binaries: list[str],
    output_dir: Path,
    target: str,
) -> list[Path]:
    """Safely extract only the manifest-declared binaries from a verified asset."""
    extracted: list[Path] = []

    if archive_type == "binary":
        if len(binaries) != 1:
            raise ToolFetchError(
                f"archive_type 'binary' expects exactly 1 binary, got {binaries!r}"
            )
        dest = output_dir / _output_binary_name(binaries[0], target)
        with archive_path.open("rb") as src:
            _write_executable(src, dest, target=target)
        extracted.append(dest)
        return extracted

    if not isinstance(extract_paths, dict):
        raise ToolFetchError(f"Missing extract_paths for archive_type {archive_type!r}")

    if archive_type == "zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            members = {}

            for info in zf.infolist():
                raw_name = info.filename.replace("\\", "/")

                if info.is_dir() and raw_name in {".", "./"}:
                    continue

                validated_name = _validate_member_path(raw_name)
                norm_name = PurePosixPath(validated_name).as_posix()

                if norm_name in members:
                    raise ToolFetchError(
                        f"Duplicate normalized ZIP member path: {norm_name!r}"
                    )

                members[norm_name] = info

            for bin_name in binaries:
                wanted = _validate_member_path(extract_paths[bin_name])
                info = members.get(wanted)
                if info is None:
                    raise ToolFetchError(
                        f"Expected member {wanted!r} not found in ZIP {archive_path.name}"
                    )
                if info.is_dir():
                    raise ToolFetchError(
                        f"Archive member {wanted!r} is a directory, expected regular file"
                    )
                unix_mode = info.external_attr >> 16
                if stat.S_ISLNK(unix_mode):
                    raise ToolFetchError(
                        f"Refusing to extract symlink member {wanted!r} from ZIP {archive_path.name}"
                    )
                dest = output_dir / _output_binary_name(bin_name, target)
                with zf.open(info, "r") as src:
                    _write_executable(src, dest, target=target)
                extracted.append(dest)
        return extracted

    if archive_type == "tar.xz":
        with tarfile.open(archive_path, "r:xz") as tf:
            members = {}

            for member in tf.getmembers():
                raw_name = member.name.replace("\\", "/")

                if member.isdir() and raw_name in {".", "./"}:
                    continue
                validated_name = _validate_member_path(raw_name)
                norm_name = PurePosixPath(validated_name).as_posix()

                if norm_name in members:
                    raise ToolFetchError(
                        f"Duplicate normalized TAR.XZ member path: {norm_name!r}"
                    )

                members[norm_name] = member
            for bin_name in binaries:
                wanted = _validate_member_path(extract_paths[bin_name])
                member = members.get(wanted)
                if member is None:
                    raise ToolFetchError(
                        f"Expected member {wanted!r} not found in TAR.XZ {archive_path.name}"
                    )
                if not member.isfile() or member.issym() or member.islnk():
                    raise ToolFetchError(
                        f"Refusing to extract non-regular member {wanted!r} from TAR.XZ {archive_path.name}"
                    )
                src = tf.extractfile(member)
                if src is None:
                    raise ToolFetchError(
                        f"Could not read member {wanted!r} from {archive_path.name}"
                    )
                dest = output_dir / _output_binary_name(bin_name, target)
                with src:
                    _write_executable(src, dest, target=target)
                extracted.append(dest)
        return extracted

    raise ToolFetchError(f"Unsupported archive_type: {archive_type!r}")


def fetch_and_bundle_tools(
    manifest_data: dict[str, Any],
    *,
    target: str,
    output_dir: Path,
    versions_out: Path | None = None,
    release_version: str = "dev",
    downloader=download_file,
) -> list[Path]:
    """Validate manifest strictly (fail-closed), download, verify SHA-256, and extract tools."""
    errors, _ = validate_manifest_data(manifest_data, require_checksums=True)
    if errors:
        joined = "\n  - ".join(errors)
        raise ToolFetchError(
            f"Manifest failed strict checksum validation (fail-closed):\n  - {joined}"
        )

    target_assets = get_target_assets(manifest_data, target)
    output_dir.mkdir(parents=True, exist_ok=True)
    installed: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="downlow_fetch_") as tmp:
        tmp_dir = Path(tmp)
        for tool_name, entry in target_assets.items():
            asset = entry["asset"]
            filename = asset["filename"]
            url = asset["url"]
            expected_sha = asset["sha256"]
            download_dest = tmp_dir / filename

            print(f"[{target}] Downloading {tool_name} ({entry['version']}): {filename}")
            downloader(url, download_dest)

            actual_sha = verify_sha256(
                download_dest,
                expected_sha,
                label=f"{tool_name}/{target} ({filename})",
            )
            print(f"[{target}] Verified SHA-256 for {filename}: {actual_sha}")

            extracted = extract_verified_asset(
                download_dest,
                archive_type=asset["archive_type"],
                extract_paths=asset.get("extract_paths"),
                binaries=entry["binaries"],
                output_dir=output_dir,
                target=target,
            )
            installed.extend(extracted)

    if versions_out is not None:
        versions_out.parent.mkdir(parents=True, exist_ok=True)
        versions_out.write_text(
            render_versions_txt(manifest_data, target=target, release_version=release_version),
            encoding="utf-8",
        )
        print(f"[{target}] Wrote version manifest to {versions_out}")

    return installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Download, verify, and extract bundled tools from config/tool-versions.yml."
    )
    parser.add_argument(
        "--manifest",
        default="config/tool-versions.yml",
        help="Path to tool-versions.yml (default: config/tool-versions.yml)",
    )
    parser.add_argument(
        "--target",
        required=True,
        choices=SUPPORTED_TARGETS,
        help="Target platform (windows-x64, windows-arm64, linux-x64, linux-arm64)",
    )
    parser.add_argument(
        "--output-dir",
        help="Destination bin/ directory for extracted executables (e.g. dist/yt/bin)",
    )
    parser.add_argument(
        "--versions-out",
        help="Optional output path for generated VERSIONS.txt (e.g. dist/yt/VERSIONS.txt)",
    )
    parser.add_argument(
        "--release-version",
        default="dev",
        help="Downlow release version label for VERSIONS.txt (default: dev)",
    )
    parser.add_argument(
        "--print-archive-name",
        action="store_true",
        help="Print the manifest's release archive filename for --target and exit.",
    )
    args = parser.parse_args(argv)

    try:
        data = load_manifest(Path(args.manifest).resolve())
        if args.print_archive_name:
            print(get_release_archive(data, args.target))
            return 0
        if not args.output_dir:
            parser.error("--output-dir is required unless --print-archive-name is specified")
        fetch_and_bundle_tools(
            data,
            target=args.target,
            output_dir=Path(args.output_dir).resolve(),
            versions_out=Path(args.versions_out).resolve() if args.versions_out else None,
            release_version=args.release_version,
        )
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
