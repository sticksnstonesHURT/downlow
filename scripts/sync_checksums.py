#!/usr/bin/env python3
"""Fetch authoritative upstream SHA-256 checksums and sync config/tool-versions.yml."""
from __future__ import annotations

import argparse
import hmac
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import time
import urllib.error
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.validate_manifest import (
    SHA256_RE,
    SUPPORTED_TARGETS,
    dump_manifest_yaml,
    load_manifest,
    normalize_gpg_fingerprint,
    validate_manifest_data,
)

USER_AGENT = "Downlow-ChecksumSync/1.0 (+https://github.com/sticksnstonesHURT/downlow)"

STANDARD_SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")
PS_ALGO_RE = re.compile(r"^Algorithm\s*:\s*(\S+)\s*$", re.IGNORECASE)
PS_HASH_RE = re.compile(r"^Hash\s*:\s*([0-9a-fA-F]{64})\s*$", re.IGNORECASE)
PS_PATH_RE = re.compile(r"^Path\s*:\s*(.+?)\s*$", re.IGNORECASE)

GPG_REJECTED_STATUSES: frozenset[str] = frozenset(
    {"BADSIG", "ERRSIG", "NO_PUBKEY", "EXPSIG", "EXPKEYSIG", "REVKEYSIG"}
)


class ChecksumSyncError(RuntimeError):
    """Raised when an authoritative upstream checksum cannot be fetched or verified."""


def fetch_bytes(
    url: str,
    *,
    timeout: int = 15,
    retries: int = 3,
) -> bytes:
    """Fetch bytes with bounded retries for transient network failures."""

    retryable_errors = (
        urllib.error.URLError,
        TimeoutError,
        ConnectionError,
    )

    for attempt in range(1, retries + 1):
        start = time.monotonic()

        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT},
            )

            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()

            print(
                f"[download] {urlparse(url).hostname}: "
                f"{len(data)} bytes in {time.monotonic() - start:.2f}s"
            )
            return data

        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504):
                raise ChecksumSyncError(
                    f"HTTP {exc.code} while fetching {url}"
                ) from exc

            error = exc

        except retryable_errors as exc:
            error = exc

        if attempt == retries:
            raise ChecksumSyncError(
                f"Download failed after {retries} attempts: {url}. "
                f"Last error: {error}"
            ) from error

        delay = 2 ** (attempt - 1)

        print(
            f"[retry] {urlparse(url).hostname}: "
            f"attempt {attempt}/{retries} failed ({error}). "
            f"Retrying in {delay}s..."
        )

        time.sleep(delay)

    raise ChecksumSyncError(f"Download failed: {url}")


def parse_checksum_table(text: str) -> dict[str, str]:
    """Parse multi-file checksum lists (e.g. yt-dlp SHA2-256SUMS, FFmpeg checksums.sha256)."""
    mapping: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = STANDARD_SUM_LINE_RE.match(line)
        if not m:
            continue
        digest = m.group(1).lower()
        raw_name = m.group(2).strip().replace("\\", "/")
        basename = raw_name.rsplit("/", 1)[-1]
        if SHA256_RE.match(digest) and basename:
            if basename in mapping and mapping[basename] != digest:
                raise ChecksumSyncError(
                    f"Conflicting SHA-256 checksums for {basename!r}: "
                    f"{mapping[basename]} vs {digest}"
                )
            mapping[basename] = digest
    return mapping


