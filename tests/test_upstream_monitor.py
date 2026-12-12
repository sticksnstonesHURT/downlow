import copy
import hashlib
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from scripts import check_upstream_deps as cud
from scripts import sync_checksums as sc
from scripts import validate_manifest as vm

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "config" / "tool-versions.yml"

PINNED_FPR = "AC0CBBE6848D6A873464AF4E57CF65933B5A7581"
BASELINE_YTDLP_VERSION = "2026.12.06"
BASELINE_YTDLP_TAG = "2026.12.06"
BASELINE_DENO_VERSION = "2.9.8"
BASELINE_DENO_TAG = "v2.9.8"
BASELINE_FFMPEG_VERSION = "N-129634-g20ecb7c5bf"
BASELINE_FFMPEG_BUILD_ID = f"ffmpeg-{BASELINE_FFMPEG_VERSION}"
BASELINE_FFMPEG_TAG = "autobuild-2026-12-06-21-58"

@pytest.fixture(autouse=True)
def _block_unexpected_network(monkeypatch):
    """Fail immediately if any test attempts a live network call."""

    def _fail_network(*args, **kwargs):
        raise AssertionError(f"Unexpected network call during offline unit test: {args!r}")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_network)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", _fail_network)


def _copy_manifest(tmp_path: Path) -> Path:
    """Create a stable baseline manifest with yt-dlp 2026.12.06 and Deno 2.9.8."""
    data = copy.deepcopy(vm.load_manifest(MANIFEST_PATH))

    yt_dlp = data["tools"]["yt-dlp"]
    yt_dlp["version"] = BASELINE_YTDLP_VERSION
    yt_dlp["release_tag"] = BASELINE_YTDLP_TAG
    yt_dlp["release_url"] = f"https://github.com/yt-dlp/yt-dlp/releases/tag/{BASELINE_YTDLP_TAG}"
    yt_dlp["checksum_source_url"] = (
        f"https://github.com/yt-dlp/yt-dlp/releases/download/{BASELINE_YTDLP_TAG}/SHA2-256SUMS"
    )
    yt_dlp["signature_source_url"] = (
        f"https://github.com/yt-dlp/yt-dlp/releases/download/{BASELINE_YTDLP_TAG}/SHA2-256SUMS.sig"
    )
    yt_dlp["gpg_verification"] = {
        "enabled": True,
        "public_key_url": "https://github.com/yt-dlp/yt-dlp/raw/master/public.key",
        "fingerprint": PINNED_FPR,
    }
    for target in vm.SUPPORTED_TARGETS:
        asset = yt_dlp["assets"][target]
        fname = asset["filename"]
        asset["url"] = (
            f"https://github.com/yt-dlp/yt-dlp/releases/download/{BASELINE_YTDLP_TAG}/{fname}"
        )
        asset["sha256"] = asset.get("sha256") or ("a" * 64)

    deno = data["tools"]["deno"]
    deno["version"] = BASELINE_DENO_VERSION
    deno["release_tag"] = BASELINE_DENO_TAG
    deno["release_url"] = f"https://github.com/denoland/deno/releases/tag/{BASELINE_DENO_TAG}"
    for target in vm.SUPPORTED_TARGETS:
        asset = deno["assets"][target]
        fname = asset["filename"]
        asset["url"] = (
            f"https://github.com/denoland/deno/releases/download/{BASELINE_DENO_TAG}/{fname}"
        )
        asset["checksum_url"] = (
            f"https://github.com/denoland/deno/releases/download/{BASELINE_DENO_TAG}/{fname}.sha256sum"
        )
        asset["sha256"] = asset.get("sha256") or ("b" * 64)

    ffmpeg = data["tools"]["ffmpeg"]
    ffmpeg["version"] = BASELINE_FFMPEG_VERSION
    ffmpeg["build_id"] = BASELINE_FFMPEG_BUILD_ID
    ffmpeg["release_tag"] = BASELINE_FFMPEG_TAG
    ffmpeg["release_url"] = (
        f"https://github.com/yt-dlp/FFmpeg-Builds/releases/tag/{BASELINE_FFMPEG_TAG}"
    )
    ffmpeg["checksum_source_url"] = (
        f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{BASELINE_FFMPEG_TAG}/checksums.sha256"
    )
    ffmpeg_suffixes = {
        "windows-x64": ("win64-gpl.zip", ".zip", ".exe"),
        "windows-arm64": ("winarm64-gpl.zip", ".zip", ".exe"),
        "linux-x64": ("linux64-gpl.tar.xz", ".tar.xz", ""),
        "linux-arm64": ("linuxarm64-gpl.tar.xz", ".tar.xz", ""),
    }
    for target, (suffix, ext, bin_ext) in ffmpeg_suffixes.items():
        fname = f"{BASELINE_FFMPEG_BUILD_ID}-{suffix}"
        stem = fname.removesuffix(ext)
        asset = ffmpeg["assets"][target]
        asset["filename"] = fname
        asset["url"] = (
            f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{BASELINE_FFMPEG_TAG}/{fname}"
        )
        asset["extract_paths"] = {
            "ffmpeg": f"{stem}/bin/ffmpeg{bin_ext}",
            "ffprobe": f"{stem}/bin/ffprobe{bin_ext}",
        }
        asset["sha256"] = asset.get("sha256") or ("c" * 64)
    dest = tmp_path / "tool-versions.yml"
    dest.write_text(vm.dump_manifest_yaml(data), encoding="utf-8")
    return dest


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_yt_dlp_release(
    tag: str,
    *,
    draft: bool = False,
    prerelease: bool = False,
    omit: set[str] | None = None,
    body: str = "Bug fixes by @alice <!-- hidden --> <b>bold</b>",
) -> dict:
    omit = omit or set()
    names = [
        "yt-dlp.exe",
        "yt-dlp_arm64.exe",
        "yt-dlp_linux",
        "yt-dlp_linux_aarch64",
        "SHA2-256SUMS",
        "SHA2-256SUMS.sig",
    ]
    assets = [
        {
            "name": name,
            "browser_download_url": f"https://github.com/yt-dlp/yt-dlp/releases/download/{tag}/{name}",
        }
        for name in names
        if name not in omit
    ]
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "body": body,
        "assets": assets,
    }


