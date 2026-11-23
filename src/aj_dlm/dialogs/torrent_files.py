"""File selection dialog for torrent payloads."""

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..formatting import format_size as _format_size


class TorrentFilesDialog(QDialog):
    """Let users select torrent payload files and sequential mode."""

    def __init__(
        self,
        files: list[dict],
        parent=None,
        live_selection: bool = False,
        sequential: bool = False,
        progress_provider=None,
        on_accept=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Choose torrent files")
        self.resize(760, 560)
        self.files = files
        self.on_accept = on_accept
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["File", "Size", "Progress"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter files…")
        self.filter.textChanged.connect(self._filter_files)
        self.items: dict[int, QTreeWidgetItem] = {}
        self.progress_bars: dict[int, QProgressBar] = {}
        for file in files:
            index = int(file.get("index", 0) or 0)
            if not index:
                continue
            item = QTreeWidgetItem([
                str(file.get("path", f"File {index}")),
                _format_size(int(file.get("length", 0) or 0)),
                "",
            ])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            selected = str(file.get("selected", "true")).lower() not in {"false", "0"}
            item.setCheckState(0, Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
            item.setData(0, Qt.ItemDataRole.UserRole, index)
            self.tree.addTopLevelItem(item)
            self.items[index] = item
            progress = QProgressBar()
            progress.setRange(0, 1000)
            progress.setTextVisible(True)
            self.tree.setItemWidget(item, 2, progress)
            self.progress_bars[index] = progress
        self.progress_provider = progress_provider
        self.count = QLabel()
        self.tree.itemChanged.connect(lambda *_args: self._update_count())
        select_all = QPushButton("Select all")
        select_all.clicked.connect(lambda: self._set_all(True))
        select_none = QPushButton("Select none")
        select_none.clicked.connect(lambda: self._set_all(False))
        selection_row = QHBoxLayout()
        selection_row.addWidget(select_all)
        selection_row.addWidget(select_none)
        selection_row.addStretch(1)
        selection_row.addWidget(self.count)
        self.sequential = QCheckBox("Download selected files one at a time")
        self.sequential.setChecked(sequential)
        self.sequential.setToolTip("Finish each selected file before starting the next one.")
        self.notice = QLabel(
            "Apply the checked files to this torrent. Existing progress is kept."
            if live_selection else "Choose which files to download."
        )
        apply_button = QPushButton("Apply selection" if live_selection else "Start selected files")
        apply_button.setDefault(True)
        apply_button.clicked.connect(self._accept_if_valid)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(apply_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.notice)
        layout.addWidget(self.filter)
        layout.addLayout(selection_row)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.sequential)
        layout.addLayout(buttons)
        self._update_count()
        self._update_progress(files)
        if progress_provider:
            self.progress_timer = QTimer(self)
            self.progress_timer.setInterval(1000)
            self.progress_timer.timeout.connect(self._refresh_progress)
            self.progress_timer.start()

    def _set_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for item in self.items.values():
            item.setCheckState(0, state)

    def _update_count(self) -> None:
        selected = sum(item.checkState(0) == Qt.CheckState.Checked for item in self.items.values())
        self.count.setText(f"{selected} of {len(self.items)} selected")

    def _filter_files(self, text: str) -> None:
        query = text.casefold().strip()
        for item in self.items.values():
            item.setHidden(bool(query) and query not in item.text(0).casefold())

    def _accept_if_valid(self) -> None:
        selected = self.selected_indexes()
        if not selected:
            self.notice.setText("Select at least one file to continue.")
            return
        on_accept = self.on_accept
        sequential = self.sequential_download()
        self.accept()
        if on_accept:
            QTimer.singleShot(50, lambda: on_accept(selected, sequential))

    def selected_indexes(self) -> list[int]:
        return [index for index, item in self.items.items() if item.checkState(0) == Qt.CheckState.Checked]

    def sequential_download(self) -> bool:
        return self.sequential.isChecked()

    def _refresh_progress(self) -> None:
        if self.progress_provider:
            self._update_progress(self.progress_provider())

    def _update_progress(self, files: list[dict]) -> None:
        for file in files:
            index = int(file.get("index", 0) or 0)
            bar = self.progress_bars.get(index)
            if bar is None:
                continue
            completed = max(0, int(file.get("completedLength", 0) or 0))
            total = max(0, int(file.get("length", 0) or 0))
            percent = min(100.0, completed * 100 / total) if total else 0.0
            selected = str(file.get("selected", "true")).lower() not in {"false", "0"}
            bar.setValue(round(percent * 10))
            if selected:
                bar.setFormat(f"{percent:.1f}%")
                bar.setToolTip(f"{_format_size(completed)} / {_format_size(total)}")
            else:
                bar.setFormat(f"Not selected · {_format_size(completed)} shared" if completed else "Not selected")
                bar.setToolTip(f"{_format_size(completed)} shared; {_format_size(total)} total")

    @staticmethod
    def _downloaded_text(file: dict) -> str:
        completed = int(file.get("completedLength", 0) or 0)
        total = int(file.get("length", 0) or 0)
        selected = str(file.get("selected", "true")).lower() not in {"false", "0"}
        if not selected:
            return "Not selected" + (f" · { _format_size(completed) } shared" if completed else "")
        return f"{_format_size(completed)} / {_format_size(total)}"
