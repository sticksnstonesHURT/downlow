#!/usr/bin/env python3
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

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

CONFIG_DIR = Path.home() / ".yt-cli"
CONFIG_FILE = CONFIG_DIR / "config.json"
VALID_BROWSERS = ("firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari")
URL_PATTERN = re.compile(r"^https?://\S+$")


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
def get_app_dir() -> Path:
    """Return the folder where the compiled executable (or yt.py) lives."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def find_tool(name: str) -> str | None:
    """Look in bundled bin/ folder first, then fall back to system PATH."""
    exe_name = f"{name}.exe" if os.name == "nt" else name
    bundled = get_app_dir() / "bin" / exe_name
    if bundled.is_file() and (os.name == "nt" or os.access(bundled, os.X_OK)):
        return str(bundled)
    return shutil.which(name)


def get_js_runtime_args(deno_bin: str | None) -> list[str]:
    """Build yt-dlp JS runtime arguments when Deno is discovered."""
    if deno_bin:
        return ["--js-runtimes", f"deno:{deno_bin}"]
    return []


# ---------- Subprocess Streaming ----------
def run_yt_dlp_live(cmd: list[str]) -> tuple[int, str]:
    """Run yt-dlp with live terminal output while capturing stderr for error inspection."""
    stderr_lines: list[str] = []
    proc = subprocess.Popen(
        cmd,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        if proc.stderr is not None:
            for line in proc.stderr:
                sys.stderr.write(line)
                sys.stderr.flush()
                stderr_lines.append(line)
        return proc.wait(), "".join(stderr_lines)
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise


# ---------- Config & Settings ----------
def load_config() -> dict:
    """Load settings from Env Vars -> Config File -> Defaults."""
    default_video = str(Path.home() / "Downloads" / "Youtube videos")
    default_music = str(Path.home() / "Downloads" / "Youtube Music")

    file_cfg: dict = {}
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_cfg = loaded
            else:
                cprint(f"WARNING: Invalid format in {CONFIG_FILE}, using defaults.", YELLOW)
        except Exception:
            cprint(f"WARNING: Could not read {CONFIG_FILE}, using defaults.", YELLOW)
    else:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(
                json.dumps(
                    {
                        "video_dir": default_video,
                        "music_dir": default_music,
                        "cookies_from_browser": "",
                        "cookies_file": "",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    return {
        "video_dir": Path(os.environ.get("YT_VIDEO_DIR") or file_cfg.get("video_dir") or default_video).expanduser(),
        "music_dir": Path(os.environ.get("YT_MUSIC_DIR") or file_cfg.get("music_dir") or default_music).expanduser(),
        "cookies_from_browser": str(os.environ.get("YT_COOKIES_BROWSER") or file_cfg.get("cookies_from_browser") or "").strip().lower(),
        "cookies_file": str(os.environ.get("YT_COOKIES_FILE") or file_cfg.get("cookies_file") or "").strip(),
    }


def save_cookie_browser(browser: str) -> None:
    """Save chosen browser to config.json without overwriting existing folder paths."""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        if CONFIG_FILE.exists():
            try:
                loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data["cookies_from_browser"] = browser
        CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        cprint(f"  -> Saved '{browser}' to {CONFIG_FILE}", GREEN)
    except Exception as e:
        cprint(f"  WARNING: Could not save config: {e}", YELLOW)


def get_cookie_args(browser: str, cookies_file: str) -> list[str]:
    """Build yt-dlp cookie arguments if configured."""
    if cookies_file:
        cookie_path = Path(cookies_file).expanduser()
        if cookie_path.is_file():
            return ["--cookies", str(cookie_path)]
        cprint(f"WARNING: Configured cookies_file not found: {cookie_path}", YELLOW)
    if browser:
        return ["--cookies-from-browser", browser]
    return []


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
    """Parse a single URL, space-separated URLs, or a .txt file path into a list of URLs."""
    text = raw_input.strip()
    if not text:
        return []

    cleaned_path = text.strip('"').strip("'")
    if not URL_PATTERN.match(cleaned_path):
        try:
            possible_file = Path(cleaned_path).expanduser()
            is_file = possible_file.is_file()
        except OSError:
            possible_file = None
            is_file = False

        if is_file and possible_file is not None:
            urls = []
            try:
                for line in possible_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if URL_PATTERN.match(line):
                        urls.append(line)
            except Exception as e:
                cprint(f"ERROR: Could not read file '{possible_file}': {e}", RED)
                return []
            if urls:
                cprint(f"  -> Loaded {len(urls)} URL(s) from {possible_file.name}", GREEN)
            return urls

    return [tok for tok in text.split() if URL_PATTERN.match(tok)]


def main() -> int:
    # ---------- CLI Flags ----------
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        print_help()
        return 0

    yt_dlp_bin = find_tool("yt-dlp")
    ffmpeg_bin = find_tool("ffmpeg")
    deno_bin = find_tool("deno")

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

    cfg = load_config()
    video_dir: Path = cfg["video_dir"]
    music_dir: Path = cfg["music_dir"]
    cookie_browser: str = cfg["cookies_from_browser"]
    cookies_file: str = cfg["cookies_file"]
    cookie_args = get_cookie_args(cookie_browser, cookies_file)
    js_runtime_args = get_js_runtime_args(deno_bin)
    prompted_browser: str | None = None

    has_ffmpeg = bool(ffmpeg_bin)
    ffmpeg_dir = str(Path(ffmpeg_bin).parent) if ffmpeg_bin else None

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
    is_playlist = False
    is_batch = len(targets) > 1

    if not is_batch:
        single_url = targets[0]
        has_list_param = bool(re.search(r"[?&]list=", single_url))
        is_pure_playlist = "/playlist?" in single_url and has_list_param

        if is_pure_playlist:
            is_playlist = True
            cprint("  -> Detected playlist link.", CYAN)
        elif has_list_param:
            cprint("\nThis link is part of a playlist:", CYAN)
            print("  1. Just this video (default)")
            print("  2. The whole playlist")
            pl_choice = input("\nChoose (1 or 2): ").strip()
            is_playlist = pl_choice == "2"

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

    # ---------- Base yt-dlp Arguments ----------
    if is_playlist:
        output_template = str(download_dir / "%(playlist_title)s" / "%(playlist_index)02d - %(title).150B.%(ext)s")
        yt_args = ["--yes-playlist", "--ignore-errors", "-o", output_template]
    else:
        output_template = str(download_dir / "%(title).150B.%(ext)s")
        yt_args = ["--no-playlist", "-o", output_template]
        if is_batch:
            yt_args.append("--ignore-errors")

    if ffmpeg_dir:
        yt_args += ["--ffmpeg-location", ffmpeg_dir]
    if js_runtime_args:
        yt_args += js_runtime_args

    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    temp_json_file: Path | None = None

    try:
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

            if audio_choice == "2":
                yt_args += ["-f", "bestaudio"]
                if has_ffmpeg:
                    yt_args.append("-x")
            elif audio_choice == "3":
                yt_args += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0", "-k"]
            else:
                yt_args += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0"]

        # ---------- VIDEO (Playlist or Batch Mode) ----------
        elif not is_single_video_mode:
            if not has_ffmpeg:
                cprint("ERROR: FFmpeg is required for video merging and embedding.", RED)
                return 1

            mode_label = "Playlist" if is_playlist else f"Batch ({len(targets)} videos)"
            cprint(f"\n{mode_label} Video Quality:", CYAN)
            print("  Common options: 2160 / 1440 / 1080 / 720 / 480 / best (default)")
            quality = input("\nChoose max quality: ").strip().lower().rstrip("p")
            if not quality:
                quality = "best"

            if quality == "best":
                fmt = "bestvideo+bestaudio/best"
            elif quality.isdigit() and int(quality) > 0:
                fmt = f"bestvideo[height<={quality}]+bestaudio/best[height<={quality}]"
            else:
                cprint("ERROR: Invalid resolution.", RED)
                return 1

            yt_args += [
                "-f", fmt,
                "--merge-output-format", "mkv",
                "--embed-thumbnail",
                "--embed-metadata",
            ]

            subs = input("\nEmbed English subtitles if available? (y/n, default: n): ").strip().lower()
            if subs in ("y", "yes"):
                yt_args += [
                    "--write-subs",
                    "--write-auto-subs",
                    "--embed-subs",
                    "--sub-langs", "en,en-orig",
                    "--compat-options", "no-keep-subs",
                ]

        # ---------- VIDEO (Single Video Mode - Full Inspector) ----------
        else:
            if not has_ffmpeg:
                cprint("ERROR: FFmpeg is required for video merging and embedding.", RED)
                return 1

            url = targets[0]
            cprint("\nFetching available qualities...", YELLOW)

            temp_dir = tempfile.TemporaryDirectory(prefix="yt_cli_info_")
            temp_base = Path(temp_dir.name) / "video"
            temp_json_file = Path(f"{temp_base}.info.json")

            fetch_cmd = (
                [
                    yt_dlp_bin,
                    "--no-playlist",
                    "--write-info-json",
                    "--skip-download",
                    "--socket-timeout",
                    "30",
                    "-o",
                    str(temp_base),
                ]
                + js_runtime_args
                + cookie_args
                + [url]
            )
            try:
                fetch = subprocess.run(
                    fetch_cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                cprint("ERROR: Fetching video metadata timed out after 60 seconds.", RED)
                return 1
            except OSError as e:
                cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
                return 1
            combined_out = fetch.stdout + "\n" + fetch.stderr

            if (fetch.returncode != 0 or not temp_json_file.exists()) and not cookie_args and is_bot_or_rate_limit(combined_out):
                chosen_browser = prompt_cookie_retry()
                if chosen_browser:
                    prompted_browser = chosen_browser
                    cookie_args = ["--cookies-from-browser", chosen_browser]
                    cprint(f"\nRetrying with {chosen_browser} cookies...", YELLOW)

                    fetch_cmd = (
                        [
                            yt_dlp_bin,
                            "--no-playlist",
                            "--write-info-json",
                            "--skip-download",
                            "--socket-timeout",
                            "30",
                            "-o",
                            str(temp_base),
                        ]
                        + js_runtime_args
                        + cookie_args
                        + [url]
                    )
                    try:
                        fetch = subprocess.run(
                            fetch_cmd,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=60,
                        )
                    except subprocess.TimeoutExpired:
                        cprint("ERROR: Fetching video metadata timed out after 60 seconds.", RED)
                        return 1
                    except OSError as e:
                        cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
                        return 1
                    combined_out = fetch.stdout + "\n" + fetch.stderr

            if fetch.returncode != 0 or not temp_json_file.exists():
                cprint("ERROR: Could not fetch video info:", RED)
                for line in combined_out.splitlines():
                    if "ERROR:" in line or "WARNING:" in line:
                        cprint(f"  {line}", RED)
                return 1

            try:
                info = json.loads(temp_json_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
                cprint(f"ERROR: Could not parse video metadata: {e}", RED)
                return 1

            if not isinstance(info, dict):
                cprint("ERROR: Unexpected video metadata format.", RED)
                return 1

            raw_formats = info.get("formats")
            formats = [f for f in raw_formats if isinstance(f, dict)] if isinstance(raw_formats, list) else []
            yt_args += ["--load-info-json", str(temp_json_file)]

            best_audio_bytes = 0
            for f in formats:
                if f.get("vcodec") == "none" and f.get("acodec") != "none":
                    raw_size = f.get("filesize") or f.get("filesize_approx") or 0
                    try:
                        size = int(raw_size)
                    except (TypeError, ValueError):
                        size = 0
                    if size > best_audio_bytes:
                        best_audio_bytes = size

            valid_heights: set[int] = set()
            for f in formats:
                if f.get("vcodec") != "none" and f.get("height") is not None:
                    try:
                        h_val = int(f["height"])
                    except (TypeError, ValueError):
                        continue
                    if h_val >= 144:
                        valid_heights.add(h_val)
            heights = sorted(valid_heights, reverse=True)

            label_map: dict[str, str] = {}
            cprint("\nAvailable resolutions:", CYAN)

            if heights:
                for h in heights:
                    max_video_bytes = 0
                    has_separate_stream = False
                    yt_label = None

                    for f in formats:
                        if f.get("vcodec") != "none" and f.get("height") == h:
                            raw_v_size = f.get("filesize") or f.get("filesize_approx") or 0
                            try:
                                v_size = int(raw_v_size)
                            except (TypeError, ValueError):
                                v_size = 0
                            if v_size > max_video_bytes:
                                max_video_bytes = v_size
                                has_separate_stream = f.get("acodec") == "none"
                            if not yt_label and f.get("format_note"):
                                m = re.search(r"(\d+p)", str(f["format_note"]))
                                if m:
                                    yt_label = m.group(1)

                    if yt_label:
                        label_map[yt_label.rstrip("p")] = str(h)

                    display_res = f"{h}p [{yt_label}]" if (yt_label and yt_label != f"{h}p") else f"{h}p"

                    if max_video_bytes > 0:
                        total_bytes = max_video_bytes + best_audio_bytes if has_separate_stream else max_video_bytes
                        size_mb = total_bytes / (1024 * 1024)
                        size_label = f"~{total_bytes / (1024**3):.2f} GB" if size_mb >= 1024 else f"~{size_mb:.0f} MB"
                        print(f"  {display_res:<15} ({size_label})")
                    else:
                        print(f"  {display_res}")
            else:
                print("  (Could not detect specific heights)")
            print("  best = Highest available (default)\n")

            quality = input("Choose quality (e.g., 1080 / 720 / best): ").strip().lower().rstrip("p")
            if not quality:
                quality = "best"
            if quality not in [str(h) for h in heights] and quality in label_map:
                quality = label_map[quality]

            if quality == "best":
                fmt = "bestvideo+bestaudio/best"
            elif quality.isdigit() and int(quality) > 0:
                fmt = f"bestvideo[height<={quality}]+bestaudio/best[height<={quality}]"
            else:
                cprint("ERROR: Invalid resolution.", RED)
                return 1

            yt_args += [
                "-f", fmt,
                "--merge-output-format", "mkv",
                "--embed-thumbnail",
                "--embed-metadata",
            ]

            # ---------- Subtitles ----------
            subs = input("\nCheck and embed subtitles? (y/n, default: n): ").strip().lower()
            if subs in ("y", "yes"):
                sub_menu = []

                manual_subs = info.get("subtitles")
                if isinstance(manual_subs, dict):
                    for code, tracks in manual_subs.items():
                        if code == "live_chat":
                            continue
                        lang_name = tracks[0].get("name", code) if (isinstance(tracks, list) and tracks and isinstance(tracks[0], dict)) else code
                        sub_menu.append({
                            "code": code,
                            "is_auto": False,
                            "desc": f"{lang_name} [tag: {code}]  -->  UPLOADER PROVIDED (Human/Studio uploaded)",
                        })

                auto_caps = info.get("automatic_captions")
                if isinstance(auto_caps, dict):
                    has_en_orig = "en-orig" in auto_caps
                    for code, tracks in auto_caps.items():
                        lang_name = tracks[0].get("name", code) if (isinstance(tracks, list) and tracks and isinstance(tracks[0], dict)) else code
                        if code.endswith("-orig"):
                            sub_menu.append({
                                "code": code,
                                "is_auto": True,
                                "desc": f"{lang_name} [tag: {code}]  -->  YOUTUBE AUTO-GENERATED (Original spoken audio)",
                            })
                        elif code == "en" and not has_en_orig:
                            already_manual = any(s["code"] == "en" and not s["is_auto"] for s in sub_menu)
                            if not already_manual:
                                sub_menu.append({
                                    "code": code,
                                    "is_auto": True,
                                    "desc": f"{lang_name} [tag: {code}]  -->  YOUTUBE AUTO-TRANSLATED (Robot translation to English)",
                                })

                if not sub_menu:
                    cprint("  -> No subtitles found on this video.", YELLOW)
                else:
                    cprint("\nAvailable subtitle tracks:", CYAN)
                    for idx, item in enumerate(sub_menu, start=1):
                        color = YELLOW if item["is_auto"] else GREEN
                        cprint(f"  {idx}. {item['desc']}", color)
                    cprint("  0. None / Skip embedding subtitles (default)\n", GRAY)

                    while True:
                        sel = input("Enter number(s) to embed (e.g., 1 or 1,2 - press Enter/0 to skip): ").strip()
                        if not sel or sel == "0":
                            cprint("  -> Skipping subtitles.", GRAY)
                            break

                        chosen_langs = []
                        need_manual = False
                        need_auto = False
                        invalid = False

                        for part in [p.strip() for p in sel.split(",")]:
                            if part.isdigit():
                                i = int(part) - 1
                                if 0 <= i < len(sub_menu):
                                    picked = sub_menu[i]
                                    chosen_langs.append(picked["code"])
                                    if picked["is_auto"]:
                                        need_auto = True
                                    else:
                                        need_manual = True
                                else:
                                    invalid = True
                            else:
                                invalid = True

                        if invalid or not chosen_langs:
                            cprint(f"  ERROR: Invalid selection. Enter numbers between 1 and {len(sub_menu)}, or 0 to skip.", RED)
                            continue

                        chosen_langs = list(dict.fromkeys(chosen_langs))
                        if need_manual:
                            yt_args.append("--write-subs")
                        if need_auto:
                            yt_args.append("--write-auto-subs")
                        yt_args += [
                            "--embed-subs",
                            "--sub-langs", ",".join(chosen_langs),
                            "--compat-options", "no-keep-subs",
                        ]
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
                    yt_args += ["--sponsorblock-mark", "sponsor"]
                    cprint("  -> Preset [clean]: Marking sponsor segments as chapters.", GRAY)
                    break
                elif sb_choice in ("2", "skip-sponsors"):
                    yt_args += ["--sponsorblock-remove", "sponsor"]
                    cprint("  -> Preset [skip-sponsors]: Cutting out sponsor segments.", GRAY)
                    break
                elif sb_choice in ("3", "deep-clean"):
                    yt_args += ["--sponsorblock-remove", "sponsor,intro,outro,selfpromo,interaction,filler"]
                    cprint("  -> Preset [deep-clean]: Cutting sponsors, intros, outros, self-promo & filler.", GRAY)
                    break
                else:
                    cprint("  ERROR: Invalid choice. Enter a valid preset number (or press Enter to skip).", RED)

        # ---------- Run Download ----------
        cprint("\nDownloading...", GREEN)
        cprint(f"Saving to: {download_dir}\n", GREEN)

        cmd = [yt_dlp_bin, "--socket-timeout", "30"] + yt_args + cookie_args
        if not temp_json_file:
            cmd += targets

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
                retry_args = []
                skip_next = False
                for arg in yt_args:
                    if skip_next:
                        skip_next = False
                        continue
                    if arg == "--load-info-json":
                        skip_next = True
                        continue
                    retry_args.append(arg)

                retry_cmd = [yt_dlp_bin, "--socket-timeout", "30"] + retry_args + cookie_args + targets
                try:
                    exit_code, _ = run_yt_dlp_live(retry_cmd)
                except OSError as e:
                    cprint(f"ERROR: Could not run yt-dlp: {e}", RED)
                    return 1

    finally:
        if temp_dir is not None:
            try:
                temp_dir.cleanup()
            except Exception:
                pass

    # ---------- Final Status ----------
    print()
    if exit_code == 0:
        cprint("Download completed successfully!", GREEN)
        if prompted_browser:
            save_ans = input(f"Save '{prompted_browser}' to config.json so it's used automatically next time? (y/n): ").strip().lower()
            if save_ans in ("y", "yes"):
                save_cookie_browser(prompted_browser)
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