def _make_deno_release(
    tag: str = "v2.9.9",
    *,
    draft: bool = False,
    prerelease: bool = False,
    omit: set[str] | None = None,
    body: str = "Deno release notes",
) -> dict:
    omit = omit or set()
    names = [
        "deno-x86_64-pc-windows-msvc.zip",
        "deno-aarch64-pc-windows-msvc.zip",
        "deno-x86_64-unknown-linux-gnu.zip",
        "deno-aarch64-unknown-linux-gnu.zip",
    ]
    assets = []
    for name in names:
        if name not in omit:
            assets.append({
                "name": name,
                "browser_download_url": f"https://github.com/denoland/deno/releases/download/{tag}/{name}",
            })
        sum_name = f"{name}.sha256sum"
        if sum_name not in omit:
            assets.append({
                "name": sum_name,
                "browser_download_url": f"https://github.com/denoland/deno/releases/download/{tag}/{sum_name}",
            })
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "body": body,
        "assets": assets,
    }

def _make_ffmpeg_release(
    tag: str = "autobuild-2026-12-10-12-00",
    *,
    revision: str = "N-129700-g1111111111",
    per_target_revisions: dict[str, str] | None = None,
    draft: bool = False,
    prerelease: bool = False,
    omit: set[str] | None = None,
    extra_assets: list[dict] | None = None,
    body: str = "FFmpeg autobuild notes",
) -> dict:
    omit = omit or set()
    per_target_revisions = per_target_revisions or {}
    suffixes = {
        "windows-x64": "win64-gpl.zip",
        "windows-arm64": "winarm64-gpl.zip",
        "linux-x64": "linux64-gpl.tar.xz",
        "linux-arm64": "linuxarm64-gpl.tar.xz",
    }
    assets: list[dict] = []
    for target, suffix in suffixes.items():
        rev = per_target_revisions.get(target, revision)
        name = f"ffmpeg-{rev}-{suffix}"
        if target not in omit and name not in omit:
            assets.append({
                "name": name,
                "browser_download_url": (
                    f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{tag}/{name}"
                ),
            })
    # Include sibling non-target assets to prove exact GPL static matching
    assets.append({
        "name": f"ffmpeg-{revision}-win64-gpl-shared.zip",
        "browser_download_url": (
            f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{tag}/ffmpeg-{revision}-win64-gpl-shared.zip"
        ),
    })
    if "checksums.sha256" not in omit:
        assets.append({
            "name": "checksums.sha256",
            "browser_download_url": (
                f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{tag}/checksums.sha256"
            ),
        })
    if extra_assets:
        assets.extend(extra_assets)
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "body": body,
        "assets": assets,
    }


# ---------- Release Filtering, Pagination & Inconclusive Cap ----------
def test_filters_drafts_prereleases_and_floating_tags():
    releases = [
        _make_yt_dlp_release("2026.12.12", draft=True),
        _make_yt_dlp_release("2026.12.11", prerelease=True),
        _make_yt_dlp_release("latest"),
        _make_yt_dlp_release("nightly"),
        _make_yt_dlp_release("2026.12.09"),
    ]
    selected = cud.select_highest_eligible_release("yt-dlp", releases)
    assert selected is not None
    assert selected[1] == "2026.12.09"


def test_pagination_does_not_stop_early_when_current_tag_seen_on_page_1():
    pages = {
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100": (
            [_make_yt_dlp_release("2026.12.06")],
            {"Link": '<https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100&page=2>; rel="next"'},
        ),
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100&page=2": (
            [_make_yt_dlp_release("2026.12.10")],
            {},
        ),
    }
    releases = cud.fetch_github_releases(
        "yt-dlp/yt-dlp",
        max_pages=3,
        api_fetcher=lambda u, _h, _t: pages[u],
    )
    selected = cud.select_highest_eligible_release("yt-dlp", releases)
    assert selected is not None
    assert selected[1] == "2026.12.10"


