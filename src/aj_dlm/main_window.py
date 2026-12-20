"""Single-window download list and application coordinator."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
import uuid
from typing import Any

from PyQt6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QPoint, QRect, Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QIcon, QPalette
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QHeaderView, QMainWindow, QMenu, QMessageBox,
    QRubberBand, QStyle, QSystemTrayIcon, QTableWidget, QToolBar,
)

from . import __version__
from .aria2 import Aria2Error, Aria2Service
from .bridge import DownloadBridge
from .config import (
    DATA_DIR, load_active_browser_url, load_downloads, load_settings,
    save_downloads, save_settings,
)
from .torrent_metadata import read_torrent_files
from .window import (
    DownloadActionsMixin, DownloadLifecycleMixin, DownloadStatusMixin, TorrentActionsMixin,
)


class DownloadTable(QTableWidget):
    """Download table with predictable multi-row context-menu selection."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._context_click_point = None
        self._selection_origin = None
        self._selection_base = set()
        self._selecting = False
        self._drag_point = None
        self._rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(50)
        self._drag_scroll_timer.timeout.connect(self._scroll_drag_selection)
        self.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)

    def _scroll_drag_selection(self) -> None:
        if not self._selecting or self._drag_point is None:
            return
        y = self._drag_point.y()
        height = self.viewport().height()
        direction = -1 if y < 20 else 1 if y >= height - 20 else 0
        if direction:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + direction * max(1, self.rowHeight(0) // 3))
            self._update_drag_selection(self._drag_point)

    def _update_drag_selection(self, point: QPoint) -> None:
        origin = self._selection_origin
        if origin is None:
            return
        scroll = self.verticalScrollBar().value()
        start_y = origin.y() - scroll
        band = QRect(QPoint(0, start_y), QPoint(self.viewport().width() - 1, point.y())).normalized()
        self._rubber_band.setGeometry(band.intersected(self.viewport().rect()))
        selection = QItemSelection()
        rows = set(self._selection_base)
        for row in range(self.rowCount()):
            top = self.rowViewportPosition(row)
            if not self.isRowHidden(row) and top <= band.bottom() and top + self.rowHeight(row) > band.top():
                rows.add(row)
        for row in rows:
            selection.select(self.model().index(row, 0), self.model().index(row, self.columnCount() - 1))
        self.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            self._selection_origin = QPoint(point.x(), point.y() + self.verticalScrollBar().value())
            additive = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self._selection_base = {index.row() for index in self.selectionModel().selectedRows()} if additive else set()
            self._selecting = False
        if event.button() == Qt.MouseButton.RightButton:
            point = event.position().toPoint()
            index = self.indexAt(point)
            if index.isValid():
                selected_rows = {row.row() for row in self.selectionModel().selectedRows()}
                if index.row() not in selected_rows:
                    self.clearSelection()
                    self.selectRow(index.row())
                self.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
                self._context_click_point = point
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._selection_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            origin = self._selection_origin - QPoint(0, self.verticalScrollBar().value())
            if self._selecting or (point - origin).manhattanLength() >= QApplication.startDragDistance():
                self._selecting = True
                self._drag_point = point
                if not self._drag_scroll_timer.isActive():
                    self._drag_scroll_timer.start()
                self._rubber_band.show()
                self._update_drag_selection(point)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._selection_origin = None
            if self._selecting:
                self._selecting = False
                self._drag_scroll_timer.stop()
                self._drag_point = None
                self._rubber_band.hide()
                event.accept()
                return
        if event.button() == Qt.MouseButton.RightButton and self._context_click_point is not None:
            point = self._context_click_point
            self._context_click_point = None
            QTimer.singleShot(0, lambda location=point: self.customContextMenuRequested.emit(location))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class MainWindow(
    DownloadLifecycleMixin, DownloadStatusMixin, DownloadActionsMixin, TorrentActionsMixin, QMainWindow,
):
    """Coordinate the download table, application services, and window UI."""

    COLUMNS = ("File name", "Size", "Progress", "Files", "Speed", "Time left", "Status", "Date added", "Location")

    def __init__(self, initial_uris: list[str] | None = None, initial_payloads: list[dict[str, Any]] | None = None):
        super().__init__()
        self.settings = load_settings()
        self.downloads: list[dict[str, Any]] = load_downloads()
        self.active_browser_url = load_active_browser_url()
        self.pending_browser_downloads: list[dict[str, Any]] = []
        self._quit_requested = False
        self._tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.tray_icon: QSystemTrayIcon | None = None
        for record in self.downloads:
            if (
                record.get("torrent")
                and record.get("selected_files")
                and not record.get("torrent_payload_started")
                and str(record.get("status", "")).lower() == "complete"
            ):
                # Older builds could mark the metadata-only probe complete after
                # a failed handoff. Retry the selected payload task on startup.
                record.pop("torrent_selection_recovery_attempted", None)
                record["status"] = "Restarting selected torrent files"
            if record.get("status") == "Restarting selected torrent files":
                record.pop("torrent_selection_recovery_attempted", None)
                record["status"] = "Waiting"
            if record.get("awaiting_file_selection"):
                record["selection_prompted"] = False
            if (
                record.get("status") == "Could not start selected files"
                and "_incomplete_torrent_indexes" in str(record.get("error_message", ""))
            ):
                # Retry selections stranded by builds that referenced a missing helper.
                record.pop("error_message", None)
                record.pop("torrent_selection_recovery_attempted", None)
                record["status"] = "Waiting"
            if record.get("status") in {"Could not restore torrent", "Aria2 unavailable"}:
                record.pop("torrent_restore_attempted", None)
            if record.get("kind") == "media" and record.get("status") not in ("Complete", "Error"):
                record["status"] = "Interrupted"
        self.aria2 = Aria2Service(int(self.settings["aria2_port"]), self)
        self.bridge = DownloadBridge(int(self.settings["extension_port"]), self)
        self._media_workers: dict[str, MediaDownloadWorker] = {}
        self.setWindowTitle("Tuxedo Download Manager")
        self.resize(1120, 650)
        self.setMinimumSize(760, 420)
        self._build_ui()
        self._setup_tray()
        self.pending_download_timer = QTimer(self)
        self.pending_download_timer.setInterval(250)
        self.pending_download_timer.timeout.connect(self._process_pending_browser_downloads)
        self.pending_download_timer.start()
        visible_columns = set(self.settings.get("visible_columns", self.COLUMNS))
        if not visible_columns.intersection(self.COLUMNS):
            visible_columns = set(self.COLUMNS)
        for index, name in enumerate(self.COLUMNS):
            self.table.setColumnHidden(index, name not in visible_columns)
        self._apply_theme()
        self._render_downloads()

        try:
            self.bridge.download_requested.connect(self._on_extension_download)
            self.bridge.active_tab_changed.connect(self._on_active_browser_tab)
            self.aria2.start()
            self.bridge.start()
            self._start_polling()
        except (Aria2Error, OSError) as exc:
            QMessageBox.critical(self, "Could not start download service", str(exc))
            self.statusBar().showMessage("Aria2 is unavailable")

        for uri in initial_uris or []:
            QTimer.singleShot(0, lambda url=uri: self._receive_download({"url": url}))
        for payload in initial_payloads or []:
            QTimer.singleShot(0, lambda item=payload: self._receive_download(item))

    def _build_ui(self) -> None:
        toolbar = QToolBar("Downloads", self)
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)
        add = QAction(QIcon.fromTheme("list-add"), "Add URL", self)
        add.triggered.connect(lambda: self._show_add_dialog())
        toolbar.addAction(add)
        media = QAction(QIcon.fromTheme("applications-multimedia"), "Media downloader", self)
        media.triggered.connect(lambda: self._show_media_dialog(self.active_browser_url))
        toolbar.addAction(media)
        toolbar.addSeparator()
        pause = QAction(QIcon.fromTheme("media-playback-pause"), "Pause", self)
        pause.triggered.connect(lambda: self._pause_selected())
        toolbar.addAction(pause)
        resume = QAction(QIcon.fromTheme("media-playback-start"), "Resume", self)
        resume.triggered.connect(lambda: self._resume_selected())
        toolbar.addAction(resume)
        remove = QAction(QIcon.fromTheme("edit-delete"), "Remove", self)
        remove.triggered.connect(lambda: self._remove_selected())
        toolbar.addAction(remove)
        files_action = QAction(QIcon.fromTheme("view-list-details"), "Torrent files", self)
        files_action.triggered.connect(self._show_torrent_files)
        toolbar.addAction(files_action)

        self.table = DownloadTable(0, len(self.COLUMNS), self)
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 135)
        self.table.setColumnWidth(8, 260)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_column_menu)
        self.table.cellDoubleClicked.connect(lambda row, _column: self._open_download(row))
        self.setCentralWidget(self.table)
        self._build_menus()
        self.statusBar().showMessage("Ready")

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("File")
        add_url = QAction("Add URL…", self)
        add_url.setShortcut("Ctrl+L")
        add_url.triggered.connect(self._show_add_dialog)
        file_menu.addAction(add_url)
        add_torrent = QAction("Add torrent from file…", self)
        add_torrent.triggered.connect(self._add_torrent_from_file)
        file_menu.addAction(add_torrent)
        file_menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self._quit_application)
        file_menu.addAction(quit_action)

        preferences = self.menuBar().addMenu("Preferences")
        theme_menu = preferences.addMenu("Theme")
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        for key, label in (("system", "Follow system"), ("light", "Light"), ("dark", "Dark")):
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(self.settings.get("theme", "system") == key)
            action.triggered.connect(lambda checked, value=key: self._set_theme(value) if checked else None)
            theme_group.addAction(action)
            theme_menu.addAction(action)
        preferences.addSeparator()
        self.confirm_action = QAction("Ask before browser downloads", self)
        self.confirm_action.setCheckable(True)
        self.confirm_action.setChecked(bool(self.settings.get("confirm_browser_downloads", True)))
        self.confirm_action.toggled.connect(self._set_confirm_browser_downloads)
        preferences.addAction(self.confirm_action)
        self.notifications_action = QAction("Notify when downloads finish", self)
        self.notifications_action.setCheckable(True)
        self.notifications_action.setChecked(bool(self.settings.get("completion_notifications", True)))
        self.notifications_action.toggled.connect(self._set_completion_notifications)
        preferences.addAction(self.notifications_action)
        self.close_to_tray_action = QAction("Closing minimizes to tray", self)
        self.close_to_tray_action.setCheckable(True)
        self.close_to_tray_action.setChecked(bool(self.settings.get("close_to_tray", False)))
        self.close_to_tray_action.setEnabled(self._tray_available)
        if not self._tray_available:
            self.close_to_tray_action.setToolTip("A system tray is not available")
        self.close_to_tray_action.toggled.connect(self._set_close_to_tray)
        preferences.addAction(self.close_to_tray_action)
        preferences.addSeparator()
        help_menu = preferences.addMenu("Help")
        logs = QAction("Logs", self)
        logs.triggered.connect(self._open_logs)
        help_menu.addAction(logs)
        about = QAction("About Tuxedo Download Manager", self)
        about.triggered.connect(self._show_about)
        help_menu.addAction(about)

    def _setup_tray(self) -> None:
        if not self._tray_available:
            return
        icon = QApplication.windowIcon()
        if icon.isNull():
            icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray_icon = QSystemTrayIcon(icon, self)
        self.tray_icon.setToolTip("Tuxedo Download Manager")
        QApplication.styleHints().colorSchemeChanged.connect(self._on_system_color_scheme_changed)
        self._update_tray_icon()
        tray_menu = QMenu(self)
        show_action = tray_menu.addAction("Show Tuxedo Download Manager")
        show_action.triggered.connect(self._restore_from_tray)
        tray_menu.addSeparator()
        quit_action = tray_menu.addAction("Quit")
        quit_action.triggered.connect(self._quit_application)
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._tray_activated)
        if self.settings.get("close_to_tray", False):
            self.tray_icon.show()
        else:
            self.tray_icon.hide()

    def _update_tray_icon(self, *_args) -> None:
        if self.tray_icon is None:
            return
        color_scheme = QApplication.styleHints().colorScheme()
        if color_scheme == Qt.ColorScheme.Dark:
            dark_panel = True
        elif color_scheme == Qt.ColorScheme.Light:
            dark_panel = False
        else:
            background = QApplication.palette().color(QPalette.ColorRole.Window)
            dark_panel = background.lightness() < 128
        icon_name = "tux-dlm-tray-dark.svg" if dark_panel else "tux-dlm-tray-light.svg"
        icon_dir = Path("/usr/share/tux-dlm/icons")
        if not icon_dir.is_dir():
            icon_dir = Path(__file__).resolve().parents[2] / "assets"
        icon = QIcon(str(icon_dir / icon_name))
        if not icon.isNull():
            self.tray_icon.setIcon(icon)

    def _on_system_color_scheme_changed(self, *_args) -> None:
        self._update_tray_icon()
        if self.settings.get("theme", "system") == "system":
            self._apply_theme()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_application(self) -> None:
        self._quit_requested = True
        if self.tray_icon is not None:
            self.tray_icon.hide()
        self.close()
        QApplication.quit()

    def _set_close_to_tray(self, enabled: bool) -> None:
        self.settings["close_to_tray"] = enabled
        save_settings(self.settings)
        if self.tray_icon is not None:
            if enabled:
                self._update_tray_icon()
                self.tray_icon.show()
            else:
                self.tray_icon.hide()

    def _add_torrent_from_file(self) -> None:
        torrent_path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Add torrent from file",
            self.settings["download_directory"],
            "Torrent files (*.torrent);;All files (*)",
        )
        if not torrent_path:
            return
        try:
            name, files = read_torrent_files(torrent_path)
            if not files:
                raise ValueError("This torrent does not contain any files.")
            metadata_directory = str(DATA_DIR / "torrent-temp" / uuid.uuid4().hex)
            os.makedirs(metadata_directory, exist_ok=True)
            cached_path = os.path.join(metadata_directory, os.path.basename(torrent_path))
            shutil.copy2(torrent_path, cached_path)
        except (OSError, ValueError, TypeError) as exc:
            if "metadata_directory" in locals():
                shutil.rmtree(metadata_directory, ignore_errors=True)
            QMessageBox.warning(self, "Could not read torrent file", str(exc))
            return
        record = {
            "gid": "",
            "url": torrent_path,
            "filename": name,
            "path": self.settings["download_directory"],
            "directory": self.settings["download_directory"],
            "metadata_directory": metadata_directory,
            "torrent_metadata_path": cached_path,
            "kind": "aria2",
            "status": "Choose files",
            "child_gids": [],
            "torrent": True,
            "torrent_file": False,
            "awaiting_file_selection": True,
            "selection_prompted": True,
            "torrent_metadata_ready": True,
            "torrent_root_name": name,
            "torrent_files": files,
            "date_added": time.time(),
        }
        self.downloads.insert(0, record)
        save_downloads(self.downloads)
        self._render_downloads()
        QTimer.singleShot(0, lambda item=record: self._prompt_torrent_selection(item))

    def _show_column_menu(self, point) -> None:
        header = self.table.horizontalHeader()
        menu = QMenu(self)
        for index, name in enumerate(self.COLUMNS):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(index))
            action.toggled.connect(
                lambda visible, column=index, menu_action=action:
                    self._toggle_column_visible(column, visible, menu_action)
            )
        menu.exec(header.mapToGlobal(point))

    def _toggle_column_visible(self, index: int, visible: bool, action: QAction) -> None:
        if not visible and sum(not self.table.isColumnHidden(column) for column in range(len(self.COLUMNS))) <= 1:
            action.blockSignals(True)
            action.setChecked(True)
            action.blockSignals(False)
            self.statusBar().showMessage("At least one column must remain visible", 3000)
            return
        self._set_column_visible(index, visible)

    def _set_column_visible(self, index: int, visible: bool) -> None:
        self.table.setColumnHidden(index, not visible)
        self.settings["visible_columns"] = [
            name for column, name in enumerate(self.COLUMNS)
            if not self.table.isColumnHidden(column)
        ]
        save_settings(self.settings)

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About Tuxedo Download Manager",
            f"<h3>Tuxedo Download Manager</h3><p>Version {__version__}</p>",
        )

    def _open_logs(self) -> None:
        log_path = DATA_DIR / "tux-dlm.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch(exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path))):
            QMessageBox.warning(self, "Could not open logs", f"Could not open {log_path}")

    def _apply_theme(self) -> None:
        mode = self.settings.get("theme", "system")
        if mode == "system":
            color_scheme = QApplication.styleHints().colorScheme()
            if color_scheme == Qt.ColorScheme.Dark:
                mode = "dark"
            elif color_scheme == Qt.ColorScheme.Light:
                mode = "light"
            else:
                background = QApplication.palette().color(QPalette.ColorRole.Window)
                mode = "dark" if background.lightness() < 128 else "light"
        if mode == "dark":
            QApplication.instance().setStyleSheet("""
                QWidget { background: #202124; color: #e8eaed; }
                QTableWidget { background: #202124; alternate-background-color: #292a2d; gridline-color: #3c4043; color: #e8eaed; selection-color: #ffffff; selection-background-color: #32aee6; }
                QTableWidget::item { color: #e8eaed; }
                QTableWidget::item:selected { color: #ffffff; background-color: #32aee6; }
                QProgressBar { color: #e8eaed; }
                QHeaderView::section { background: #292a2d; padding: 6px; border: 0; }
                QToolBar { spacing: 6px; border: 0; padding: 5px; }
                QLineEdit, QComboBox { background: #292a2d; border: 1px solid #5f6368; padding: 5px; }
                QPushButton { background: #3c4043; border: 1px solid #5f6368; border-radius: 4px; padding: 6px 12px; }
                QPushButton:hover { background: #4b4f52; }
                QMenuBar, QMenu { background: #202124; color: #e8eaed; }
            """)
        elif mode == "light":
            QApplication.instance().setStyleSheet("""
                QWidget { background: #f6f7f8; color: #202124; }
                QTableWidget { background: #ffffff; alternate-background-color: #f1f3f4; gridline-color: #dadce0; color: #202124; selection-color: #ffffff; selection-background-color: #258ab8; }
                QTableWidget::item { color: #202124; }
                QTableWidget::item:selected { color: #ffffff; background-color: #258ab8; }
                QProgressBar { color: #202124; }
                QHeaderView::section { background: #eef0f2; padding: 6px; border: 0; }
                QToolBar { spacing: 6px; border: 0; padding: 5px; }
                QLineEdit, QComboBox { background: white; border: 1px solid #c4c7c5; padding: 5px; }
                QPushButton { background: #f1f3f4; border: 1px solid #c4c7c5; border-radius: 4px; padding: 6px 12px; }
                QPushButton:hover { background: #e8eaed; }
                QMenuBar, QMenu { background: #f6f7f8; color: #202124; }
            """)
        else:
            QApplication.instance().setStyleSheet("")

    def _set_theme(self, value: str) -> None:
        self.settings["theme"] = value
        save_settings(self.settings)
        self._apply_theme()

    def _set_confirm_browser_downloads(self, enabled: bool) -> None:
        self.settings["confirm_browser_downloads"] = enabled
        save_settings(self.settings)

    def _set_completion_notifications(self, enabled: bool) -> None:
        self.settings["completion_notifications"] = enabled
        save_settings(self.settings)

    def _start_polling(self) -> None:
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(900)
        self.poll_timer.timeout.connect(self._refresh_statuses)
        self.poll_timer.start()

    def _open_download(self, row_index: int) -> None:
        if not 0 <= row_index < len(self.downloads):
            return
        path = self.downloads[row_index].get("path", "")
        if path and os.path.isfile(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_download_folder(self) -> None:
        item = self._selected()
        path = str(item.get("path", "")) if item else ""
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ApplicationPaletteChange:
            self._update_tray_icon()
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.windowState() & Qt.WindowState.WindowMinimized
            and self.settings.get("close_to_tray", False)
            and self.tray_icon is not None
        ):
            QTimer.singleShot(0, self.hide)

    def closeEvent(self, event) -> None:
        if (
            self.settings.get("close_to_tray", False)
            and self.tray_icon is not None
            and not self._quit_requested
        ):
            save_settings(self.settings)
            save_downloads(self.downloads)
            event.ignore()
            self.hide()
            return
        save_settings(self.settings)
        save_downloads(self.downloads)
        self.bridge.stop()
        for worker in list(self._media_workers.values()):
            worker.stop()
            worker.wait(2000)
        torrent_controls = [
            path
            for record in self.downloads if record.get("torrent")
            for path in _torrent_control_paths(record, self.aria2)
        ]
        self.aria2.shutdown()
        self._delete_download_files(torrent_controls)
        super().closeEvent(event)
