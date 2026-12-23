# Downlow

Save YouTube videos, audio and subtitles on Windows or Linux with **Downlow Frost** on your desktop or **Downlow CLI** in your terminal.

![Downlow Frost with video and audio downloads, a live progress bar and a failed link ready to retry](downlow_frost/preview/downloads.png)

## Pick your version

**New here? Choose Frost.** Pick **x64** for most Intel or AMD computers, or **ARM64** for Snapdragon PCs and Linux systems that report `aarch64`.

| Your computer | Desktop app · Downlow Frost | Terminal · Downlow CLI |
| --- | --- | --- |
| Windows x64 | [Downlow-Frost-windows-x64.zip][fwx] | [downlow-windows-x64.zip][cwx] |
| Windows ARM64 | [Downlow-Frost-windows-arm64.zip][fwa] | [downlow-windows-arm64.zip][cwa] |
| Linux x64 | [Downlow-Frost-linux-x64.tar.gz][flx] | [downlow-linux-x64.tar.gz][clx] |
| Linux ARM64 | [Downlow-Frost-linux-arm64.tar.gz][fla] | [downlow-linux-arm64.tar.gz][cla] |

Extract the **whole archive**. Both versions include Python and the media tools. [Start with Frost](#start-with-frost) · [Use the CLI](#start-with-the-cli) · [Run from source](#run-from-source)

Each [GitHub release](https://github.com/sticksnstonesHURT/downlow/releases) includes `SHA256SUMS` for all eight archives and `checksums.sha256` for the four CLI archives.

## Start with Frost

1. Open the extracted `Downlow-Frost` folder. Double-click **Downlow-Frost.exe** on Windows or open **Downlow-Frost** in your Linux file manager. No terminal needed.
2. Paste a link. For **Video**, click **Fetch** if you want to see available resolutions and subtitle languages. For **Audio**, choose **MP3** or keep the source audio with **Opus (Original)**.
3. Check the output folder and click **Download**.

- **Batch** — Paste several links or drop a UTF-8 `.txt` file with one link per line onto the URL field. Click **Download**. Links run one at a time, each with its own **Cancel** and **Retry**.
- **Playlist** — Paste one playlist link and check **Playlist** before downloading.
- **Settings** — Set your folders, download defaults, UI scale and Frost depth. Click **Save changes**. You can override the defaults for any download.

![Frost settings with the scale and Frost controls, video and music folders, download defaults and optional cookies](downlow_frost/preview/settings.png)

## Start with the CLI

Add the extracted `yt` folder to your `PATH` once so you can run `yt` from anywhere (keep `yt` inside its extracted folder so it finds the bundled `bin/` tools):

- **Linux / WSL (Bash):** `echo 'export PATH="/path/to/yt:$PATH"' >> ~/.bashrc && source ~/.bashrc`
- **Windows (PowerShell):** `[Environment]::SetEnvironmentVariable("Path", "$env:Path;C:\path\to\yt", "User")` *(then open a new terminal)*

*(Skipping `PATH`? Run `./yt` on Linux or `.\yt.exe` in PowerShell from inside the extracted `yt` folder.)*

Run `yt` on its own to start interactively (paste a link or press Enter to use your clipboard), or pass a link directly. Only download media you have permission to save.

```bash
yt
yt 'https://youtu.be/aqz-KE-bpKQ'
```

The same command works for video and audio. Press Enter at each prompt for the best available video with audio, no subtitles and no cuts.

| To get | Choose at the prompts |
| --- | --- |
| A smaller video | `1` for video, then `1080` or `720` for the maximum height. |
| Subtitles | Choose video and quality, type `y` at the subtitle prompt, then enter a listed track number or several like `1,2`. |
| MP3 | `2` for audio only, then `1` for MP3. |
| Original audio | `2` for audio only, then `2` for the original or `3` for both original and MP3. |

At the SponsorBlock prompt, Enter keeps the full recording. Video merges use MKV by default. Choose MP4 in Frost's **Settings → Container** to change it for both apps.

https://github.com/user-attachments/assets/9b9afc33-11f6-4f60-8ad8-2458d56668d3

### Playlists, batches and help

| Task | Command |
| --- | --- |
| Start interactively | `yt` |
| Download a link | `yt 'https://youtu.be/aqz-KE-bpKQ'` |
| Read a batch file | `yt links.txt` |
| Show help | `yt --help` |

- **Playlist** — Run `yt` and paste the playlist URL (or press Enter to read the clipboard). For a video inside a playlist, choose `1` for that video or `2` for the whole list.
- **Batch** — Save `links.txt` with one URL per line and run `yt links.txt`. Choose options once for the batch. Video batches and playlists offer English subtitles when available.
- **Version** — Open `VERSIONS.txt` in the extracted folder for the release and bundled tool versions.

### When a link needs sign-in

In Frost, choose a signed-in browser or a Netscape-format `cookies.txt` under **Settings → Browser Cookies**. The CLI shares that setting. An existing file takes priority.

```bash
# Bash · use Firefox for one run
YT_COOKIES_BROWSER=firefox yt
```

```powershell
# PowerShell · use an export in your home folder for this session
$env:YT_COOKIES_FILE = "$HOME\cookies.txt"
yt
```

## Quick answers

- **Where are my files?** Look under `Downloads/Youtube videos` or `Downloads/Youtube Music` in your home folder. In Frost, double-click a completed row to locate its file.
- **Why does Windows warn me?** New, unsigned builds can trigger [Microsoft Defender SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation). Use the project's Releases page and keep security protections enabled.
- **How do I verify an archive?** Put it beside the same release's `SHA256SUMS`. On Linux, run `sha256sum --check --ignore-missing SHA256SUMS` and look for `OK` beside your filename. In PowerShell, run `Get-FileHash .\Downlow-Frost-windows-x64.zip -Algorithm SHA256` with your filename and compare the result to its entry. Stop if it differs.
- **Are cookies safe to share?** No. They can grant account access. Downlow uses a disposable copy of your configured export and leaves the original unchanged. Keep it private.
- **Why is Fetch unavailable?** Select Video, uncheck Playlist and enter one video link. You can download a batch or playlist directly.

## Run from source

With Python 3.12, put `yt-dlp`, `ffmpeg`, `ffprobe` and `deno` in `bin/` or on your `PATH`. From the repository root, run `python yt.py`. The CLI uses the Python standard library. For the desktop app, follow the [Frost source instructions](downlow_frost/README.md#run-or-rebuild-from-source).

For the full test suite, activate a virtual environment in the repository root and run

```bash
python -m pip install -r requirements-dev.txt -r requirements-gui.txt
QT_QPA_PLATFORM=offscreen python -B -m pytest -p no:cacheprovider
```

## License and developer docs

[MIT license](LICENSE) · [Third-party licenses and notices](THIRD_PARTY_LICENSES.md) · [Frost guide and builds](downlow_frost/README.md) · [Shared engine API](SHARED_CORE.md)

[fwx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-windows-x64.zip
[fwa]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-windows-arm64.zip
[flx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-linux-x64.tar.gz
[fla]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/Downlow-Frost-linux-arm64.tar.gz
[cwx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-windows-x64.zip
[cwa]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-windows-arm64.zip
[clx]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-linux-x64.tar.gz
[cla]: https://github.com/sticksnstonesHURT/downlow/releases/latest/download/downlow-linux-arm64.tar.gz
