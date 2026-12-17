"""Índice de símbolos do workspace: busca, resolução de chamadas e referências.

O índice é incremental: cada arquivo só é reprocessado quando muda
(`mtime_ns` + tamanho, com digest blake2b para não cair em gravação rápida de
mesmo tamanho). O resultado fica em `<workspace>/.mini-harness/index.json`,
então reiniciar o serviço/worker não reindexa o projeto inteiro.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from .symbols import (
    EXACT,
    LIKELY,
    SYMBOL_KINDS,
    UNRESOLVED,
    Symbol,
    index_source,
    module_name,
)
from .workspace import IGNORED_NAMES

# Versão do formato do cache: mudou a estrutura dos símbolos? Sobe aqui e o
# cache antigo é descartado (reindexação completa e automática).
INDEX_VERSION = 2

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


class ProjectIndex:
    """Índice de símbolos do workspace, incremental e persistido em disco."""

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
        # Quantos arquivos foram realmente reprocessados (AST) no último refresh.
        self.files_parsed = 0
        self.refreshes = 0
        self.directories_scanned = 0
        self.traversal_truncated = False

    def set_source_reader(self, reader: Callable[[str | Path], str]) -> None:
        """Share workspace snapshot caching for symbol-source excerpts."""
        self._source_reader = reader

    # ------------------------------------------------------------------
    # Construção
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        with self._lock:
            self._refresh_locked()

    def _refresh_locked(self) -> None:
        """Reindexa só o que mudou (stat por arquivo; AST só nos alterados)."""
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
                # Arquivo com erro de sintaxe também fica registrado: só volta
                # a ser lido quando o conteúdo muda (mtime/tamanho), nunca a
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
            return FileEntry(**base, error=f"não foi possível ler: {exc}")

        digest = hashlib.blake2b(bruto, digest_size=16).hexdigest()

        try:
            texto = bruto.decode("utf-8")
        except UnicodeDecodeError:
            return FileEntry(**base, digest=digest, error="arquivo não é UTF-8")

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

    # ------------------------------------------------------------------
    # Consultas
    # ------------------------------------------------------------------

    def symbols(self) -> list[Symbol]:
        with self._lock:
            return [
                simbolo
                for entrada in self._files.values()
                for simbolo in entrada.symbols
            ]

    def entries(self) -> list[FileEntry]:
        with self._lock:
            return list(self._files.values())

    def module_path(self, modulo: str) -> str | None:
        """Caminho do arquivo que define o módulo (None se for externo)."""
        return self._modules.get(modulo)

    def local_imports(self, entry: FileEntry) -> list[str]:
        """Módulos DO PROJETO que este arquivo importa (ordem estável)."""
        achados: list[str] = []

        for destino in entry.imports.values():
            modulo, _, nome = destino.partition("|")

            candidatos = [modulo]

            if nome:
                candidatos.append(f"{modulo}.{nome}" if modulo else nome)

            for candidato in candidatos:
                caminho = self._modules.get(candidato)

                if caminho is None or caminho == entry.path:
                    continue

                if candidato not in achados:
                    achados.append(candidato)

        return sorted(achados)

    def broken(self) -> list[FileEntry]:
        """Arquivos que não puderam ser indexados (sintaxe ilegível etc.)."""
        return [entrada for entrada in self._files.values() if entrada.error]

    def stats(self) -> dict[str, int]:
        return {
            "arquivos": len(self._files),
            "arquivos_com_erro": len(self.broken()),
            "simbolos": sum(len(entrada.symbols) for entrada in self._files.values()),
            "funcoes": sum(
                1
                for simbolo in self.symbols()
                if simbolo.kind in ("function", "method")
            ),
            "classes": sum(1 for s in self.symbols() if s.kind == "class"),
            "directories_scanned": self.directories_scanned,
            "traversal_truncated": int(self.traversal_truncated),
        }

    def find(
        self,
        query: str,
        *,
        kind: str | None = None,
        regex: bool = False,
        limit: int = 40,
    ) -> list[Symbol]:
        """Busca por nome/qualname (texto ou regex), do mais provável ao menos.

        `query` vazio devolve os símbolos maiores do projeto (um mapa rápido).
        """
        texto = (query or "").strip()
        alvo_kind = (kind or "").strip().lower() or None

        if alvo_kind and alvo_kind not in SYMBOL_KINDS and alvo_kind != "any":
            alvo_kind = None

        candidatos: list[tuple[int, Symbol]] = []
        padrao = None

        if texto:
            try:
                padrao = re.compile(
                    texto if regex else re.escape(texto), re.IGNORECASE
                )
            except re.error as exc:
                raise ValueError(f"Regex inválida: {exc}") from None

        for simbolo in self.symbols():
            if alvo_kind and alvo_kind != "any" and simbolo.kind != alvo_kind:
                continue

            if padrao is None:
                candidatos.append((0, simbolo))
                continue

            alvo = padrao.search(simbolo.name)

            if alvo is None:
                if not padrao.search(simbolo.qualname):
                    continue

                candidatos.append((3, simbolo))
                continue

            nome = simbolo.name.lower()
            consulta = texto.lower()

            if nome == consulta:
                candidatos.append((0, simbolo))
            elif nome.startswith(consulta):
                candidatos.append((1, simbolo))
            else:
                candidatos.append((2, simbolo))

        candidatos.sort(key=lambda par: (par[0], par[1].path, par[1].start))

        return [simbolo for _, simbolo in candidatos[: max(1, limit)]]

    def get(self, query: str) -> list[Symbol]:
        with self._lock:
            return self._get_locked(query)

    def _get_locked(self, query: str) -> list[Symbol]:
        """Resolve um nome: `símbolo`, `Classe.metodo` ou `arquivo.py:símbolo`."""
        texto = (query or "").strip()

        if not texto:
            return []

        if ":" in texto:
            arquivo, _, nome = texto.partition(":")
            caminho = arquivo.replace("\\", "/").lstrip("./")
            return [
                simbolo
                for simbolo in self._by_name.get(nome.strip(), [])
                if simbolo.path == caminho or simbolo.path.endswith("/" + caminho)
            ]

        if "." in texto:
            alvo = texto.lower()

            return [
                simbolo
                for simbolo in self.symbols()
                if simbolo.qualname.lower() == alvo
                or simbolo.qualname.lower().endswith("." + alvo)
            ]

        return list(self._by_name.get(texto, []))

    def nested_of(self, symbol: Symbol) -> list[Symbol]:
        """Funções/classes declaradas DENTRO deste símbolo (pela faixa de linhas)."""
        return [
            outro
            for outro in self.symbols()
            if outro.path == symbol.path
            and outro.qualname != symbol.qualname
            and symbol.start <= outro.start
            and outro.end <= symbol.end
        ]

    def _symbols_in(self, path: str) -> list[Symbol]:
        entrada = self._files.get(path)

        return entrada.symbols if entrada is not None else []

    def _enclosing_class(self, symbol: Symbol) -> str:
        """`Classe` dona do método (\"\" se o símbolo não é método)."""
        atual = symbol.qualname

        while "." in atual:
            atual = atual.rsplit(".", 1)[0]
            dono = self._by_qualname.get(atual)

            if dono is not None and dono.kind == "class":
                return atual

        return ""

    def _import_target(self, symbol: Symbol, receptor: str, nome: str) -> Symbol | None:
        """`receptor.nome(...)` onde `receptor` é um import do arquivo."""
        entrada = self._files.get(symbol.path)

        if entrada is None:
            return None

        destino = entrada.imports.get(receptor)

        if not destino:
            return None

        modulo, _, importado = destino.partition("|")
        caminho = self._modules.get(modulo)

        if caminho is not None:
            simbolos = self._symbols_in(caminho)

            # `import mod` -> mod.funcao()
            if not importado:
                for outro in simbolos:
                    if outro.name == nome:
                        return outro

            # `from mod import funcao` (o próprio nome importado)
            elif importado == nome:
                for outro in simbolos:
                    if outro.name == nome:
                        return outro

            # `from mod import Classe` -> Classe.metodo()
            for outro in simbolos:
                if outro.qualname == f"{importado}.{nome}":
                    return outro

        if importado:
            # `from pkg import submod` -> submod.funcao()
            submódulo = self._modules.get(
                f"{modulo}.{importado}" if modulo else importado
            )

            if submódulo is not None:
                for outro in self._symbols_in(submódulo):
                    if outro.name == nome:
                        return outro

        return None

    def resolve_call(self, symbol: Symbol, chamada: str) -> tuple[Symbol | None, str]:
        """Quem é `chamada` feita dentro de `symbol`, com grau de confiança.

        As regras são deliberadamente conservadoras: um grafo de chamadas feito
        por AST não sabe o tipo do receptor, e resolver `obj.append()` para um
        `append` qualquer do projeto encheria o contexto de código irrelevante —
        que é exatamente o desperdício que este índice existe para evitar.
        """
        texto = (chamada or "").strip()

        if not texto:
            return None, UNRESOLVED

        # `.nome` = método em receptor desconhecido: não dá para saber qual.
        if texto.startswith("."):
            return None, UNRESOLVED

        if "." in texto:
            receptor, _, nome = texto.rpartition(".")

            if receptor.rsplit(".", 1)[-1] in ("self", "cls"):
                classe = self._enclosing_class(symbol)

                if classe:
                    alvo = self._by_qualname.get(f"{classe}.{nome}")

                    if alvo is not None:
                        return alvo, EXACT

                return None, UNRESOLVED

            alvo = self._import_target(symbol, receptor, nome)

            if alvo is not None:
                return alvo, EXACT

            return None, UNRESOLVED

        # 1) função/ classe aninhada do próprio símbolo
        for outro in self.nested_of(symbol):
            if outro.name == texto:
                return outro, EXACT

        # 2) outro símbolo no mesmo arquivo
        for outro in self._symbols_in(symbol.path):
            if outro.name == texto and outro.qualname != symbol.qualname:
                return outro, EXACT

        # 3) nome importado neste arquivo
        alvo = self._import_target(symbol, texto, texto)

        if alvo is not None:
            return alvo, EXACT

        # 4) nome único no projeto inteiro (palpite estrutural, não certeza)
        candidatos = self._by_name.get(texto) or []

        if len(candidatos) == 1:
            return candidatos[0], LIKELY

        return None, UNRESOLVED

    def references(self, symbol: Symbol, *, limit: int = 12) -> list[Symbol]:
        """Símbolos que chamam `symbol` (casamento por nome: relação LIKELY)."""
        achados: list[Symbol] = []

        for entrada in self._files.values():
            for outro in entrada.symbols:
                if outro.qualname == symbol.qualname and outro.path == symbol.path:
                    continue

                if symbol.name in outro.call_names:
                    achados.append(outro)

                    if len(achados) >= limit:
                        return achados

        return achados

    def source(self, symbol: Symbol) -> str:
        """Código-fonte do símbolo (as linhas dele no arquivo)."""
        caminho = self.root / symbol.path

        try:
            texto = (
                self._source_reader(caminho)
                if self._source_reader is not None
                else caminho.read_text(encoding="utf-8")
            )
            linhas = texto.splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            return f"(não foi possível ler {symbol.path}: {exc})"

        inicio = max(1, symbol.start)
        fim = min(len(linhas), symbol.end)

        return "\n".join(linhas[inicio - 1 : fim])