def parse_single_asset_checksum(text: str, expected_filename: str) -> str:
    """Parse a per-asset checksum file (standard sha256sum OR PowerShell Get-FileHash).

    Deno publishes Linux checksums in standard '<hash>  <filename>' format and Windows
    checksums in PowerShell Get-FileHash format ('Algorithm / Hash / Path').
    """
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        raise ChecksumSyncError(f"Empty checksum file for {expected_filename}")

    # 1. Standard sha256sum format: "<64-hex>  <filename>"
    table = parse_checksum_table(cleaned)
    if expected_filename in table:
        return table[expected_filename]
    if len(table) == 1:
        only_name, _ = next(iter(table.items()))
        raise ChecksumSyncError(
            f"Checksum file filename mismatch: expected {expected_filename!r}, found {only_name!r}"
        )

    # 2. PowerShell Get-FileHash format:
    #    Algorithm : SHA256
    #    Hash      : <64-HEX>
    #    Path      : C:\...\<filename>
    algo: str | None = None
    digest: str | None = None
    path_name: str | None = None
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if m := PS_ALGO_RE.match(line):
            algo = m.group(1).upper()
        elif m := PS_HASH_RE.match(line):
            digest = m.group(1).lower()
        elif m := PS_PATH_RE.match(line):
            path_name = m.group(1).strip().replace("\\", "/").rsplit("/", 1)[-1]

    if digest is not None:
        if algo is not None and algo != "SHA256":
            raise ChecksumSyncError(
                f"Unexpected hash algorithm {algo!r} in checksum file for {expected_filename}"
            )
        if path_name is not None and path_name != expected_filename:
            raise ChecksumSyncError(
                f"Checksum file Path mismatch: expected {expected_filename!r}, found {path_name!r}"
            )
        if SHA256_RE.match(digest):
            return digest

    # 3. Bare 64-hex digest
    if SHA256_RE.match(cleaned.lower()):
        return cleaned.lower()

    raise ChecksumSyncError(
        f"Could not parse SHA-256 checksum for {expected_filename!r} from upstream file"
    )


def _parse_gpg_import_fingerprints(status_text: str) -> list[str]:
    """Extract imported primary-key fingerprints from GPG --status-fd output."""
    fingerprints: list[str] = []
    for raw_line in status_text.splitlines():
        parts = raw_line.strip().split()
        if len(parts) >= 4 and parts[0] == "[GNUPG:]" and parts[1] == "IMPORT_OK":
            try:
                fingerprints.append(normalize_gpg_fingerprint(parts[3]))
            except ValueError:
                continue
    return fingerprints


def _verify_gpg_status_output(status_text: str, expected_fingerprint: str) -> str:
    """Validate GPG --status-fd output from --verify and confirm VALIDSIG fingerprint."""
    has_goodsig = False
    validsig_pairs: list[tuple[str, str]] = []

    for raw_line in status_text.splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 2 or parts[0] != "[GNUPG:]":
            continue
        tag = parts[1]
        if tag in GPG_REJECTED_STATUSES:
            raise ChecksumSyncError(
                f"GPG signature verification rejected due to status '{tag}': {raw_line.strip()}"
            )
        if tag == "GOODSIG":
            has_goodsig = True
        elif tag == "VALIDSIG":
            # GnuPG DETAILS format:
            # VALIDSIG <fpr> <sig_date> <sig_ts> <exp_ts> <ver> <res> <pkalgo> <hashalgo> <sigclass> [<primary_fpr>]
            if len(parts) < 3:
                raise ChecksumSyncError(f"Malformed GPG VALIDSIG status line: {raw_line.strip()}")
            try:
                sig_fpr = normalize_gpg_fingerprint(parts[2])
                primary_fpr = (
                    normalize_gpg_fingerprint(parts[11]) if len(parts) >= 12 else sig_fpr
                )
            except ValueError as exc:
                raise ChecksumSyncError(
                    f"Malformed fingerprint in GPG VALIDSIG status line: {raw_line.strip()}"
                ) from exc
            validsig_pairs.append((sig_fpr, primary_fpr))

    if not has_goodsig or not validsig_pairs:
        raise ChecksumSyncError(
            "GPG verification did not emit both GOODSIG and VALIDSIG status lines"
        )

    matched_signer: str | None = None
    for sig_fpr, primary_fpr in validsig_pairs:
        if hmac.compare_digest(primary_fpr, expected_fingerprint) or hmac.compare_digest(
            sig_fpr, expected_fingerprint
        ):
            matched_signer = primary_fpr
        else:
            raise ChecksumSyncError(
                "GPG signature was created by an unexpected key: "
                f"expected={expected_fingerprint} actual_primary={primary_fpr} actual_signing={sig_fpr}"
            )

    assert matched_signer is not None
    return matched_signer


