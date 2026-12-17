#!/usr/bin/env python3
import os
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

from downlow.commands import ENGLISH_SUBTITLES, download_command, parse_quality
from downlow.models import DownloadMode, DownloadRequest, SponsorBlock, SubtitleTrack
from downlow.targets import TargetKind, classify, parse_targets as read_targets
from downlow.config import VALID_BROWSERS, config_path, get_cookie_args, load_settings, save_cookie_browser
from downlow.metadata import MetadataError, inspect_video
from downlow.events import DiagnosticEvent, DownloadEvent, ProgressEvent, WarningEvent
from downlow.runner import run_download
from downlow.tools import discover_tools

# Enable ANSI colors on Windows terminals
if os.name == "nt":
    os.system("")

# ---------- Terminal Colors ----------
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
MAGENTA = "\033[95m"
GRAY = "\033[90m"
RESET = "\033[0m"



def cprint(text: str, color: str = "") -> None:
    print(f"{color}{text}{RESET}")


def print_help() -> None:
    cprint("Usage:", CYAN)
    print("  yt                     Interactive mode (prompts for URL or grabs from clipboard)")
    print("  yt <url> [url2 ...]    Download one or more YouTube URLs directly")
    print("  yt <links.txt>         Batch download URLs from a text file")
    print("  yt --update / -U       Update the bundled yt-dlp binary")
    print("  yt --help / -h         Show this help message")


# ---------- Bundled Tool Lookup ----------
def warn(message: str) -> None:
    cprint(f"WARNING: {message}", YELLOW)


def render_event(event: DownloadEvent) -> None:
    if isinstance(event, DiagnosticEvent):
        stream = sys.stderr if event.stderr else sys.stdout
        stream.write(event.text)
        stream.flush()
    elif isinstance(event, WarningEvent):
        warn(event.message)
    elif isinstance(event, ProgressEvent):
        parts = ["[download]"]
        if event.playlist_index:
            parts.append(f"{event.playlist_index}/{event.playlist_count or '?'}")
        if event.downloaded_bytes is not None:
            if event.total_bytes:
                parts.append(f"{event.downloaded_bytes / event.total_bytes:5.1%} of")
                estimate = "~" if event.estimated else ""
                parts.append(f"{estimate}{event.total_bytes / 1024**2:.2f} MiB")
            else:
                parts.append(f"{event.downloaded_bytes / 1024**2:.2f} MiB")
        if event.speed_bps is not None:
            parts.append(f"at {event.speed_bps / 1024**2:.2f} MiB/s")
        if event.eta_seconds is not None:
            parts.append(f"ETA {int(event.eta_seconds)}s")
        if event.finished:
            parts.append("complete")
        text = " ".join(parts)
        if sys.stdout.isatty():
            print("\r" + text.ljust(78), end="\n" if event.finished else "", flush=True)
        else:
            print(text, flush=True)


def run_yt_dlp_live(cmd: list[str]) -> tuple[int, str]:
    return run_download(cmd, job_id="cli", emit=render_event)


def is_bot_or_rate_limit(output: str) -> bool:
    """Detect YouTube anti-bot or HTTP 429 rate-limit errors."""
    text = output.lower()
    return any(
        phrase in text
        for phrase in ("sign in to confirm", "http error 429", "too many requests")
    )


def prompt_cookie_retry() -> str | None:
    """Explain the YouTube block and ask if the user wants to retry with browser cookies."""
    cprint("\nYouTube temporarily blocked this IP (common on VPNs or shared ISPs like Jio).", YELLOW)
    cprint("Retrying with your browser's YouTube cookies usually fixes this.", YELLOW)
    browser = input("Retry using browser cookies? (firefox / edge / chrome / brave, or Enter to cancel): ").strip().lower()

    if not browser:
        return None
    if browser not in VALID_BROWSERS:
        cprint(f"ERROR: Unsupported browser '{browser}'. Try: {', '.join(VALID_BROWSERS)}", RED)
        return None

    if os.name == "nt" and browser in ("chrome", "edge", "brave", "opera", "vivaldi", "chromium"):
        cprint(f"  NOTE: On Windows, {browser} locks its cookies while open.", YELLOW)
        input(f"  Close all {browser} windows, then press Enter to continue...")

    return browser


