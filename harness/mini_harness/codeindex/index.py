"""Project-wide source index with persistent refresh and symbol lookup."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from ..symbols import (
    Symbol,
)
from .lookup import IndexLookupMixin
from .model import FileEntry, MAX_INDEX_DIRECTORIES, MAX_INDEXED_FILES
from .storage import IndexStorageMixin


class ProjectIndex(IndexStorageMixin, IndexLookupMixin):
    """Ãndice de sÃ­mbolos do workspace, incremental e persistido em disco."""

    def __init__(
        self,
        root: str | Path,
        *,
        cache_path: str | Path | None = None,
        max_files: int = MAX_INDEXED_FILES,
        max_directories: int = MAX_INDEX_DIRECTORIES,
        source_reader: Callable[[str | Path], str] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.cache_path = (
            Path(cache_path)
            if cache_path is not None
            else self.root / ".mini-harness" / "index.json"
        )
        self.max_files = max(1, int(max_files))
        self.max_directories = max(1, int(max_directories))
        self._source_reader = source_reader
        self._lock = threading.RLock()

        self._files: dict[str, FileEntry] = {}
        self._invalidated_paths: set[str] = set()
        self._by_name: dict[str, list[Symbol]] = {}
        self._by_qualname: dict[str, Symbol] = {}
        self._modules: dict[str, str] = {}
        self._loaded = False
        # Quantos arquivos foram realmente reprocessados (AST) no Ãºltimo refresh.
        self.files_parsed = 0
        self.refreshes = 0
        self.directories_scanned = 0
        self.traversal_truncated = False

    def set_source_reader(self, reader: Callable[[str | Path], str]) -> None:
        """Share workspace snapshot caching for symbol-source excerpts."""
        self._source_reader = reader

    def refresh(self) -> None:
        with self._lock:
            self._refresh_locked()
