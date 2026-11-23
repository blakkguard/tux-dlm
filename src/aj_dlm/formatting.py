"""Shared display formatting and URL-derived download names."""

from __future__ import annotations

import os
from urllib.parse import parse_qs, urlsplit


def format_bytes(value: int) -> str:
    """Format a byte count using binary units."""
    if value < 1024:
        return f"{value} B"
    amount = float(value)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        amount /= 1024
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
    return f"{value} B"


def format_size(size: int) -> str:
    """Format a file size for compact dialog labels."""
    return format_bytes(size)


def format_duration(seconds: float) -> str:
    """Format an estimated duration as minutes or hours and minutes."""
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def guess_filename(url: str) -> str:
    """Derive a default filename from a URL or magnet display name."""
    parsed = urlsplit(url)
    if parsed.scheme == "magnet":
        return parse_qs(parsed.query).get("dn", ["Torrent download"])[0] or "Torrent download"
    return os.path.basename(parsed.path) or "Download"