# ---------- Cross-Platform Clipboard ----------
def get_clipboard() -> str:
    """Grab text from clipboard on Windows, Linux (Wayland/X11), or macOS."""
    if sys.platform == "win32":
        commands = [["powershell", "-NoProfile", "-Command", "Get-Clipboard"]]
    elif sys.platform == "darwin":
        commands = [["pbpaste"]]
    else:
        commands = [
            ["wl-paste", "--no-newline"],
            ["xclip", "-o", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--output"],
        ]

    for cmd in commands:
        if shutil.which(cmd[0]):
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=2,
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip()
            except Exception:
                continue
    return ""


# ---------- Input Parsing (Single URL, Batch URLs, or .txt File) ----------
def parse_targets(raw_input: str) -> list[str]:
    try:
        urls, source = read_targets(raw_input)
    except (OSError, UnicodeError) as e:
        cprint(f"ERROR: Could not read file '{raw_input}': {e}", RED)
        return []
    if source and urls:
        cprint(f"  -> Loaded {len(urls)} URL(s) from {source.name}", GREEN)
    return list(urls)


def describe_track(track: SubtitleTrack) -> str:
    if not track.is_auto:
        desc = "UPLOADER PROVIDED (Human/Studio uploaded)"
    elif track.code.endswith("-orig"):
        desc = "YOUTUBE AUTO-GENERATED (Original spoken audio)"
    else:
        desc = "YOUTUBE AUTO-TRANSLATED (Robot translation to English)"
    return f"{track.name} [tag: {track.code}]  -->  {desc}"


def main() -> int:
    # ---------- CLI Flags ----------
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        print_help()
        return 0

    tools = discover_tools()
    yt_dlp_bin = tools.yt_dlp
    ffmpeg_bin = tools.ffmpeg
    if not yt_dlp_bin:
        cprint("ERROR: yt-dlp not found (neither bundled in bin/ nor in PATH).", RED)
        return 1

    if len(sys.argv) > 1 and sys.argv[1] in ("--update", "-U"):
        cprint("Updating yt-dlp...", CYAN)
        try:
            return subprocess.run([yt_dlp_bin, "-U"], timeout=120).returncode
        except subprocess.TimeoutExpired:
            cprint("ERROR: yt-dlp update timed out after 120 seconds.", RED)
            return 1
        except OSError as e:
            cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
            return 1

    cfg = load_settings(warn=warn)
    video_dir = cfg.video_dir
    music_dir = cfg.music_dir
    cookie_args = get_cookie_args(cfg.cookies, warn=warn)
    prompted_browser: str | None = None

    has_ffmpeg = bool(ffmpeg_bin)

    # ---------- Get URL(s) from CLI args, Prompt, or Clipboard ----------
    if len(sys.argv) > 1:
        raw_input = " ".join(sys.argv[1:]).strip()
        targets = parse_targets(raw_input)
        if targets:
            preview = targets[0] if len(targets) == 1 else f"{len(targets)} URLs"
            cprint(f"\n  -> Target: {preview}", GREEN)
    else:
        print()
        raw_input = input("Enter YouTube URL(s), path to .txt file (or press Enter for clipboard): ").strip()

        if not raw_input:
            clip_text = get_clipboard()
            targets = parse_targets(clip_text)
            if targets:
                preview = targets[0] if len(targets) == 1 else f"{len(targets)} URLs"
                cprint(f"  -> Using from clipboard: {preview}", GREEN)
        else:
            targets = parse_targets(raw_input)

    if not targets:
        cprint("ERROR: No valid URL(s) provided (and none found in clipboard).", RED)
        return 1

    # ---------- Smart Playlist Detection ----------
    kind = classify(targets)
    is_playlist = kind is TargetKind.PLAYLIST
    is_batch = kind is TargetKind.BATCH
    if is_playlist:
        cprint("  -> Detected playlist link.", CYAN)
    elif kind is TargetKind.WATCH_WITH_LIST:
        cprint("\nThis link is part of a playlist:", CYAN)
        print("  1. Just this video (default)")
        print("  2. The whole playlist")
        is_playlist = input("\nChoose (1 or 2): ").strip() == "2"

    is_single_video_mode = (not is_playlist) and (not is_batch)

    # ---------- Ask Type ----------
    cprint("\nWhat do you want to download?", CYAN)
    print("  1. Video + Audio (default)")
    print("  2. Audio only")
    dl_type = input("\nChoose (1 or 2): ").strip()

    is_audio_only = dl_type == "2"
    download_dir = music_dir if is_audio_only else video_dir

    # ---------- Create Folder ----------
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        cprint(f"ERROR: Could not create download folder: {e}", RED)
        return 1

    mode = DownloadMode.VIDEO
    quality = None
    subtitles = ()
    preset = SponsorBlock.NONE
    temp_json_file = None

    with ExitStack() as stack:
        # ---------- AUDIO ONLY ----------
        if is_audio_only:
            cprint("\nAudio format:", CYAN)
            print("  1. MP3 (Highest Quality - default)")
            print("  2. Best original (opus/m4a)")
            print("  3. Both (Keep original + MP3)")
            audio_choice = input("\nChoose (1/2/3): ").strip()

            if audio_choice not in ("1", "2", "3", ""):
                cprint("ERROR: Invalid audio choice.", RED)
                return 1

            if not has_ffmpeg and audio_choice in ("1", "3", ""):
                cprint("ERROR: FFmpeg is required for MP3 conversion.", RED)
                return 1

            mode = {"2": DownloadMode.AUDIO_ORIGINAL, "3": DownloadMode.AUDIO_BOTH}.get(
                audio_choice, DownloadMode.AUDIO_MP3
            )

        # ---------- VIDEO (Playlist or Batch Mode) ----------
        elif not is_single_video_mode:
            if not has_ffmpeg:
                cprint("ERROR: FFmpeg is required for video merging and embedding.", RED)
                return 1

            mode_label = "Playlist" if is_playlist else f"Batch ({len(targets)} videos)"
            cprint(f"\n{mode_label} Video Quality:", CYAN)
            print("  Common options: 2160 / 1440 / 1080 / 720 / 480 / best (default)")
            quality = input("\nChoose max quality: ").strip().lower().rstrip("p")
            try:
                quality = parse_quality(quality)
            except ValueError as e:
                cprint(f"ERROR: {e}", RED)
                return 1

            subs = input("\nEmbed English subtitles if available? (y/n, default: n): ").strip().lower()
            if subs in ("y", "yes"):
                subtitles = ENGLISH_SUBTITLES

        # ---------- VIDEO (Single Video Mode - Full Inspector) ----------
        else:
            if not has_ffmpeg:
                cprint("ERROR: FFmpeg is required for video merging and embedding.", RED)
                return 1

            url = targets[0]
            cprint("\nFetching available qualities...", YELLOW)

            while True:
                try:
                    inspection = stack.enter_context(inspect_video(url, tools, cookie_args))
                    break
                except MetadataError as e:
                    if not cookie_args and is_bot_or_rate_limit(e.diagnostics):
                        chosen_browser = prompt_cookie_retry()
                        if chosen_browser:
                            prompted_browser = chosen_browser
                            cookie_args = ["--cookies-from-browser", chosen_browser]
                            cprint(f"\nRetrying with {chosen_browser} cookies...", YELLOW)
                            continue
                    cprint(f"ERROR: {e}", RED)
                    for line in e.diagnostics.splitlines():
                        if "ERROR:" in line or "WARNING:" in line:
                            cprint(f"  {line}", RED)
                    return 1
                except OSError as e:
                    cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
                    return 1

            temp_json_file = inspection.path
            metadata = inspection.metadata
            cprint("\nAvailable resolutions:", CYAN)
            for item in metadata.resolutions:
                label = f"{item.height}p"
                if item.label and item.label != label:
                    label += f" [{item.label}]"
                if item.estimated_bytes:
                    mb = item.estimated_bytes / 1024**2
                    size = f"~{mb / 1024:.2f} GB" if mb >= 1024 else f"~{mb:.0f} MB"
                    print(f"  {label:<15} ({size})")
                else:
                    print(f"  {label}")
            if not metadata.resolutions:
                print("  (Could not detect specific heights)")
            print("  best = Highest available (default)\n")
            try:
                choice = input("Choose quality (e.g., 1080 / 720 / best): ")
                quality = metadata.resolve_height(parse_quality(choice))
            except ValueError as e:
                cprint(f"ERROR: {e}", RED)
                return 1

            # ---------- Subtitles ----------
            subs = input("\nCheck and embed subtitles? (y/n, default: n): ").strip().lower()
            if subs in ("y", "yes"):
                sub_menu = metadata.subtitles
                if not sub_menu:
                    cprint("  -> No subtitles found on this video.", YELLOW)
                else:
                    cprint("\nAvailable subtitle tracks:", CYAN)
                    for idx, item in enumerate(sub_menu, start=1):
                        cprint(f"  {idx}. {describe_track(item)}", YELLOW if item.is_auto else GREEN)
                    cprint("  0. None / Skip embedding subtitles (default)\n", GRAY)

                    while True:
                        sel = input("Enter number(s) to embed (e.g., 1 or 1,2 - press Enter/0 to skip): ").strip()
                        if not sel or sel == "0":
                            cprint("  -> Skipping subtitles.", GRAY)
                            break

                        parts = [part.strip() for part in sel.split(",")]
                        if not all(part.isdecimal() and 1 <= int(part) <= len(sub_menu) for part in parts):
                            cprint(f"  ERROR: Invalid selection. Enter numbers between 1 and {len(sub_menu)}, or 0 to skip.", RED)
                            continue
                        subtitles = tuple(sub_menu[int(part) - 1] for part in parts)
                        chosen_langs = dict.fromkeys(track.code for track in subtitles)
                        cprint(f"  -> Embedding: {', '.join(chosen_langs)}", GRAY)
                        break

        # ---------- SponsorBlock ----------
        if has_ffmpeg:
            cprint("\nSponsorBlock preset (skip sponsors & junk):", CYAN)
            cprint("  0. None / Keep full original video (default)", GRAY)
            if not is_audio_only:
                cprint("  1. clean         --> Mark sponsor segments as chapters (nothing cut)", GREEN)
            cprint("  2. skip-sponsors --> Remove paid sponsor segments only", YELLOW)
            cprint("  3. deep-clean    --> Remove sponsors, intros, outros, self-promo & filler", MAGENTA)

            while True:
                prompt = "\nChoose preset (0/2/3, default: 0): " if is_audio_only else "\nChoose preset (0/1/2/3, default: 0): "
                sb_choice = input(prompt).strip().lower()

                if sb_choice in ("", "0", "none"):
                    cprint("  -> SponsorBlock disabled.", GRAY)
                    break
                elif not is_audio_only and sb_choice in ("1", "clean"):
                    preset = SponsorBlock.MARK
                    cprint("  -> Preset [clean]: Marking sponsor segments as chapters.", GRAY)
                    break
                elif sb_choice in ("2", "skip-sponsors"):
                    preset = SponsorBlock.SKIP
                    cprint("  -> Preset [skip-sponsors]: Cutting out sponsor segments.", GRAY)
                    break
                elif sb_choice in ("3", "deep-clean"):
                    preset = SponsorBlock.DEEP
                    cprint("  -> Preset [deep-clean]: Cutting sponsors, intros, outros, self-promo & filler.", GRAY)
                    break
                else:
                    cprint("  ERROR: Invalid choice. Enter a valid preset number (or press Enter to skip).", RED)

        # ---------- Run Download ----------
        cprint("\nDownloading...", GREEN)
        cprint(f"Saving to: {download_dir}\n", GREEN)

        request = DownloadRequest(
            tuple(targets), download_dir, mode, playlist=is_playlist,
            quality=quality, subtitles=subtitles, sponsorblock=preset, cookies=cfg.cookies,
        )
        cmd = download_command(request, tools, cookie_args, temp_json_file)

        try:
            exit_code, stderr_out = run_yt_dlp_live(cmd)
        except OSError as e:
            cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
            return 1

        # Fallback cookie retry for single-item downloads only on bot-detection / HTTP 429
        if exit_code != 0 and is_single_video_mode and not cookie_args and is_bot_or_rate_limit(stderr_out):
            chosen_browser = prompt_cookie_retry()
            if chosen_browser:
                prompted_browser = chosen_browser
                cookie_args = ["--cookies-from-browser", chosen_browser]
                cprint(f"\nRetrying download with {chosen_browser} cookies...\n", YELLOW)
                retry_cmd = download_command(request, tools, cookie_args)
                try:
                    exit_code, _ = run_yt_dlp_live(retry_cmd)
                except OSError as e:
                    cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
                    return 1

    # ---------- Final Status ----------
    print()
    if exit_code == 0:
        cprint("Download completed successfully!", GREEN)
        if prompted_browser:
            save_ans = input(f"Save '{prompted_browser}' to config.json so it's used automatically next time? (y/n): ").strip().lower()
            if save_ans in ("y", "yes"):
                try:
                    save_cookie_browser(prompted_browser)
                    cprint(f"  -> Saved '{prompted_browser}' to {config_path()}", GREEN)
                except OSError as e:
                    cprint(f"  WARNING: Could not save config: {e}", YELLOW)
    elif is_playlist or is_batch:
        cprint(f"Finished with some skipped/unavailable items (Exit code: {exit_code}).", YELLOW)
        cprint("Tip: If YouTube blocked your IP, set 'cookies_from_browser' in ~/.yt-cli/config.json.", GRAY)
    else:
        cprint(f"ERROR: Download failed (Exit code: {exit_code})", RED)
    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        cprint("\nCancelled by user.", YELLOW)
        sys.exit(130)
