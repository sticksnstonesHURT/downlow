# Downlow Frost

Frost is Downlow's native PySide6 desktop interface. It shares the CLI's download engine and uses a serial queue. Qt draws the glass, lighting, grid, icons and transfer effects locally.

![Smoked Quartz Glass downloads preview](preview/downloads.png)

The preview shows sample jobs to illustrate the different row states. The app starts with an empty queue. [View the inline settings page](preview/settings.png).

## Run the desktop build

Choose the archive for your operating system and CPU. Local builds go to `downlow_frost/dist/`. Each archive contains the app, Python runtime, Qt libraries, fonts and the four verified tools. Keep the entire extracted folder together.

| Platform | Archive | Launch |
| --- | --- | --- |
| Windows | `Downlow-Frost-windows-x64.zip` or `Downlow-Frost-windows-arm64.zip` | Choose Extract All, then open `Downlow-Frost\Downlow-Frost.exe`. |
| Linux, including WSLg | `Downlow-Frost-linux-x64.tar.gz` or `Downlow-Frost-linux-arm64.tar.gz` | Extract on the Linux filesystem and run `./Downlow-Frost/Downlow-Frost`. |

For example, on WSLg ARM64, place the release archive and `SHA256SUMS` in a fresh directory and run

```sh
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf Downlow-Frost-linux-arm64.tar.gz
./Downlow-Frost/Downlow-Frost
```

The Windows build is unsigned. Check the ZIP against `SHA256SUMS` using `Get-FileHash .\Downlow-Frost-windows-arm64.zip` in PowerShell, substituting your archive name. The Windows GUI executable opens without a console. The app needs a graphical desktop. On Linux it prefers Wayland when available and respects an explicit `QT_QPA_PLATFORM`.

## Use Frost

- Paste URLs, drop URLs or a UTF-8 text file, or enter a batch path. Use one link per line in a file. Blank lines and lines beginning with `#` are ignored. Press Enter or **Download** to queue one row per link with the current options. Rows run one at a time. Cancel and retry affect only the selected row.
- Choose **Playlist** for a single playlist URL. It stays in one row. If some items fail, **Partial** shows how many files were saved. **Failed** means no file was saved.
- In **Video**, choose **Off** or an English subtitle preset before downloading. **Fetch** previews a single video's title and resolutions and lists all available subtitle tracks. It selects the best match for your current preset. Switch to **Audio** for MP3 or the original audio codec.
- Edit the output folder directly or use **Browse**. Video and music keep separate session paths, even when you save new defaults in **Settings**. **Reset** clears both session paths and restores the saved options without changing the URL, queued downloads or config file.
- In **Settings**, preview **UI Scale** and drag **Frost** from 0% (matte) to 100% (full glass). Use the arrow keys for fine adjustments or Home and End for the limits. **Save changes** and **Discard** activate when a setting changes. Saving keeps Settings open.
- **Unlimited** allows up to four concurrent fragment requests for supported HLS and DASH streams. A custom speed limit leaves yt-dlp's fragment count unchanged. A direct HTTPS stream still downloads as one stream.
- Progress covers the media streams and processing together. Each playlist item starts a fresh percentage. Double-click a completed row or choose **Folder** to select its first file in Explorer or a compatible Linux file manager. On desktops without file selection, Frost opens the parent directory.
- Frost uses Smoked Quartz Glass and starts at 65%. Earlier themes migrate automatically. The previous Subtle, Balanced and Deep levels migrate to 25%, 65% and 100% in `frost.ini`.
- **Retry** runs the original request in the same row. Completed playlist items stay in the output folder when you cancel.
- Qt paints the light pools, grain, bevels and transfer sheen on every platform. The glass works without desktop transparency. Windows 11 can also apply a dark native title bar and a system backdrop. Motion stops when the corresponding work ends or the page is hidden.

Frost and the CLI share download preferences in `~/.yt-cli/config.json`. A configured cookie file takes precedence over browser cookies when the file exists. Each operation uses a disposable copy of the export. Frost stores its appearance and preferred audio format in `~/.yt-cli/frost.ini`. Workspace zoom starts at 100% on top of native OS scaling. The legacy `ui_scale` key is preserved for compatibility.

### Temporary storage

Allow space for downloads and merging on the drive containing `%LOCALAPPDATA%\Downlow-Frost\staging` (Windows) or `~/.cache/downlow-frost/staging` (Linux). Each job uses a private directory. Frost removes it after the tools exit and checks for abandoned jobs at the next launch. Active jobs in other Frost windows keep their directories.

Frost ignores external yt-dlp configuration files during downloads to keep intermediates in this cache. For populated folders or transfers between drives, Frost handles the final handoff itself so yt-dlp cannot reprocess existing files in place. A matching filename is preserved. Retrying a playlist can download earlier items into the cache again.

## Run or rebuild from source

Run commands from the repository root with the virtual environment activated. Source runs use Downlow's normal tool discovery in `bin/` and on `PATH`.

```sh
python -m pip install -r requirements-gui.txt
python -B -m downlow.gui
```

`python -m downlow_frost` starts the same application. Use the pinned PySide6 version in `requirements-gui.txt` to match the release builds.

Build natively with Python 3.12 on Windows or Linux. AMD64 and x86_64 produce `x64` archives. ARM64 and AArch64 produce `arm64` archives. The build uses PyInstaller and the existing checksum-enforcing `scripts/fetch_tools.py` with the matching target. It checks the architecture of the application and all four tools before starting the packaged app. Windows builds require a GUI bootloader. Linux builders need the Qt Wayland and XCB libraries, including `libxcb-cursor0`, `libxcb-icccm4`, `libxcb-keysyms1`, `libxkbcommon-x11-0` and `libsm6` on Ubuntu. The build checks both platform plugins with `ldd`.

```sh
python -m pip install -r requirements-dev.txt -r requirements-build.txt
python -B -m pytest -p no:cacheprovider
python -B scripts/validate_manifest.py --check-requirements --require-checksums
python -B -m downlow_frost.build
```

Append `--check-desktop --check-output desktop.json` to the executable or source launch command for a short startup check. It uses a temporary profile, compares the rendered panel at both Frost limits, checks all three font families and tool discovery, and exits. It does not contact a media provider. Exit code 0 means success. The optional JSON report works without a terminal.

## Packaging and releases

Run **Actions → Package → Run workflow** on the branch to test all four platforms before tagging. Packaging runs manually or through the Release workflow. Each Frost archive has a separate `.sha256` workflow artifact. To reproduce the archive check locally, run `python -B -m downlow_frost.build --release-version dev --verify-archive`. This builds for the host, records the label in `VERSIONS.txt`, then extracts and tests the frozen app and tools offscreen.

A `vX.Y.Z` tag publishes four CLI and four Frost archives. `SHA256SUMS` covers all eight. The original `checksums.sha256` covers only the CLI. Each Frost archive includes the [Downlow license](../LICENSE), [third-party notices](../THIRD_PARTY_LICENSES.md) and the accompanying `licenses/` directory.

## Bundled fonts

The [Oswald](https://github.com/google/fonts/tree/main/ofl/oswald), [Roboto](https://github.com/google/fonts/tree/main/ofl/roboto) and [JetBrains Mono](https://github.com/google/fonts/tree/main/ofl/jetbrainsmono) files are included locally with their respective SIL Open Font License texts in `fonts/`.
