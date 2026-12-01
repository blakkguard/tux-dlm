"""Application entry point."""

from __future__ import annotations

import sys
import json
import os
import logging

from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from .main_window import MainWindow
from .config import DATA_DIR


class InstanceGuard:
    """Forward URI launches to the existing desktop process."""

    KEY = "tux-dlm-instance"

    def __init__(self, app: QApplication):
        self.server = QLocalServer(app)
        socket = QLocalSocket()
        socket.connectToServer(self.KEY)
        if socket.waitForConnected(250):
            self.is_primary = False
            return
        QLocalServer.removeServer(self.KEY)
        self.is_primary = self.server.listen(self.KEY)

    def attach(self, window: MainWindow) -> None:
        if not self.is_primary:
            return

        def accept_connections() -> None:
            while self.server.hasPendingConnections():
                connection = self.server.nextPendingConnection()
                connection.readyRead.connect(lambda sock=connection: self._read_message(sock, window))
                if connection.bytesAvailable():
                    self._read_message(connection, window)

        self.server.newConnection.connect(accept_connections)
        accept_connections()

    @staticmethod
    def _read_message(connection, window: MainWindow) -> None:
        try:
            payload = json.loads(bytes(connection.readAll()).decode("utf-8"))
            for item in payload.get("payloads", []):
                if isinstance(item, dict):
                    window._receive_download(item)
            for url in payload.get("urls", []):
                window._receive_download({"url": url})
        except Exception:
            pass
        finally:
            connection.disconnectFromServer()


def main() -> int:
    """Initialize the desktop app, forward duplicate launches, and run Qt."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=DATA_DIR / "tux-dlm.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    app = QApplication(["tux-dlm"])
    app.setApplicationName("tux-dlm")
    app.setDesktopFileName("tux-dlm")
    app.setApplicationDisplayName("Tuxedo Download Manager")
    app.setOrganizationName("tux-dlm")
    app_icon = QIcon("/usr/share/icons/hicolor/scalable/apps/tux-dlm.svg")
    if app_icon.isNull():
        app_icon = QIcon.fromTheme("tux-dlm")
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    incoming = []
    incoming_payloads = []
    args = iter(sys.argv[1:])
    for arg in args:
        if arg == "--native-payload-file":
            payload_path = next(args, "")
            try:
                with open(payload_path, encoding="utf-8") as stream:
                    payload = json.load(stream)
                if isinstance(payload, dict) and str(payload.get("url", "")).lower().startswith(("http://", "https://", "ftp://", "magnet:")):
                    incoming_payloads.append(payload)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            finally:
                if os.path.basename(payload_path).startswith("tux-dlm-native-"):
                    try:
                        os.unlink(payload_path)
                    except OSError:
                        pass
        elif arg.lower().startswith(("http://", "https://", "ftp://", "magnet:")):
            incoming.append(arg)
    instance = InstanceGuard(app)
    if not instance.is_primary:
        sock = QLocalSocket()
        sock.connectToServer(instance.KEY)
        if sock.waitForConnected(250):
            sock.write(json.dumps({"urls": incoming, "payloads": incoming_payloads}).encode("utf-8"))
            sock.waitForBytesWritten(1000)
            sock.disconnectFromServer()
        return 0
    window = MainWindow(incoming, incoming_payloads)
    instance.attach(window)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
