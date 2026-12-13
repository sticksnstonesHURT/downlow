#!/usr/bin/env python3
"""Validate and query Downlow's central dependency manifest (config/tool-versions.yml)."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlparse

import yaml

try:
    from packaging.version import InvalidVersion, Version as PackagingVersion
except ImportError:  # pragma: no cover - fallback when packaging is not installed
    InvalidVersion = ValueError  # type: ignore[assignment]
    PackagingVersion = None  # type: ignore[assignment]

SUPPORTED_TARGETS: tuple[str, ...] = (
    "windows-x64",
    "windows-arm64",
    "linux-x64",
    "linux-arm64",
)

EXPECTED_RELEASE_ARCHIVES: dict[str, str] = {
    "windows-x64": "downlow-windows-x64.zip",
    "windows-arm64": "downlow-windows-arm64.zip",
    "linux-x64": "downlow-linux-x64.tar.gz",
    "linux-arm64": "downlow-linux-arm64.tar.gz",
}

REQUIRED_TOOLS: dict[str, tuple[str, ...]] = {
    "yt-dlp": ("yt-dlp",),
    "ffmpeg": ("ffmpeg", "ffprobe"),
    "deno": ("deno",),
}

REQUIRED_PYTHON_PACKAGES: tuple[str, ...] = ("pyinstaller", "pytest", "pyyaml")

ALLOWED_ARCHIVE_TYPES: frozenset[str] = frozenset({"binary", "zip", "tar.xz"})

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
GPG_FINGERPRINT_RE = re.compile(r"^[0-9A-F]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PYTHON_VERSION_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
STRICT_REQUIREMENT_RE = re.compile(
    r"^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==(\S+)$"
)
INLINE_COMMENT_RE = re.compile(r"\s+#.*$")
PEP503_SEP_RE = re.compile(r"[-_.]+")

TOOL_VERSION_PATTERNS: dict[str, re.Pattern[str]] = {
    "yt-dlp": re.compile(r"^\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$"),
    "ffmpeg": re.compile(r"^(?:N-\d+-g[0-9a-f]{7,}|\d+\.\d+(?:\.\d+)?)$"),
    "deno": re.compile(r"^\d+\.\d+\.\d+$"),
}
TOOL_TAG_PATTERNS: dict[str, re.Pattern[str]] = {
    "yt-dlp": re.compile(r"^\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$"),
    "ffmpeg": re.compile(r"^autobuild-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}$"),
    "deno": re.compile(r"^v\d+\.\d+\.\d+$"),
}
FLOATING_URL_MARKERS: tuple[str, ...] = (
    "/releases/latest",
    "/download/latest/",
    "latest-win",
    "latest-linux",
)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def normalize_package_name(name: str) -> str:
    """Normalize a Python package name per PEP 503."""
    return PEP503_SEP_RE.sub("-", name).lower()


def normalize_gpg_fingerprint(value: Any) -> str:
    """Normalize a 40-hex GPG key fingerprint to uppercase compact form."""
    if not isinstance(value, str):
        raise ValueError(f"GPG fingerprint must be a 40-character hex string (got {value!r})")
    normalized = "".join(value.split()).upper()
    if not GPG_FINGERPRINT_RE.match(normalized):
        raise ValueError(
            f"GPG fingerprint must be exactly 40 hexadecimal characters (got {value!r})"
        )
    return normalized


def dump_manifest_yaml(data: dict[str, Any]) -> str:
    """Serialize manifest data with consistent YAML formatting."""
    return yaml.safe_dump(data, sort_keys=False, width=120)


def _validate_https_url(
    url: Any,
    field: str,
    errors: list[str],
    *,
    disallow_floating: bool = True,
) -> None:
    if not _is_non_empty_str(url):
        errors.append(f"{field}: must be a non-empty HTTPS URL string")
        return
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        errors.append(f"{field}: must be a valid https:// URL (got {url!r})")
        return
    if disallow_floating:
        lower = url.lower()
        for marker in FLOATING_URL_MARKERS:
            if marker in lower:
                errors.append(f"{field}: floating/latest URL is not allowed ({url!r})")
                return


def _validate_repo_relative_path(raw_path: Any, field: str, errors: list[str]) -> str | None:
    """Validate that a manifest path is a safe relative path within the repository."""
    if not _is_non_empty_str(raw_path):
        errors.append(f"{field}: must be a non-empty relative path")
        return None

    norm = raw_path.replace("\\", "/")
    win_path = PureWindowsPath(raw_path)
    if (
        norm.startswith("/")
        or raw_path.startswith("\\")
        or win_path.is_absolute()
        or bool(win_path.drive)
    ):
        errors.append(f"{field}: absolute paths are not allowed ({raw_path!r})")
        return None

    parts = Path(norm).parts
    if not parts or any(part == ".." for part in parts):
        errors.append(f"{field}: path must not escape the repository ({raw_path!r})")
        return None

    return norm


def _validate_requirements_file(
    req_path: Path,
    rel_path: str,
    seen_pins: dict[str, tuple[str, int, str]],
    errors: list[str],
) -> None:
    """Validate every non-empty, non-comment line in a requirements file.

    Policy:
    - Blank lines and full-line comments starting with '#' are ignored.
    - Inline comments preceded by whitespace (' # ...') are stripped per pip's
      requirements file format before validating the specifier.
    - Environment markers (';') are explicitly rejected.
    - Every remaining line must use strict 'package==version' syntax.
    - Package names are normalized per PEP 503; duplicate entries (including
      identical duplicate pins within or across files) are rejected.
    """
    if PackagingVersion is None:
        errors.append(
            f"{rel_path}: PEP 440 version validation requires 'packaging.version.Version', "
            "but 'packaging' is not installed in this Python environment"
        )
        return

    try:
        content = req_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{rel_path}: could not read requirements file: {exc}")
        return

    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        spec = INLINE_COMMENT_RE.sub("", stripped).strip()
        if not spec:
            continue

        if ";" in spec:
            errors.append(
                f"{rel_path}:{lineno}: environment markers (';') are not allowed "
                f"in pinned requirements files ({stripped!r})"
            )
            continue

        match = STRICT_REQUIREMENT_RE.match(spec)
        if not match:
            errors.append(
                f"{rel_path}:{lineno}: requirement must use strict 'package==version' syntax "
                f"(got {spec!r})"
            )
            continue

        pkg_raw, version = match.group(1), match.group(2)
        try:
            PackagingVersion(version)
        except InvalidVersion:
            errors.append(
                f"{rel_path}:{lineno}: invalid PEP 440 version {version!r} "
                f"for package {pkg_raw!r}"
            )
            continue

        norm_pkg = normalize_package_name(pkg_raw)
        if norm_pkg in seen_pins:
            prev_file, prev_line, prev_ver = seen_pins[norm_pkg]
            errors.append(
                f"{rel_path}:{lineno}: duplicate requirement for package {norm_pkg!r} "
                f"(already pinned to {prev_ver!r} at {prev_file}:{prev_line})"
            )
            continue

        seen_pins[norm_pkg] = (rel_path, lineno, version)


def load_manifest(path: Path) -> dict[str, Any]:
    """Load YAML manifest from disk and ensure top-level mapping."""
    if not path.is_file():
        raise FileNotFoundError(f"Manifest file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Manifest root must be a YAML mapping")
    return data


def get_release_archive(data: dict[str, Any], target: str) -> str:
    """Return the manifest's expected final release archive name for target."""
    if target not in SUPPORTED_TARGETS:
        raise ValueError(f"Unsupported target: {target!r}")
    archives = data.get("project", {}).get("release_archives", {})
    archive = archives.get(target)
    if not _is_non_empty_str(archive):
        raise ValueError(f"Missing release_archives entry for target {target!r}")
    return archive


