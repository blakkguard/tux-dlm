"""Dialog for entering a direct download URL and destination."""

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)


class AddDownloadDialog(QDialog):
    """Collect a direct download URL, optional filename, and folder."""

    download_requested = pyqtSignal(str, str, str)

    def __init__(self, download_dir: str, url: str = "", filename: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add download")
        self.setMinimumWidth(520)
        self.url = QLineEdit(url)
        self.url.setPlaceholderText("https://example.com/file.zip or magnet:…")
        self.filename = QLineEdit(filename)
        self.directory = QLineEdit(download_dir)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.directory, 1)
        folder_row.addWidget(browse)
        form = QFormLayout()
        form.addRow("URL", self.url)
        form.addRow("Save as", self.filename)
        form.addRow("Folder", folder_row)
        self.error = QLabel()
        self.error.setStyleSheet("color: #c01c28")
        self.add_button = QPushButton("Download")
        self.add_button.setDefault(True)
        self.add_button.clicked.connect(self._accept_if_valid)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.add_button)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addLayout(buttons)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose download folder", self.directory.text())
        if path:
            self.directory.setText(path)

    def _accept_if_valid(self) -> None:
        if not self.url.text().strip():
            self.error.setText("Enter a download URL.")
            return
        if not self.directory.text().strip():
            self.error.setText("Choose a download folder.")
            return
        self.error.clear()
        self.add_button.setEnabled(False)
        self.add_button.setText("Adding…")
        self.download_requested.emit(
            self.url.text().strip(),
            self.filename.text().strip(),
            self.directory.text().strip(),
        )

    def show_submission_error(self, message: str) -> None:
        """Show why submission failed and let the user retry in this dialog."""
        self.error.setText(message)
        self.add_button.setText("Download")
        self.add_button.setEnabled(True)

    def values(self) -> tuple[str, str, str]:
        return self.url.text().strip(), self.filename.text().strip(), self.directory.text().strip()
