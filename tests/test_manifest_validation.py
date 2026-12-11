import copy
from pathlib import Path

import pytest

from scripts import validate_manifest as vm


REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "config" / "tool-versions.yml"


@pytest.fixture
def valid_manifest_data():
    """Load the repository manifest and return a deep-copied dict for mutation tests."""
    return copy.deepcopy(vm.load_manifest(MANIFEST_PATH))


def _fill_valid_checksums(data: dict) -> dict:
    filled = copy.deepcopy(data)
    for tool in filled["tools"].values():
        for asset in tool["assets"].values():
            asset["sha256"] = "a" * 64
    return filled


# ---------- Repository Manifest & CLI ----------
def test_repo_manifest_passes_schema_and_requirements_check():
    data = vm.load_manifest(MANIFEST_PATH)
    errors, warnings = vm.validate_manifest_data(
        data,
        require_checksums=False,
        repo_root=REPO_ROOT,
    )
    assert errors == []
    # Either all 12 checksums are populated (0 warnings) or unverified (12 warnings)
    assert len(warnings) in (0, 12)


def test_unverified_manifest_fails_strict_checksum_mode(valid_manifest_data):
    for tool in valid_manifest_data["tools"].values():
        for asset in tool["assets"].values():
            asset["sha256"] = None
    errors, _ = vm.validate_manifest_data(valid_manifest_data, require_checksums=True)
    assert len(errors) == 12
    assert all("required checksum is missing" in err for err in errors)


def test_valid_manifest_with_checksums_passes_strict_mode(valid_manifest_data):
    filled = _fill_valid_checksums(valid_manifest_data)
    errors, warnings = vm.validate_manifest_data(
        filled,
        require_checksums=True,
        repo_root=REPO_ROOT,
    )
    assert errors == []
    assert warnings == []


def test_missing_license_field_is_allowed(valid_manifest_data):
    for tool in valid_manifest_data["tools"].values():
        tool.pop("license", None)
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert errors == []


def test_cli_main_success_and_missing_file(tmp_path, capsys):
    assert vm.main([str(MANIFEST_PATH), "--check-requirements"]) == 0
    assert "Manifest validation PASSED" in capsys.readouterr().out

    assert vm.main([str(tmp_path / "does-not-exist.yml")]) == 1
    assert "Could not load manifest" in capsys.readouterr().err


# ---------- Missing Required Fields ----------
@pytest.mark.parametrize("top_key", ["schema_version", "project", "python_toolchain", "tools"])
def test_missing_top_level_section_fails(valid_manifest_data, top_key):
    del valid_manifest_data[top_key]
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert errors


def test_missing_required_tool_fails(valid_manifest_data):
    del valid_manifest_data["tools"]["deno"]
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("missing required tool entries" in e and "deno" in e for e in errors)


def test_missing_target_platform_in_assets_fails(valid_manifest_data):
    del valid_manifest_data["tools"]["yt-dlp"]["assets"]["windows-arm64"]
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("missing targets" in e and "windows-arm64" in e for e in errors)


def test_missing_ffprobe_in_ffmpeg_binaries_fails(valid_manifest_data):
    valid_manifest_data["tools"]["ffmpeg"]["binaries"] = ["ffmpeg"]
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.ffmpeg.binaries" in e for e in errors)


def test_missing_checksum_source_url_and_asset_checksum_url_fails(valid_manifest_data):
    valid_manifest_data["tools"]["deno"]["assets"]["linux-x64"].pop("checksum_url", None)
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.deno.assets.linux-x64.checksum_url" in e for e in errors)


# ---------- GPG Verification Config Validation ----------
def test_missing_gpg_verification_when_signature_url_set_fails(valid_manifest_data):
    valid_manifest_data["tools"]["yt-dlp"].pop("gpg_verification", None)
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.yt-dlp.gpg_verification" in e for e in errors)


def test_gpg_verification_non_https_public_key_url_fails(valid_manifest_data):
    valid_manifest_data["tools"]["yt-dlp"]["gpg_verification"]["public_key_url"] = (
        "http://github.com/yt-dlp/yt-dlp/raw/master/public.key"
    )
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.yt-dlp.gpg_verification.public_key_url" in e for e in errors)


@pytest.mark.parametrize(
    "bad_fpr",
    [
        None,
        "",
        "AC0CBBE6",
        "ac0cbbe6848d6a873464af4e57cf65933b5a7581",  # lowercase not normalized
        "AC0C BBE6 848D 6A87 3464 AF4E 57CF 6593 3B5A 7581",  # spaces not normalized
        "Z" * 40,
        12345,
    ],
)
def test_gpg_verification_invalid_or_unnormalized_fingerprint_fails(valid_manifest_data, bad_fpr):
    valid_manifest_data["tools"]["yt-dlp"]["gpg_verification"]["fingerprint"] = bad_fpr
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.yt-dlp.gpg_verification.fingerprint" in e for e in errors)


def test_gpg_verification_enabled_without_signature_source_url_fails(valid_manifest_data):
    valid_manifest_data["tools"]["yt-dlp"].pop("signature_source_url", None)
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.yt-dlp.signature_source_url" in e for e in errors)


def test_normalize_gpg_fingerprint():
    raw = "ac0c bbe6 848d 6a87 3464 af4e 57cf 6593 3b5a 7581"
    assert vm.normalize_gpg_fingerprint(raw) == "AC0CBBE6848D6A873464AF4E57CF65933B5A7581"
    with pytest.raises(ValueError):
        vm.normalize_gpg_fingerprint("not-a-fingerprint")


