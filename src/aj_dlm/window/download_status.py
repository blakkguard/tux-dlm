"""Aria2 status reconciliation, completion notices, and table rendering."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from typing import Any

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QApplication, QProgressBar, QTableWidgetItem

from ..aria2 import Aria2Error
from ..config import save_downloads
from ..formatting import format_bytes as _format_bytes, format_duration as _format_duration
from ..torrent_files import (
    _saved_torrent_path, _torrent_control_paths,
    _unselected_incomplete_torrent_paths,
)
from ..torrent_metadata import read_torrent_files


class DownloadStatusMixin:
    """Reconcile engine state with saved records and visible table rows."""

    def _find_download(self, key: str) -> dict[str, Any] | None:
        return next((item for item in self.downloads if item.get("gid") == key), None)

    def _refresh_statuses(self) -> None:
        changed = False
        for record in self.downloads:
            if record.get("kind") != "aria2":
                continue
            previous_status = str(record.get("status", ""))
            url = str(record.get("url", ""))
            record.setdefault(
                "torrent",
                url.lower().startswith("magnet:") or url.split("?", 1)[0].lower().endswith(".torrent"),
            )
            parent_status = self.aria2.tell(str(record.get("gid", "")))
            if record.get("status") == "Could not start selected files" and record.get("error_message"):
                continue
            if not parent_status:
                if (
                    record.get("torrent")
                    and record.get("selected_files")
                    and not record.get("torrent_restore_attempted")
                    and str(record.get("status", "")).lower() != "complete"
                ):
                    record["torrent_restore_attempted"] = True
                    metadata_file = _saved_torrent_path(record, {})
                    try:
                        if metadata_file and os.path.isfile(metadata_file):
                            new_gid = self.aria2.add_torrent_file(
                                metadata_file,
                                str(record.get("directory", self.settings["download_directory"])),
                                [int(index) for index in record.get("selected_files", [])],
                                remove_unselected=not bool(record.get("sequential_download")),
                            )
                        elif record.get("torrent_file"):
                            new_gid = self.aria2.add(
                                str(record.get("url", "")),
                                str(record.get("directory", self.settings["download_directory"])),
                                selected_files=[int(index) for index in record.get("selected_files", [])],
                                remove_unselected=not bool(record.get("sequential_download")),
                            )
                        else:
                            raise Aria2Error("Saved torrent metadata is missing; remove this torrent and add it again")
                        record["torrent_payload_started"] = True
                        record["gid"] = new_gid
                        record["child_gids"] = []
                        if str(record.get("status", "")).lower() == "paused":
                            self.aria2.pause(new_gid)
                        else:
                            record["status"] = "Waiting"
                        changed = True
                    except (Aria2Error, OSError) as exc:
                        record["status"] = "Could not restore torrent"
                        record["error_message"] = str(exc)
                        changed = True
                    continue
                if record.get("awaiting_file_selection"):
                    metadata_file = _saved_torrent_path(record, {})
                    if metadata_file and os.path.isfile(metadata_file):
                        try:
                            parsed_name, parsed_files = read_torrent_files(metadata_file)
                            if parsed_name:
                                record["filename"] = parsed_name
                                record["torrent_root_name"] = parsed_name
                            record["torrent_files"] = parsed_files
                            record["torrent_metadata_ready"] = True
                            record["status"] = "Choose files"
                            if not record.get("selection_prompted"):
                                record["selection_prompted"] = True
                                QTimer.singleShot(0, lambda item=record: self._prompt_torrent_selection(item))
                        except (OSError, ValueError, TypeError):
                            record["status"] = "Could not read saved torrent metadata"
                    else:
                        record["status"] = "Saved torrent metadata file not found"
                    changed = True
                continue
            child_gids = parent_status.get("followedBy") or record.get("child_gids") or []
            record["child_gids"] = [str(gid) for gid in child_gids]
            child_statuses = [
                child for gid in record["child_gids"]
                if (child := self.aria2.tell(gid)) is not None
            ]
            torrent_status = next(
                (status for status in [parent_status, *child_statuses] if status.get("bittorrent")),
                None,
            )
            parent_files = parent_status.get("files", [])
            metadata_probe_complete = (
                record.get("torrent")
                and record.get("selected_files")
                and not record.get("awaiting_file_selection")
                and not record.get("torrent_payload_started")
                and not record.get("torrent_selection_recovery_attempted")
                and str(parent_status.get("status", "")).lower() == "complete"
                and not child_statuses
                and parent_files
                and all(
                    os.path.basename(str(file.get("path", ""))).lower().startswith("[metadata]")
                    for file in parent_files
                )
            )
            if metadata_probe_complete:
                logging.info(
                    "Replacing metadata-only torrent gid=%s selected=%s sequential=%s",
                    record.get("gid"), record.get("selected_files"), record.get("sequential_download"),
                )
                record["torrent_selection_recovery_attempted"] = True
                record["status"] = "Restarting selected torrent files"
                save_downloads(self.downloads)
                try:
                    selected = [int(index) for index in record.get("selected_files", [])]
                    active_index = record.get("sequential_active") if record.get("sequential_download") else None
                    logging.info(
                        "Metadata recovery handoff ready gid=%s indexes=%s sequential=%s",
                        record.get("gid"), selected, record.get("sequential_download"),
                    )
                    self._start_torrent_with_selection(
                        record, selected, bool(record.get("sequential_download")),
                        active_index=active_index,
                    )
                except Exception as exc:
                    logging.exception("Metadata recovery handoff failed before starting payload")
                    record["status"] = "Could not start selected files"
                    record["error_message"] = str(exc)
                    save_downloads(self.downloads)
                    self._render_downloads()
                changed = True
                continue
            if torrent_status:
                record["torrent_gid"] = str(torrent_status.get("gid", record.get("gid", "")))
                remove_unselected = not bool(record.get("sequential_download"))
                if record.get("unselected_cleanup_configured") != remove_unselected:
                    try:
                        self.aria2.remove_unselected_files_on_complete(
                            str(torrent_status.get("gid", "")), remove_unselected,
                        )
                        record["unselected_cleanup_configured"] = remove_unselected
                        changed = True
                    except Aria2Error:
                        pass
                # Aria2 writes a root .aria2 snapshot when a live file-selection
                # change internally restarts a torrent. The payload can be
                # rechecked from the private metainfo cache if the app restarts.
                self._delete_download_files(_torrent_control_paths(record, self.aria2))
            if (
                record.get("torrent_file")
                and str(parent_status.get("status", "")).lower() == "complete"
                and not child_statuses
            ):
                waiting_for = time.time() - float(record.get("date_added", time.time()))
                record["status"] = "Reading torrent metadata" if waiting_for < 15 else "Torrent task unavailable"
                record["size"] = "Torrent metadata"
                record["progress"] = "—"
                record["files_display"] = "—"
                record["speed"] = "—"
                record["eta"] = "—"
                record["files_tooltip"] = "Waiting for Aria2 to report the torrent's files."
                changed = True
                continue
            statuses = child_statuses or [parent_status]
            total = sum(int(status.get("totalLength", 0) or 0) for status in statuses)
            completed = sum(int(status.get("completedLength", 0) or 0) for status in statuses)
            speed = sum(int(status.get("downloadSpeed", 0) or 0) for status in statuses)

            states = {str(status.get("status", "unknown")).lower() for status in statuses}
            error_messages = [
                str(status.get("errorMessage", ""))
                for status in statuses
                if str(status.get("status", "")).lower() == "error" and status.get("errorMessage")
            ]
            if error_messages:
                record["error_message"] = "\n".join(error_messages)
            else:
                record.pop("error_message", None)
            if "active" in states:
                display_status = "Downloading"
            elif "waiting" in states:
                display_status = "Waiting"
            elif "paused" in states:
                display_status = "Paused"
            elif "error" in states:
                display_status = "Error"
            elif states and states <= {"complete", "removed"}:
                display_status = "Complete"
            else:
                display_status = str(parent_status.get("status", "Unknown")).capitalize()
            record["status"] = display_status

            info = (parent_status.get("bittorrent") or {}).get("info") or {}
            for child in child_statuses:
                info = info or ((child.get("bittorrent") or {}).get("info") or {})
            torrent_name = info.get("name")
            if torrent_name and not str(torrent_name).lower().startswith("[metadata]"):
                record["filename"] = str(torrent_name)
                record["torrent_root_name"] = str(torrent_name)

            files = [file for status in statuses for file in status.get("files", [])]
            metadata_file = ""
            metadata_error = ""
            if record.get("torrent"):
                file_by_index = {}
                for status in [parent_status, *child_statuses]:
                    for file in status.get("files", []):
                        index = int(file.get("index", 0) or 0)
                        if index:
                            previous = file_by_index.get(index, {})
                            file_by_index[index] = {**previous, **file}
                real_files = [
                    file for file in file_by_index.values()
                    if not os.path.basename(str(file.get("path", ""))).lower().startswith("[metadata]")
                ]
                if record.get("awaiting_file_selection") and not real_files:
                    cached_files = record.get("torrent_files", []) if record.get("torrent_metadata_ready") else []
                    if cached_files:
                        real_files = cached_files
                    else:
                        metadata_file = _saved_torrent_path(record, parent_status)
                        if metadata_file and os.path.isfile(metadata_file):
                            try:
                                parsed_name, parsed_files = read_torrent_files(metadata_file)
                                if parsed_name:
                                    record["filename"] = parsed_name
                                    record["torrent_root_name"] = parsed_name
                                real_files = parsed_files
                            except (OSError, ValueError, TypeError):
                                metadata_error = "Could not read saved torrent metadata"
                metadata_ready = bool(real_files)
                if metadata_ready:
                    record["torrent_files"] = sorted(real_files, key=lambda file: int(file.get("index", 0)))
                    record["torrent_metadata_ready"] = True
                    files = record["torrent_files"]
                    if record.get("sequential_download"):
                        requested = set(int(index) for index in record.get("selected_files", []))
                        for file in record["torrent_files"]:
                            file["selected"] = int(file.get("index", 0) or 0) in requested
                elif record.get("awaiting_file_selection"):
                    record.pop("torrent_files", None)
                    record["torrent_metadata_ready"] = False
            if (
                record.get("awaiting_file_selection")
                and record.get("selected_files")
                and record.get("torrent_metadata_ready")
            ):
                # A previously accepted chooser can leave a persisted row with
                # selected indexes but the old awaiting flag. Treat those indexes
                # as the user's committed choice and start them from cached metadata.
                selected = [int(index) for index in record.get("selected_files", [])]
                sequential = bool(record.get("sequential_download"))
                active_index = record.get("sequential_active") if sequential else None
                record["awaiting_file_selection"] = False
                record["selection_prompted"] = False
                record.pop("torrent_selection_recovery_attempted", None)
                record["status"] = "Starting selected files"
                self._start_torrent_with_selection(
                    record, selected, sequential, active_index=active_index,
                )
                changed = True
                continue
            if record.get("awaiting_file_selection") and record.get("torrent_metadata_ready"):
                record["status"] = "Choose files"
                if not record.get("selection_prompted"):
                    record["selection_prompted"] = True
                    QTimer.singleShot(0, lambda item=record: self._prompt_torrent_selection(item))
                changed = True
                continue
            if record.get("awaiting_file_selection"):
                parent_state = str(parent_status.get("status", "")).lower()
                if parent_state == "error":
                    record["status"] = "Torrent metadata unavailable"
                elif metadata_error:
                    record["status"] = metadata_error
                elif parent_state == "complete" and (not metadata_file or not os.path.isfile(metadata_file)):
                    record["status"] = "Saved torrent metadata file not found"
                elif parent_state == "complete":
                    record["status"] = "Reading saved torrent metadata"
                else:
                    record["status"] = "Fetching torrent metadata"
                changed = True
                continue
            file_paths = [file.get("path") for file in files if file.get("path")]
            if record.get("torrent") and files:
                if record.get("sequential_download"):
                    selected_indexes = set(int(index) for index in record.get("selected_files", []))
                    selected_file_data = [
                        file for file in record.get("torrent_files", [])
                        if int(file.get("index", 0) or 0) in selected_indexes
                        and int(file.get("length", 0) or 0) > 0
                    ]
                    if selected_file_data:
                        total = sum(int(file.get("length", 0) or 0) for file in selected_file_data)
                        completed = sum(min(
                            int(file.get("completedLength", 0) or 0),
                            int(file.get("length", 0) or 0),
                        ) for file in selected_file_data)
                display_files = record.get("torrent_files", []) if record.get("sequential_download") else files
                sized_files = [
                    file for file in display_files
                    if int(file.get("length", 0) or 0) > 0
                    and str(file.get("selected", "true")).lower() not in {"false", "0"}
                ]
                completed_files = sum(
                    int(file.get("completedLength", 0) or 0) >= int(file.get("length", 0) or 0)
                    for file in sized_files
                )
                record["files_display"] = f"{completed_files}/{len(sized_files)}" if sized_files else "—"
                record["files_tooltip"] = "\n".join(
                    (
                        f"✓ {os.path.basename(file.get('path', 'Torrent file'))} — "
                        f"{(int(file.get('completedLength', 0) or 0) * 100 / int(file.get('length', 1) or 1)):.0f}% complete"
                    )
                    if str(file.get("selected", "true")).lower() not in {"false", "0"}
                    else (
                        f"○ {os.path.basename(file.get('path', 'Torrent file'))} — Not selected"
                        + (
                            f"; { _format_bytes(int(file.get('completedLength', 0) or 0)) } shared"
                            if int(file.get("completedLength", 0) or 0) > 0 else ""
                        )
                    )
                    for file in [file for file in display_files if int(file.get("length", 0) or 0) > 0][:150]
                )
                if record.get("torrent") and total > 0 and completed >= total:
                    display_status = "Complete"
                    record["status"] = display_status
                elif display_status == "Downloading" and sized_files:
                    display_status = f"Downloading ({completed_files}/{len(sized_files)} files)"
                    record["status"] = display_status
                if record.get("sequential_download"):
                    selected_indexes = [int(index) for index in record.get("selected_files", [])]
                    selected_files_data = {
                        int(file.get("index", 0) or 0): file
                        for file in record.get("torrent_files", [])
                    }
                    completed_indexes = {
                        index for index in selected_indexes
                        if index in selected_files_data
                        and int(selected_files_data[index].get("length", 0) or 0) > 0
                        and int(selected_files_data[index].get("completedLength", 0) or 0)
                        >= int(selected_files_data[index].get("length", 0) or 0)
                    }
                    unfinished = [index for index in selected_indexes if index not in completed_indexes]
                    if not unfinished:
                        record["status"] = "Complete"
                        self._delete_download_files(_unselected_incomplete_torrent_paths(record))
                    elif record.get("sequential_active") in completed_indexes:
                        next_index = unfinished[0]
                        next_status = str(torrent_status.get("status", "")).lower() if torrent_status else ""
                        if next_status in {"complete", "error", "removed"}:
                            self._start_torrent_with_selection(
                                record, selected_indexes, sequential=True, active_index=next_index,
                            )
                        else:
                            try:
                                self.aria2.select_files(str(record.get("torrent_gid", "")), [next_index])
                                record["sequential_active"] = next_index
                                record["status"] = (
                                    f"Downloading file {selected_indexes.index(next_index) + 1} of "
                                    f"{len(selected_indexes)}"
                                )
                                changed = True
                                save_downloads(self.downloads)
                            except Aria2Error as exc:
                                record["status"] = "Could not advance sequential download"
                                record["error_message"] = str(exc)
                    elif record.get("sequential_active") in selected_indexes:
                        active_position = selected_indexes.index(record["sequential_active"]) + 1
                        record["status"] = f"Downloading file {active_position} of {len(selected_indexes)}"
            elif record.get("torrent"):
                record["files_display"] = "—"
            if record.get("torrent") and file_paths:
                try:
                    record["path"] = os.path.commonpath(file_paths)
                    if os.path.isfile(record["path"]):
                        record["path"] = os.path.dirname(record["path"])
                except ValueError:
                    pass
            elif file_paths and not record.get("torrent"):
                record["path"] = file_paths[0]
                record["filename"] = os.path.basename(record["path"]) or record.get("filename", "")

            record["size"] = _format_bytes(total)
            record["progress"] = f"{completed * 100 / total:.1f}%" if total else "—"
            record["speed"] = f"{_format_bytes(speed)}/s" if speed else "—"
            remaining = (total - completed) / speed if speed and total else 0
            record["eta"] = _format_duration(remaining) if remaining else "—"
            if record.get("status", "").lower() == "complete" and previous_status.lower() != "complete":
                self._notify_completed(record)
            changed = True
        if changed:
            self._render_downloads()
            save_downloads(self.downloads)

    def _notify_completed(self, record: dict[str, Any]) -> None:
        if not self.settings.get("completion_notifications", True):
            return
        filename = str(record.get("filename") or "Download")
        notifier = shutil.which("notify-send")
        if notifier:
            try:
                subprocess.Popen(
                    [notifier, "--app-name=Tuxedo Download Manager", "--expire-time=10000", "Download complete", filename],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except OSError:
                pass
        self.statusBar().showMessage(f"Download complete: {filename}", 10000)
        QApplication.alert(self, 10000)

    def _render_downloads(self) -> None:
        self.table.setRowCount(len(self.downloads))
        for r, record in enumerate(self.downloads):
            status = record.get("status", "Waiting")
            progress = record.get("progress", "—")
            values = (
                record.get("filename", "Download"), record.get("size", "Unknown"),
                record.get("files_display", "—"), record.get("speed", "—"), record.get("eta", "—"), status,
                time.strftime("%Y-%m-%d %H:%M", time.localtime(record.get("date_added", time.time()))),
                record.get("path", ""),
            )
            for c, value in enumerate(values):
                column = c if c < 2 else c + 1
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record.get("gid"))
                    tooltip = str(record.get("url", ""))
                    if record.get("files_tooltip"):
                        tooltip += "\n\nFiles:\n" + record["files_tooltip"]
                    if record.get("error_message"):
                        tooltip += "\n\nAria2 error:\n" + str(record["error_message"])
                    item.setToolTip(tooltip)
                elif column == 6 and record.get("error_message"):
                    item.setToolTip(str(record["error_message"]))
                self.table.setItem(r, column, item)

            progress_bar = QProgressBar(self.table)
            progress_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            progress_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            progress_bar.setTextVisible(True)
            progress_bar.setRange(0, 100)
            if str(status).lower() == "complete":
                percent = 100.0
            else:
                try:
                    percent = float(str(progress).strip().removesuffix("%"))
                except ValueError:
                    percent = None
            if percent is None:
                progress_bar.setValue(0)
                progress_bar.setFormat("—")
            else:
                percent = min(100.0, max(0.0, percent))
                progress_bar.setValue(round(percent))
                progress_bar.setFormat(f"{percent:.1f}%")
            self.table.setCellWidget(r, 2, progress_bar)
