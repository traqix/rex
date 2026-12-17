"""Freio de maratona de leitura (ver `READ_MARATHON_LIMIT`).

O freio de estagnação (`STAGNATION_LIMIT`) conta voltas sem informação nova.
Uma maratona de leitura não cai nele: cada volta traz linhas novas de outro
arquivo, então "há progresso". O turno real foi a 41 chamadas ao modelo
(2,3 M de tokens de prompt) lendo 55 faixas de código sem escrever, editar nem
executar nada.

Aqui a conta é outra: voltas SEGUIDAS sem AÇÃO (`ACTION_TOOLS`: escrever,
editar, criar diretório, rodar comando, mandar mensagem). Estourou o limite, o
turno fecha com uma resposta explicando a parada em vez de continuar lendo.

Módulo separado (como `read_policy.py`) para o laço do turno ficar legível.
"""

from __future__ import annotations

from .constants import (
    ACTION_TOOLS,
    READ_MARATHON_LIMIT,
    READ_MARATHON_MESSAGE,
    STOP_READ_MARATHON,
)
from .support import RunResult, _with_note


def is_action(name: str, arguments: dict | None) -> bool:
    """A chamada muda o mundo (escrita/edição/comando) ou só lê/busca?"""
    if name in ACTION_TOOLS:
        return True

    if name != "batch":
        return False

    calls = (arguments or {}).get("calls")

    if not isinstance(calls, list):
        return False

    return any(
        isinstance(item, dict) and str(item.get("tool") or "") in ACTION_TOOLS
        for item in calls
    )


def effective_limit(limit: int | None) -> int:
    """Freio efetivo: o do agente quando informado, senão o do módulo. 0 = off."""
    if limit is None:
        return max(0, int(READ_MARATHON_LIMIT))

    return max(0, int(limit))


def marathon_result(
    *,
    streak: int,
    last_text: str,
    turns: int,
    executed: list[str],
    usage: dict[str, int],
    metrics: dict[str, int],
    limit: int | None = None,
) -> RunResult | None:
    """`RunResult` de parada quando a maratona de leitura estourou.

    `limit` é o freio do agente (`Agent.read_marathon_limit`, vindo de
    `HARNESS_READ_MARATHON_LIMIT`); None usa a constante do módulo. 0 desliga.
    """
    limite = effective_limit(limit)

    if not limite or streak < limite:
        return None

    return RunResult(
        turns=turns,
        final_message=_with_note(
            last_text, READ_MARATHON_MESSAGE.format(limit=limite)
        ),
        stopped_reason=STOP_READ_MARATHON,
        tool_calls=executed,
        usage=usage,
        metrics=metrics,
    )