def test_pagination_does_not_stop_early_when_newer_tag_seen_on_page_1():
    pages = {
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100": (
            [_make_yt_dlp_release("2026.12.08")],
            {"Link": '<https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100&page=2>; rel="next"'},
        ),
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100&page=2": (
            [_make_yt_dlp_release("2026.12.11")],
            {},
        ),
    }
    releases = cud.fetch_github_releases(
        "yt-dlp/yt-dlp",
        max_pages=3,
        api_fetcher=lambda u, _h, _t: pages[u],
    )
    selected = cud.select_highest_eligible_release("yt-dlp", releases)
    assert selected is not None
    assert selected[1] == "2026.12.11"


def test_pagination_cap_with_pages_remaining_returns_inconclusive_error():
    pages = {
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100": (
            [_make_yt_dlp_release("2026.12.06"), _make_yt_dlp_release("2026.12.08")],
            {"Link": '<https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100&page=2>; rel="next"'},
        ),
    }
    with pytest.raises(cud.UpstreamMonitorError, match="inconclusive"):
        cud.fetch_github_releases(
            "yt-dlp/yt-dlp",
            max_pages=1,
            api_fetcher=lambda u, _h, _t: pages[u],
        )


# ---------- Malformed Assets vs. Pending Assets (No Fallback) ----------
@pytest.mark.parametrize(
    "bad_assets",
    [
        None,
        "not-a-list",
        ["not-a-dict"],
        [{"name": "", "browser_download_url": "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.10/yt-dlp.exe"}],
        [{"name": "yt-dlp.exe", "browser_download_url": ""}],
        [{"name": "yt-dlp.exe"}],
    ],
)
def test_newer_release_with_malformed_assets_errors_without_fallback(tmp_path, bad_assets):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    newer_broken = {
        "tag_name": "2026.12.10",
        "draft": False,
        "prerelease": False,
        "assets": bad_assets,
    }
    older_valid = _make_yt_dlp_release("2026.12.08")

    with pytest.raises(cud.UpstreamMonitorError, match="2026.12.10"):
        cud.check_tool_update(
            "yt-dlp",
            manifest,
            write=False,
            api_fetcher=lambda _u, _h, _t: ([newer_broken, older_valid], {}),
        )
    assert manifest.read_bytes() == original_bytes


def test_pending_assets_returns_missing_list_without_fallback(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    releases = [
        _make_yt_dlp_release("2026.12.10", omit={"yt-dlp_arm64.exe", "SHA2-256SUMS.sig"}),
        _make_yt_dlp_release("2026.12.08"),
    ]

    res = cud.check_tool_update(
        "yt-dlp",
        manifest,
        write=True,
        api_fetcher=lambda _u, _h, _t: (releases, {}),
    )
    assert res.status == "pending_assets"
    assert res.new_version == "2026.12.10"
    assert set(res.missing_assets) == {"yt-dlp_arm64.exe", "SHA2-256SUMS.sig"}
    assert manifest.read_bytes() == original_bytes


# ---------- Rate Limits, Malformed Retry Headers & Off-Host URLs/Redirects ----------
def test_headerless_429_waits_60_seconds_before_retrying():
    calls: list[str] = []
    sleeps: list[float] = []

    def fake_api(url, _h, _t):
        calls.append(url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return ([_make_yt_dlp_release("2026.12.06")], {})

    releases = cud.fetch_github_releases(
        "yt-dlp/yt-dlp",
        api_fetcher=fake_api,
        sleep_fn=sleeps.append,
        clock_fn=lambda: 1000.0,
    )
    assert len(releases) == 1
    assert sleeps == [60]


@pytest.mark.parametrize(
    "headers",
    [
        {"Retry-After": "not-a-number-or-date"},
        {"Retry-After": "-5"},
        {"Retry-After": ""},
        {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "abc"},
    ],
)
def test_malformed_retry_headers_fail_explicitly_without_sleeping(headers):
    sleeps: list[float] = []

    def fake_api(url, _h, _t):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", headers, None)

    with pytest.raises(cud.UpstreamMonitorError, match="malformed|negative|empty"):
        cud.fetch_github_releases(
            "yt-dlp/yt-dlp",
            api_fetcher=fake_api,
            sleep_fn=sleeps.append,
            clock_fn=lambda: 1000.0,
        )
    assert sleeps == []


def test_rate_limit_exceeding_max_wait_fails_explicitly():
    def over_cap_api(url, _h, _t):
        raise urllib.error.HTTPError(
            url,
            403,
            "Forbidden",
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "5000"},
            None,
        )

    with pytest.raises(cud.UpstreamMonitorError, match="exceeds max wait"):
        cud.fetch_github_releases(
            "yt-dlp/yt-dlp",
            api_fetcher=over_cap_api,
            sleep_fn=lambda _d: None,
            clock_fn=lambda: 1000.0,
        )


@pytest.mark.parametrize(
    "bad_next_url",
    [
        "https://evil.example/repos/yt-dlp/yt-dlp/releases?page=2",
        "http://api.github.com/repos/yt-dlp/yt-dlp/releases?page=2",
        "https://user:pass@api.github.com/repos/yt-dlp/yt-dlp/releases?page=2",
        "https://api.github.com:8443/repos/yt-dlp/yt-dlp/releases?page=2",
    ],
)
def test_off_host_or_non_https_pagination_links_rejected(bad_next_url):
    pages = {
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100": (
            [_make_yt_dlp_release("2026.12.06")],
            {"Link": f'<{bad_next_url}>; rel="next"'},
        ),
    }
    with pytest.raises(cud.UpstreamMonitorError, match="Refusing non-GitHub-API"):
        cud.fetch_github_releases(
            "yt-dlp/yt-dlp",
            github_token="secret-token",
            api_fetcher=lambda u, _h, _t: pages[u],
        )


