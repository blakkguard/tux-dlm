"""Selection, pause/resume, removal, and context-menu behavior."""

from __future__ import annotations

import os
import shutil
from typing import Any

from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QCheckBox, QMessageBox, QMenu

from ..aria2 import Aria2Error
from ..config import DATA_DIR, save_downloads
from ..torrent_files import (
    _matching_torrent_metadata_paths, _remove_saved_torrent_metadata,
    _saved_torrent_path, _saved_torrent_paths, _torrent_control_paths,
    _unselected_incomplete_torrent_paths,
)


class DownloadActionsMixin:
    """Methods operating on selected download records in the main window."""

    def _selected(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        return self.downloads[row] if 0 <= row < len(self.downloads) else None

    def _selected_records(self) -> list[dict[str, Any]]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        if not rows and 0 <= self.table.currentRow() < len(self.downloads):
            rows = [self.table.currentRow()]
        return [self.downloads[row] for row in rows if 0 <= row < len(self.downloads)]

    def _pause_selected(self) -> None:
        for item in self._selected_records():
            if item.get("kind") == "aria2":
                self._control_aria2_gids(item, "pause")

    def _resume_selected(self) -> None:
        items = [item for item in self._selected_records() if item.get("kind") == "aria2"]
        if not items:
            return
        try:
            self.aria2.start()
        except (Aria2Error, OSError) as exc:
            for item in items:
                item["status"] = "Aria2 unavailable"
                item["error_message"] = str(exc)
            self._render_downloads()
            self.statusBar().showMessage(f"Could not restart Aria2: {exc}", 7000)
            return
        needs_refresh = False
        for item in items:
            if item.get("torrent") and item.get("selected_files"):
                status = self.aria2.tell(str(item.get("gid", "")))
                if not status:
                    item.pop("torrent_restore_attempted", None)
                    needs_refresh = True
                    continue
            self._control_aria2_gids(item, "resume")
        if needs_refresh:
            self._refresh_statuses()

    def _control_aria2_gids(self, item: dict[str, Any], command: str) -> None:
        gids = list(dict.fromkeys([str(item.get("gid", "")), *(item.get("child_gids") or [])]))
        operation = self.aria2.pause if command == "pause" else self.aria2.resume
        last_error = None
        for gid in gids:
            if not gid:
                continue
            try:
                operation(gid)
            except Aria2Error as exc:
                last_error = exc
        if last_error and len(gids) == 1:
            self.statusBar().showMessage(str(last_error), 5000)

    def _remove_selected(self) -> None:
        items = self._selected_records()
        if not items:
            return
        prompt = QMessageBox(self)
        prompt.setIcon(QMessageBox.Icon.Question)
        prompt.setWindowTitle("Remove downloads" if len(items) > 1 else "Remove download")
        if len(items) == 1:
            prompt.setText(f"Remove ‘{items[0].get('filename', 'Download')}’ from the list?")
        else:
            prompt.setText(f"Remove {len(items)} downloads from the list?")
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
        delete_files = QCheckBox("Also delete downloaded files from disk")
        prompt.setCheckBox(delete_files)
        if prompt.exec() != QMessageBox.StandardButton.Yes:
            return

        deletion_errors: list[str] = []
        for item in items:
            all_download_paths = self._download_file_paths(item)
            paths_to_delete = all_download_paths if delete_files.isChecked() else []
            control_files = [path for path in all_download_paths if path.endswith(".aria2")]
            for candidate in _saved_torrent_paths(item, {}):
                control_files.extend((candidate, candidate + ".aria2"))
            if item.get("torrent"):
                control_files.extend(_torrent_control_paths(item, self.aria2))
                control_files.extend(_unselected_incomplete_torrent_paths(item))
                control_files.extend(_matching_torrent_metadata_paths(item))
            if item.get("kind") == "media":
                worker = self._media_workers.get(item["gid"])
                if worker:
                    worker.stop()
                    worker.wait(2000)
            elif self.aria2.is_running():
                if item.get("torrent"):
                    self._remove_torrent_task(item)
                else:
                    try:
                        self.aria2.remove(str(item.get("gid", "")))
                    except Aria2Error as exc:
                        self.statusBar().showMessage(str(exc), 5000)
            deletion_errors.extend(self._delete_download_files(sorted(set(paths_to_delete + control_files))))
            self._cleanup_torrent_temp(item)
            if item in self.downloads:
                self.downloads.remove(item)
            self._media_workers.pop(item.get("gid", ""), None)

        save_downloads(self.downloads)
        self._render_downloads()
        if deletion_errors:
            QMessageBox.warning(
                self, "Some files could not be deleted",
                "The downloads were removed from the list, but these paths could not be deleted:\n\n"
                + "\n".join(deletion_errors[:10]),
            )

    @staticmethod
    def _cleanup_torrent_temp(item: dict[str, Any]) -> None:
        temp_root = (DATA_DIR / "torrent-temp").resolve()
        metadata_directory = str(item.get("metadata_directory", ""))
        if metadata_directory:
            candidate = os.path.realpath(metadata_directory)
            if os.path.commonpath((str(temp_root), candidate)) == str(temp_root):
                shutil.rmtree(candidate, ignore_errors=True)
        metadata_file = _saved_torrent_path(item, {})
        for candidate in _saved_torrent_paths(item, {}):
            _remove_saved_torrent_metadata(candidate)
        for candidate in _matching_torrent_metadata_paths(item):
            _remove_saved_torrent_metadata(candidate)

    def _download_file_paths(self, item: dict[str, Any]) -> list[str]:
        paths: set[str] = set()
        if item.get("kind") == "aria2":
            if item.get("path"):
                paths.add(str(item["path"]))
            for file in item.get("torrent_files", []):
                if file.get("path"):
                    paths.add(str(file["path"]))
            gids = list(dict.fromkeys([str(item.get("gid", "")), *(item.get("child_gids") or [])]))
            for gid in gids:
                status = self.aria2.tell(gid) if gid else None
                if status:
                    paths.update(str(file["path"]) for file in status.get("files", []) if file.get("path"))
        elif item.get("path"):
            paths.add(str(item["path"]))
            worker = self._media_workers.get(item.get("gid", ""))
            if worker and worker.output_path:
                paths.add(worker.output_path)

        files = set()
        for path in paths:
            expanded = os.path.expanduser(path)
            if not os.path.isabs(expanded):
                continue
            absolute = os.path.abspath(expanded)
            if os.path.isdir(absolute):
                continue
            files.add(absolute)
            files.add(absolute + ".aria2")
        return sorted(files)

    @staticmethod
    def _delete_download_files(paths: list[str]) -> list[str]:
        errors = []
        for path in paths:
            try:
                if os.path.lexists(path) and not os.path.isdir(path):
                    os.remove(path)
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        return errors

    def _show_context_menu(self, point) -> None:
        index = self.table.indexAt(point)
        if index.row() < 0:
            return
        selected_rows = {row.row() for row in self.table.selectionModel().selectedRows()}
        if index.row() not in selected_rows:
            self.table.clearSelection()
            self.table.selectRow(index.row())
        self.table.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
        menu = QMenu(self)
        menu.addAction("Pause", self._pause_selected)
        menu.addAction("Resume", self._resume_selected)
        menu.addAction("Open file", lambda: self._open_download(self.table.currentRow()))
        menu.addAction("Open containing folder", self._open_download_folder)
        selected = self._selected()
        if selected and selected.get("torrent") and selected.get("torrent_files"):
            menu.addAction("Choose torrent files…", self._show_torrent_files)
        menu.addAction("Remove from list", self._remove_selected)
        menu.exec(self.table.viewport().mapToGlobal(point))
