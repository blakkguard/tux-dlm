"""Create direct and media downloads and handle browser handoffs."""

from __future__ import annotations

import os
import logging
import shutil
import time
import uuid
from typing import Any

from PyQt6.QtWidgets import QApplication, QMessageBox

from ..aria2 import Aria2Error
from ..config import DATA_DIR, save_active_browser_url, save_downloads
from ..dialogs import AddDownloadDialog, MediaDownloadWorker, MediaDownloaderDialog
from ..formatting import guess_filename


class DownloadLifecycleMixin:
    """Methods requiring MainWindow download state, services, and table callbacks."""

    def _show_add_dialog(self, url: str = "", filename: str = "", payload: dict[str, Any] | None = None) -> None:
        dialog = AddDownloadDialog(self.settings["download_directory"], url, filename, self)

        def submit(link: str, name: str, folder: str) -> None:
            try:
                if self._start_download(link, name, folder, payload, error_parent=dialog):
                    dialog.accept()
                elif not dialog.error.text():
                    dialog.show_submission_error("Aria2 did not accept the download. Check the URL and try again.")
            except Exception as exc:
                logging.exception("Could not submit download URL")
                dialog.show_submission_error(f"Could not add download: {exc}")

        dialog.download_requested.connect(submit)
        dialog.exec()

    def _receive_download(self, payload: dict[str, Any]) -> None:
        url = str(payload.get("url", "")).strip()
        if not url:
            return
        if QApplication.activeModalWidget() is not None:
            self.pending_browser_downloads.append(dict(payload))
            self.statusBar().showMessage("Browser download queued until the open dialog closes", 5000)
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if payload.get("action") == "media":
            self._show_media_dialog(
                url, str(payload.get("cookies", "")), str(payload.get("referrer", "")),
                str(payload.get("userAgent", "")),
            )
            return
        if self.settings.get("confirm_browser_downloads", True):
            self._show_add_dialog(url, str(payload.get("filename", "")), payload)
        else:
            self._start_download(url, str(payload.get("filename", "")), self.settings["download_directory"], payload)

    def _on_extension_download(self, payload: dict[str, Any]) -> None:
        self._receive_download(payload)

    def _on_active_browser_tab(self, url: str) -> None:
        if url.startswith(("http://", "https://")):
            self.active_browser_url = url
            save_active_browser_url(url)

    def _process_pending_browser_downloads(self) -> None:
        if not self.pending_browser_downloads or QApplication.activeModalWidget() is not None:
            return
        payload = self.pending_browser_downloads.pop(0)
        self._receive_download(payload)

    def _start_download(
        self,
        url: str,
        filename: str = "",
        directory: str = "",
        payload: dict[str, Any] | None = None,
        error_parent=None,
    ) -> bool:
        metadata_directory = ""
        try:
            if not self.aria2.is_running():
                self.aria2.start()
            details = payload or {}
            is_magnet = url.lower().startswith("magnet:")
            awaiting_file_selection = is_magnet and not details.get("selected_files")
            if awaiting_file_selection:
                metadata_directory = str(DATA_DIR / "torrent-temp" / uuid.uuid4().hex)
            gid = self.aria2.add(
                url, directory or self.settings["download_directory"], filename,
                user_agent=str(details.get("userAgent", "")),
                cookies=str(details.get("cookies", "")),
                referrer=str(details.get("referrer", "")),
                selected_files=details.get("selected_files"),
                metadata_only=awaiting_file_selection,
                metadata_directory=metadata_directory,
            )
        except (Aria2Error, OSError) as exc:
            if metadata_directory:
                shutil.rmtree(metadata_directory, ignore_errors=True)
            if error_parent is not None:
                error_parent.show_submission_error(f"Could not add download: {exc}")
            else:
                QMessageBox.warning(self, "Could not add download", str(exc))
            return False
        row = {
            "gid": gid,
            "url": url,
            "filename": filename or guess_filename(url),
            "path": os.path.join(directory or self.settings["download_directory"], filename) if filename else directory or self.settings["download_directory"],
            "directory": directory or self.settings["download_directory"],
            "metadata_directory": metadata_directory,
            "kind": "aria2",
            "status": "Waiting",
            "child_gids": [],
            "torrent": url.lower().startswith("magnet:") or url.split("?", 1)[0].lower().endswith(".torrent"),
            "torrent_file": not url.lower().startswith("magnet:") and url.split("?", 1)[0].lower().endswith(".torrent"),
            "awaiting_file_selection": awaiting_file_selection,
            "date_added": time.time(),
        }
        self.downloads.insert(0, row)
        save_downloads(self.downloads)
        self._render_downloads()
        self.statusBar().showMessage("Download added", 3000)
        return True

    def _show_media_dialog(self, url: str = "", cookies: str = "", referrer: str = "", user_agent: str = "") -> None:
        dialog = MediaDownloaderDialog(self.settings["download_directory"], url, cookies, referrer, user_agent, self)
        dialog.download_requested.connect(self._start_media_download)
        dialog.exec()

    def _start_media_download(self, url: str, format_selector: str, directory: str, title: str, cookies: str, referrer: str, user_agent: str) -> None:
        key = f"media-{uuid.uuid4().hex}"
        record = {
            "gid": key, "url": url, "filename": title or url, "path": directory,
            "kind": "media", "status": "Starting", "progress": "0%", "speed": "—", "eta": "—",
            "date_added": time.time(),
        }
        self.downloads.insert(0, record)
        save_downloads(self.downloads)
        worker = MediaDownloadWorker(url, directory, format_selector, cookies, referrer, user_agent)
        self._media_workers[key] = worker
        worker.progress.connect(lambda progress, speed, eta, status, k=key: self._update_media(k, progress, speed, eta, status))
        worker.finished_path.connect(lambda path, error, k=key: self._media_finished(k, path, error))
        worker.start()
        self._render_downloads()

    def _update_media(self, key: str, progress: str, speed: str, eta: str, status: str) -> None:
        row = self._find_download(key)
        if row is not None:
            row["progress"] = progress
            row["speed"] = speed
            row["eta"] = eta
            row["status"] = status
            self._render_downloads()

    def _media_finished(self, key: str, path: str, error: str) -> None:
        row = self._find_download(key)
        if row is not None:
            row["status"] = "Error" if error else "Complete"
            row["path"] = error or path
            if not error and os.path.isfile(path):
                row["filename"] = os.path.basename(path)
            if not error:
                self._notify_completed(row)
            save_downloads(self.downloads)
            self._render_downloads()
        self._media_workers.pop(key, None)
