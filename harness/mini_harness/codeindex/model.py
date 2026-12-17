"""Persistent data structures and version constants for the source index."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..symbols import Symbol

# 3: passou a indexar atribuições de módulo (`kind="constant"`).
INDEX_VERSION = 3

# Tetos de segurança do indexador.
MAX_INDEXED_FILES = 2_000
MAX_INDEXED_FILE_BYTES = 1_000_000
MAX_INDEX_DIRECTORIES = 10_000


@dataclass
class FileEntry:
    """O que o índice sabe de UM arquivo."""

    path: str
    mtime_ns: int
    size: int
    digest: str = ""
    module: str = ""
    is_package: bool = False
    symbols: list[Symbol] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)
    error: str = ""
    # `if __name__ == "__main__":` no arquivo (entrada executável)
    is_entry: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mtime_ns": self.mtime_ns,
            "size": self.size,
            "digest": self.digest,
            "module": self.module,
            "is_package": self.is_package,
            "symbols": [item.to_dict() for item in self.symbols],
            "imports": self.imports,
            "error": self.error,
            "is_entry": self.is_entry,
        }

    @classmethod
    def from_dict(cls, path: str, data: dict[str, Any]) -> "FileEntry":
        return cls(
            path=path,
            mtime_ns=int(data.get("mtime_ns") or 0),
            size=int(data.get("size") or 0),
            digest=str(data.get("digest") or ""),
            module=str(data.get("module") or ""),
            is_package=bool(data.get("is_package")),
            symbols=[
                Symbol.from_dict(item) for item in (data.get("symbols") or [])
            ],
            imports=dict(data.get("imports") or {}),
            error=str(data.get("error") or ""),
            is_entry=bool(data.get("is_entry")),
        )
