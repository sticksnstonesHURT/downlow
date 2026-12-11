import copy
import hashlib
import io
import os
import stat
import tarfile
import zipfile
import urllib.error
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import fetch_tools as ft
from scripts import sync_checksums as sc
from scripts import validate_manifest as vm

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "config" / "tool-versions.yml"

PINNED_FPR = "AC0CBBE6848D6A873464AF4E57CF65933B5A7581"
OTHER_FPR = "1111111111111111111111111111111111111111"
SUBKEY_FPR = "2222222222222222222222222222222222222222"
PUBKEY_URL = "https://github.com/yt-dlp/yt-dlp/raw/master/public.key"


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_tar_xz_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------- Fail-Closed Checksum Verification ----------
def test_fetch_and_bundle_fails_closed_when_any_sha256_is_null(tmp_path):
    data = copy.deepcopy(vm.load_manifest(MANIFEST_PATH))
    data["tools"]["deno"]["assets"]["linux-x64"]["sha256"] = None

    with pytest.raises(ft.ToolFetchError, match="fail-closed"):
        ft.fetch_and_bundle_tools(
            data,
            target="linux-x64",
            output_dir=tmp_path / "bin",
        )


def test_verify_sha256_mismatch_aborts(tmp_path):
    sample = tmp_path / "asset.bin"
    sample.write_bytes(b"real payload")

    with pytest.raises(ft.ToolFetchError, match="SHA-256 mismatch"):
        ft.verify_sha256(sample, "0" * 64, label="yt-dlp/linux-x64")

    with pytest.raises(ft.ToolFetchError, match="fail-closed"):
        ft.verify_sha256(sample, None, label="yt-dlp/linux-x64")


# ---------- End-to-End Manifest Consumption & Verified Bundling ----------
@pytest.mark.parametrize("target,ext", [("linux-x64", ""), ("windows-x64", ".exe")])
def test_fetch_and_bundle_tools_verifies_extracts_and_writes_versions(tmp_path, target, ext):
    data = copy.deepcopy(vm.load_manifest(MANIFEST_PATH))

    yt_bytes = b"yt-dlp-binary"
    ff_asset = data["tools"]["ffmpeg"]["assets"][target]
    ff_paths = ff_asset["extract_paths"]
    if ff_asset["archive_type"] == "tar.xz":
        ff_bytes = _make_tar_xz_bytes({
            ff_paths["ffmpeg"]: b"ffmpeg-binary",
            ff_paths["ffprobe"]: b"ffprobe-binary",
        })
    else:
        ff_bytes = _make_zip_bytes({
            ff_paths["ffmpeg"]: b"ffmpeg-binary",
            ff_paths["ffprobe"]: b"ffprobe-binary",
        })
    deno_path = data["tools"]["deno"]["assets"][target]["extract_paths"]["deno"]
    deno_bytes = _make_zip_bytes({deno_path: b"deno-binary"})

    payload_by_url = {
        data["tools"]["yt-dlp"]["assets"][target]["url"]: yt_bytes,
        ff_asset["url"]: ff_bytes,
        data["tools"]["deno"]["assets"][target]["url"]: deno_bytes,
    }

    for tool in data["tools"].values():
        for asset in tool["assets"].values():
            if asset["url"] in payload_by_url:
                asset["sha256"] = _sha256_bytes(payload_by_url[asset["url"]])
            else:
                asset["sha256"] = "f" * 64

    def fake_download(url: str, dest: Path) -> Path:
        dest.write_bytes(payload_by_url[url])
        return dest

    bin_dir = tmp_path / "dist" / "yt" / "bin"
    versions_file = tmp_path / "dist" / "yt" / "VERSIONS.txt"

    installed = ft.fetch_and_bundle_tools(
        data,
        target=target,
        output_dir=bin_dir,
        versions_out=versions_file,
        release_version="v1.2.3",
        downloader=fake_download,
    )

    assert len(installed) == 4
    assert (bin_dir / f"yt-dlp{ext}").read_bytes() == b"yt-dlp-binary"
    assert (bin_dir / f"ffmpeg{ext}").read_bytes() == b"ffmpeg-binary"
    assert (bin_dir / f"ffprobe{ext}").read_bytes() == b"ffprobe-binary"
    assert (bin_dir / f"deno{ext}").read_bytes() == b"deno-binary"

    if os.name != "nt" and not target.startswith("windows-"):
        assert os.access(bin_dir / "yt-dlp", os.X_OK)
        assert os.access(bin_dir / "ffmpeg", os.X_OK)

    versions_text = versions_file.read_text(encoding="utf-8")
    assert "Downlow: v1.2.3" in versions_text
    assert f"target: {target}" in versions_text
    assert _sha256_bytes(yt_bytes) in versions_text


