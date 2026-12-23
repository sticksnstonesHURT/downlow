# Downlow licenses and notices

Copyright (c) 2026 sticksnstonesHURT. Downlow's own CLI, desktop interface and
shared engine are available under the [MIT License](LICENSE). The portable
archives also contain software from other projects. Each component retains
its own copyright and license.

The versions below follow the [tool manifest](https://github.com/sticksnstonesHURT/downlow/blob/main/config/tool-versions.yml)
and the Python build requirements. See `VERSIONS.txt` in the extracted folder
for the tool builds shipped with your download. Updating a tool separately
can change its version and notices.

## Media tools in both editions

Downlow launches the programs in `bin/` as separate processes.

| Component | Version | License and source |
| --- | --- | --- |
| yt-dlp | 2026.12.12 | The [project source](https://github.com/yt-dlp/yt-dlp/tree/2026.12.12) uses the [Unlicense](licenses/yt-dlp-Unlicense.txt). The [upstream licensing notes](https://github.com/yt-dlp/yt-dlp/blob/2026.12.12/README.md#licensing) identify the combined PyInstaller executables shipped here as [GPLv3 or later](licenses/GPL-3.0.txt). See the [included dependency notices](licenses/yt-dlp-dependencies.txt). |
| FFmpeg and ffprobe | N-130409-gf2651a2760 | [GNU GPLv3 or later](licenses/GPL-3.0.txt). All four targets use the **static GPL** variant from [yt-dlp/FFmpeg-Builds, 2026-12-20](https://github.com/yt-dlp/FFmpeg-Builds/releases/tag/autobuild-2026-12-20-18-28). |
| Deno | 2.9.9 | [MIT License](licenses/Deno-MIT.txt), copyright 2018–2026 the Deno authors. [Runtime source](https://github.com/denoland/deno/tree/v2.9.9). |

The [FFmpeg build configuration](https://github.com/yt-dlp/FFmpeg-Builds/blob/autobuild-2026-12-20-18-28/variants/defaults-gpl.sh)
enables both `--enable-gpl` and `--enable-version3` and selects `COPYING.GPLv3`.
See the [FFmpeg source at f2651a2760](https://github.com/FFmpeg/FFmpeg/tree/f2651a27608601d1787168dadfcf64f841897c66)
and the [matching build scripts, dependencies and patches](https://github.com/yt-dlp/FFmpeg-Builds/tree/autobuild-2026-12-20-18-28).

## Python runtime in both editions

- **CPython 3.12** is distributed under the Python Software Foundation License
  and the [additional notices for Python and its libraries](https://docs.python.org/3.12/license.html).
  See [CPython source](https://github.com/python/cpython/tree/3.12). Frost includes
  `Python-LICENSE.txt` when the build interpreter provides it.
- **PyInstaller 6.22.3** packages each application. Its
  [GPLv2-or-later terms and bootloader exception](licenses/PyInstaller.txt)
  permit distribution of the embedded bootloader with Downlow under Downlow's
  own terms. The exception does not cover modifications to PyInstaller itself.
  The same file includes the Apache 2.0 terms for runtime hooks and related
  modules. [PyInstaller source](https://github.com/pyinstaller/pyinstaller/tree/v6.22.3).

## Downlow Frost only

**Qt, PySide6 (Qt for Python) and Shiboken6 6.12.1** are provided under the
[GNU LGPLv3](licenses/LGPL-3.0.txt), which incorporates the
[GNU GPLv3](licenses/GPL-3.0.txt). Copyright belongs to The Qt Company and
the respective contributors. See [Qt sources](https://code.qt.io/cgit/qt/qt5.git/tree/?h=v6.12.1),
[PySide6 and Shiboken sources](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.12.1)
and [Qt's third-party notices](https://doc.qt.io/qt-6/licenses-used-in-qt.html).

Frost loads the shared libraries dynamically from `_internal/`. You may
replace or relink them with interface-compatible modified versions and
reverse engineer the application to debug those changes. Close Frost before
replacing libraries. Keep the directory layout and use libraries and plugins
for the same operating system and CPU. You can also
[run or rebuild Frost from source](https://github.com/sticksnstonesHURT/downlow/tree/main/downlow_frost#run-or-rebuild-from-source).

**Fonts** are bundled under the SIL Open Font License 1.1. Each font's full
notice is next to its file in `_internal/downlow_frost/fonts/` in Frost and
in `downlow_frost/fonts/` in the source tree.

| Font | Copyright | Notice |
| --- | --- | --- |
| [Oswald](https://github.com/google/fonts/tree/main/ofl/oswald) | 2016 The Oswald Project Authors | `Oswald-OFL.txt` |
| [Roboto](https://github.com/google/fonts/tree/main/ofl/roboto) | 2011 The Roboto Project Authors | `Roboto-OFL.txt` |
| [JetBrains Mono](https://github.com/google/fonts/tree/main/ofl/jetbrainsmono) | 2020 The JetBrains Mono Project Authors | `JetBrainsMono-OFL.txt` |

## Redistributing a build

Keep the applicable license texts and attribution notices with the binaries.
When distributing GPL or LGPL components, also provide access to the complete
corresponding source for the binaries you ship, including applicable patches
and build scripts. Check the exact versions and source availability for each
release. This notice alone does not supply that source.
