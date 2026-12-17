"""Read overlap policy and version-aware cache invalidation for an agent turn."""

from __future__ import annotations

import re
from typing import Any, Callable

from ..webcoverage import (
    blocked_message,
    deliveries_from_text,
    record_delivery,
    web_key,
)


def build_read_interceptor(
    agent,
    metrics: dict[str, int],
    read_coverage: dict[str, list[tuple[int, int]]],
    read_totals: dict[str, int],
    read_versions: dict[str, tuple[int, ...]],
    context_coverage: dict[str, list[tuple[int, int]]],
    context_totals: dict[str, int],
    read_call_versions: dict,
    seen_calls: set[tuple[str, str]],
    state_holder: dict[str, Any],
):
    def invalidate_changed_read(path: str, key: str, signature) -> None:
        if signature is None or read_versions.get(key) != signature:
            read_coverage.pop(key, None)
            read_totals.pop(key, None)
            read_versions.pop(key, None)
            context_coverage.pop(key, None)
            context_totals.pop(key, None)
        for call_key, sources in list(read_call_versions.items()):
            old = sources.get(key)
            if old is not None and old[1] != signature:
                seen_calls.discard(call_key)
                agent._stubbed_keys.discard(call_key)
                agent._drop_cached_result(call_key)
                read_call_versions.pop(call_key, None)
        for call_key, sources in list(agent._result_cache_versions.items()):
            old = sources.get(key)
            if old is not None and old[1] != signature:
                seen_calls.discard(call_key)
                agent._stubbed_keys.discard(call_key)
                agent._drop_cached_result(call_key)

    def intercept_read_file(
        name: str, arguments: dict[str, Any], execute: Callable[[], str]
    ) -> str:
        state = state_holder["current"]
        if state is not None:
            state["calls"] += 1
        if name == "read_files":
            return intercept_read_files(arguments, execute)
        if name == "web_fetch":
            return intercept_web_fetch(arguments, execute)
        # `read_coverage` é o HISTÓRICO do turno (base das métricas), não o que
        # está visível. Sem `state` (chamada fora do laço do turno), o que vale
        # é o que as mensagens ainda mostram — não o histórico.
        if state is not None:
            policy_coverage = state["coverage"]
            policy_totals = state["totals"]
        else:
            policy_coverage, policy_totals = agent._visible_read_state(
                context_coverage, context_totals
            )
        requested = agent._read_file_range(arguments, policy_totals)
        if requested:
            path, start, end = requested
            key = agent._coverage_path(path)
            signature = agent.toolbox.workspace.file_version(path)
            invalidate_changed_read(path, key, signature)
            if signature is None or read_versions.get(key) != signature:
                policy_coverage.pop(key, None)
                policy_totals.pop(key, None)
            if agent._fully_covered(policy_coverage, path, start, end):
                if state is not None:
                    state["blocked"] += 1
                metrics["tool_repeats_blocked"] += 1
                line_count = max(0, end - start + 1)
                metrics["read_requests"] += 1
                metrics["read_lines_requested"] += line_count
                metrics["read_lines_overlap"] += line_count
                if agent.on_tool_skip is not None:
                    try:
                        agent.on_tool_skip(
                            "read_file", arguments, "read_coverage"
                        )
                    except Exception:
                        pass
                return (
                    f"LEITURA BLOQUEADA: {path} linhas {start}-{end} já foram "
                    "entregues e ainda estão visíveis no contexto atual. "
                    "Reutilize esse trecho agora. Se o arquivo for alterado, "
                    "a mudança invalida a cobertura e libera uma nova leitura."
                )

        raw = execute()
        metrics["tool_executions"] += 1
        previous_coverage = {
            path: list(ranges) for path, ranges in policy_coverage.items()
        }
        filtered = agent._filter_read_file_overlap(
            raw, previous_coverage, str(arguments.get("path") or "")
        )
        agent._record_metrics(
            "read_file",
            arguments,
            raw,
            metrics,
            read_coverage,
            include_output_chars=False,
            totals=read_totals,
            versions=read_versions,
            version_for=agent.toolbox.workspace.file_version,
        )
        if state is not None:
            scratch = {
                "tool_output_chars": 0,
                "search_requests": 0,
                "read_requests": 0,
                "read_lines_requested": 0,
                "read_lines_unique": 0,
                "read_lines_overlap": 0,
            }
            agent._record_metrics(
                "read_file",
                arguments,
                raw,
                scratch,
                policy_coverage,
                include_output_chars=False,
                totals=policy_totals,
            )
        return filtered

    def intercept_web_fetch(
        arguments: dict[str, Any], execute: Callable[[], str]
    ) -> str:
        """URL já entregue (web_plan ou web_fetch anterior) não volta inteira.

        A cobertura de uma página é medida em BLOCOS `§N` (`webcoverage`):
        `blocos=12 entregues=12` = página toda no prompt → a 2ª chamada é
        barrada. Entrega parcial NÃO barra: falta conteúdo, e pedir de novo
        com `focus`/`max_chars` maior é legítimo.
        """
        state = state_holder["current"]
        url = str(arguments.get("url") or "")

        if state is not None:
            policy_coverage = state["coverage"]
            policy_totals = state["totals"]
        else:
            policy_coverage, policy_totals = agent._visible_read_state(
                context_coverage, context_totals
            )

        chave = web_key(url).casefold()
        total = int(policy_totals.get(chave) or 0)

        if url and total and agent._fully_covered(policy_coverage, chave, 1, total):
            if state is not None:
                state["blocked"] += 1
            metrics["tool_repeats_blocked"] += 1
            metrics["web_fetch_blocked"] = int(metrics.get("web_fetch_blocked", 0)) + 1
            if agent.on_tool_skip is not None:
                try:
                    agent.on_tool_skip("web_fetch", arguments, "web_coverage")
                except Exception:
                    pass
            return blocked_message(url)

        raw = execute()
        metrics["tool_executions"] += 1

        for alvo, entregues, blocos in deliveries_from_text(raw):
            record_delivery(policy_coverage, policy_totals, alvo, entregues, blocos)
            record_delivery(read_coverage, read_totals, alvo, entregues, blocos)

        return raw

    def intercept_read_files(
        arguments: dict[str, Any], execute: Callable[[], str]
    ) -> str:
        paths = arguments.get("paths")
        if not isinstance(paths, list) or not paths:
            raw = execute()
            metrics["tool_executions"] += 1
            return raw
        state = state_holder["current"]
        if state is not None:
            policy_coverage = state["coverage"]
            policy_totals = state["totals"]
        else:
            policy_coverage, policy_totals = agent._visible_read_state(
                context_coverage, context_totals
            )
        requested: list[tuple[str, int, int]] = []
        for path in paths:
            item = agent._read_file_range(
                {
                    "path": path,
                    "offset": 1,
                    "limit": arguments.get("limit", 120),
                },
                policy_totals,
            )
            if item is None:
                continue
            requested.append(item)
            key = agent._coverage_path(item[0])
            signature = agent.toolbox.workspace.file_version(item[0])
            invalidate_changed_read(item[0], key, signature)
            if signature is None or read_versions.get(key) != signature:
                policy_coverage.pop(key, None)
                policy_totals.pop(key, None)
        if requested and len(requested) == len(paths) and all(
            agent._fully_covered(policy_coverage, path, start, end)
            for path, start, end in requested
        ):
            if state_holder["current"] is not None:
                state_holder["current"]["blocked"] += 1
            metrics["tool_repeats_blocked"] += 1
            for path, start, end in requested:
                line_count = max(0, end - start + 1)
                metrics["read_requests"] += 1
                metrics["read_lines_requested"] += line_count
                metrics["read_lines_overlap"] += line_count
            return (
                "LEITURA BLOQUEADA: todos os arquivos/faixas de read_files já "
                "estão visíveis no contexto atual. Reutilize esses trechos; "
                "uma edição invalida a cobertura e permite lê-los novamente."
            )

        raw = execute()
        metrics["tool_executions"] += 1
        previous_coverage = {
            path: list(ranges) for path, ranges in policy_coverage.items()
        }
        blocks = list(re.finditer(r"(?m)^=== (.+?) ===\r?\n", raw))
        if not blocks:
            return raw
        parts: list[str] = []
        for index, match in enumerate(blocks):
            end = blocks[index + 1].start() if index + 1 < len(blocks) else len(raw)
            path = match.group(1).replace("\\", "/")
            body = raw[match.end():end].rstrip()
            filtered = agent._filter_read_file_overlap(
                body, previous_coverage, path
            )
            if body.lower().startswith("(não lido:"):
                parts.append(f"=== {path} ===\n{body}")
                continue
            agent._record_metrics(
                "read_file",
                {"path": path},
                body,
                metrics,
                read_coverage,
                include_output_chars=False,
                totals=read_totals,
                versions=read_versions,
                version_for=agent.toolbox.workspace.file_version,
            )
            if state is not None:
                scratch = {
                    "tool_output_chars": 0,
                    "search_requests": 0,
                    "read_requests": 0,
                    "read_lines_requested": 0,
                    "read_lines_unique": 0,
                    "read_lines_overlap": 0,
                }
                agent._record_metrics(
                    "read_file",
                    {"path": path},
                    body,
                    scratch,
                    policy_coverage,
                    include_output_chars=False,
                    totals=policy_totals,
                )
            if filtered.startswith("LEITURA BLOQUEADA:"):
                metrics["tool_repeats_blocked"] += 1
            parts.append(f"=== {path} ===\n{filtered}")
            previous_coverage = {
                source: list(ranges) for source, ranges in policy_coverage.items()
            }
        return "\n\n".join(parts)
    return intercept_read_file