def test_fetch_and_bundle_aborts_on_tampered_download(tmp_path):
    data = copy.deepcopy(vm.load_manifest(MANIFEST_PATH))
    for tool in data["tools"].values():
        for asset in tool["assets"].values():
            asset["sha256"] = "a" * 64

    def tampered_download(_url: str, dest: Path) -> Path:
        dest.write_bytes(b"tampered-content")
        return dest

    bin_dir = tmp_path / "bin"
    with pytest.raises(ft.ToolFetchError, match="SHA-256 mismatch"):
        ft.fetch_and_bundle_tools(
            data,
            target="linux-x64",
            output_dir=bin_dir,
            downloader=tampered_download,
        )
    assert list(bin_dir.iterdir()) == []


# ---------- Archive Extraction Safety ----------
@pytest.mark.parametrize("bad_path", ["../evil", "/etc/passwd", "a/../../b", "C:/evil.exe"])
def test_validate_member_path_rejects_traversal(bad_path):
    with pytest.raises(ft.ToolFetchError, match="Unsafe archive member path"):
        ft._validate_member_path(bad_path)


def test_zip_extraction_rejects_symlink_member(tmp_path):
    zpath = tmp_path / "symlink.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zi = zipfile.ZipInfo("deno")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")

    with pytest.raises(ft.ToolFetchError, match="Refusing to extract symlink"):
        ft.extract_verified_asset(
            zpath,
            archive_type="zip",
            extract_paths={"deno": "deno"},
            binaries=["deno"],
            output_dir=tmp_path / "out",
            target="linux-x64",
        )


def test_tar_xz_extraction_rejects_symlink_member(tmp_path):
    tpath = tmp_path / "symlink.tar.xz"
    with tarfile.open(tpath, "w:xz") as tf:
        ti = tarfile.TarInfo("pkg/bin/ffmpeg")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/passwd"
        tf.addfile(ti)

    with pytest.raises(ft.ToolFetchError, match="Refusing to extract non-regular member"):
        ft.extract_verified_asset(
            tpath,
            archive_type="tar.xz",
            extract_paths={"ffmpeg": "pkg/bin/ffmpeg"},
            binaries=["ffmpeg"],
            output_dir=tmp_path / "out",
            target="linux-x64",
        )


def test_zip_extraction_rejects_missing_member(tmp_path):
    zpath = tmp_path / "empty.zip"
    zpath.write_bytes(_make_zip_bytes({"other.txt": b"hello"}))

    with pytest.raises(ft.ToolFetchError, match="not found in ZIP"):
        ft.extract_verified_asset(
            zpath,
            archive_type="zip",
            extract_paths={"deno": "deno"},
            binaries=["deno"],
            output_dir=tmp_path / "out",
            target="linux-x64",
        )


# ---------- Upstream Checksum Parsers ----------
def test_parse_checksum_table_handles_standard_and_binary_marker():
    h1, h2 = "1" * 64, "2" * 64
    raw = f"# comment\n{h1}  yt-dlp.exe\n{h2} *./yt-dlp_linux\n"
    assert sc.parse_checksum_table(raw) == {
        "yt-dlp.exe": h1,
        "yt-dlp_linux": h2,
    }


