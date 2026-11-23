"""Read a saved BitTorrent metadata file to display its payload file list."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any


MAX_TORRENT_METADATA_SIZE = 64 * 1024 * 1024


def read_torrent_files(path: str | os.PathLike[str]) -> tuple[str, list[dict[str, Any]]]:
    """Return the torrent name and its v1 or v2 payload files."""
    torrent_path = Path(path)
    if torrent_path.stat().st_size > MAX_TORRENT_METADATA_SIZE:
        raise ValueError("Torrent metadata file is unexpectedly large")
    data = torrent_path.read_bytes()
    metadata, position = _decode(data, 0, 0)
    if position != len(data) or not isinstance(metadata, dict):
        raise ValueError("Invalid torrent metadata")
    info = metadata.get(b"info")
    if not isinstance(info, dict):
        raise ValueError("Torrent metadata has no info dictionary")

    name = _text(info.get(b"name.utf-8", info.get(b"name", b"Torrent")))
    files: list[dict[str, Any]] = []
    entries = info.get(b"files")
    if isinstance(entries, list):
        for index, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                continue
            components = entry.get(b"path.utf-8", entry.get(b"path", []))
            if not isinstance(components, list):
                continue
            relative = os.path.join(name, *(_text(part) for part in components))
            files.append(_file(index, relative, entry.get(b"length", 0)))
    else:
        length = info.get(b"length")
        if length is not None:
            files.append(_file(1, name, length))
        else:
            tree = info.get(b"file tree")
            if isinstance(tree, dict):
                _read_v2_tree(tree, [name], files)

    if not files:
        raise ValueError("Torrent metadata contains no files")
    return name, files


def read_torrent_hashes(path: str | os.PathLike[str]) -> tuple[str, str]:
    """Return the v1 SHA-1 and v2 SHA-256 hashes for a torrent's info dictionary."""
    torrent_path = Path(path)
    if torrent_path.stat().st_size > MAX_TORRENT_METADATA_SIZE:
        raise ValueError("Torrent metadata file is unexpectedly large")
    data = torrent_path.read_bytes()
    if len(data) > MAX_TORRENT_METADATA_SIZE:
        raise ValueError("Torrent metadata file is unexpectedly large")
    metadata, position = _decode(data, 0, 0)
    info = metadata.get(b"info") if isinstance(metadata, dict) else None
    if position != len(data) or not isinstance(info, dict):
        raise ValueError("Invalid torrent metadata")
    encoded = _encode(info)
    return hashlib.sha1(encoded).hexdigest(), hashlib.sha256(encoded).hexdigest()


def _encode(value: Any) -> bytes:
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii") + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_encode(item) for item in value) + b"e"
    if isinstance(value, dict):
        return b"d" + b"".join(_encode(key) + _encode(value[key]) for key in sorted(value)) + b"e"
    raise ValueError("Invalid torrent metadata value")


def _decode(data: bytes, position: int, depth: int) -> tuple[Any, int]:
    if depth > 64 or position >= len(data):
        raise ValueError("Invalid torrent metadata structure")
    marker = data[position:position + 1]
    if marker == b"i":
        end = data.find(b"e", position + 1)
        if end < 0:
            raise ValueError("Invalid torrent integer")
        return int(data[position + 1:end]), end + 1
    if marker == b"l":
        result = []
        position += 1
        while position < len(data) and data[position:position + 1] != b"e":
            value, position = _decode(data, position, depth + 1)
            result.append(value)
        if position >= len(data):
            raise ValueError("Invalid torrent list")
        return result, position + 1
    if marker == b"d":
        result = {}
        position += 1
        while position < len(data) and data[position:position + 1] != b"e":
            key, position = _decode(data, position, depth + 1)
            if not isinstance(key, bytes):
                raise ValueError("Invalid torrent dictionary key")
            value, position = _decode(data, position, depth + 1)
            result[key] = value
        if position >= len(data):
            raise ValueError("Invalid torrent dictionary")
        return result, position + 1
    if marker.isdigit():
        colon = data.find(b":", position)
        if colon < 0:
            raise ValueError("Invalid torrent byte string")
        size = int(data[position:colon])
        start = colon + 1
        end = start + size
        if size < 0 or end > len(data):
            raise ValueError("Invalid torrent byte string length")
        return data[start:end], end
    raise ValueError("Invalid torrent metadata token")


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _file(index: int, path: str, length: Any) -> dict[str, Any]:
    return {
        "index": index,
        "path": path,
        "length": max(0, int(length)),
        "completedLength": 0,
        "selected": True,
    }


def _read_v2_tree(node: dict, parents: list[str], output: list[dict[str, Any]]) -> None:
    for component, child in node.items():
        if not isinstance(child, dict):
            continue
        if component == b"":
            if b"length" in child:
                output.append(_file(len(output) + 1, os.path.join(*parents), child[b"length"]))
            continue
        _read_v2_tree(child, [*parents, _text(component)], output)
