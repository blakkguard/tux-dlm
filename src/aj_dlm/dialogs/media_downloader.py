"""Media URL analysis, download workers, and the media downloader dialog."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)

logger = logging.getLogger(__name__)


def _yt_dlp_javascript_runtime_args() -> list[str]:
    for runtime, executable in (("deno", "deno"), ("node", "node"), ("quickjs", "qjs")):
        path = shutil.which(executable)
        if path:
            return ["--js-runtimes", f"{runtime}:{path}"]
    return []


class MediaProbeWorker(QThread):
    """Read a media page and available formats without blocking the UI."""

    complete = pyqtSignal(dict)

    def __init__(self, url: str, cookies: str = "", referrer: str = "", user_agent: str = ""):
        super().__init__()
        self.url = url
        self.cookies = cookies
        self.referrer = referrer
        self.user_agent = user_agent

    def run(self) -> None:
        binary = shutil.which("yt-dlp")
        if not binary:
            self.complete.emit({"error": "yt-dlp is missing. Install it with: sudo apt install yt-dlp"})
            return
        try:
            command = [binary, "--dump-single-json", "--no-warnings", "--no-playlist"]
            command.extend(_yt_dlp_javascript_runtime_args())
            if self.cookies:
                command.extend(["--add-headers", f"Cookie:{self.cookies}"])
            if self.referrer:
                command.extend(["--referer", self.referrer])
            if self.user_agent:
                command.extend(["--add-headers", f"User-Agent:{self.user_agent}"])
            command.append(self.url)
            result = subprocess.run(
                command,
                capture_output=True, text=True, timeout=90, check=False,
            )
            if result.returncode:
                diagnostic = result.stderr.strip() or "Could not read media information"
                logger.warning("yt-dlp media analysis failed: %s", diagnostic.replace(url, "[media URL]"))
                raise RuntimeError(diagnostic)
            self.complete.emit(json.loads(result.stdout))
        except Exception as exc:
            self.complete.emit({"error": str(exc)})


class MediaDownloadWorker(QThread):
    """Run yt-dlp and report transfer progress from a background thread."""

    progress = pyqtSignal(str, str, str, str)
    finished_path = pyqtSignal(str, str)

    def __init__(self, url: str, output_dir: str, format_selector: str, cookies: str = "", referrer: str = "", user_agent: str = ""):
        super().__init__()
        self.url = url
        self.output_dir = output_dir
        self.format_selector = format_selector
        self.cookies = cookies
        self.referrer = referrer
        self.user_agent = user_agent
        self.process: subprocess.Popen | None = None
        self.cancel_requested = False
        self.output_path = ""

    def run(self) -> None:
        binary = shutil.which("yt-dlp")
        if not binary:
            self.finished_path.emit("", "yt-dlp is not installed")
            return
        os.makedirs(self.output_dir, exist_ok=True)
        template = str(Path(self.output_dir) / "%(title).180s [%(id)s].%(ext)s")
        command = [binary, "--newline", "--progress", "--no-playlist", "--format", self.format_selector, "--output", template]
        command.extend(_yt_dlp_javascript_runtime_args())
        if self.format_selector == "bestaudio":
            command.extend(["--extract-audio", "--audio-format", "mp3"])
        else:
            # Keep the selected codecs but remux them into Matroska so video
            # downloads do not remain in WebM when yt-dlp selects WebM streams.
            command.extend(["--remux-video", "mkv"])
        if self.cookies:
            command.extend(["--add-headers", f"Cookie:{self.cookies}"])
        if self.referrer:
            command.extend(["--referer", self.referrer])
        if self.user_agent:
            command.extend(["--add-headers", f"User-Agent:{self.user_agent}"])
        command.append(self.url)
        try:
            self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            latest = "Starting"
            diagnostics: list[str] = []
            if self.process.stdout:
                for line in self.process.stdout:
                    line = line.strip()
                    if line and not line.startswith("[download]"):
                        safe_line = line.replace(self.url, "[media URL]")
                        diagnostics.append(safe_line)
                        diagnostics = diagnostics[-40:]
                        logger.info("yt-dlp: %s", safe_line)
                    if line.startswith("[download]"):
                        latest = line.removeprefix("[download]").strip()
                        percent = re.search(r"(\d+(?:\.\d+)?)%", latest)
                        speed = re.search(r"\bat\s+(\S+/s)", latest)
                        eta = re.search(r"\bETA\s+(\S+)", latest)
                        self.progress.emit(
                            f"{percent.group(1)}%" if percent else "—",
                            speed.group(1) if speed else "—",
                            eta.group(1) if eta else "—",
                            "Downloading",
                        )
                    elif line.startswith(("[Merger]", "[ExtractAudio]", "[VideoRemuxer]")):
                        self.progress.emit("100%", "—", "—", "Processing")
                    if "Destination:" in line:
                        self.output_path = line.split("Destination:", 1)[1].strip()
                    elif "Merging formats into" in line:
                        match = re.search(r'Merging formats into "([^"]+)"', line)
                        if match:
                            self.output_path = match.group(1)
            code = self.process.wait()
            if code == 0:
                self.finished_path.emit(self.output_path or self.output_dir, "")
            else:
                logger.error("yt-dlp exited with status %s; diagnostic output:\n%s", code, "\n".join(diagnostics))
                self.finished_path.emit("", f"yt-dlp exited with status {code}; see Help > Logs for details")
        except Exception as exc:
            self.finished_path.emit("", str(exc))

    def stop(self) -> None:
        self.cancel_requested = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


class MediaDownloaderDialog(QDialog):
    """Collect a media URL, output format, and destination from the user."""

    download_requested = pyqtSignal(str, str, str, str, str, str, str)

    def __init__(self, download_dir: str, initial_url: str = "", cookies: str = "", referrer: str = "", user_agent: str = "", parent=None):
        super().__init__(parent)
        self.download_dir = download_dir
        self.cookies = cookies
        self.referrer = referrer
        self.user_agent = user_agent
        self.media_title = ""
        self.setWindowTitle("Media downloader")
        self.setMinimumWidth(560)
        self.url = QLineEdit(initial_url)
        self.url.setPlaceholderText("Paste a video or media page URL")
        self.info = QLabel("Paste a link and analyze it to see available formats.")
        self.formats = QComboBox()
        self.formats.addItem("Best quality (video + audio)", "bestvideo*+bestaudio/best")
        self.formats.addItem("Best quality (single file)", "best")
        self.formats.addItem("Audio only (MP3)", "bestaudio")
        self.output_dir = QLineEdit(download_dir)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        folder = QHBoxLayout()
        folder.addWidget(self.output_dir, 1)
        folder.addWidget(browse)
        analyze = QPushButton("Analyze")
        analyze.clicked.connect(self._analyze)
        self.download_button = QPushButton("Download")
        self.download_button.setEnabled(False)
        self.download_button.clicked.connect(self._download)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        top = QHBoxLayout()
        top.addWidget(self.url, 1)
        top.addWidget(analyze)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close)
        buttons.addWidget(self.download_button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.info)
        layout.addWidget(QLabel("Format"))
        layout.addWidget(self.formats)
        layout.addWidget(QLabel("Save folder"))
        layout.addLayout(folder)
        layout.addLayout(buttons)
        self._probe: MediaProbeWorker | None = None

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose media folder", self.output_dir.text())
        if path:
            self.output_dir.setText(path)

    def _analyze(self) -> None:
        url = self.url.text().strip()
        if not url:
            self.info.setText("Enter a media page URL first.")
            return
        self.info.setText("Analyzing media…")
        self.download_button.setEnabled(False)
        self._probe = MediaProbeWorker(url, self.cookies, self.referrer, self.user_agent)
        self._probe.complete.connect(self._show_probe)
        self._probe.start()

    def _show_probe(self, data: dict) -> None:
        if data.get("error"):
            self.info.setText(data["error"])
            return
        self.media_title = str(data.get("title", "Media item"))
        self.info.setText(f"{self.media_title} · {data.get('duration_string', 'Duration unknown')}")
        formats = self.formats
        formats.clear()
        formats.addItem("Best quality (video + audio)", "bestvideo*+bestaudio/best")
        formats.addItem("Best quality (single file)", "best")
        heights = sorted({int(item["height"]) for item in data.get("formats", []) if item.get("height")}, reverse=True)
        for height in heights:
            formats.addItem(f"Up to {height}p (video + audio)", f"bestvideo[height<={height}]+bestaudio/best[height<={height}]")
        formats.addItem("Audio only (MP3)", "bestaudio")
        self.download_button.setEnabled(True)

    def _download(self) -> None:
        selector = self.formats.currentData() or "bestvideo*+bestaudio/best"
        self.download_requested.emit(self.url.text().strip(), str(selector), self.output_dir.text().strip(), self.media_title, self.cookies, self.referrer, self.user_agent)
        self.accept()