def test_parse_single_asset_checksum_handles_linux_and_powershell_formats():
    h_linux = "a" * 64
    assert (
        sc.parse_single_asset_checksum(
            f"{h_linux}  deno-x86_64-unknown-linux-gnu.zip\n",
            "deno-x86_64-unknown-linux-gnu.zip",
        )
        == h_linux
    )

    h_win = "B" * 64
    ps_output = (
        "\nAlgorithm : SHA256\n"
        f"Hash      : {h_win}\n"
        "Path      : C:\\a\\deno\\deno\\target\\release\\deno-x86_64-pc-windows-msvc.zip\n"
    )
    assert (
        sc.parse_single_asset_checksum(ps_output, "deno-x86_64-pc-windows-msvc.zip")
        == h_win.lower()
    )

    with pytest.raises(sc.ChecksumSyncError, match="Path mismatch"):
        sc.parse_single_asset_checksum(ps_output, "deno-aarch64-pc-windows-msvc.zip")


# ---------- Pinned GPG Signing-Key Verification ----------
def test_verify_gpg_signature_accepts_correct_fingerprint_and_isolates_gnupghome(monkeypatch):
    seen_homes: list[str] = []
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, env=None, **_kw):
        seen_cmds.append(cmd)
        gnupg_home = env["GNUPGHOME"]
        seen_homes.append(gnupg_home)
        assert Path(gnupg_home).is_dir()
        assert "downlow_gpg_" in gnupg_home
        if "--import" in cmd:
            return MagicMock(returncode=0, stdout=f"[GNUPG:] IMPORT_OK 1 {PINNED_FPR}\n", stderr="")
        return MagicMock(
            returncode=0,
            stdout=(
                f"[GNUPG:] GOODSIG 57CF65933B5A7581 yt-dlp\n"
                f"[GNUPG:] VALIDSIG {PINNED_FPR} 2026-12-06 1796515200 0 4 0 22 8 00 {PINNED_FPR}\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(sc.shutil, "which", lambda _name: "/usr/bin/gpg")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)

    verified = sc.verify_gpg_signature(
        b"checksums",
        b"detached-sig",
        public_key_url=PUBKEY_URL,
        expected_fingerprint=PINNED_FPR,
        fetcher=lambda _url: b"PUBLIC-KEY-DATA",
    )

    assert verified == PINNED_FPR
    assert len(seen_cmds) == 2
    assert "--status-fd" in seen_cmds[0] and "--import" in seen_cmds[0]
    assert "--status-fd" in seen_cmds[1] and "--verify" in seen_cmds[1]
    assert seen_homes[0] == seen_homes[1]
    # Temporary GNUPGHOME is cleaned up after verification
    assert not Path(seen_homes[0]).exists()


def test_verify_gpg_signature_accepts_subkey_of_pinned_primary_key(monkeypatch):
    def fake_run(cmd, **_kw):
        if "--import" in cmd:
            return MagicMock(returncode=0, stdout=f"[GNUPG:] IMPORT_OK 1 {PINNED_FPR}\n", stderr="")
        return MagicMock(
            returncode=0,
            stdout=(
                f"[GNUPG:] GOODSIG 2222222222222222 yt-dlp\n"
                f"[GNUPG:] VALIDSIG {SUBKEY_FPR} 2026-12-06 1796515200 0 4 0 22 8 00 {PINNED_FPR}\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(sc.shutil, "which", lambda _name: "/usr/bin/gpg")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)

    assert (
        sc.verify_gpg_signature(
            b"checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=PINNED_FPR,
            fetcher=lambda _url: b"PUBLIC-KEY-DATA",
        )
        == PINNED_FPR
    )


def test_verify_gpg_signature_aborts_before_verify_on_unexpected_imported_key(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout=f"[GNUPG:] IMPORT_OK 1 {OTHER_FPR}\n", stderr="")

    monkeypatch.setattr(sc.shutil, "which", lambda _name: "/usr/bin/gpg")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)

    with pytest.raises(sc.ChecksumSyncError, match="does not match pinned fingerprint"):
        sc.verify_gpg_signature(
            b"checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=PINNED_FPR,
            fetcher=lambda _url: b"ATTACKER-KEY",
        )
    assert len(calls) == 1 and "--import" in calls[0]


def test_verify_gpg_signature_rejects_valid_sig_from_unexpected_signing_key(monkeypatch):
    """Even if the pinned key is also present in the keyring, a valid sig from another key must fail."""
    def fake_run(cmd, **_kw):
        if "--import" in cmd:
            return MagicMock(
                returncode=0,
                stdout=f"[GNUPG:] IMPORT_OK 1 {PINNED_FPR}\n[GNUPG:] IMPORT_OK 1 {OTHER_FPR}\n",
                stderr="",
            )
        return MagicMock(
            returncode=0,
            stdout=(
                f"[GNUPG:] GOODSIG 1111111111111111 Attacker\n"
                f"[GNUPG:] VALIDSIG {OTHER_FPR} 2026-12-06 1796515200 0 4 0 22 8 00 {OTHER_FPR}\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(sc.shutil, "which", lambda _name: "/usr/bin/gpg")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)

    with pytest.raises(sc.ChecksumSyncError, match="unexpected key"):
        sc.verify_gpg_signature(
            b"checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=PINNED_FPR,
            fetcher=lambda _url: b"MULTI-KEY-BUNDLE",
        )


def test_verify_gpg_signature_rejects_invalid_signature_with_expected_key(monkeypatch):
    def fake_run(cmd, **_kw):
        if "--import" in cmd:
            return MagicMock(returncode=0, stdout=f"[GNUPG:] IMPORT_OK 1 {PINNED_FPR}\n", stderr="")
        return MagicMock(
            returncode=1,
            stdout="[GNUPG:] BADSIG 57CF65933B5A7581 yt-dlp\n",
            stderr="gpg: BAD signature",
        )

    monkeypatch.setattr(sc.shutil, "which", lambda _name: "/usr/bin/gpg")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)

    with pytest.raises(sc.ChecksumSyncError, match="GPG signature verification FAILED"):
        sc.verify_gpg_signature(
            b"tampered-checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=PINNED_FPR,
            fetcher=lambda _url: b"PUBLIC-KEY-DATA",
        )


@pytest.mark.parametrize("bad_fpr", ["", None, "AC0CBBE6", "G" * 40])
def test_verify_gpg_signature_rejects_missing_or_malformed_fingerprint(bad_fpr):
    with pytest.raises(sc.ChecksumSyncError, match="Invalid pinned GPG fingerprint"):
        sc.verify_gpg_signature(
            b"checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=bad_fpr,
            fetcher=lambda _url: b"PUBLIC-KEY-DATA",
        )


def test_verify_gpg_signature_fails_when_gpg_missing(monkeypatch):
    monkeypatch.setattr(sc.shutil, "which", lambda _name: None)
    with pytest.raises(sc.ChecksumSyncError, match="not installed in PATH"):
        sc.verify_gpg_signature(
            b"checksums",
            b"detached-sig",
            public_key_url=PUBKEY_URL,
            expected_fingerprint=PINNED_FPR,
            fetcher=lambda _url: b"PUBLIC-KEY-DATA",
        )


def test_resolve_upstream_checksums_runs_pinned_gpg_automatically_and_fails_closed(monkeypatch):
    data = copy.deepcopy(vm.load_manifest(MANIFEST_PATH))
    gpg_calls: list[tuple[str, str]] = []

    def fake_verify(data_bytes, sig_bytes, *, public_key_url, expected_fingerprint, fetcher):
        gpg_calls.append((public_key_url, expected_fingerprint))
        return expected_fingerprint

    monkeypatch.setattr(sc, "verify_gpg_signature", fake_verify)

    h = "a" * 64
    responses = {
        data["tools"]["yt-dlp"]["checksum_source_url"]: (
            f"{h}  yt-dlp.exe\n{h}  yt-dlp_arm64.exe\n{h}  yt-dlp_linux\n{h}  yt-dlp_linux_aarch64\n"
        ).encode(),
        data["tools"]["yt-dlp"]["signature_source_url"]: b"SIG-BYTES",
        data["tools"]["ffmpeg"]["checksum_source_url"]: "\n".join(
            f"{h}  {a['filename']}" for a in data["tools"]["ffmpeg"]["assets"].values()
        ).encode(),
    }
    for asset in data["tools"]["deno"]["assets"].values():
        responses[asset["checksum_url"]] = f"{h}  {asset['filename']}\n".encode()

    resolved = sc.resolve_upstream_checksums(data, fetcher=lambda u: responses[u])
    assert len(resolved) == 12
    assert gpg_calls == [(PUBKEY_URL, PINNED_FPR)]

    # Missing fingerprint must fail closed during normal sync
    data_missing_fpr = copy.deepcopy(data)
    data_missing_fpr["tools"]["yt-dlp"]["gpg_verification"]["fingerprint"] = None
    with pytest.raises(sc.ChecksumSyncError, match="missing pinned GPG fingerprint"):
        sc.resolve_upstream_checksums(data_missing_fpr, fetcher=lambda u: responses[u])



# ---------- Download Reliability ----------
def test_download_retries_transient_network_error_then_succeeds(tmp_path, monkeypatch):
    dest = tmp_path / "asset.bin"
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        if len(calls) == 1:
            raise urllib.error.URLError("temporary connection failure")
        return io.BytesIO(b"complete payload")

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    result = ft.download_file("https://example.com/asset.bin", dest)

    assert result == dest
    assert dest.read_bytes() == b"complete payload"
    assert len(calls) == 2


def test_download_retries_transient_http_status_then_succeeds(tmp_path, monkeypatch):
    dest = tmp_path / "asset.bin"
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 503, "Service Unavailable", {}, None
            )
        return io.BytesIO(b"complete payload")

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    ft.download_file("https://example.com/asset.bin", dest)

    assert dest.read_bytes() == b"complete payload"
    assert len(calls) == 2


def test_download_does_not_retry_permanent_http_error(tmp_path, monkeypatch):
    dest = tmp_path / "asset.bin"
    dest.write_bytes(b"existing content")
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, None
        )

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    with pytest.raises(ft.ToolFetchError):
        ft.download_file("https://example.com/missing.bin", dest)

    assert len(calls) == 1
    assert dest.read_bytes() == b"existing content"
    assert list(tmp_path.iterdir()) == [dest]


def test_download_exhausted_retries_preserves_existing_destination(
    tmp_path, monkeypatch
):
    dest = tmp_path / "asset.bin"
    dest.write_bytes(b"existing content")
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        raise urllib.error.URLError("connection unavailable")

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    with pytest.raises(ft.ToolFetchError):
        ft.download_file("https://example.com/asset.bin", dest)

    assert len(calls) == 3
    assert dest.read_bytes() == b"existing content"
    assert list(tmp_path.iterdir()) == [dest]


def test_download_atomically_replaces_destination_after_success(
    tmp_path, monkeypatch
):
    dest = tmp_path / "asset.bin"
    dest.write_bytes(b"old content")

    def fake_urlopen(request, timeout):
        return io.BytesIO(b"new complete content")

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)

    ft.download_file("https://example.com/asset.bin", dest)

    assert dest.read_bytes() == b"new complete content"
    assert list(tmp_path.iterdir()) == [dest]



def test_download_retries_when_connection_drops_mid_transfer(
    tmp_path, monkeypatch
):
    dest = tmp_path / "asset.bin"
    responses = []

    class InterruptedResponse(io.BytesIO):
        def __init__(self):
            super().__init__(b"partial")
            self.interrupted = False

        def read(self, size=-1):
            if not self.interrupted:
                self.interrupted = True
                return super().read(4)
            raise ConnectionResetError("connection dropped")

    responses.extend([
        InterruptedResponse(),
        io.BytesIO(b"complete payload"),
    ])

    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        return responses.pop(0)

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)

    ft.download_file("https://example.com/asset.bin", dest)

    assert len(calls) == 2
    assert dest.read_bytes() == b"complete payload"
    assert list(tmp_path.iterdir()) == [dest]