def verify_gpg_signature(
    data_bytes: bytes,
    sig_bytes: bytes,
    *,
    public_key_url: str,
    expected_fingerprint: str,
    fetcher=fetch_bytes,
) -> str:
    """Verify detached GPG signature against a pinned signing-key fingerprint.

    Imports the downloaded public key into an isolated temporary GNUPGHOME,
    confirms the pinned key identity before verifying the detached signature,
    and inspects GPG's machine-readable --status-fd VALIDSIG output to ensure
    the signature itself was created by the pinned key.
    """
    try:
        pinned_fpr = normalize_gpg_fingerprint(expected_fingerprint)
    except ValueError as exc:
        raise ChecksumSyncError(f"Invalid pinned GPG fingerprint: {exc}") from exc

    parsed_url = urlparse(public_key_url) if isinstance(public_key_url, str) else None
    if not parsed_url or parsed_url.scheme != "https" or not parsed_url.netloc:
        raise ChecksumSyncError(
            f"Invalid GPG public_key_url: must be an HTTPS URL (got {public_key_url!r})"
        )

    gpg_bin = shutil.which("gpg")
    if not gpg_bin:
        raise ChecksumSyncError("GPG verification requires 'gpg', but it is not installed in PATH")

    key_bytes = fetcher(public_key_url)
    with tempfile.TemporaryDirectory(prefix="downlow_gpg_") as tmp:
        tmp_path = Path(tmp)
        gnupg_home = tmp_path / "gnupg"
        gnupg_home.mkdir(mode=0o700)
        key_file = tmp_path / "public.key"
        data_file = tmp_path / "SHA2-256SUMS"
        sig_file = tmp_path / "SHA2-256SUMS.sig"
        key_file.write_bytes(key_bytes)
        data_file.write_bytes(data_bytes)
        sig_file.write_bytes(sig_bytes)

        env = os.environ.copy()
        env["GNUPGHOME"] = str(gnupg_home)

        imp = subprocess.run(
            [gpg_bin, "--batch", "--status-fd", "1", "--import", str(key_file)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if imp.returncode != 0:
            raise ChecksumSyncError(f"Failed to import upstream GPG public key: {imp.stderr}")

        imported_fprs = _parse_gpg_import_fingerprints(imp.stdout)
        if not any(hmac.compare_digest(fpr, pinned_fpr) for fpr in imported_fprs):
            raise ChecksumSyncError(
                "Imported GPG public key does not match pinned fingerprint: "
                f"expected={pinned_fpr} imported={imported_fprs}"
            )

        ver = subprocess.run(
            [gpg_bin, "--batch", "--status-fd", "1", "--verify", str(sig_file), str(data_file)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if ver.returncode != 0:
            raise ChecksumSyncError(f"GPG signature verification FAILED: {ver.stderr}")

        return _verify_gpg_status_output(ver.stdout, pinned_fpr)


def resolve_upstream_checksums(
    manifest_data: dict[str, Any],
    *,
    fetcher=fetch_bytes,
    verify_gpg: bool | None = None,
    tool_names: Iterable[str] | None = None,
) -> dict[tuple[str, str], str]:
    """Fetch and parse upstream SHA-256 checksums for the selected tools.

    If tool_names is omitted, resolve checksums for all tools in the manifest.
    When a tool enables gpg_verification in the manifest, detached signature
    verification using the pinned fingerprint runs automatically and fails closed.
    """
    resolved: dict[tuple[str, str], str] = {}
    tools = manifest_data.get("tools", {})

    if tool_names is None:
        selected_names = list(tools.keys())
    else:
        selected_names = list(tool_names)
        unknown = [name for name in selected_names if name not in tools]
        if unknown:
            raise ChecksumSyncError(f"Unknown tool name(s) for checksum sync: {unknown}")

    for tool_name in selected_names:
        tool = tools[tool_name]
        assets = tool.get("assets", {})
        shared_url = tool.get("checksum_source_url")
        sig_url = tool.get("signature_source_url")
        gpg_cfg = tool.get("gpg_verification")

        has_gpg_config = gpg_cfg is not None or sig_url is not None
        gpg_enabled = isinstance(gpg_cfg, dict) and gpg_cfg.get("enabled") is True
        should_verify_gpg = gpg_enabled or (bool(verify_gpg) and has_gpg_config)

        if shared_url:
            raw_bytes = fetcher(shared_url)
            if should_verify_gpg:
                if not isinstance(gpg_cfg, dict):
                    raise ChecksumSyncError(
                        f"{tool_name}: GPG verification enabled/requested, but gpg_verification config is missing"
                    )
                if not sig_url:
                    raise ChecksumSyncError(
                        f"{tool_name}: GPG verification enabled/requested, but signature_source_url is missing"
                    )
                public_key_url = gpg_cfg.get("public_key_url")
                expected_fpr = gpg_cfg.get("fingerprint")
                if not expected_fpr:
                    raise ChecksumSyncError(
                        f"{tool_name}: missing pinned GPG fingerprint in manifest"
                    )
                if not public_key_url:
                    raise ChecksumSyncError(
                        f"{tool_name}: missing GPG public_key_url in manifest"
                    )
                sig_bytes = fetcher(sig_url)
                verified_fpr = verify_gpg_signature(
                    raw_bytes,
                    sig_bytes,
                    public_key_url=public_key_url,
                    expected_fingerprint=expected_fpr,
                    fetcher=fetcher,
                )
                print(
                    f"[{tool_name}] Verified GPG signature for {shared_url} "
                    f"(pinned fingerprint: {verified_fpr})"
                )
            table = parse_checksum_table(raw_bytes.decode("utf-8", errors="replace"))
            for target in SUPPORTED_TARGETS:
                filename = assets[target]["filename"]
                if filename not in table:
                    raise ChecksumSyncError(
                        f"{tool_name}/{target}: asset {filename!r} not found in {shared_url}"
                    )
                resolved[(tool_name, target)] = table[filename]
        else:
            for target in SUPPORTED_TARGETS:
                asset = assets[target]
                filename = asset["filename"]
                checksum_url = asset.get("checksum_url")
                if not checksum_url:
                    raise ChecksumSyncError(
                        f"{tool_name}/{target}: no checksum_source_url or checksum_url configured"
                    )
                raw_bytes = fetcher(checksum_url)
                digest = parse_single_asset_checksum(
                    raw_bytes.decode("utf-8", errors="replace"),
                    filename,
                )
                resolved[(tool_name, target)] = digest

    return resolved


def apply_checksums_to_manifest(
    manifest_data: dict[str, Any],
    resolved: dict[tuple[str, str], str],
) -> int:
    """Apply resolved checksums to manifest dict in-place. Returns count of changed entries."""
    changed = 0
    for (tool_name, target), digest in resolved.items():
        asset = manifest_data["tools"][tool_name]["assets"][target]
        if asset.get("sha256") != digest:
            asset["sha256"] = digest
            changed += 1
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync authoritative upstream SHA-256 checksums into config/tool-versions.yml."
    )
    parser.add_argument(
        "--manifest",
        default="config/tool-versions.yml",
        help="Path to tool-versions.yml (default: config/tool-versions.yml)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--write",
        action="store_true",
        help="Write verified upstream SHA-256 checksums into the manifest.",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="Check that manifest checksums match authoritative upstream checksums (exit 1 on drift).",
    )
    parser.add_argument(
        "--verify-gpg",
        action="store_true",
        help="Force GPG signature verification for any tool with signature config (enabled tools always verify).",
    )
    args = parser.parse_args(argv)

    manifest_path = Path(args.manifest).resolve()
    try:
        data = load_manifest(manifest_path)
        resolved = resolve_upstream_checksums(
            data,
            verify_gpg=True if args.verify_gpg else None,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.check:
        mismatches: list[str] = []
        for (tool_name, target), upstream_sha in resolved.items():
            current = data["tools"][tool_name]["assets"][target].get("sha256")
            if current != upstream_sha:
                mismatches.append(
                    f"  - {tool_name}/{target}: manifest={current!r} upstream={upstream_sha!r}"
                )
        if mismatches:
            print("Checksum check FAILED (manifest differs from upstream):", file=sys.stderr)
            for line in mismatches:
                print(line, file=sys.stderr)
            return 1
        print(f"Checksum check PASSED: all {len(resolved)} asset hashes match upstream.")
        return 0

    changed = apply_checksums_to_manifest(data, resolved)
    errors, _ = validate_manifest_data(data, require_checksums=True)
    if errors:
        print("ERROR: Updated manifest failed strict validation:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    manifest_path.write_text(dump_manifest_yaml(data), encoding="utf-8")
    print(f"Updated {changed} checksum(s) across {len(resolved)} assets in {args.manifest}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
