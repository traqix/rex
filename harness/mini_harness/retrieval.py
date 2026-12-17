"""Deterministic, local retrieval used before an agent asks the LLM."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .codeindex import ProjectIndex
from .projectmap import project_map_text
from .symbolcontext import read_symbol_context
from .symbols import Symbol
from .workspace import Workspace, WorkspaceError

DEFAULT_CONTEXT_CHARS = 6_000
MAX_SYMBOLS = 4
MAX_SEARCH_HITS = 16
MAX_QUERY_TERMS = 8

_PATH = re.compile(
    r"(?<![\w])(?:[\w.-]+[\\/])*[\w.-]+\.(?:py|md|rst|txt|toml|ini|json|ya?ml|ps1|cfg|xml)(?::\d+(?::\d+)?)?",
    re.IGNORECASE,
)
_STACK_LOCATION = re.compile(
    r"(?P<path>(?:[\w.-]+[\\/])*[\w.-]+\.py):(?P<line>\d+)(?::\d+)?",
    re.IGNORECASE,
)
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_STOP_WORDS = frozenset(
    "a ao aos as com como da das de dei do dos e em entre esse esta fazer foi for "
    "isso mais mesmo minha no nos nossa o os ou para pela pelo por que quero se "
    "sobre tarefa tenho uma um arquivo arquivos funcao classe metodo leia ler "
    "codigo implementar corrigir analisar atualizar modificar buscar".split()
)


@dataclass(frozen=True)
class ContextPack:
    """Structured result of local retrieval, ready to add to a model prompt."""

    text: str
    files: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()
    search_hits: int = 0
    chars: int = 0
    index_files_parsed: int = 0
    read_ranges: tuple[tuple[str, int, int], ...] = ()
    read_totals: tuple[tuple[str, int], ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "files": list(self.files),
            "symbols": list(self.symbols),
            "search_hits": self.search_hits,
            "chars": self.chars,
            "index_files_parsed": self.index_files_parsed,
            "read_ranges": [list(item) for item in self.read_ranges],
            "read_totals": [list(item) for item in self.read_totals],
        }


class ContextPlanner:
    """Find explicitly named code, nearby symbols, and tests without an LLM.

    This is intentionally conservative: exact paths, stack locations, symbol
    names, and distinctive identifiers are strong evidence. Broad semantic
    guesses are left to the model and its normal search tools.
    """

    def __init__(
        self,
        workspace: Workspace,
        index: ProjectIndex,
        *,
        max_chars: int = DEFAULT_CONTEXT_CHARS,
    ) -> None:
        self.workspace = workspace
        self.index = index
        self.max_chars = max(1_000, int(max_chars))

    def prepare(self, query: str) -> ContextPack:
        query = (query or "").strip()
        if not query:
            return ContextPack(text="")

        self.index.refresh()
        parsed = self.index.files_parsed
        paths = self._paths(query)
        terms = self._terms(query)
        symbols = self._rank_symbols(query, terms, paths)
        chunks: list[tuple[str, tuple[str, ...], tuple[str, ...], int]] = []
        covered: dict[str, list[tuple[int, int]]] = {}

        # Exact symbol retrieval includes nested definitions and direct local
        # dependencies through the same parser used by read_symbol.
        per_symbol = max(1_500, self.max_chars // max(1, min(len(symbols), MAX_SYMBOLS)))
        for symbol in symbols[:MAX_SYMBOLS]:
            try:
                excerpt = read_symbol_context(
                    self.index,
                    symbol.qualname,
                    depth=1,
                    references=True,
                    max_chars=per_symbol,
                )
            except Exception:
                continue
            chunks.append((excerpt, (symbol.path,), (symbol.qualname,), 0))
            self._add_excerpt_coverage(excerpt, covered)

        related_tests = self._related_tests(symbols)
        for test_symbol in related_tests:
            try:
                excerpt = read_symbol_context(
                    self.index,
                    test_symbol.qualname,
                    depth=1,
                    references=False,
                    max_chars=max(1_000, self.max_chars // 5),
                )
            except Exception:
                continue
            chunks.append((
                f"TESTE RELACIONADO (associa\u00e7\u00e3o lexical):\n{excerpt}",
                (test_symbol.path,),
                (test_symbol.qualname,),
                0,
            ))
            self._add_excerpt_coverage(excerpt, covered)

        # Explicit stack-trace locations are more precise than a lexical hit.
        for path, line in self._stack_locations(query):
            start, end = max(1, line - 8), line + 18
            if self._covered(path, start, end, covered):
                continue
            excerpt = self._line_context(path, line, before=8, after=18)
            if excerpt:
                chunks.append((excerpt, (path,), (), 0))

        # Search distinctive identifiers in one local pass, preserving line
        # numbers and neighboring code. Search is limited to named files when
        # the user supplied paths; otherwise it spans the workspace.
        if terms:
            pattern = "|".join(re.escape(term) for term in terms)
            search_paths = paths or [
                entry.path for entry in sorted(self.index.entries(), key=lambda item: item.path)
                if not entry.error
            ]
            hit_parts: list[str] = []
            paths_in_hits: list[str] = []
            count = 0
            for target in search_paths:
                if len(hit_parts) >= MAX_SEARCH_HITS:
                    break
                try:
                    hits = self.workspace.search_text(
                        pattern,
                        path=target,
                        max_results=min(4, MAX_SEARCH_HITS - len(hit_parts)),
                        ignore_case=False,
                        context=2,
                    )
                except WorkspaceError:
                    continue
                if not hits or hits.startswith("Nenhuma ocorr\u00eancia"):
                    continue
                hits, novos_hits = self._remove_covered_hits(hits, covered)
                if not hits:
                    continue
                hit_parts.append(hits)
                for match in re.finditer(r"(?:^|\n)([^\n:]+):\d+:", hits):
                    source = match.group(1).replace("\\", "/")
                    if source not in paths_in_hits:
                        paths_in_hits.append(source)
                count += novos_hits
            if hit_parts:
                hits = "\n".join(hit_parts)
                chunks.append((f"BUSCA LOCAL (termos: {', '.join(terms)}):\n{hits}", tuple(paths_in_hits), (), count))

        # A named documentation/configuration file gets a small, useful
        # opening excerpt even when the task has no distinctive identifiers.
        for path in paths:
            if path.lower().endswith(".py"):
                continue
            if not terms:
                try:
                    excerpt = self.workspace.read_file(path, offset=1, limit=45, max_chars=1_200)
                except WorkspaceError:
                    continue
                chunks.append((f"ARQUIVO EXPLICITAMENTE CITADO: {path}\n{excerpt}", (path,), (), 0))

        # If nothing explicit matched, provide a compact structural map. This
        # avoids paying a tool round just to discover the project layout.
        if not chunks and self.index.entries():
            try:
                overview = project_map_text(self.index, max_chars=min(1_800, self.max_chars))
            except Exception:
                overview = ""
            if overview:
                chunks.append((f"MAPA LOCAL DO PROJETO:\n{overview}", (), (), 0))

        text, files, symbol_names, hits, ranges, totals = self._pack(chunks)
        return ContextPack(
            text=text,
            files=files,
            symbols=symbol_names,
            search_hits=hits,
            chars=len(text),
            index_files_parsed=parsed,
            read_ranges=ranges,
            read_totals=totals,
        )

    def _paths(self, query: str) -> list[str]:
        paths: list[str] = []
        for match in _PATH.finditer(query):
            raw = match.group(0).replace("\\", "/")
            raw = re.sub(r":\d+(?::\d+)?$", "", raw)
            try:
                resolved = self.workspace.resolve(raw)
            except WorkspaceError:
                continue
            if resolved.is_file():
                relative = self.workspace.relative(resolved)
                if relative not in paths:
                    paths.append(relative)
        return paths[:4]

    @staticmethod
    def _stack_locations(query: str) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for match in _STACK_LOCATION.finditer(query):
            path = match.group("path").replace("\\", "/")
            item = (path, int(match.group("line")))
            if item not in found:
                found.append(item)
        return found[:5]

    @staticmethod
    def _terms(query: str) -> list[str]:
        terms: list[str] = []
        for token in _IDENTIFIER.findall(query):
            if token.lower() in _STOP_WORDS or len(token) < 4:
                continue
            if "_" not in token and not any(char.isupper() for char in token[1:]) and len(token) < 7:
                continue
            if token not in terms:
                terms.append(token)
        return terms[:MAX_QUERY_TERMS]

    def _rank_symbols(
        self, query: str, terms: list[str], paths: list[str]
    ) -> list[Symbol]:
        lowered = query.lower()
        term_set = {term.lower() for term in terms}
        ranked: list[tuple[int, Symbol]] = []
        path_set = set(paths)
        for symbol in self.index.symbols():
            score = 0
            name = symbol.name.lower()
            qualname = symbol.qualname.lower()
            if re.search(rf"(?<![\w]){re.escape(qualname)}(?![\w])", lowered):
                score += 30
            elif re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", lowered):
                score += 22
            symbol_tokens = {
                token.lower()
                for token in _IDENTIFIER.findall(
                    f"{symbol.name} {symbol.qualname} {symbol.signature} {symbol.doc}"
                )
            }
            score += 5 * len(term_set & symbol_tokens)
            if symbol.path in path_set:
                score += 12
            if score >= 10:
                ranked.append((score, symbol))
        ranked.sort(key=lambda item: (-item[0], item[1].path, item[1].start))

        # Avoid returning nested symbols separately when their parent
        # read_symbol result already contains them.
        selected: list[Symbol] = []
        for _, symbol in ranked:
            if any(
                parent.path == symbol.path
                and parent.start <= symbol.start
                and symbol.end <= parent.end
                for parent in selected
            ):
                continue
            selected.append(symbol)
            if len(selected) >= MAX_SYMBOLS:
                break
        return selected

    def _related_tests(self, symbols: list[Symbol]) -> list[Symbol]:
        targets = {symbol.name.lower() for symbol in symbols if symbol.kind != "class"}
        if not targets:
            targets = {symbol.name.lower() for symbol in symbols}
        if not targets:
            return []
        candidates: list[tuple[int, Symbol]] = []
        for symbol in self.index.symbols():
            path = f"/{symbol.path.lower()}"
            if "/tests/" not in path and not Path(symbol.path).name.lower().startswith("test_"):
                continue
            name = symbol.name.lower()
            score = max(
                (20 if target in name else 0)
                for target in targets
            )
            if score:
                candidates.append((score, symbol))
        candidates.sort(key=lambda item: (-item[0], item[1].path, item[1].start))
        return [symbol for _, symbol in candidates[:2]]

    @staticmethod
    def _add_excerpt_coverage(
        excerpt: str, coverage: dict[str, list[tuple[int, int]]]
    ) -> None:
        for match in re.finditer(r"--- ([^\r\n:]+):(\d+)-(\d+) ---", excerpt):
            path = match.group(1).replace("\\", "/")
            coverage.setdefault(path, []).append((int(match.group(2)), int(match.group(3))))

    @staticmethod
    def _covered(
        path: str, start: int, end: int, coverage: dict[str, list[tuple[int, int]]]
    ) -> bool:
        return any(
            old_start <= start and old_end >= end
            for old_start, old_end in coverage.get(path.replace("\\", "/"), [])
        )

    @staticmethod
    def _remove_covered_hits(
        text: str, coverage: dict[str, list[tuple[int, int]]]
    ) -> tuple[str, int]:
        kept: list[str] = []
        new_hits = 0
        for line in text.splitlines():
            match = re.match(r"([^\r\n:]+):(\d+):", line)
            if match:
                path = match.group(1).replace("\\", "/")
                number = int(match.group(2))
                if any(start <= number <= end for start, end in coverage.get(path, [])):
                    continue
                if "\u2192" in line:
                    new_hits += 1
            kept.append(line)
        return "\n".join(kept), new_hits

    def _line_context(self, path: str, line: int, *, before: int, after: int) -> str:
        try:
            target = self.workspace.resolve(path)
            relative = self.workspace.relative(target)
            excerpt = self.workspace.read_file(
                relative,
                offset=max(1, line - before),
                limit=before + after + 1,
                max_chars=min(2_500, self.max_chars),
            )
        except WorkspaceError:
            return ""
        return f"LOCALIZA\u00c7\u00c3O DE STACK TRACE ({relative}:{line}):\n{excerpt}"

    def _pack(
        self,
        chunks: Iterable[tuple[str, tuple[str, ...], tuple[str, ...], int]],
    ) -> tuple[
        str,
        tuple[str, ...],
        tuple[str, ...],
        int,
        tuple[tuple[str, int, int], ...],
        tuple[tuple[str, int], ...],
    ]:
        parts: list[str] = []
        files: list[str] = []
        symbols: list[str] = []
        hits = 0
        ranges: set[tuple[str, int, int]] = set()
        totals: dict[str, int] = {}
        header = "CONTEXTO LOCAL PR\u00e9-CARREGADO (extra\u00eddo sem LLM; valide no c\u00f3digo-fonte):"
        used = len(header) + 2
        seen: set[str] = set()
        for text, source_files, source_symbols, count in chunks:
            if not text or text in seen:
                continue
            seen.add(text)
            remaining = self.max_chars - used
            if remaining <= 0:
                break
            if len(text) > remaining:
                marker = "\n[contexto local cortado pelo or\u00e7amento]"
                trecho = text[: max(0, remaining - len(marker))].rsplit("\n", 1)[0]
                text = trecho + marker
            else:
                self._collect_visible_ranges(text, ranges, totals)
            parts.append(text)
            used += len(text) + 2
            for path in source_files:
                if path and path not in files:
                    files.append(path)
            for symbol in source_symbols:
                if symbol and symbol not in symbols:
                    symbols.append(symbol)
            hits += count
        if not parts:
            return "", (), (), 0, (), ()
        result = header + "\n\n" + "\n\n".join(parts)
        if len(result) > self.max_chars:
            result = result[: self.max_chars]
        return (
            result,
            tuple(files),
            tuple(symbols),
            hits,
            tuple(sorted(ranges)),
            tuple(sorted(totals.items())),
        )

    @staticmethod
    def _collect_visible_ranges(
        text: str,
        ranges: set[tuple[str, int, int]],
        totals: dict[str, int],
    ) -> None:
        # Only complete chunks are indexed: a truncated excerpt must never
        # cause the agent to believe unseen lines were already delivered.
        if "cortado" in text.lower() or "continua em " in text.lower():
            return
        for match in re.finditer(
            r"--- ([^\r\n:]+):(\d+)-(\d+) ---", text
        ):
            ranges.add((match.group(1).replace("\\", "/"), int(match.group(2)), int(match.group(3))))
        for match in re.finditer(
            r"\[([^\]\r\n]+): linhas (\d+)-(\d+) de (\d+)\]", text
        ):
            path = match.group(1).replace("\\", "/")
            start, end, total = map(int, match.group(2, 3, 4))
            ranges.add((path, start, end))
            totals[path] = total
        # Search results carry exact source line numbers; context lines are
        # also shown to the model, so all numbered lines are covered.
        search_lines: dict[str, list[int]] = {}
        for match in re.finditer(r"(?m)^([^\r\n:]+):(\d+):", text):
            path = match.group(1).replace("\\", "/")
            search_lines.setdefault(path, []).append(int(match.group(2)))
        for path, numbers in search_lines.items():
            ranges.update((path, number, number) for number in numbers)
