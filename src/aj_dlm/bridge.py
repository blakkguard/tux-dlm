"""Loopback HTTP bridge used by the Firefox extension."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger(__name__)


class DownloadBridge(QObject):
    """Accept Firefox handoff requests only from the local machine."""

    download_requested = pyqtSignal(dict)
    active_tab_changed = pyqtSignal(str)

    def __init__(self, port: int = 56900, parent: QObject | None = None):
        super().__init__(parent)
        self.port = port
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        """Serve health checks and download requests on the loopback interface."""
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def _cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self) -> None:
                body = json.dumps({"app": "tux-dlm", "online": True}).encode()
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 1024 * 1024)
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(payload, dict):
                        raise ValueError("Invalid URL")
                    url = str(payload.get("url", ""))
                    if payload.get("type") == "active_tab":
                        if not url.startswith(("http://", "https://")):
                            raise ValueError("Invalid active tab URL")
                        bridge.active_tab_changed.emit(url)
                    elif url.startswith(("http://", "https://", "ftp://", "magnet:")):
                        bridge.download_requested.emit(payload)
                    else:
                        raise ValueError("Invalid URL")
                    body = b'{"accepted":true}'
                    status = 202
                except Exception as exc:
                    logger.info("Rejected extension request: %s", exc)
                    body = b'{"accepted":false}'
                    status = 400
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name="tux-dlm-extension-bridge")
        self.thread.start()

    def stop(self) -> None:
        """Stop the HTTP server and release its local port."""
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