def test_tar_extraction_rejects_traversal_member(tmp_path):
    archive_path = tmp_path / "traversal.tar.xz"
    archive_buffer = io.BytesIO()

    with tarfile.open(fileobj=archive_buffer, mode="w:xz") as tf:
        content = b"malicious binary"
        info = tarfile.TarInfo("../../usr/bin/yt")
        info.size = len(content)
        tf.addfile(info, io.BytesIO(content))

    archive_path.write_bytes(archive_buffer.getvalue())

    with pytest.raises(ft.ToolFetchError, match="Unsafe archive member path"):
        ft.extract_verified_asset(
            archive_path,
            archive_type="tar.xz",
            extract_paths={"yt": "usr/bin/yt"},
            binaries=["yt"],
            output_dir=tmp_path / "output",
            target="linux-arm64",
        )


def test_tar_extraction_rejects_traversal_member(tmp_path):
    archive_path = tmp_path / "traversal.tar.xz"
    archive_buffer = io.BytesIO()

    with tarfile.open(fileobj=archive_buffer, mode="w:xz") as tf:
        content = b"malicious binary"
        info = tarfile.TarInfo("../../usr/bin/yt")
        info.size = len(content)
        tf.addfile(info, io.BytesIO(content))

    archive_path.write_bytes(archive_buffer.getvalue())

    with pytest.raises(ft.ToolFetchError, match="Unsafe archive member path"):
        ft.extract_verified_asset(
            archive_path,
            archive_type="tar.xz",
            extract_paths={"yt": "usr/bin/yt"},
            binaries=["yt"],
            output_dir=tmp_path / "output",
            target="linux-arm64",
        )