def get_target_assets(data: dict[str, Any], target: str) -> dict[str, dict[str, Any]]:
    """Return per-tool metadata and asset entry for a specific target platform."""
    if target not in SUPPORTED_TARGETS:
        raise ValueError(f"Unsupported target: {target!r}")
    tools = data.get("tools", {})
    result: dict[str, dict[str, Any]] = {}
    for tool_name in REQUIRED_TOOLS:
        tool = tools[tool_name]
        result[tool_name] = {
            "version": tool["version"],
            "release_tag": tool["release_tag"],
            "upstream_repo": tool["upstream_repo"],
            "binaries": list(tool["binaries"]),
            "asset": dict(tool["assets"][target]),
        }
    return result


def render_versions_txt(
    data: dict[str, Any],
    *,
    target: str,
    release_version: str = "dev",
) -> str:
    """Generate VERSIONS.txt contents directly from the manifest for a target."""
    project_name = data.get("project", {}).get("name", "Downlow")
    target_assets = get_target_assets(data, target)

    lines = [
        f"{project_name}: {release_version}",
        f"target: {target}",
    ]
    for tool_name, entry in target_assets.items():
        asset = entry["asset"]
        sha = asset.get("sha256") or "unverified"
        if tool_name == "ffmpeg":
            lines.append(
                f"ffmpeg: {entry['version']} (tag: {entry['release_tag']}, asset: {asset['filename']}, sha256: {sha})"
            )
            lines.append(f"ffprobe: {entry['version']} (matching ffmpeg build)")
        else:
            lines.append(
                f"{tool_name}: {entry['version']} (tag: {entry['release_tag']}, asset: {asset['filename']}, sha256: {sha})"
            )
    return "\n".join(lines) + "\n"


