"""Agent context/cache helpers."""

from __future__ import annotations

from .constants import *

import re
from typing import Any, Callable

from ..tool_specs import SEARCH_CODE_MARKER


import re
from typing import Any, Callable

class AgentReadMixin:
    def _loop_notice(
        self,
        kind: str,
        name: str,
        arguments: dict[str, Any],
        template: str,
    ) -> str:
        """Aviso de loop para o modelo + relato para quem está olhando o chat.

        O `on_tool_skip` é opcional: sem ele nada muda para o modelo.
        """
        if self.on_tool_skip is not None:
            try:
                self.on_tool_skip(name, arguments, kind)
            except Exception:  # progresso nunca derruba o loop
                pass

        return template.format(name=name)

    @staticmethod
    def _coverage_path(path: str) -> str:
        normalized = str(path or "").replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        return normalized.casefold()

    def _materialized_read(self, name: str, arguments: dict[str, Any]) -> bool:
        """O `read_file` pedido já está inteiro no prompt de sistema?

        Verdadeiro quando o arquivo foi injetado em `messages[0]` (bloco
        ARQUIVO EM ESTUDO / ARQUIVO(S) CITADO(S)) **e** a versão em disco ainda
        é a mesma: nesse caso reviver o resultado do cache só duplicaria o
        mesmo texto no prompt. Se o arquivo mudou, a assinatura não bate e a
        leitura roda de novo (como deve).
        """
        if name != "read_file":
            return False

        caminho = str(arguments.get("path") or "")

        if not caminho:
            return False

        materializados = getattr(self, "_materialized_files", None) or {}
        assinatura = materializados.get(self._coverage_path(caminho))

        if assinatura is None:
            return False

        return assinatura == self.toolbox.workspace.file_version(caminho)

    @staticmethod
    def _merge_coverage(
        coverage: dict[str, list[tuple[int, int]]], path: str, start: int, end: int
    ) -> None:
        if end < start:
            return
        key = AgentReadMixin._coverage_path(path)
        merged: list[tuple[int, int]] = []
        for old_start, old_end in sorted([*coverage.get(key, []), (start, end)]):
            if merged and old_start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], old_end))
            else:
                merged.append((old_start, old_end))
        coverage[key] = merged

    @staticmethod
    def _fully_covered(
        coverage: dict[str, list[tuple[int, int]]], path: str, start: int, end: int
    ) -> bool:
        return any(
            old_start <= start and old_end >= end
            for old_start, old_end in coverage.get(AgentReadMixin._coverage_path(path), [])
        )

    def _visible_read_state(
        self,
        context_coverage: dict[str, list[tuple[int, int]]],
        context_totals: dict[str, int],
    ) -> tuple[dict[str, list[tuple[int, int]]], dict[str, int]]:
        """Coverage still present in the prompt, excluding compacted results."""
        coverage = {path: list(ranges) for path, ranges in context_coverage.items()}
        totals = dict(context_totals)
        calls: dict[str, tuple[str, dict[str, Any]]] = {}
        messages = self.messages[self._turn_start :]
        for message in messages:
            if message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                call_id, name, raw = self._read_call(call)
                arguments, error = self._parse_arguments(raw)
                if not error:
                    calls[call_id] = (name, arguments)

        scratch = {
            "tool_output_chars": 0,
            "search_requests": 0,
            "read_requests": 0,
            "read_lines_requested": 0,
            "read_lines_unique": 0,
            "read_lines_overlap": 0,
        }
        for message in messages:
            if message.get("role") != "tool":
                continue
            content = str(message.get("content") or "")
            if content.startswith(STUB_PREFIX):
                continue
            call = calls.get(str(message.get("tool_call_id") or ""))
            if call is None:
                continue
            name, arguments = call
            self._record_metrics(
                name,
                arguments,
                content,
                scratch,
                coverage,
                include_output_chars=False,
                totals=totals,
            )
        return coverage, totals

    @staticmethod
    def _read_file_range(
        arguments: dict[str, Any], totals: dict[str, int]
    ) -> tuple[str, int, int] | None:
        path = str(arguments.get("path") or "")
        if not path:
            return None
        try:
            offset = int(arguments.get("offset") or 1)
            limit = arguments.get("limit")
            if offset < 1 or (limit is not None and int(limit) < 1):
                return None
            total = totals.get(AgentReadMixin._coverage_path(path))
            if limit is None and total is None:
                return None
            end = total if limit is None else offset + max(1, int(limit)) - 1
            if total is not None:
                end = min(end, total)
            return path, offset, end
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _filter_read_file_overlap(
        result: str,
        coverage: dict[str, list[tuple[int, int]]],
        requested_path: str,
    ) -> str:
        header = re.search(r"\[([^\]\r\n]+): linhas (\d+)-(\d+) de (\d+)\]", result)
        if not header:
            old = coverage.get(AgentReadMixin._coverage_path(requested_path), [])
            if not old:
                return result
            source_lines = result.splitlines()
            total = len(source_lines)
            if not total:
                return result
            normalized = requested_path.replace("\\", "/")
            numbered = "\n".join(f"{number}: {line}" for number, line in enumerate(source_lines, 1))
            result = f"[{normalized}: linhas 1-{total} de {total}]\n{numbered}"
            header = re.search(r"\[([^\]\r\n]+): linhas (\d+)-(\d+) de (\d+)\]", result)
            if not header:
                return result
        path = header.group(1).replace("\\", "/")
        total = int(header.group(4))
        old = coverage.get(AgentReadMixin._coverage_path(path), [])
        lines: list[tuple[int, str]] = []
        # Linhas SEM número (o aviso "… continua; use offset=N" e o "(fim do
        # arquivo)") não são conteúdo do arquivo, mas são a única indicação de
        # que falta ler o resto. Reconstruir a resposta só com as linhas
        # numeradas apagava esse aviso: o modelo recebia um corte cego e
        # ficava pedindo janelas — num turno real, 133 leituras do mesmo
        # arquivo.
        rodape: list[str] = []
        for line in result[header.end():].splitlines():
            match = re.match(r"(\d+): (.*)$", line)
            if not match:
                if line.strip():
                    rodape.append(line)
                continue
            number = int(match.group(1))
            if not any(start <= number <= end for start, end in old):
                lines.append((number, line))
        if not lines:
            start, end = int(header.group(2)), int(header.group(3))
            return (
                f"LEITURA BLOQUEADA: {path} linhas {start}-{end} já foram "
                "entregues e seguem visíveis no contexto atual. Reutilize esse "
                "trecho; uma alteração do arquivo libera a próxima leitura."
            )

        grouped: list[list[tuple[int, str]]] = []
        for item in lines:
            if not grouped or item[0] != grouped[-1][-1][0] + 1:
                grouped.append([])
            grouped[-1].append(item)
        inicio, fim = int(header.group(2)), int(header.group(3))
        vistas = {numero for numero, _ in lines}
        omitidas = [numero for numero in range(inicio, fim + 1) if numero not in vistas]
        skipped = max(0, fim - inicio + 1 - len(lines))
        parts = []
        if skipped:
            faixas = AgentReadMixin._spans(omitidas)
            onde = f" — faixas {faixas}" if faixas else ""
            parts.append(
                f"Linhas já entregues anteriormente foram omitidas "
                f"({skipped} linhas{onde}); abaixo estão somente linhas novas."
            )
        for group in grouped:
            parts.append(
                f"[{path}: linhas {group[0][0]}-{group[-1][0]} de {total}]\n"
                + "\n".join(line for _, line in group)
            )
        if rodape:
            parts.append("\n".join(rodape))
        return "\n\n".join(parts)

    @staticmethod
    def _spans(numeros: list[int]) -> str:
        """`[1,2,3,7,9,10]` → `"1-3, 7, 9-10"` (faixas compactas de linhas)."""
        if not numeros:
            return ""

        ordenados = sorted(set(numeros))
        partes: list[str] = []
        inicio = anterior = ordenados[0]

        for numero in ordenados[1:]:
            if numero != anterior + 1:
                partes.append(
                    f"{inicio}-{anterior}" if anterior > inicio else str(inicio)
                )
                inicio = numero
            anterior = numero

        partes.append(f"{inicio}-{anterior}" if anterior > inicio else str(inicio))

        return ", ".join(partes)

    @staticmethod
    def _visible_numbered_ranges(
        result: str,
    ) -> tuple[list[tuple[str, int, int]], dict[str, int]]:
        """Measure only numbered lines that survived clipping/compaction."""
        headers = list(
            re.finditer(r"\[([^\]\r\n]+): linhas (\d+)-(\d+) de (\d+)\]", result)
        )
        ranges: list[tuple[str, int, int]] = []
        totals: dict[str, int] = {}
        for index, header in enumerate(headers):
            path = header.group(1).replace("\\", "/")
            total = int(header.group(4))
            totals[AgentReadMixin._coverage_path(path)] = total
            end = headers[index + 1].start() if index + 1 < len(headers) else len(result)
            body = result[header.end():end]
            visible = sorted({int(match.group(1)) for match in re.finditer(r"(?m)^(\d+): ", body)})
            if not visible:
                continue
            start = previous = visible[0]
            for line in visible[1:]:
                if line != previous + 1:
                    ranges.append((path, start, previous))
                    start = line
                previous = line
            ranges.append((path, start, previous))
        return ranges, totals

    @staticmethod
    def _record_metrics(
        name: str,
        arguments: dict[str, Any],
        result: str,
        metrics: dict[str, int],
        coverage: dict[str, list[tuple[int, int]]],
        *,
        include_output_chars: bool = True,
        totals: dict[str, int] | None = None,
        versions: dict[str, tuple[int, ...]] | None = None,
        version_for: Callable[[str], tuple[int, ...] | None] | None = None,
        skip_intercepted_reads: bool = False,
    ) -> int | None:
        if include_output_chars:
            metrics["tool_output_chars"] += len(result)
        if result.startswith(("Você já chamou", "Você já releu", "Resultado idêntico", "[resultado antigo", "LEITURA BLOQUEADA:")):
            return 0
        if name == "batch":
            calls = arguments.get("calls")
            if isinstance(calls, list):
                blocks = list(re.finditer(r"(?m)^\[(\d+)\] ([^\r\n]+) \u2192\n", result))
                for block_index, match in enumerate(blocks):
                    call_index = int(match.group(1)) - 1
                    if not 0 <= call_index < len(calls) or not isinstance(calls[call_index], dict):
                        continue
                    item = calls[call_index]
                    inner_name = str(item.get("tool") or "")
                    if skip_intercepted_reads and inner_name in {"read_file", "read_files"}:
                        continue
                    inner_args = item.get("args")
                    if not isinstance(inner_args, dict):
                        inner_args = {}
                    end = blocks[block_index + 1].start() if block_index + 1 < len(blocks) else len(result)
                    inner_result = result[match.end():end].rstrip()
                    AgentReadMixin._record_metrics(
                        inner_name,
                        inner_args,
                        inner_result,
                        metrics,
                        coverage,
                        include_output_chars=False,
                        totals=totals,
                        versions=versions,
                        version_for=version_for,
                        skip_intercepted_reads=skip_intercepted_reads,
                    )
            return None
        if skip_intercepted_reads and name in {"read_file", "read_files"}:
            return None
        if name in {"search_text", "search_symbols", "project_map", "inspect_code"}:
            metrics["search_requests"] += 1

        ranges: list[tuple[str, int, int]] = []
        if name == "read_file":
            path = str(arguments.get("path") or "")
            ranges, visible_totals = AgentReadMixin._visible_numbered_ranges(result)
            has_range_header = bool(
                re.search(r"\[[^\]\r\n]+: linhas \d+-\d+ de \d+\]", result)
            )
            if ranges:
                path = ranges[0][0]
                if totals is not None:
                    totals.update(visible_totals)
            elif (
                not has_range_header
                and path
                and not result.lower().startswith(("arquivo n\u00e3o encontrado", "arquivo excede", "arquivo vazio"))
            ):
                total = max(1, len(result.splitlines()))
                ranges.append((path.replace("\\", "/"), 1, total))
                if totals is not None:
                    totals[AgentReadMixin._coverage_path(path)] = total
        elif name == "read_files":
            ranges, visible_totals = AgentReadMixin._visible_numbered_ranges(result)
            if totals is not None:
                totals.update(visible_totals)
        elif name in {"read_symbol", "inspect_code"}:
            ranges.extend(
                (match.group(1).replace("\\", "/"), int(match.group(2)), int(match.group(3)))
                for match in re.finditer(r"--- ([^\r\n:]+):(\d+)-(\d+) ---", result)
            )
        elif name == "search_text":
            # As ocorrências vêm antes do bloco de código anexado pelo harness
            # (`SEARCH_CODE_MARKER`): contá-las no texto inteiro pegaria as
            # linhas numeradas do código como se fossem `arquivo:linha:`.
            cabeca, _, cauda = result.partition(SEARCH_CODE_MARKER)
            hits: dict[str, set[int]] = {}
            for match in re.finditer(r"(?:^|\n)([^\r\n:]+):(\d+):", cabeca):
                hits.setdefault(match.group(1).replace("\\", "/"), set()).add(int(match.group(2)))
            ranges.extend((path, line, line) for path, lines in hits.items() for line in lines)
            if cauda and "cortado em " not in cauda:
                ranges.extend(
                    (match.group(1).replace("\\", "/"), int(match.group(2)), int(match.group(3)))
                    for match in re.finditer(r"--- ([^\r\n:]+):(\d+)-(\d+) ---", cauda)
                )

        if not ranges:
            return 0 if name == "search_text" and result.lower().startswith("nenhuma ocorr") else None
        metrics["read_requests"] += 1
        new_lines = 0
        for path, start, end in ranges:
            if end < start:
                continue
            metrics["read_lines_requested"] += end - start + 1
            key = AgentReadMixin._coverage_path(path)
            existing = coverage.setdefault(key, [])
            overlap = 0
            for old_start, old_end in existing:
                overlap += max(0, min(end, old_end) - max(start, old_start) + 1)
            overlap = min(end - start + 1, overlap)
            metrics["read_lines_overlap"] += overlap
            new_for_range = end - start + 1 - overlap
            metrics["read_lines_unique"] += new_for_range
            new_lines += new_for_range
            AgentReadMixin._merge_coverage(coverage, path, start, end)
            if versions is not None and version_for is not None:
                signature = version_for(path)
                key = AgentReadMixin._coverage_path(path)
                if signature is not None:
                    versions[key] = signature
        return new_lines
