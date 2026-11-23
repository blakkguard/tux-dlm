"""Torrent metadata lookup, selection, and sidecar-file cleanup helpers."""

from __future__ import annotations

import base64
import binascii
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .aria2 import Aria2Service
from .torrent_metadata import read_torrent_hashes


def _saved_torrent_path(record: dict[str, Any], status: dict[str, Any]) -> str:
    explicit = str(record.get("torrent_metadata_path", ""))
    if explicit and os.path.isfile(explicit):
        return explicit
    paths = _saved_torrent_paths(record, status)
    return next((path for path in paths if os.path.isfile(path)), paths[0] if paths else "")


def _saved_torrent_paths(record: dict[str, Any], status: dict[str, Any]) -> list[str]:
    explicit = str(record.get("torrent_metadata_path", ""))
    if explicit:
        return [explicit]
    directory = str(record.get("metadata_directory") or record.get("directory") or status.get("dir") or "")
    if not directory:
        return []
    directories = list(dict.fromkeys(filter(None, (
        str(record.get("metadata_directory", "")),
        str(record.get("directory", "")),
        str(status.get("dir", "")),
    ))))
    candidates = [str(status.get("infoHash", ""))]
    for exact_topic in parse_qs(urlsplit(str(record.get("url", ""))).query).get("xt", []):
        topic = exact_topic.lower()
        if topic.startswith("urn:btih:"):
            candidates.append(exact_topic.split(":", 2)[-1])
        elif topic.startswith("urn:btmh:1220"):
            candidates.append(exact_topic.split(":", 2)[-1][4:])
    for candidate in candidates:
        candidate = candidate.strip().lower()
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", candidate):
            info_hash = candidate
        elif re.fullmatch(r"[a-z2-7]{32}", candidate):
            try:
                info_hash = base64.b32decode(candidate.upper()).hex()
            except (ValueError, binascii.Error):
                continue
        else:
            continue
        return [os.path.join(folder, f"{info_hash}.torrent") for folder in directories]
    return []


def _torrent_control_paths(record: dict[str, Any], aria2: Aria2Service) -> list[str]:
    """Return aria2's root-level multi-file torrent resume sidecar paths."""
    gids = list(dict.fromkeys([
        str(record.get("gid", "")),
        str(record.get("torrent_gid", "")),
        *(record.get("child_gids") or []),
    ]))
    paths = set()
    for gid in gids:
        status = aria2.tell(gid) if gid else None
        if not status or not status.get("bittorrent"):
            continue
        name = str(
            ((status.get("bittorrent") or {}).get("info") or {}).get("name")
            or record.get("torrent_root_name")
            or ""
        )
        directory = str(status.get("dir") or record.get("directory", ""))
        if name and directory:
            paths.add(os.path.join(directory, name + ".aria2"))
    fallback_name = str(record.get("torrent_root_name") or record.get("filename") or "")
    fallback_directory = str(record.get("directory", ""))
    if fallback_name and fallback_directory:
        paths.add(os.path.join(fallback_directory, fallback_name + ".aria2"))
    return sorted(paths)


def _incomplete_torrent_indexes(record: dict[str, Any], indexes: list[int]) -> list[int]:
    """Return selected torrent indexes whose payload is not fully downloaded."""
    files_by_index = {
        int(item.get("index", 0) or 0): item
        for item in record.get("torrent_files", [])
        if int(item.get("index", 0) or 0) > 0
    }
    incomplete = []
    for raw_index in indexes:
        index = int(raw_index)
        item = files_by_index.get(index)
        if item is None:
            # Unknown progress must not cause a selected file to be skipped.
            incomplete.append(index)
            continue
        length = int(item.get("length", 0) or 0)
        completed = int(item.get("completedLength", 0) or 0)
        if length > 0 and completed < length:
            incomplete.append(index)
    return incomplete


def _unselected_incomplete_torrent_paths(record: dict[str, Any]) -> list[str]:
    """Remove sparse fragments for unselected torrent files when the task is removed."""
    directory = os.path.realpath(str(record.get("directory", "")))
    if not directory:
        return []
    paths = set()
    for torrent_file in record.get("torrent_files", []):
        length = int(torrent_file.get("length", 0) or 0)
        completed = int(torrent_file.get("completedLength", 0) or 0)
        selected = str(torrent_file.get("selected", "true")).lower() not in {"false", "0"}
        path = str(torrent_file.get("path", ""))
        if selected or not length or completed >= length or not path:
            continue
        expanded = os.path.expanduser(path)
        if not os.path.isabs(expanded):
            expanded = os.path.join(directory, expanded)
        absolute = os.path.realpath(expanded)
        try:
            if os.path.commonpath((directory, absolute)) == directory:
                paths.update((absolute, absolute + ".aria2"))
        except ValueError:
            continue
    return sorted(paths)


def _matching_torrent_metadata_paths(record: dict[str, Any]) -> list[str]:
    """Find saved metainfo sidecars by matching their info hash to the magnet URI."""
    expected_hashes = set()
    for exact_topic in parse_qs(urlsplit(str(record.get("url", ""))).query).get("xt", []):
        topic = exact_topic.lower()
        if topic.startswith("urn:btih:"):
            candidate = exact_topic.split(":", 2)[-1].strip().lower()
            if re.fullmatch(r"[0-9a-f]{40}", candidate):
                expected_hashes.add(candidate)
            elif re.fullmatch(r"[a-z2-7]{32}", candidate):
                try:
                    expected_hashes.add(base64.b32decode(candidate.upper()).hex())
                except (ValueError, binascii.Error):
                    pass
        elif topic.startswith("urn:btmh:1220"):
            candidate = exact_topic.split(":", 2)[-1][4:].strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", candidate):
                expected_hashes.add(candidate)
    if not expected_hashes:
        return []

    directories = set(filter(None, (
        str(record.get("metadata_directory", "")),
        str(record.get("directory", "")),
    )))
    matches = []
    for directory in directories:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if not entry.is_file(follow_symlinks=False) or not entry.name.lower().endswith(".torrent"):
                        continue
                    try:
                        hashes = read_torrent_hashes(entry.path)
                    except (OSError, ValueError, TypeError):
                        continue
                    if expected_hashes.intersection(hashes):
                        matches.append(entry.path)
        except OSError:
            continue
    return matches


def _remove_saved_torrent_metadata(path: str) -> None:
    """Remove Aria2's temporary metadata sidecar after its file list is cached."""
    for candidate in (path, path + ".aria2") if path else ():
        try:
            os.unlink(candidate)
        except FileNotFoundError:
            pass
        except OSError:
            # Metadata is already cached in the download record; cleanup can retry later.
            pass