def validate_manifest_data(
    data: Any,
    *,
    require_checksums: bool = False,
    repo_root: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Validate parsed manifest data.

    Returns (errors, warnings). Any error means the manifest is invalid.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(data, dict):
        return (["Manifest root must be a YAML mapping"], warnings)

    # 1. Schema version
    if data.get("schema_version") != 1:
        errors.append("schema_version: must be integer 1")

    # 2. Project section
    project = data.get("project")
    if not isinstance(project, dict):
        errors.append("project: must be a mapping")
    else:
        if project.get("name") != "Downlow":
            errors.append("project.name: must be 'Downlow'")
        if project.get("cli_command") != "yt":
            errors.append("project.cli_command: must be 'yt'")

        targets = project.get("supported_targets")
        if not isinstance(targets, list) or tuple(targets) != SUPPORTED_TARGETS:
            errors.append(
                f"project.supported_targets: must be exact list {list(SUPPORTED_TARGETS)}"
            )

        archives = project.get("release_archives")
        if not isinstance(archives, dict):
            errors.append("project.release_archives: must be a mapping")
        else:
            extra_arch_keys = set(archives.keys()) - set(SUPPORTED_TARGETS)
            missing_arch_keys = set(SUPPORTED_TARGETS) - set(archives.keys())
            if missing_arch_keys:
                errors.append(
                    f"project.release_archives: missing targets {sorted(missing_arch_keys)}"
                )
            if extra_arch_keys:
                errors.append(
                    f"project.release_archives: unsupported targets {sorted(extra_arch_keys)}"
                )
            for target, expected_name in EXPECTED_RELEASE_ARCHIVES.items():
                actual = archives.get(target)
                if actual != expected_name:
                    errors.append(
                        f"project.release_archives.{target}: expected {expected_name!r}, got {actual!r}"
                    )

    # 3. Python toolchain section
    toolchain = data.get("python_toolchain")
    if not isinstance(toolchain, dict):
        errors.append("python_toolchain: must be a mapping")
    else:
        py_ver = toolchain.get("python_version")
        if not _is_non_empty_str(py_ver) or not PYTHON_VERSION_RE.match(py_ver):
            errors.append(f"python_toolchain.python_version: invalid version {py_ver!r}")

        if "packages" in toolchain:
            errors.append(
                "python_toolchain.packages: must not be defined in manifest; "
                "requirements files are the authoritative source for Python package pins"
            )

        req_files = toolchain.get("requirements_files")
        if not isinstance(req_files, dict) or not req_files:
            errors.append("python_toolchain.requirements_files: must be a non-empty mapping")
        else:
            validated_req_paths: list[tuple[str, str]] = []
            for label, rel_path in req_files.items():
                norm_rel = _validate_repo_relative_path(
                    rel_path, f"python_toolchain.requirements_files.{label}", errors
                )
                if norm_rel is not None:
                    validated_req_paths.append((label, norm_rel))

            if repo_root is not None:
                repo_root_resolved = repo_root.resolve()
                seen_pins: dict[str, tuple[str, int, str]] = {}
                for label, norm_rel in validated_req_paths:
                    full_path = (repo_root_resolved / norm_rel).resolve()
                    try:
                        full_path.relative_to(repo_root_resolved)
                    except ValueError:
                        errors.append(
                            f"python_toolchain.requirements_files.{label}: "
                            f"path escapes repository root ({norm_rel!r})"
                        )
                        continue
                    if not full_path.is_file():
                        errors.append(
                            f"python_toolchain.requirements_files.{label}: "
                            f"file not found ({norm_rel})"
                        )
                        continue
                    _validate_requirements_file(full_path, norm_rel, seen_pins, errors)

                for req_pkg in REQUIRED_PYTHON_PACKAGES:
                    norm_req = normalize_package_name(req_pkg)
                    if norm_req not in seen_pins:
                        errors.append(
                            f"python_toolchain.requirements_files: missing required pinned package {req_pkg!r}"
                        )

    # 4. Bundled tools section
    tools = data.get("tools")
    if not isinstance(tools, dict):
        errors.append("tools: must be a mapping")
        return errors, warnings

    missing_tools = set(REQUIRED_TOOLS.keys()) - set(tools.keys())
    extra_tools = set(tools.keys()) - set(REQUIRED_TOOLS.keys())
    if missing_tools:
        errors.append(f"tools: missing required tool entries {sorted(missing_tools)}")
    if extra_tools:
        errors.append(f"tools: unsupported tool entries {sorted(extra_tools)}")

    for tool_name, expected_bins in REQUIRED_TOOLS.items():
        tool = tools.get(tool_name)
        prefix = f"tools.{tool_name}"
        if not isinstance(tool, dict):
            errors.append(f"{prefix}: must be a mapping")
            continue

        version = tool.get("version")
        if not _is_non_empty_str(version) or not TOOL_VERSION_PATTERNS[tool_name].match(version):
            errors.append(f"{prefix}.version: invalid format {version!r}")

        release_tag = tool.get("release_tag")
        if not _is_non_empty_str(release_tag) or not TOOL_TAG_PATTERNS[tool_name].match(release_tag):
            errors.append(f"{prefix}.release_tag: invalid format {release_tag!r}")

        if tool_name == "deno" and _is_non_empty_str(version) and _is_non_empty_str(release_tag):
            if release_tag != f"v{version}":
                errors.append(
                    f"{prefix}.release_tag: expected 'v{version}' to match version {version!r}"
                )

        if tool_name == "yt-dlp" and _is_non_empty_str(version) and _is_non_empty_str(release_tag):
            if release_tag != version:
                errors.append(
                    f"{prefix}.release_tag: expected {version!r} to match version {version!r}"
                )

        if tool_name == "ffmpeg" and _is_non_empty_str(version):
            build_id = tool.get("build_id")
            if build_id != f"ffmpeg-{version}":
                errors.append(
                    f"{prefix}.build_id: expected 'ffmpeg-{version}' (got {build_id!r})"
                )

        repo = tool.get("upstream_repo")
        if not _is_non_empty_str(repo) or not REPO_RE.match(repo):
            errors.append(f"{prefix}.upstream_repo: must be 'owner/repo' (got {repo!r})")

        _validate_https_url(tool.get("release_url"), f"{prefix}.release_url", errors)

        has_shared_checksum_source = False
        if "checksum_source_url" in tool and tool["checksum_source_url"] is not None:
            has_shared_checksum_source = True
            _validate_https_url(
                tool["checksum_source_url"], f"{prefix}.checksum_source_url", errors
            )
            if _is_non_empty_str(tool["checksum_source_url"]) and _is_non_empty_str(release_tag):
                if f"/{release_tag}/" not in urlparse(tool["checksum_source_url"]).path:
                    errors.append(
                        f"{prefix}.checksum_source_url: URL must reference pinned release_tag {release_tag!r}"
                    )

        has_signature_source = (
            "signature_source_url" in tool and tool["signature_source_url"] is not None
        )
        if has_signature_source:
            _validate_https_url(
                tool["signature_source_url"], f"{prefix}.signature_source_url", errors
            )

        gpg_cfg = tool.get("gpg_verification")
        if has_signature_source and gpg_cfg is None:
            errors.append(
                f"{prefix}.gpg_verification: required when {prefix}.signature_source_url is set"
            )
        elif gpg_cfg is not None:
            g_prefix = f"{prefix}.gpg_verification"
            if not isinstance(gpg_cfg, dict):
                errors.append(f"{g_prefix}: must be a mapping")
            else:
                enabled = gpg_cfg.get("enabled")
                if not isinstance(enabled, bool):
                    errors.append(f"{g_prefix}.enabled: must be a boolean (got {enabled!r})")
                if enabled is True:
                    if not has_signature_source:
                        errors.append(
                            f"{prefix}.signature_source_url: required when {g_prefix}.enabled is true"
                        )
                    _validate_https_url(
                        gpg_cfg.get("public_key_url"),
                        f"{g_prefix}.public_key_url",
                        errors,
                    )
                    fpr = gpg_cfg.get("fingerprint")
                    if not isinstance(fpr, str) or not GPG_FINGERPRINT_RE.match(fpr):
                        errors.append(
                            f"{g_prefix}.fingerprint: must be a normalized 40-character uppercase hex string (got {fpr!r})"
                        )
                else:
                    if gpg_cfg.get("public_key_url") is not None:
                        _validate_https_url(
                            gpg_cfg.get("public_key_url"),
                            f"{g_prefix}.public_key_url",
                            errors,
                        )
                    if gpg_cfg.get("fingerprint") is not None:
                        fpr = gpg_cfg.get("fingerprint")
                        if not isinstance(fpr, str) or not GPG_FINGERPRINT_RE.match(fpr):
                            errors.append(
                                f"{g_prefix}.fingerprint: must be a normalized 40-character uppercase hex string (got {fpr!r})"
                            )

        binaries = tool.get("binaries")
        if not isinstance(binaries, list) or tuple(binaries) != expected_bins:
            errors.append(f"{prefix}.binaries: must be exact list {list(expected_bins)}")

        assets = tool.get("assets")
        if not isinstance(assets, dict):
            errors.append(f"{prefix}.assets: must be a mapping")
            continue

        missing_targets = set(SUPPORTED_TARGETS) - set(assets.keys())
        extra_targets = set(assets.keys()) - set(SUPPORTED_TARGETS)
        if missing_targets:
            errors.append(f"{prefix}.assets: missing targets {sorted(missing_targets)}")
        if extra_targets:
            errors.append(f"{prefix}.assets: unsupported targets {sorted(extra_targets)}")

        for target in SUPPORTED_TARGETS:
            asset = assets.get(target)
            a_prefix = f"{prefix}.assets.{target}"
            if not isinstance(asset, dict):
                errors.append(f"{a_prefix}: must be a mapping")
                continue

            filename = asset.get("filename")
            if not _is_non_empty_str(filename) or "/" in filename or "\\" in filename:
                errors.append(f"{a_prefix}.filename: must be a plain filename (got {filename!r})")

            url = asset.get("url")
            _validate_https_url(url, f"{a_prefix}.url", errors)
            if _is_non_empty_str(url) and _is_non_empty_str(filename):
                url_path = urlparse(url).path
                if not url_path.endswith(f"/{filename}"):
                    errors.append(
                        f"{a_prefix}.url: URL path must end with '/{filename}' (got {url!r})"
                    )
                if _is_non_empty_str(release_tag) and f"/{release_tag}/" not in url_path:
                    errors.append(
                        f"{a_prefix}.url: URL must reference pinned release_tag {release_tag!r}"
                    )

            checksum_url = asset.get("checksum_url")
            if checksum_url is not None:
                _validate_https_url(checksum_url, f"{a_prefix}.checksum_url", errors)
                if _is_non_empty_str(checksum_url) and _is_non_empty_str(release_tag):
                    if f"/{release_tag}/" not in urlparse(checksum_url).path:
                        errors.append(
                            f"{a_prefix}.checksum_url: URL must reference pinned release_tag {release_tag!r}"
                        )
            elif not has_shared_checksum_source:
                errors.append(
                    f"{a_prefix}.checksum_url: required when {prefix}.checksum_source_url is not set"
                )

            archive_type = asset.get("archive_type")
            if archive_type not in ALLOWED_ARCHIVE_TYPES:
                errors.append(
                    f"{a_prefix}.archive_type: must be one of {sorted(ALLOWED_ARCHIVE_TYPES)} (got {archive_type!r})"
                )

            extract_paths = asset.get("extract_paths")
            if archive_type == "binary":
                if extract_paths is not None:
                    errors.append(
                        f"{a_prefix}.extract_paths: must be null for archive_type 'binary'"
                    )
            elif archive_type in ("zip", "tar.xz"):
                if not isinstance(extract_paths, dict):
                    errors.append(
                        f"{a_prefix}.extract_paths: must be a mapping for archive_type {archive_type!r}"
                    )
                else:
                    if set(extract_paths.keys()) != set(expected_bins):
                        errors.append(
                            f"{a_prefix}.extract_paths: keys must match binaries {list(expected_bins)}"
                        )
                    for bin_name, member_path in extract_paths.items():
                        if not _is_non_empty_str(member_path):
                            errors.append(
                                f"{a_prefix}.extract_paths.{bin_name}: must be a non-empty relative path"
                            )
                        elif member_path.startswith("/") or ".." in Path(member_path).parts:
                            errors.append(
                                f"{a_prefix}.extract_paths.{bin_name}: path must be relative without '..'"
                            )

            sha256 = asset.get("sha256")
            if sha256 is None:
                msg = f"{a_prefix}.sha256: unverified (null)"
                if require_checksums:
                    errors.append(f"{a_prefix}.sha256: required checksum is missing (null)")
                else:
                    warnings.append(msg)
            elif not isinstance(sha256, str) or not SHA256_RE.match(sha256):
                errors.append(
                    f"{a_prefix}.sha256: must be a 64-character lowercase hex string or null (got {sha256!r})"
                )

    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Downlow's central dependency manifest."
    )
    parser.add_argument(
        "manifest",
        nargs="?",
        default="config/tool-versions.yml",
        help="Path to tool-versions.yml (default: config/tool-versions.yml)",
    )
    parser.add_argument(
        "--require-checksums",
        action="store_true",
        help="Fail if any asset sha256 is null (required for verified builds/releases).",
    )
    parser.add_argument(
        "--check-requirements",
        action="store_true",
        help="Validate listed requirements-*.txt files for strict 'package==version' pins.",
    )
    args = parser.parse_args(argv)

    manifest_path = Path(args.manifest).resolve()
    repo_root = manifest_path.parent.parent if args.check_requirements else None

    try:
        data = load_manifest(manifest_path)
    except Exception as exc:
        print(f"ERROR: Could not load manifest: {exc}", file=sys.stderr)
        return 1

    errors, warnings = validate_manifest_data(
        data,
        require_checksums=args.require_checksums,
        repo_root=repo_root,
    )

    for warning in warnings:
        print(f"WARNING: {warning}")

    if errors:
        print(f"Manifest validation FAILED ({len(errors)} error(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    status = "strict (all checksums verified)" if args.require_checksums else "schema-valid"
    print(f"Manifest validation PASSED ({status}): {args.manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
