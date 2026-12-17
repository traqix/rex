"""Public compatibility facade for service worker supervision."""

from .manager_common import (
    IGNORED_PARTS,
    MAX_PROGRESS_STEPS,
    WATCHED_SUFFIXES,
    ReloadResult,
    WorkerCancelled,
    WorkerError,
    WorkerProcess,
    WorkerTimeout,
    scan_paths,
)
from .pool import WorkerPool
from .supervisor import WorkerManager
from .watcher import Watcher, reload_when_idle

__all__ = [
    "IGNORED_PARTS", "MAX_PROGRESS_STEPS", "WATCHED_SUFFIXES",
    "ReloadResult", "Watcher", "WorkerCancelled", "WorkerError",
    "WorkerManager", "WorkerPool", "WorkerProcess", "WorkerTimeout",
    "reload_when_idle", "scan_paths",
]
