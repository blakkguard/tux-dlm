"""Torrent file selection and task lifecycle actions."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox

from ..aria2 import Aria2Error
from ..config import save_downloads
from ..dialogs import TorrentFilesDialog
from ..torrent_files import _incomplete_torrent_indexes, _saved_torrent_path


class TorrentActionsMixin:
    """Torrent actions using MainWindow's Aria2, state, dialogs, and status bar."""

    def _show_torrent_files(self) -> None:
        record = self._selected()
        files = record.get("torrent_files", []) if record else []
        if not record or record.get("kind") != "aria2" or not record.get("torrent"):
            self.statusBar().showMessage("Select a torrent first", 4000)
            return
        if not files:
            self.statusBar().showMessage("Torrent file list is not available yet", 5000)
            return
        awaiting_selection = bool(record.get("awaiting_file_selection"))
        dialog = TorrentFilesDialog(
            files,
            self,
            live_selection=not awaiting_selection,
            sequential=bool(record.get("sequential_download")),
            progress_provider=lambda item=record: item.get("torrent_files", []),
            on_accept=lambda indexes, sequential: self._queue_torrent_selection(
                record, indexes, sequential, awaiting_selection,
            ),
        )
        dialog.exec()

    def _prompt_torrent_selection(self, record: dict[str, Any]) -> None:
        if record not in self.downloads or not record.get("awaiting_file_selection"):
            return
        dialog = TorrentFilesDialog(
            record.get("torrent_files", []),
            self,
            sequential=bool(record.get("sequential_download")),
            progress_provider=lambda item=record: item.get("torrent_files", []),
        )
        if dialog.exec() != TorrentFilesDialog.DialogCode.Accepted:
            self._remove_torrent_task(record)
            self._cleanup_torrent_temp(record)
            self.downloads.remove(record)
            save_downloads(self.downloads)
            self._render_downloads()
            return
        self._queue_torrent_selection(
            record, dialog.selected_indexes(), dialog.sequential_download(), True,
        )

    def _queue_torrent_selection(
        self,
        record: dict[str, Any],
        selected_indexes: list[int],
        sequential: bool,
        initial_selection: bool,
    ) -> None:
        selected_indexes = list(dict.fromkeys(int(index) for index in selected_indexes))
        if initial_selection:
            record["selected_files"] = selected_indexes
            record["sequential_download"] = sequential
            if sequential:
                incomplete = _incomplete_torrent_indexes(record, selected_indexes)
                record["sequential_active"] = incomplete[0] if incomplete else selected_indexes[0]
            else:
                record.pop("sequential_active", None)
            record["awaiting_file_selection"] = False
            record["selection_prompted"] = False
            record["status"] = "Starting selected files"
        else:
            record["status"] = "Applying file selection"
        save_downloads(self.downloads)
        self._render_downloads()
        if initial_selection:
            QTimer.singleShot(
                100,
                lambda: self._start_torrent_with_selection(record, selected_indexes, sequential),
            )
        else:
            QTimer.singleShot(
                100,
                lambda: self._apply_torrent_file_selection(record, selected_indexes, sequential),
            )

    def _remove_torrent_task(self, record: dict[str, Any]) -> None:
        old_gids = list(dict.fromkeys([str(record.get("gid", "")), *(record.get("child_gids") or [])]))
        for gid in reversed(old_gids):
            if gid:
                try:
                    self.aria2.remove(gid)
                except Aria2Error:
                    pass

    def _start_torrent_with_selection(
        self,
        record: dict[str, Any],
        selected_indexes: list[int],
        sequential: bool = False,
        active_index: int | None = None,
    ) -> None:
        # Replace the metadata-only probe with a torrent task limited to the chosen files.
        selected_indexes = list(dict.fromkeys(int(index) for index in selected_indexes))
        incomplete_indexes = _incomplete_torrent_indexes(record, selected_indexes)
        current_index = active_index
        if sequential:
            current_index = current_index or (incomplete_indexes[0] if incomplete_indexes else selected_indexes[0])
            task_indexes = [current_index]
        else:
            task_indexes = selected_indexes
        metadata_file = _saved_torrent_path(record, {})
        selected = set(selected_indexes)
        logging.info(
            "Starting selected torrent files gid=%s metadata=%s indexes=%s task_indexes=%s sequential=%s",
            record.get("gid"), metadata_file, selected_indexes, task_indexes, sequential,
        )
        record["selected_files"] = selected_indexes
        record["sequential_download"] = sequential
        record["awaiting_file_selection"] = False
        record["selection_prompted"] = False
        # If Aria2 rejects the replacement task, keep the error visible instead
        # of prompting for metadata again on the next status refresh.
        record["torrent_restore_attempted"] = True
        for file in record.get("torrent_files", []):
            file["selected"] = int(file.get("index", 0) or 0) in selected
        record["status"] = "Starting selected files"
        save_downloads(self.downloads)
        self._remove_torrent_task(record)
        try:
            if metadata_file and os.path.isfile(metadata_file):
                new_gid = self.aria2.add_torrent_file(
                    metadata_file,
                    str(record.get("directory", self.settings["download_directory"])),
                    task_indexes,
                    remove_unselected=not sequential,
                )
            elif record.get("torrent_file"):
                new_gid = self.aria2.add(
                    str(record.get("url", "")),
                    str(record.get("directory", self.settings["download_directory"])),
                    selected_files=task_indexes,
                    remove_unselected=not sequential,
                )
            else:
                raise Aria2Error("Saved torrent metadata is missing; remove this torrent and add it again")
        except Exception as exc:
            logging.exception("Could not start selected torrent files")
            record["status"] = "Could not start selected files"
            record["error_message"] = str(exc)
            save_downloads(self.downloads)
            self._render_downloads()
            QMessageBox.warning(self, "Could not apply file selection", str(exc))
            return
        record.pop("torrent_restore_attempted", None)
        record.pop("torrent_selection_recovery_attempted", None)
        record["torrent_payload_started"] = True
        record.pop("error_message", None)
        logging.info("Selected torrent task created old_gid=%s new_gid=%s", record.get("gid"), new_gid)
        record["gid"] = new_gid
        record["child_gids"] = []
        record["status"] = "Waiting"
        record["selected_files"] = selected_indexes
        record["sequential_download"] = sequential
        record["unselected_cleanup_configured"] = not sequential
        if sequential:
            record["sequential_active"] = current_index
        else:
            record.pop("sequential_active", None)
        record.pop("torrent_restore_attempted", None)
        selected = set(selected_indexes)
        for file in record.get("torrent_files", []):
            file["selected"] = int(file.get("index", 0) or 0) in selected
        record["awaiting_file_selection"] = False
        record["selection_prompted"] = False
        save_downloads(self.downloads)
        self._render_downloads()
        self.statusBar().showMessage("Torrent started with selected files", 5000)

    def _apply_torrent_file_selection(
        self,
        record: dict[str, Any],
        selected_indexes: list[int],
        sequential: bool = False,
    ) -> None:
        selected_indexes = list(dict.fromkeys(int(index) for index in selected_indexes))
        incomplete_indexes = _incomplete_torrent_indexes(record, selected_indexes)
        task_indexes = [incomplete_indexes[0]] if sequential and incomplete_indexes else selected_indexes
        torrent_gid = str(record.get("torrent_gid", ""))
        if not torrent_gid:
            gids = list(dict.fromkeys([str(record.get("gid", "")), *(record.get("child_gids") or [])]))
            for gid in gids:
                status = self.aria2.tell(gid) if gid else None
                if status and status.get("bittorrent"):
                    torrent_gid = str(status.get("gid", gid))
                    record["torrent_gid"] = torrent_gid
                    break
        if not torrent_gid:
            QMessageBox.warning(self, "Torrent task unavailable", "Could not find the active Aria2 torrent task.")
            return
        torrent_status = self.aria2.tell(torrent_gid)
        if not torrent_status or str(torrent_status.get("status", "")).lower() in {"complete", "error", "removed"}:
            self._start_torrent_with_selection(record, selected_indexes, sequential)
            return
        try:
            self.aria2.remove_unselected_files_on_complete(torrent_gid, not sequential)
            self.aria2.select_files(torrent_gid, task_indexes)
        except Aria2Error as exc:
            QMessageBox.warning(self, "Could not apply file selection", str(exc))
            return
        selected = set(selected_indexes)
        for file in record.get("torrent_files", []):
            file["selected"] = int(file.get("index", 0) or 0) in selected
        record["selected_files"] = selected_indexes
        record["sequential_download"] = sequential
        record["unselected_cleanup_configured"] = not sequential
        if sequential and task_indexes:
            record["sequential_active"] = task_indexes[0]
        else:
            record.pop("sequential_active", None)
        record["status"] = "Applying file selection"
        save_downloads(self.downloads)
        self._render_downloads()
        self.statusBar().showMessage("Torrent file selection updated", 5000)
