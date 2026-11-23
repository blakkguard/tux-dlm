"""Main-window behavior grouped by responsibility."""

from .download_actions import DownloadActionsMixin
from .download_lifecycle import DownloadLifecycleMixin
from .download_status import DownloadStatusMixin
from .torrent_actions import TorrentActionsMixin

__all__ = [
    "DownloadActionsMixin",
    "DownloadLifecycleMixin",
    "DownloadStatusMixin",
    "TorrentActionsMixin",
]
