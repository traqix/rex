"""Hook de turno: plano estrutural (AST) obrigatório e cobertura sincera.

Duas correções que moram entre o `prepare` do contexto e o laço de ferramentas:

1. `attach_inspection_plan`: quando o pedido é de inspeção de código e o
   contexto lexical saiu com **0 símbolos**, o harness consulta o índice AST
   (`astplan.py`) antes da primeira chamada ao modelo. Sem isso a busca por
   símbolo ficava opcional — dependia de o modelo lembrar de usar `read_symbol`
   em vez de sair lendo o mesmo arquivo inteiro.
2. `drop_evicted_coverage`: o que a compactação tirou do contexto sai da
   cobertura, senão o harness continua dizendo "já entregue e visível" para um
   trecho que o modelo não vê mais.

São funções de módulo (recebem o agente) pelo mesmo motivo de `read_policy.py`:
o laço do turno fica legível e os arquivos respeitam o teto de linhas.
"""

from __future__ import annotations

from typing import Any

from ..astplan import looks_like_code_inspection, prefetch_reads
from .context import drop_evicted


def attach_inspection_plan(
    agent,
    query: str,
    pack: Any,
    context_coverage: dict[str, list[tuple[int, int]]],
    read_versions: dict[str, tuple[int, ...]],
    metrics: dict[str, int],
) -> bool:
    """Anexa o plano estrutural ao prompt antes da 1ª volta (True se anexou)."""
    planner = getattr(agent.toolbox, "inspection_plan", None)

    if planner is None or not looks_like_code_inspection(query):
        return False

    # O contexto lexical já achou alvo: o plano não é necessário.
    if tuple(getattr(pack, "symbols", ()) or ()):
        return False

    # `ContextPlanner.prepare` já atualizou o índice usado pelo último `pack`;
    # sem pack (builder ausente ou com falha) é preciso refrescar antes.
    plan = planner(query, refresh=pack is None)
    text = str(getattr(plan, "text", "") or "")

    if not text:
        return False

    symbols = tuple(getattr(plan, "symbols", ()) or ())
    agent.messages[0]["content"] += "\n\n" + text
    metrics["context_chars"] = int(metrics.get("context_chars", 0)) + len(text)
    metrics["context_files"] = max(
        int(metrics.get("context_files", 0)),
        len(getattr(plan, "files", ()) or ()),
    )
    metrics["context_symbols"] = len(symbols)
    metrics["inspection_plan"] = 1
    metrics["inspection_plan_symbols"] = len(symbols)

    ranges = 0

    for item in prefetch_reads(plan, context_coverage):
        path = str(item["path"])
        agent._merge_coverage(
            context_coverage, path, int(item["start"]), int(item["end"])
        )
        signature = agent.toolbox.workspace.file_version(path)
        if signature is not None:
            read_versions[agent._coverage_path(path)] = signature
        ranges += 1

    metrics["inspection_plan_ranges"] = ranges

    return True


def drop_evicted_coverage(agent, coverage: dict[str, list[tuple[int, int]]]) -> None:
    """Tira da cobertura as faixas que a compactação mandou para o stub."""
    evicted = getattr(agent, "_evicted_ranges", None)

    if not evicted:
        return

    for path, start, end in evicted:
        drop_evicted(coverage, path, start, end)

    agent._evicted_ranges = []