# ---------- Unsupported Platforms & Extra Entries ----------
def test_unsupported_platform_in_assets_fails(valid_manifest_data):
    valid_manifest_data["tools"]["deno"]["assets"]["macos-arm64"] = copy.deepcopy(
        valid_manifest_data["tools"]["deno"]["assets"]["linux-arm64"]
    )
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("unsupported targets" in e and "macos-arm64" in e for e in errors)


def test_unsupported_tool_entry_fails(valid_manifest_data):
    valid_manifest_data["tools"]["aria2"] = {}
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("unsupported tool entries" in e and "aria2" in e for e in errors)


def test_wrong_release_archive_extension_fails(valid_manifest_data):
    valid_manifest_data["project"]["release_archives"]["windows-x64"] = "yt-windows-x64.tar.gz"
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("project.release_archives.windows-x64" in e for e in errors)


# ---------- Malformed Versions, URLs, Extract Paths & Checksums ----------
@pytest.mark.parametrize(
    "tool_name,bad_version",
    [
        ("yt-dlp", "latest"),
        ("yt-dlp", "2026-12-06"),
        ("ffmpeg", "master-latest"),
        ("deno", "v2.9.8"),
    ],
)
def test_malformed_tool_version_fails(valid_manifest_data, tool_name, bad_version):
    valid_manifest_data["tools"][tool_name]["version"] = bad_version
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any(f"tools.{tool_name}.version" in e for e in errors)


def test_deno_tag_version_mismatch_fails(valid_manifest_data):
    valid_manifest_data["tools"]["deno"]["release_tag"] = "v2.9.9"
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.deno.release_tag" in e for e in errors)


def test_ffmpeg_build_id_mismatch_fails(valid_manifest_data):
    valid_manifest_data["tools"]["ffmpeg"]["build_id"] = "ffmpeg-wrong"
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.ffmpeg.build_id" in e for e in errors)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://github.com/yt-dlp/yt-dlp/releases/download/2026.12.06/yt-dlp_linux",
        "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux",
        "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.06/wrong-name",
        "not-a-url",
    ],
)
def test_invalid_or_floating_asset_url_fails(valid_manifest_data, bad_url):
    valid_manifest_data["tools"]["yt-dlp"]["assets"]["linux-x64"]["url"] = bad_url
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.yt-dlp.assets.linux-x64.url" in e for e in errors)


@pytest.mark.parametrize("bad_sha", ["abc123", "A" * 64, "g" * 64, 12345])
def test_malformed_checksum_fails(valid_manifest_data, bad_sha):
    valid_manifest_data["tools"]["deno"]["assets"]["linux-x64"]["sha256"] = bad_sha
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("tools.deno.assets.linux-x64.sha256" in e for e in errors)


def test_path_traversal_in_extract_paths_fails(valid_manifest_data):
    valid_manifest_data["tools"]["deno"]["assets"]["linux-x64"]["extract_paths"]["deno"] = "../deno"
    errors, _ = vm.validate_manifest_data(valid_manifest_data)
    assert any("extract_paths.deno" in e for e in errors)


def test_requirements_pin_mismatch_is_caught(valid_manifest_data, tmp_path):
    (tmp_path / "requirements-build.txt").write_text("pyinstaller==6.0.0\n", encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text("pytest==9.2.0\nPyYAML==6.0.4\n", encoding="utf-8")
    errors, _ = vm.validate_manifest_data(valid_manifest_data, repo_root=tmp_path)
    assert any("python_toolchain.packages.pyinstaller" in e for e in errors)


@pytest.mark.parametrize(
    "dev_reqs",
    [
        "pytest==9.2.0\n",
        "pytest==9.2.0\nPyYAML\n",
    ],
)
def test_missing_or_unpinned_requirements_pin_is_caught(valid_manifest_data, tmp_path, dev_reqs):
    (tmp_path / "requirements-build.txt").write_text("pyinstaller==6.22.3\n", encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text(dev_reqs, encoding="utf-8")
    errors, _ = vm.validate_manifest_data(valid_manifest_data, repo_root=tmp_path)
    assert any(
        "python_toolchain.packages.pyyaml" in e and "missing pinned requirement" in e
        for e in errors
    )


# ---------- Manifest Query & VERSIONS.txt Helpers ----------
def test_get_release_archive_and_target_assets(valid_manifest_data):
    assert vm.get_release_archive(valid_manifest_data, "windows-x64") == "downlow-windows-x64.zip"
    assert vm.get_release_archive(valid_manifest_data, "linux-arm64") == "downlow-linux-arm64.tar.gz"
    with pytest.raises(ValueError):
        vm.get_release_archive(valid_manifest_data, "macos-arm64")

    assets = vm.get_target_assets(valid_manifest_data, "linux-x64")
    assert set(assets.keys()) == {"yt-dlp", "ffmpeg", "deno"}
    assert assets["ffmpeg"]["binaries"] == ["ffmpeg", "ffprobe"]


def test_render_versions_txt_uses_downlow_and_manifest_fields(valid_manifest_data):
    filled = _fill_valid_checksums(valid_manifest_data)
    text = vm.render_versions_txt(filled, target="linux-x64", release_version="v1.0.0")
    assert "Downlow: v1.0.0" in text
    assert "yt-cli:" not in text
    assert "target: linux-x64" in text
    assert "yt-dlp: 2026.12.06" in text
    assert "ffmpeg: N-129634-g20ecb7c5bf" in text
    assert "ffprobe: N-129634-g20ecb7c5bf" in text
    assert "deno: 2.9.8" in text
    assert f"sha256: {'a' * 64}" in text