def test_redirect_handler_rejects_off_host_redirect():
    handler = cud._GitHubApiRedirectHandler()
    req = urllib.request.Request(
        "https://api.github.com/repos/yt-dlp/yt-dlp/releases?per_page=100",
        headers={"Authorization": "Bearer secret-token"},
    )
    with pytest.raises(cud.UpstreamMonitorError, match="Refusing non-GitHub-API"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/leak")


# ---------- Preview, Write Verification, Hash Mismatches & GPG Failures ----------
def test_preview_preserves_manifest_and_labels_verification_accurately(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    report_path = tmp_path / "preview.md"
    rel = _make_deno_release("v2.9.9")
    h = "b" * 64

    res = cud.check_tool_update(
        "deno",
        manifest,
        write=False,
        report_out=report_path,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
        bytes_fetcher=lambda u: f"{h}  {u.rsplit('/', 1)[-1].removesuffix('.sha256sum')}\n".encode(),
        asset_downloader=lambda *_a: (_ for _ in ()).throw(AssertionError("preview must not download")),
    )
    assert res.status == "update_available"
    assert res.new_version == "2.9.9"
    assert res.new_release_tag == "v2.9.9"
    assert res.verification_summary == "checksums retrieved (asset downloads skipped in preview)"
    assert "checksums retrieved (asset downloads skipped in preview)" in report_path.read_text(encoding="utf-8")
    assert manifest.read_bytes() == original_bytes


def test_write_verifies_all_4_assets_and_updates_manifest_then_idempotent_rerun(tmp_path, monkeypatch):
    manifest = _copy_manifest(tmp_path)
    report_path = tmp_path / "pr.md"
    json_path = tmp_path / "out.json"
    rel = _make_yt_dlp_release("2026.12.10")

    payloads = {
        "yt-dlp.exe": b"win64-bin",
        "yt-dlp_arm64.exe": b"winarm64-bin",
        "yt-dlp_linux": b"linux64-bin",
        "yt-dlp_linux_aarch64": b"linuxarm64-bin",
    }
    sums_text = "\n".join(f"{_sha256(data)}  {name}" for name, data in payloads.items()) + "\n"
    monkeypatch.setattr(sc, "verify_gpg_signature", lambda *_a, **_kw: PINNED_FPR)

    def fake_bytes(url: str) -> bytes:
        if url.endswith("SHA2-256SUMS"):
            return sums_text.encode("utf-8")
        if url.endswith("SHA2-256SUMS.sig"):
            return b"SIG"
        raise AssertionError(f"Unexpected URL: {url}")

    downloaded: list[str] = []

    def fake_download(url: str, dest: Path) -> Path:
        downloaded.append(url)
        dest.write_bytes(payloads[url.rsplit("/", 1)[-1]])
        return dest

    res = cud.check_tool_update(
        "yt-dlp",
        manifest,
        write=True,
        report_out=report_path,
        json_out=json_path,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
        bytes_fetcher=fake_bytes,
        asset_downloader=fake_download,
    )
    assert res.status == "written"
    assert len(downloaded) == 4
    assert res.verification_summary == "4/4 downloaded assets verified"
    report_text = report_path.read_text(encoding="utf-8")
    assert "4/4 downloaded assets verified" in report_text
    assert "`@alice`" in report_text
    assert "<!-- hidden -->" not in report_text
    assert json.loads(json_path.read_text(encoding="utf-8"))["status"] == "written"

    updated_bytes = manifest.read_bytes()
    assert vm.load_manifest(manifest)["tools"]["yt-dlp"]["version"] == "2026.12.10"

    # Up-to-date rerun leaves the manifest byte-for-byte unchanged
    rerun = cud.check_tool_update(
        "yt-dlp",
        manifest,
        write=True,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
    )
    assert rerun.status == "up_to_date"
    assert manifest.read_bytes() == updated_bytes


def test_write_aborts_on_download_hash_mismatch_preserving_manifest(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    rel = _make_deno_release("v2.9.9")
    h = "c" * 64

    with pytest.raises(cud.UpstreamMonitorError, match="SHA-256 mismatch"):
        cud.check_tool_update(
            "deno",
            manifest,
            write=True,
            api_fetcher=lambda _u, _h, _t: ([rel], {}),
            bytes_fetcher=lambda u: f"{h}  {u.rsplit('/', 1)[-1].removesuffix('.sha256sum')}\n".encode(),
            asset_downloader=lambda _u, d: (d.write_bytes(b"corrupted") or d),
        )
    assert manifest.read_bytes() == original_bytes


@pytest.mark.parametrize("mode", ["missing", "disabled"])
def test_yt_dlp_missing_or_disabled_gpg_config_fails_closed(tmp_path, mode):
    manifest = _copy_manifest(tmp_path)
    data = vm.load_manifest(manifest)
    if mode == "missing":
        data["tools"]["yt-dlp"].pop("gpg_verification", None)
    else:
        data["tools"]["yt-dlp"]["gpg_verification"]["enabled"] = False
    manifest.write_text(vm.dump_manifest_yaml(data), encoding="utf-8")
    original_bytes = manifest.read_bytes()

    with pytest.raises(cud.UpstreamMonitorError):
        cud.check_tool_update(
            "yt-dlp",
            manifest,
            write=False,
            api_fetcher=lambda _u, _h, _t: ([_make_yt_dlp_release("2026.12.10")], {}),
        )
    assert manifest.read_bytes() == original_bytes


def test_yt_dlp_gpg_verification_failure_preserves_manifest(tmp_path, monkeypatch):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    rel = _make_yt_dlp_release("2026.12.10")

    def fail_gpg(*_a, **_kw):
        raise sc.ChecksumSyncError("GPG signature was created by an unexpected key")

    monkeypatch.setattr(sc, "verify_gpg_signature", fail_gpg)

    with pytest.raises(cud.UpstreamMonitorError, match="unexpected key"):
        cud.check_tool_update(
            "yt-dlp",
            manifest,
            write=True,
            api_fetcher=lambda _u, _h, _t: ([rel], {}),
            bytes_fetcher=lambda _u: b"dummy",
        )
    assert manifest.read_bytes() == original_bytes


# ---------- Transactional Write & Failure Rollback ----------
@pytest.mark.parametrize("fail_stage", ["serialization", "report", "json", "manifest_replace"])
def test_output_serialization_and_replace_failures_preserve_manifest_and_cleanup(
    tmp_path, monkeypatch, fail_stage
):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    report_path = tmp_path / "pr.md"
    json_path = tmp_path / "out.json"
    rel = _make_deno_release("v2.9.9")
    payload = b"deno-zip"
    h = _sha256(payload)

    if fail_stage == "serialization":
        monkeypatch.setattr(
            cud,
            "dump_manifest_yaml",
            lambda _d: (_ for _ in ()).throw(RuntimeError("simulated yaml dump failure")),
        )
    else:
        real_replace = os.replace
        target_by_stage = {
            "report": report_path.resolve(),
            "json": json_path.resolve(),
            "manifest_replace": manifest.resolve(),
        }
        fail_target = target_by_stage[fail_stage]

        def failing_replace(src, dst):
            if Path(dst).resolve() == fail_target:
                raise OSError(f"simulated {fail_stage} replace failure")
            return real_replace(src, dst)

        monkeypatch.setattr(cud.os, "replace", failing_replace)

    with pytest.raises((OSError, RuntimeError), match="simulated"):
        cud.check_tool_update(
            "deno",
            manifest,
            write=True,
            report_out=report_path,
            json_out=json_path,
            api_fetcher=lambda _u, _h, _t: ([rel], {}),
            bytes_fetcher=lambda u: f"{h}  {u.rsplit('/', 1)[-1].removesuffix('.sha256sum')}\n".encode(),
            asset_downloader=lambda _u, d: (d.write_bytes(payload) or d),
        )

    assert manifest.read_bytes() == original_bytes
    assert not list(tmp_path.glob(".*.tmp"))
    if fail_stage == "manifest_replace":
        assert report_path.is_file()
        assert json_path.is_file()


# ---------- Direct-Call Alias Guards, CLI Validation & Deferred FFmpeg ----------
@pytest.mark.parametrize("alias_kwarg", ["report_out", "json_out"])
def test_direct_call_rejects_output_path_aliasing_manifest_even_in_preview(tmp_path, alias_kwarg):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    called = False

    def should_not_fetch(*_a):
        nonlocal called
        called = True
        return ([], {})

    with pytest.raises(cud.UpstreamMonitorError, match="must not alias --manifest"):
        cud.check_tool_update(
            "deno",
            manifest,
            write=False,
            api_fetcher=should_not_fetch,
            **{alias_kwarg: manifest},
        )
    assert not called
    assert manifest.read_bytes() == original_bytes


def test_cli_rejects_tool_all_with_report_out_or_write(tmp_path):
    manifest = _copy_manifest(tmp_path)
    with pytest.raises(SystemExit) as exc1:
        cud.main(["--manifest", str(manifest), "--tool", "all", "--write"])
    assert exc1.value.code == 2

    with pytest.raises(SystemExit) as exc2:
        cud.main(["--manifest", str(manifest), "--tool", "all", "--report-out", str(tmp_path / "r.md")])
    assert exc2.value.code == 2


def test_tool_all_checks_yt_dlp_ffmpeg_and_deno(tmp_path, monkeypatch):
    manifest = _copy_manifest(tmp_path)
    json_path = tmp_path / "all.json"

    monkeypatch.setattr(
        cud,
        "check_tool_update",
        lambda tool_name, *_a, **_kw: cud.ToolCheckResult(tool=tool_name, status="up_to_date"),
    )
    code = cud.main(["--manifest", str(manifest), "--tool", "all", "--json-out", str(json_path)])
    assert code == 0
    results = json.loads(json_path.read_text(encoding="utf-8"))["results"]
    assert {r["tool"]: r["status"] for r in results} == {
        "yt-dlp": "up_to_date",
        "ffmpeg": "up_to_date",
        "deno": "up_to_date",
    }


# ---------- FFmpeg Release Monitoring ----------
def test_ffmpeg_dated_tag_ordering_ignores_latest_drafts_and_prereleases():
    releases = [
        _make_ffmpeg_release("latest", revision="N-199999-gffffffff"),
        _make_ffmpeg_release("autobuild-2026-12-20-00-00", draft=True),
        _make_ffmpeg_release("autobuild-2026-12-19-00-00", prerelease=True),
        _make_ffmpeg_release("autobuild-2026-12-08-10-00"),
        _make_ffmpeg_release("autobuild-2026-12-12-18-30"),
    ]
    selected = cud.select_highest_eligible_release("ffmpeg", releases)
    assert selected is not None
    assert selected[1] is None
    assert selected[2] == "autobuild-2026-12-12-18-30"


def test_ffmpeg_newer_dated_tag_with_same_source_revision_is_update_candidate(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    report_path = tmp_path / "ffmpeg-same-rev.md"
    new_tag = "autobuild-2026-12-09-12-00"
    rel = _make_ffmpeg_release(new_tag, revision=BASELINE_FFMPEG_VERSION)
    h = "d" * 64
    sums = "\n".join(
        f"{h}  {a['name']}" for a in rel["assets"] if a["name"] != "checksums.sha256"
    ) + "\n"

    res = cud.check_tool_update(
        "ffmpeg",
        manifest,
        write=False,
        report_out=report_path,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
        bytes_fetcher=lambda _u: sums.encode("utf-8"),
        asset_downloader=lambda *_a: (_ for _ in ()).throw(AssertionError("preview must not download")),
    )
    assert res.status == "update_available"
    assert res.old_version == BASELINE_FFMPEG_VERSION
    assert res.new_version == BASELINE_FFMPEG_VERSION
    assert res.old_release_tag == BASELINE_FFMPEG_TAG
    assert res.new_release_tag == new_tag
    assert res.old_build_id == BASELINE_FFMPEG_BUILD_ID
    assert res.new_build_id == BASELINE_FFMPEG_BUILD_ID
    report_text = report_path.read_text(encoding="utf-8")
    assert BASELINE_FFMPEG_TAG in report_text
    assert new_tag in report_text
    assert BASELINE_FFMPEG_BUILD_ID in report_text
    assert "checksums retrieved (asset downloads skipped in preview)" in report_text
    assert manifest.read_bytes() == original_bytes


def test_ffmpeg_missing_assets_returns_pending_assets_without_fallback(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    releases = [
        _make_ffmpeg_release(
            "autobuild-2026-12-10-12-00",
            omit={"windows-arm64", "checksums.sha256"},
        ),
        _make_ffmpeg_release("autobuild-2026-12-08-12-00"),
    ]

    res = cud.check_tool_update(
        "ffmpeg",
        manifest,
        write=True,
        api_fetcher=lambda _u, _h, _t: (releases, {}),
    )
    assert res.status == "pending_assets"
    assert res.new_release_tag == "autobuild-2026-12-10-12-00"
    assert res.new_version is None
    assert any("windows-arm64" in item for item in res.missing_assets)
    assert "checksums.sha256" in res.missing_assets
    assert manifest.read_bytes() == original_bytes


def test_ffmpeg_rejects_duplicate_asset_names_multiple_target_matches_and_mixed_revisions(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_bytes = manifest.read_bytes()
    tag = "autobuild-2026-12-10-12-00"

    # 1. Duplicate exact asset name
    dup_name_rel = _make_ffmpeg_release(
        tag,
        extra_assets=[{
            "name": "checksums.sha256",
            "browser_download_url": (
                f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{tag}/checksums.sha256"
            ),
        }],
    )
    with pytest.raises(cud.UpstreamMonitorError, match="duplicate asset name"):
        cud.check_tool_update(
            "ffmpeg",
            manifest,
            write=False,
            api_fetcher=lambda _u, _h, _t: ([dup_name_rel], {}),
        )

    # 2. Multiple matching archives for one target
    multi_match_rel = _make_ffmpeg_release(
        tag,
        revision="N-129700-g1111111111",
        extra_assets=[{
            "name": "ffmpeg-N-129701-g2222222222-win64-gpl.zip",
            "browser_download_url": (
                f"https://github.com/yt-dlp/FFmpeg-Builds/releases/download/{tag}/"
                "ffmpeg-N-129701-g2222222222-win64-gpl.zip"
            ),
        }],
    )
    with pytest.raises(cud.UpstreamMonitorError, match="multiple matching archives"):
        cud.check_tool_update(
            "ffmpeg",
            manifest,
            write=False,
            api_fetcher=lambda _u, _h, _t: ([multi_match_rel], {}),
        )

    # 3. Conflicting build revisions across targets
    mixed_rev_rel = _make_ffmpeg_release(
        tag,
        revision="N-129700-g1111111111",
        per_target_revisions={"linux-arm64": "N-129701-g2222222222"},
    )
    with pytest.raises(cud.UpstreamMonitorError, match="conflicting build revisions"):
        cud.check_tool_update(
            "ffmpeg",
            manifest,
            write=False,
            api_fetcher=lambda _u, _h, _t: ([mixed_rev_rel], {}),
        )

    assert manifest.read_bytes() == original_bytes


def test_ffmpeg_preview_vs_verified_write_updates_paths_report_and_preserves_other_tools(tmp_path):
    manifest = _copy_manifest(tmp_path)
    original_data = vm.load_manifest(manifest)
    original_bytes = manifest.read_bytes()
    preview_report = tmp_path / "ffmpeg-preview.md"
    write_report = tmp_path / "ffmpeg-write.md"
    write_json = tmp_path / "ffmpeg-write.json"

    new_tag = "autobuild-2026-12-10-12-00"
    new_rev = "N-129700-g1111111111"
    new_build_id = f"ffmpeg-{new_rev}"
    rel = _make_ffmpeg_release(new_tag, revision=new_rev)

    payloads = {
        f"{new_build_id}-win64-gpl.zip": b"ffmpeg-win64",
        f"{new_build_id}-winarm64-gpl.zip": b"ffmpeg-winarm64",
        f"{new_build_id}-linux64-gpl.tar.xz": b"ffmpeg-linux64",
        f"{new_build_id}-linuxarm64-gpl.tar.xz": b"ffmpeg-linuxarm64",
    }
    sums_text = "\n".join(f"{_sha256(data)}  {name}" for name, data in payloads.items()) + "\n"

    # Preview skips downloads and leaves manifest untouched
    preview = cud.check_tool_update(
        "ffmpeg",
        manifest,
        write=False,
        report_out=preview_report,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
        bytes_fetcher=lambda _u: sums_text.encode("utf-8"),
        asset_downloader=lambda *_a: (_ for _ in ()).throw(AssertionError("preview must not download")),
    )
    assert preview.status == "update_available"
    assert preview.verification_summary == "checksums retrieved (asset downloads skipped in preview)"
    assert manifest.read_bytes() == original_bytes

    # Write downloads and verifies all 4 archives, updates ffmpeg only, and preserves yt-dlp & deno
    downloaded: list[str] = []

    def fake_download(url: str, dest: Path) -> Path:
        downloaded.append(url)
        dest.write_bytes(payloads[url.rsplit("/", 1)[-1]])
        return dest

    written = cud.check_tool_update(
        "ffmpeg",
        manifest,
        write=True,
        report_out=write_report,
        json_out=write_json,
        api_fetcher=lambda _u, _h, _t: ([rel], {}),
        bytes_fetcher=lambda _u: sums_text.encode("utf-8"),
        asset_downloader=fake_download,
    )
    assert written.status == "written"
    assert len(downloaded) == 4
    assert written.verification_summary == "4/4 downloaded assets verified"
    assert written.pr_title == f"deps(ffmpeg): update to {new_tag}"

    updated = vm.load_manifest(manifest)
    ff = updated["tools"]["ffmpeg"]
    assert ff["version"] == new_rev
    assert ff["build_id"] == new_build_id
    assert ff["release_tag"] == new_tag
    assert ff["assets"]["windows-x64"]["extract_paths"] == {
        "ffmpeg": f"{new_build_id}-win64-gpl/bin/ffmpeg.exe",
        "ffprobe": f"{new_build_id}-win64-gpl/bin/ffprobe.exe",
    }
    assert ff["assets"]["windows-arm64"]["extract_paths"] == {
        "ffmpeg": f"{new_build_id}-winarm64-gpl/bin/ffmpeg.exe",
        "ffprobe": f"{new_build_id}-winarm64-gpl/bin/ffprobe.exe",
    }
    assert ff["assets"]["linux-x64"]["extract_paths"] == {
        "ffmpeg": f"{new_build_id}-linux64-gpl/bin/ffmpeg",
        "ffprobe": f"{new_build_id}-linux64-gpl/bin/ffprobe",
    }
    assert ff["assets"]["linux-arm64"]["extract_paths"] == {
        "ffmpeg": f"{new_build_id}-linuxarm64-gpl/bin/ffmpeg",
        "ffprobe": f"{new_build_id}-linuxarm64-gpl/bin/ffprobe",
    }
    assert updated["tools"]["yt-dlp"] == original_data["tools"]["yt-dlp"]
    assert updated["tools"]["deno"] == original_data["tools"]["deno"]

    report_text = write_report.read_text(encoding="utf-8")
    assert BASELINE_FFMPEG_BUILD_ID in report_text
    assert new_build_id in report_text
    assert BASELINE_FFMPEG_TAG in report_text
    assert new_tag in report_text
    assert "4/4 downloaded assets verified" in report_text
    assert json.loads(write_json.read_text(encoding="utf-8"))["new_build_id"] == new_build_id


@pytest.mark.parametrize("tag", [BASELINE_FFMPEG_TAG, "autobuild-2026-12-05-21-58"])
def test_ffmpeg_equal_or_older_tag_skips_uploads_and_preserves_manifest(tmp_path, tag):
    manifest = _copy_manifest(tmp_path)
    original = manifest.read_bytes()
    release = _make_ffmpeg_release(tag, revision="N-999999-g123456789a")

    def unexpected(*_args):
        pytest.fail("An equal or older tag must skip checksum and archive downloads")

    result = cud.check_tool_update(
        "ffmpeg",
        manifest,
        write=True,
        api_fetcher=lambda *_: ([release], {}),
        bytes_fetcher=unexpected,
        asset_downloader=unexpected,
    )
    assert result.status == "up_to_date"
    assert manifest.read_bytes() == original


@pytest.mark.parametrize(
    "mode,expected_code,expected_error",
    [
        ("missing_checksum", 1, "not found in"),
        ("corrupt_write", 1, "SHA-256 mismatch"),
        ("corrupt_preview", 1, "SHA-256 mismatch"),
        ("verified_preview", 0, None),
    ],
)
def test_ffmpeg_cli_checksum_failures_and_verified_preview(
    tmp_path, monkeypatch, capsys, mode, expected_code, expected_error
):
    manifest = _copy_manifest(tmp_path)
    original = manifest.read_bytes()
    report = tmp_path / "report.md"
    result = tmp_path / "result.json"
    release = _make_ffmpeg_release()
    archives = {
        item["name"]: item["name"].encode()
        for item in release["assets"]
        if item["name"].endswith(("-gpl.zip", "-gpl.tar.xz"))
    }
    assert len(archives) == 4
    affected = next(name for name in archives if name.endswith("-linuxarm64-gpl.tar.xz"))
    checksums = "".join(
        f"{_sha256(data)}  {name}\n"
        for name, data in archives.items()
        if mode != "missing_checksum" or name != affected
    )
    downloads = []

    def fetch(url):
        assert url.endswith("/checksums.sha256")
        return checksums.encode()

    def download(url, dest):
        name = url.rsplit("/", 1)[-1]
        downloads.append(name)
        corrupt = mode.startswith("corrupt_") and name == affected
        dest.write_bytes(b"corrupt" if corrupt else archives[name])
        return dest

    # Exercise the real CLI and monitor, replacing only their network operations.
    real_check = cud.check_tool_update

    def offline_check(*args, **kwargs):
        return real_check(
            *args,
            **kwargs,
            api_fetcher=lambda *_: ([release], {}),
            bytes_fetcher=fetch,
            asset_downloader=download,
        )

    monkeypatch.setattr(cud, "check_tool_update", offline_check)
    code = cud.main([
        "--tool", "ffmpeg",
        "--manifest", str(manifest),
        "--report-out", str(report),
        "--json-out", str(result),
        "--verify-downloads" if mode.endswith("preview") else "--write",
    ])
    assert code == expected_code
    assert manifest.read_bytes() == original
    if mode == "missing_checksum":
        assert downloads == []
    elif mode.startswith("corrupt_"):
        assert affected in downloads
    else:
        assert sorted(downloads) == sorted(archives)

    if expected_error:
        err = capsys.readouterr().err
        assert expected_error in err
        assert "linux-arm64" in err
        assert not report.exists()
        assert not result.exists()
    else:
        data = json.loads(result.read_text(encoding="utf-8"))
        assert data["status"] == "update_available"
        assert data["verification_summary"] == "4/4 downloaded assets verified"
        assert data["verification_summary"] in report.read_text(encoding="utf-8")


# ---------- New sync_checksums Helper Behaviors ----------
def test_resolve_upstream_checksums_per_tool_selection_and_unknown_tool_rejection(tmp_path):
    data = vm.load_manifest(_copy_manifest(tmp_path))
    fetched: list[str] = []

    def tracking_fetch(url: str) -> bytes:
        fetched.append(url)
        fname = url.rsplit("/", 1)[-1].removesuffix(".sha256sum")
        return f"{'a' * 64}  {fname}\n".encode("utf-8")

    # All tool names must be validated before any network request starts
    with pytest.raises(sc.ChecksumSyncError, match="Unknown tool name"):
        sc.resolve_upstream_checksums(
            data,
            fetcher=tracking_fetch,
            tool_names=["deno", "no-such-tool"],
        )
    assert fetched == []

    # Per-tool selection fetches only Deno's 4 checksum URLs
    resolved = sc.resolve_upstream_checksums(data, fetcher=tracking_fetch, tool_names=["deno"])
    assert len(resolved) == 4
    assert all(tool == "deno" for tool, _target in resolved)
    assert len(fetched) == 4


def test_parse_checksum_table_accepts_identical_duplicates_and_rejects_conflicts():
    h1, h2 = "1" * 64, "2" * 64
    identical = f"{h1}  yt-dlp.exe\n{h1}  ./yt-dlp.exe\n"
    assert sc.parse_checksum_table(identical) == {"yt-dlp.exe": h1}

    conflicting = f"{h1}  yt-dlp.exe\n{h2}  yt-dlp.exe\n"
    with pytest.raises(sc.ChecksumSyncError, match="Conflicting SHA-256"):
        sc.parse_checksum_table(conflicting)
