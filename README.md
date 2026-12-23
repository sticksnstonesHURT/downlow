# Downlow

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![PySide6 Qt 6](https://img.shields.io/badge/PySide6-Qt_6-41CD52?logo=qt&logoColor=white)
![yt-dlp Bundled](https://img.shields.io/badge/yt--dlp-Bundled-FF0000?logo=youtube&logoColor=white)
![FFmpeg Bundled](https://img.shields.io/badge/FFmpeg-Bundled-007808?logo=ffmpeg&logoColor=white)
![Deno Runtime](https://img.shields.io/badge/Deno-Runtime-111111?logo=deno&logoColor=white)
![License MIT](https://img.shields.io/badge/License-MIT-blue)

Save YouTube videos, audio, and subtitles on Windows or Linux with **Downlow Frost** on your desktop or **Downlow CLI** in your terminal.

![Downlow Frost with video and audio downloads, a live progress bar and a failed link ready to retry](downlow_frost/preview/downloads.png)

-----------------------

## Pick your version

**New here? Choose Frost.** Pick **x64** for most Intel or AMD computers, or **ARM64** for Snapdragon PCs and Linux systems that report `aarch64`.

All release archives and checksums are published on the **[GitHub Releases page](https://github.com/sticksnstonesHURT/downlow/releases)**. Direct links to the latest builds:

| Your computer | Desktop app (Downlow Frost) | Terminal (Downlow CLI) |
| --- | --- | --- |
| Windows x64 | [Downlow-Frost-windows-x64.zip][fwx] | [downlow-windows-x64.zip][cwx] |
| Windows ARM64 | [Downlow-Frost-windows-arm64.zip][fwa] | [downlow-windows-arm64.zip][cwa] |
| Linux x64 | [Downlow-Frost-linux-x64.tar.gz][flx] | [downlow-linux-x64.tar.gz][clx] |
| Linux ARM64 | [Downlow-Frost-linux-arm64.tar.gz][fla] | [downlow-linux-arm64.tar.gz][cla] |

Extract the **whole archive** before running. Both versions bundle Python and all required media tools. Every release includes `SHA256SUMS` (all eight archives) and `checksums.sha256` (CLI archives).

Jump to: [Start with Frost](#start-with-frost) | [Start with the CLI](#start-with-the-cli) | [Cookies & sign-in](#when-a-link-needs-sign-in-cookies) | [Run from source](#run-from-source)


-----------------------

## Start with Frost (Application / Desktop GUI)

1. Open the extracted `Downlow-Frost` folder. Double-click **Downlow-Frost.exe** on Windows or open **Downlow-Frost** in your Linux file manager. No terminal needed.
2. Paste a link. For **Video**, click **Fetch** if you want to see available resolutions and subtitle languages. For **Audio**, choose **MP3** or keep the source audio with **Opus (Original)**.
3. Check the output folder and click **Download**.

- **Batch:** Paste several links or drop a UTF-8 `.txt` file with one link per line onto the URL field. Click **Download**. Links run one at a time, each with its own **Cancel** and **Retry**.
- **Playlist:** Paste one playlist link and check **Playlist** before downloading.
- **Settings:** Set your folders, download defaults, UI scale, and Frost depth. Click **Save changes**. You can override the defaults for any download.

![Frost settings with the scale and Frost controls, video and music folders, download defaults and optional cookies](downlow_frost/preview/settings.png)

-----------------------

## Start with the CLI

Add the extracted `yt` folder to your `PATH` once so you can run `yt` from anywhere (keep `yt` inside its extracted folder so it finds the bundled `bin/` tools):

- **Linux / WSL (Bash):** `echo 'export PATH="/path/to/yt:$PATH"' >> ~/.bashrc && source ~/.bashrc`
- **Windows (PowerShell):** `[Environment]::SetEnvironmentVariable("Path", "$env:Path;C:\path\to\yt", "User")` *(then open a new terminal)*

*(Skipping `PATH`? Run `./yt` on Linux or `.\yt.exe` in PowerShell from inside the extracted `yt` folder.)*

Run `yt` on its own to start interactively (paste a link or press Enter to use your clipboard), or pass a link directly. Only download media you have permission to save.

```bash
yt
yt '[https://youtu.be/aqz-KE-bpKQ](https://youtu.be/aqz-KE-bpKQ)'
```

The same command works for video and audio. Press Enter at each prompt for the best available video with audio, no subtitles, and no cuts.

| To get | Choose at the prompts |
| --- | --- |
| A smaller video | `1` for video, then `1080` or `720` for the maximum height. |
| Subtitles | Choose video and quality, type `y` at the subtitle prompt, then enter a listed track number or several like `1,2`. |
| MP3 | `2` for audio only, then `1` for MP3. |
| Original audio | `2` for audio only, then `2` for the original or `3` for both original and MP3. |

At the SponsorBlock prompt, Enter keeps the full recording. Video merges default to MKV. Set `"container": "mp4"` in `~/.yt-cli/config.json` or choose MP4 in Frost's **Settings → Container**. `YT_CONTAINER=mp4` overrides the saved setting. A flag such as `--container mp4` or `--mkv` takes priority for one run.

https://github.com/user-attachments/assets/9b9afc33-11f6-4f60-8ad8-2458d56668d3

-----------------------

### Playlists, batches and help

| Task | Command |
| --- | --- |
| Start interactively | `yt` |
| Download a link | `yt 'https://youtu.be/aqz-KE-bpKQ'` |
| Merge video as MP4 | `yt --container mp4` or `yt --mp4` |
| Merge video as MKV | `yt --mkv` |
| Read a batch file | `yt links.txt` |
| Show help | `yt --help` |

- **Playlist:** Run `yt` and paste the playlist URL (or press Enter to read the clipboard). For a video inside a playlist, choose `1` for that video or `2` for the whole list.

- **Batch:** Save `links.txt` with one URL per line and run `yt links.txt`. Choose options once for the batch. Video batches and playlists offer English subtitles when available.

- **Version:** Open `VERSIONS.txt` in the extracted folder for the release and bundled tool versions.

-----------------------

## When a link needs sign-in (Cookies)

Age-restricted, members-only, or private videos require YouTube cookies. You have two ways to supply them:

### Option 1: Use a signed-in browser (quickest)

Stay signed in to YouTube in **Firefox** (or another supported browser), then pick that browser in Frost under **Settings → Browser Cookies** and click **Save changes**. The CLI shares this saved setting automatically.

*Note for Windows users:* Chrome, Edge, and Brave lock their cookie database while running and use app-bound encryption on Windows. If browser-direct mode fails, use **Firefox** or export a `cookies.txt` file with Option 2 below.

### Option 2: Export a `cookies.txt` file (most reliable)

1. Open a **private / incognito window** in your browser and sign in to YouTube. *(Using a fresh private window prevents YouTube from rotating and invalidating your exported cookies while you keep browsing normally.)*
2. Install a Netscape-format cookie exporter extension (for example, **Get cookies.txt LOCALLY** for Chrome/Edge, or **cookies.txt** for Firefox) and allow it to run in private/incognito mode.
3. While on `youtube.com`, click the extension and export your cookies to a `cookies.txt` file.
4. Close the private window **without signing out**.
5. Select that `cookies.txt` file in Frost under **Settings → Browser Cookies** (an existing file takes priority over a selected browser).

-----------------------

### CLI one-run overrides

To pass cookies for a single CLI run or shell session without changing your saved settings:

```bash
# Linux / WSL (Bash)
YT_COOKIES_BROWSER=firefox yt
YT_COOKIES_FILE="$HOME/cookies.txt" yt
```

```powershell
# Windows (PowerShell)
$env:YT_COOKIES_FILE = "$HOME\cookies.txt"
yt
```

**Security note:**

Treat `cookies.txt` like a password and never share or commit it. Downlow reads from a disposable copy on each run and never modifies your original file.

-----------------------

## Quick answers

### Where are my downloaded files?
Files save to `Downloads/Youtube videos` or `Downloads/Youtube Music` inside your home folder by default. In Frost, double-click any completed row (or click **Folder**) to locate the file directly.

### Why does Windows show a SmartScreen warning?
Release builds are currently unsigned, so new versions can trigger [Microsoft Defender SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). Download only from the official [Releases page](https://github.com/sticksnstonesHURT/downlow/releases), verify the SHA-256 checksum below, and keep Windows security protections enabled.

### How do I verify a downloaded archive?
Download `SHA256SUMS` from the same release into the same folder as your archive, then run the command for your OS and verify the hash matches (stop if it does not):

```bash
# Linux / WSL (look for "OK" beside your filename)
sha256sum --check --ignore-missing SHA256SUMS
```

```powershell
# Windows PowerShell (compare the Hash output against SHA256SUMS)
Get-FileHash .\Downlow-Frost-windows-x64.zip -Algorithm SHA256
```

### Why is the Fetch button disabled in Frost?
**Fetch** inspects a single video's resolutions and subtitle tracks. Select **Video**, uncheck **Playlist**, and enter one video URL. Playlists and batch lists can be downloaded directly without fetching.

-----------------------

## Run from source

With Python 3.12, place `yt-dlp`, `ffmpeg`, `ffprobe`, and `deno` in `bin/` or on your `PATH`. From the repository root, run `python yt.py` (the CLI uses only the Python standard library).

To run the full test suite from a virtual environment in the repository root:

```bash
python -m pip install -r requirements-dev.txt -r requirements-gui.txt
QT_QPA_PLATFORM=offscreen python -B -m pytest -p no:cacheprovider
```

Developer documentation: [Frost build & architecture guide](downlow_frost/README.md) | [Shared engine API](SHARED_CORE.md)

-----------------------

## License

- **Downlow source code:** Licensed under the **[MIT License](LICENSE)** (Copyright 2026 sticksnstonesHURT). You are free to use, modify, and redistribute the CLI, Frost interface, and shared engine under MIT terms.


- **Bundled third-party software:** Prebuilt portable archives include third-party binaries and libraries under their own licenses, including `FFmpeg`/`ffprobe` and `yt-dlp` binaries (**GPLv3+**), `PySide6`/Qt (**LGPLv3**, Frost only), `Deno` (**MIT**), and bundled fonts (**SIL OFL 1.1**). See **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** (also included inside every release archive) for full license texts and upstream source links.

[fwx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-windows-x64.zip
[fwa]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-windows-arm64.zip
[flx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-linux-x64.tar.gz
[fla]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-linux-arm64.tar.gz
[cwx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-windows-x64.zip
[cwa]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-windows-arm64.zip
[clx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-linux-x64.tar.gz
[cla]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-linux-arm64.tar.gz
