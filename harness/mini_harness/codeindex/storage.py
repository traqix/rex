"""Index persistence, file scanning, and invalidation operations."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Iterator

from ..symbols import Symbol, index_source, module_name
from ..workspace import IGNORED_NAMES
from .model import FileEntry, INDEX_VERSION, MAX_INDEXED_FILE_BYTES


class IndexStorageMixin:
    def _refresh_locked(self) -> None:
        """Reindexa sÃ³ o que mudou (stat por arquivo; AST sÃ³ nos alterados)."""
        if not self._loaded:
            self._load_cache()
            self._loaded = True

        self.files_parsed = 0
        self.refreshes += 1
        self.directories_scanned = 0
        self.traversal_truncated = False
        vistos: set[str] = set()
        mudou = False
        for relativo in self._invalidated_paths:
            if self._files.pop(relativo, None) is not None:
                mudou = True

        for caminho in self._iter_python_files():
            relativo = caminho.relative_to(self.root).as_posix()

            try:
                stat = caminho.stat()
            except OSError:
                continue

            vistos.add(relativo)
            atual = self._files.get(relativo)

            if (
                atual is not None
                and atual.mtime_ns == stat.st_mtime_ns
                and atual.size == stat.st_size
            ):
                # Arquivo com erro de sintaxe tambÃ©m fica registrado: sÃ³ volta
                # a ser lido quando o conteÃºdo muda (mtime/tamanho), nunca a
                # cada consulta.
                continue

            entrada = self._index_file(caminho, relativo, stat)

            if entrada is not None:
                self._files[relativo] = entrada
                self.files_parsed += 1
                mudou = True

        for relativo in list(self._files):
            if relativo not in vistos:
                del self._files[relativo]
                mudou = True

        if mudou or not self._by_name:
            self._rebuild()

        if mudou:
            self._save_cache()
        self._invalidated_paths.clear()

    def _iter_python_files(self) -> Iterator[Path]:
        """Walk deterministically, pruning ignored folders and stopping at caps."""
        pending = [self.root]
        yielded = 0
        while pending:
            if self.directories_scanned >= self.max_directories:
                self.traversal_truncated = True
                return

            folder = pending.pop()
            self.directories_scanned += 1
            try:
                with os.scandir(folder) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name.lower())
            except OSError:
                continue

            child_directories: list[Path] = []
            for entry_index, entry in enumerate(entries):
                if entry.name in IGNORED_NAMES:
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        child_directories.append(Path(entry.path))
                    elif entry.name.endswith(".py") and entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
                        yielded += 1
                        if yielded >= self.max_files:
                            self.traversal_truncated = bool(
                                entry_index < len(entries) - 1
                                or child_directories
                                or pending
                            )
                            return
                except OSError:
                    continue

            pending.extend(reversed(child_directories))

    def invalidate_path(self, path: str | Path) -> None:
        """Drop one cached file immediately after a workspace write."""
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            relative = candidate.resolve().relative_to(self.root).as_posix()
        except (OSError, ValueError):
            return

        with self._lock:
            self._invalidated_paths.add(relative)
            if relative in self._files:
                del self._files[relative]
                self._rebuild()
                self._save_cache()

    def _index_file(self, caminho: Path, relativo: str, stat) -> FileEntry | None:
        base = {
            "path": relativo,
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
        }

        if stat.st_size > MAX_INDEXED_FILE_BYTES:
            return FileEntry(
                **base,
                error=f"grande demais para indexar ({stat.st_size} bytes)",
            )

        try:
            bruto = caminho.read_bytes()
        except OSError as exc:
            return FileEntry(**base, error=f"nÃ£o foi possÃ­vel ler: {exc}")

        digest = hashlib.blake2b(bruto, digest_size=16).hexdigest()

        try:
            texto = bruto.decode("utf-8")
        except UnicodeDecodeError:
            return FileEntry(**base, digest=digest, error="arquivo nÃ£o Ã© UTF-8")

        symbols, imports, erro, eh_entrada = index_source(relativo, texto)
        modulo, eh_pacote = module_name(relativo)

        return FileEntry(
            **base,
            digest=digest,
            module=modulo,
            is_package=eh_pacote,
            symbols=symbols,
            imports=imports,
            error=erro,
            is_entry=eh_entrada,
        )

    def _rebuild(self) -> None:
        por_nome: dict[str, list[Symbol]] = {}
        por_qualname: dict[str, Symbol] = {}
        modulos: dict[str, str] = {}

        for entrada in self._files.values():
            if entrada.module:
                modulos[entrada.module] = entrada.path

            for simbolo in entrada.symbols:
                por_nome.setdefault(simbolo.name, []).append(simbolo)
                por_qualname.setdefault(simbolo.qualname, simbolo)

        self._by_name = por_nome
        self._by_qualname = por_qualname
        self._modules = modulos

    def _load_cache(self) -> None:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return

        if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
            return

        for relativo, bruto in (data.get("files") or {}).items():
            try:
                self._files[relativo] = FileEntry.from_dict(relativo, bruto)
            except (TypeError, ValueError):
                continue

    def _save_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return

        payload = {
            "version": INDEX_VERSION,
            "files": {
                relativo: entrada.to_dict()
                for relativo, entrada in self._files.items()
            },
        }

        temporario = self.cache_path.with_name(
            f"{self.cache_path.name}.{id(self)}.tmp"
        )

        try:
            temporario.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            temporario.replace(self.cache_path)
        except OSError:
            try:
                temporario.unlink()
            except OSError:
                pass
