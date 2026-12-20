This app was created with Codex under the direction of Blakkguard.

# Tuxedo Download Manager

Tuxedo Download Manager (`tux-dlm`) is a Linux download manager built with PyQt6 and Aria2. It brings regular downloads, torrents, and media downloads into one queue, with progress and controls in a single window.

## Features

- Download HTTP, HTTPS, and FTP links, magnet links, and torrent files.
- Choose which files to download from a torrent and add more files later.
- Track progress, speed, time remaining, and torrent file progress.
- Download media with `yt-dlp`; `ffmpeg` remuxes video to Matroska and extracts audio to MP3.
- Capture Firefox downloads automatically, use right-click actions, and launch the app when needed.
- Follow the system color scheme or choose light or dark mode.
- Minimize to the system tray and receive completion notifications. Toggle them in **Preferences → Notify when downloads finish**.
- Drag across the download list to select multiple rows. Hold Ctrl while dragging to add to the selection.

## Install on Debian or Ubuntu

Install the `.deb` package. It declares the required runtime dependencies, including Python 3, PyQt6, Aria2, `yt-dlp`, Node.js, `ffmpeg`, and desktop notification tools.

From this checkout, install the included package with:

```sh
sudo apt install ./tux-dlm_1.1.0_all.deb
```

To build a package from this checkout, install `debhelper` and `dpkg-dev`, then run:

```sh
dpkg-buildpackage -us -uc -b
```

The package is written to the parent directory. Install it with:

```sh
sudo apt install ../tux-dlm_<version>_all.deb
```

Replace `<version>` with the version in the package filename. The installed command and application menu entry are both named `tux-dlm` and **Tuxedo Download Manager**, respectively. The package also registers `magnet:` links.

## Firefox connector

Install **Tuxedo Download Manager Connector** from [Firefox Add-ons](https://addons.mozilla.org/en-US/firefox/addon/tux-download-manager-connector/). The Debian package installs the native messaging host that lets Firefox start and communicate with Tux-DLM.

The connector sends selected download URLs and referrers, and may pass cookies for the requested URL, to the local Tux-DLM app so it can handle browser downloads. It does not send these to a Tux-DLM server.

### Extension development

The source extension is in `extension/firefox/`. To build an XPI for development or testing:

```sh
./build-firefox-extension.sh
```

The script requires `zip` and writes the XPI to `dist/`. For temporary development testing, load the `extension/firefox/` directory from `about:debugging` in Firefox.

## Preferences and logs

Settings and download state are stored in the XDG configuration and data directories under `tux-dlm`. Logs are stored at `~/.local/share/tux-dlm/tux-dlm.log` and `~/.local/share/tux-dlm/aria2.log` by default. The application’s **Help → Logs** command opens the application log.

## Development

Run the application from the checkout with:

```sh
PYTHONPATH=src python3 -m aj_dlm
```

The Python package keeps the historical `aj_dlm` import name; the installed application and Debian package use `tux-dlm`.

## License

Tuxedo Download Manager is licensed under GPL-3.0-or-later. See [`LICENSE`](LICENSE).