def test_tar_extraction_rejects_duplicate_normalized_paths(tmp_path):
    archive_path = tmp_path / "duplicate.tar.xz"
    archive_buffer = io.BytesIO()

    with tarfile.open(fileobj=archive_buffer, mode="w:xz") as tf:
        for name in ("./usr/bin/yt", "usr/bin/yt"):
            content = name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))

    archive_path.write_bytes(archive_buffer.getvalue())

    with pytest.raises(
        ft.ToolFetchError,
        match="Duplicate normalized TAR.XZ member path",
    ):
        ft.extract_verified_asset(
            archive_path,
            archive_type="tar.xz",
            extract_paths={"yt": "usr/bin/yt"},
            binaries=["yt"],
            output_dir=tmp_path / "output",
            target="linux-arm64",
        )



def test_tar_extraction_accepts_root_directory_entry(tmp_path):
    archive_path = tmp_path / "root-entry.tar.xz"
    archive_buffer = io.BytesIO()

    with tarfile.open(fileobj=archive_buffer, mode="w:xz") as tf:
        root = tarfile.TarInfo(".")
        root.type = tarfile.DIRTYPE
        tf.addfile(root)

        content = b"valid binary"
        info = tarfile.TarInfo("usr/bin/yt")
        info.size = len(content)
        tf.addfile(info, io.BytesIO(content))

    archive_path.write_bytes(archive_buffer.getvalue())

    extracted = ft.extract_verified_asset(
        archive_path,
        archive_type="tar.xz",
        extract_paths={"yt": "usr/bin/yt"},
        binaries=["yt"],
        output_dir=tmp_path / "output",
        target="linux-arm64",
    )

    assert len(extracted) == 1
    assert extracted[0].read_bytes() == b"valid binary"


def test_zip_extraction_rejects_duplicate_normalized_paths(tmp_path):
    archive_path = tmp_path / "duplicate.zip"

    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("usr/bin/yt", b"first binary")
        zf.writestr("usr\\bin\\yt", b"second binary")

    with pytest.raises(
        ft.ToolFetchError,
        match="Duplicate normalized ZIP member path",
    ):
        ft.extract_verified_asset(
            archive_path,
            archive_type="zip",
            extract_paths={"yt": "usr/bin/yt"},
            binaries=["yt"],
            output_dir=tmp_path / "output",
            target="linux-arm64",
        )



def test_download_respects_retry_after_header(tmp_path, monkeypatch):
    dest = tmp_path / "asset.bin"
    calls = []
    delays = []

    def fake_urlopen(request, timeout):
        calls.append(request)

        if len(calls) == 1:
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                {"Retry-After": "4"},
                None,
            )

        return io.BytesIO(b"complete payload")

    monkeypatch.setattr(ft.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(time, "sleep", delays.append)

    ft.download_file("https://example.com/asset.bin", dest)

    assert len(calls) == 2
    assert delays == [4]
    assert dest.read_bytes() == b"complete payload"
