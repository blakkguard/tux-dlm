#!/usr/bin/python3
"""Firefox native messaging host that opens tux-dlm for browser downloads."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request


APP_URL = "http://127.0.0.1:56900/"
MAX_MESSAGE_SIZE = 1024 * 1024


def read_message() -> dict | None:
    header = sys.stdin.buffer.read(4)
    if len(header) != 4:
        return None
    length = struct.unpack("<I", header)[0]
    if length > MAX_MESSAGE_SIZE:
        return None
    body = sys.stdin.buffer.read(length)
    if len(body) != length:
        return None
    message = json.loads(body.decode("utf-8"))
    return message if isinstance(message, dict) else None


def reply(message: dict) -> None:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(body)) + body)
    sys.stdout.buffer.flush()


def send_to_running_app(payload: dict) -> bool:
    request = urllib.request.Request(
        APP_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=1) as response:
            return response.status in (200, 202)
    except (OSError, urllib.error.URLError):
        return False


def start_app(payload: dict) -> bool:
    executable = shutil.which("tux-dlm") or "/usr/bin/tux-dlm"
    try:
        # Start the app without a payload; deliver it only after its bridge is ready.
        process = subprocess.Popen(
            [executable],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=os.environ.copy(),
        )
    except OSError:
        return False

    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if send_to_running_app(payload):
            return True
        # A second instance may exit after finding the primary process; keep
        # waiting for that process's HTTP bridge to become ready.
        process.poll()
        time.sleep(0.2)
    return send_to_running_app(payload)


def save_active_tab_url(url: str) -> None:
    data_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "tux-dlm"
    data_dir.mkdir(parents=True, exist_ok=True)
    destination = data_dir / "active-tab.json"
    temporary = data_dir / f".active-tab-{os.getpid()}.tmp"
    temporary.write_text(json.dumps({"url": url}), encoding="utf-8")
    temporary.replace(destination)


def main() -> int:
    try:
        payload = read_message()
        if not payload or not isinstance(payload.get("url"), str):
            reply({"accepted": False, "error": "Invalid download request"})
            return 1
        if payload.get("type") == "active_tab":
            if not payload["url"].startswith(("http://", "https://")):
                reply({"accepted": False, "error": "Invalid active tab URL"})
                return 1
            save_active_tab_url(payload["url"])
            send_to_running_app(payload)
            reply({"accepted": True})
            return 0
        if not payload["url"].lower().startswith(("http://", "https://", "ftp://", "magnet:")):
            reply({"accepted": False, "error": "Unsupported URL"})
            return 1
        accepted = send_to_running_app(payload) or start_app(payload)
        reply({"accepted": accepted})
        return 0 if accepted else 1
    except Exception:
        reply({"accepted": False, "error": "Could not start tux-dlm"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
