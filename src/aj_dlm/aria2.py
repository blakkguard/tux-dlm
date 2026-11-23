"""Local Aria2 process supervision and its small JSON-RPC client."""

from __future__ import annotations

import json
import base64
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal


class Aria2Error(RuntimeError):
    """An Aria2 process or JSON-RPC operation failed."""

    pass


class Aria2Service(QObject):
    """Own the local Aria2 daemon and expose its operations to the UI."""

    error = pyqtSignal(str)

    def __init__(self, port: int = 16800, parent: QObject | None = None):
        super().__init__(parent)
        self.port = int(port)
        self.process: subprocess.Popen | None = None
        self.rpc_url = f"http://127.0.0.1:{self.port}/jsonrpc"
        self.token = ""
        self._log_file = None

    def start(self) -> None:
        """Start Aria2 with a loopback-only RPC endpoint and saved session."""
        if self.process and self.process.poll() is None:
            try:
                self.call("aria2.getVersion")
                return
            except Aria2Error:
                # The child process is alive but its RPC endpoint is not. Replace it.
                self.shutdown()
        binary = shutil.which("aria2c")
        if not binary:
            raise Aria2Error("Aria2 is missing. Install it with: sudo apt install aria2")
        self.token = "tuxdlm-local-rpc"
        data_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "tux-dlm"
        data_dir.mkdir(parents=True, exist_ok=True)
        session = data_dir / "aria2.session"
        session.touch(exist_ok=True)
        self._log_file = open(data_dir / "aria2.log", "ab", buffering=0)
        command = [
            binary,
            "--enable-rpc=true",
            "--rpc-listen-all=false",
            f"--rpc-listen-port={self.port}",
            f"--rpc-secret={self.token}",
            "--rpc-save-upload-metadata=false",
            "--continue=true",
            f"--input-file={session}",
            f"--save-session={session}",
            "--save-session-interval=30",
            "--auto-save-interval=0",
            "--disk-cache=32M",
            "--file-allocation=none",
        ]
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=self._log_file,
            start_new_session=True,
        )
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise Aria2Error("Aria2 exited during startup. Check ~/.local/share/tux-dlm/aria2.log")
            try:
                self.call("aria2.getVersion")
                return
            except (OSError, Aria2Error):
                time.sleep(0.08)
        self.shutdown()
        raise Aria2Error("Aria2 did not start its local RPC service")

    def is_running(self) -> bool:
        """Return whether the managed Aria2 process is still alive."""
        return bool(self.process and self.process.poll() is None)

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        """Call one authenticated JSON-RPC method on the local daemon."""
        payload = {"jsonrpc": "2.0", "id": "tux-dlm", "method": method, "params": [f"token:{self.token}", *(params or [])]}
        request = urllib.request.Request(
            self.rpc_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise Aria2Error(str(exc)) from exc
        if result.get("error"):
            raise Aria2Error(result["error"].get("message", "Aria2 RPC error"))
        return result.get("result")

    def add(
        self,
        url: str,
        directory: str,
        filename: str = "",
        user_agent: str = "",
        cookies: str = "",
        referrer: str = "",
        selected_files: list[int] | None = None,
        metadata_only: bool = False,
        metadata_directory: str = "",
        remove_unselected: bool = True,
    ) -> str:
        """Add a URL or magnet task, optionally limiting it to torrent files."""
        clean = url.strip()
        if not clean.startswith(("http://", "https://", "ftp://", "magnet:")):
            raise Aria2Error("Enter an HTTP, HTTPS, FTP, or magnet link")
        task_directory = metadata_directory if metadata_only and metadata_directory else directory
        os.makedirs(task_directory, exist_ok=True)
        torrent_file_url = clean.split("?", 1)[0].lower().endswith(".torrent")
        options: dict[str, str] = {
            "dir": task_directory,
            "follow-torrent": "mem" if torrent_file_url else "true",
            "continue": "true",
            "file-allocation": "none",
        }
        if selected_files is not None:
            options["select-file"] = ",".join(str(index) for index in selected_files)
            options["bt-remove-unselected-file"] = "true" if remove_unselected else "false"
            if not metadata_only:
                options["bt-save-metadata"] = "false"
                options["bt-load-saved-metadata"] = "false"
                options["check-integrity"] = "true"
        if metadata_only:
            options["bt-metadata-only"] = "true"
            options["bt-save-metadata"] = "true"
        headers = []
        if user_agent:
            headers.append(f"User-Agent: {user_agent}")
        if cookies:
            headers.append(f"Cookie: {cookies}")
        if referrer:
            headers.append(f"Referer: {referrer}")
        if headers:
            options["header"] = headers
        is_torrent = clean.lower().startswith("magnet:") or torrent_file_url
        if filename and not is_torrent:
            options["out"] = os.path.basename(filename)
        gid = self.call("aria2.addUri", [[clean], options])
        if not gid:
            raise Aria2Error("Aria2 did not accept the download")
        return str(gid)

    def add_torrent_file(
        self,
        torrent_path: str,
        directory: str,
        selected_files: list[int],
        remove_unselected: bool = True,
    ) -> str:
        """Add a torrent from Tuxedo Download Manager's private metadata cache."""
        if not selected_files:
            raise Aria2Error("Select at least one torrent file")
        try:
            torrent_data = base64.b64encode(Path(torrent_path).read_bytes()).decode("ascii")
        except OSError as exc:
            raise Aria2Error(f"Could not read cached torrent metadata: {exc}") from exc
        os.makedirs(directory, exist_ok=True)
        options = {
            "dir": directory,
            "select-file": ",".join(str(index) for index in selected_files),
            "file-allocation": "none",
            "bt-remove-unselected-file": "true" if remove_unselected else "false",
            "check-integrity": "true",
            "continue": "true",
        }
        gid = self.call("aria2.addTorrent", [torrent_data, [], options])
        if not gid:
            raise Aria2Error("Aria2 did not accept the torrent metadata")
        return str(gid)

    def pause(self, gid: str) -> None:
        """Pause an active download by its Aria2 task ID."""
        self.call("aria2.pause", [gid])

    def resume(self, gid: str) -> None:
        """Resume a paused download by its Aria2 task ID."""
        self.call("aria2.unpause", [gid])

    def select_files(self, gid: str, indexes: list[int]) -> None:
        """Change the selected torrent payload files without restarting the task."""
        if not indexes:
            raise Aria2Error("Select at least one torrent file")
        self.call("aria2.changeOption", [gid, {
            "select-file": ",".join(str(index) for index in indexes),
        }])

    def remove_unselected_files_on_complete(self, gid: str, enabled: bool = True) -> None:
        """Tell Aria2 whether to discard unselected torrent files at completion."""
        self.call("aria2.changeOption", [gid, {
            "bt-remove-unselected-file": "true" if enabled else "false",
        }])

    def remove(self, gid: str) -> None:
        """Remove a task, including a completed task result when necessary."""
        try:
            self.call("aria2.remove", [gid])
        except Aria2Error:
            self.call("aria2.removeDownloadResult", [gid])

    def tell(self, gid: str) -> dict[str, Any] | None:
        """Return current task details, or ``None`` when Aria2 no longer knows it."""
        try:
            return self.call("aria2.tellStatus", [gid, [
                "gid", "status", "totalLength", "completedLength", "downloadSpeed",
                "uploadSpeed", "connections", "files", "errorCode", "errorMessage",
                "followedBy", "followedFrom", "bittorrent", "infoHash",
            ]])
        except Aria2Error:
            return None

    def shutdown(self) -> None:
        """Save the session and stop Aria2, terminating it if graceful shutdown fails."""
        try:
            if self.process and self.process.poll() is None:
                self.call("aria2.saveSession")
                self.call("aria2.shutdown")
                self.process.wait(timeout=3)
        except Exception:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
        finally:
            self.process = None
            if self._log_file:
                self._log_file.close()
                self._log_file = None
