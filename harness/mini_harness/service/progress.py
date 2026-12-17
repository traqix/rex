"""Structured progress events emitted by the worker."""


from __future__ import annotations

import time
from typing import Any

from ..agent import brief, notice_kind
from ..toolview import tool_target, tool_text
from .protocol import (
    MSG_PROGRESS,
)

class Progress:
    """Andamento do turno: vai para o protocolo (o cliente mostra) e para o log.

    Sem isso o turno era uma caixa preta: o chat só mostrava "trabalhando há Ns"
    e o log ficava mudo entre `turno inicio` e `turno ok`.
    """

    def __init__(
        self,
        emit=None,
        *,
        logger=None,
        agent: str = "",
        counter: list[int] | None = None,
    ) -> None:
        self._emit = emit
        self._logger = logger
        self._agent = agent
        # Cronômetro por ferramenta: nome -> (início, alvo)
        self._started: dict[str, tuple[float, str]] = {}
        # Contador compartilhado entre os agentes da equipe (`seq` ordena).
        self._counter = counter if counter is not None else [0]

    def child(self, agent: str) -> "Progress":
        """Mesma saída, marcada com o nome do agente (equipe)."""
        return Progress(
            self._emit,
            logger=self._logger,
            agent=agent,
            counter=self._counter,
        )

    def send(
        self,
        stage: str,
        *,
        text: str | None = None,
        log: str | None = None,
        **info: Any,
    ) -> None:
        # `text` é a frase curta que aparece no chat; `log` é o detalhe maior
        # que vai para o arquivo de log.
        short = text or log or stage

        if self._emit is not None:
            self._counter[0] += 1
            payload: dict[str, Any] = {
                "type": MSG_PROGRESS,
                "stage": stage,
                "agent": self._agent,
                # `text` é o rótulo curto que o serviço mostra no /status.
                "text": short,
                "seq": self._counter[0],
            }
            payload.update(info)

            try:
                self._emit(payload)
            except Exception:  # progresso nunca derruba o turno
                pass

        if self._logger is not None:
            self._logger.info(
                "ANDAMENTO%s | %s",
                f" [{self._agent}]" if self._agent else "",
                log or short,
            )

    # -- ganchos usados pelo Agent/Team ---------------------------------

    def iteration(self, number: int) -> None:
        self.send(
            "llm",
            iteration=number,
            text=f"pensando (iteração {number})",
        )

    def tool_start(self, name: str, arguments: dict[str, Any] | None = None) -> None:
        target = tool_target(name, arguments)
        self._started[name] = (time.time(), target)
        self.send(
            "tool",
            name=name,
            target=target,
            text=tool_text(name, target),
            log=f"{name} inicio | alvo={target or '-'} | args={brief(arguments or {}, 120)}",
        )

    def tool_done(self, name: str, result: str) -> None:
        started, target = self._started.pop(name, (None, ""))

        if started is None or notice_kind(result):
            # Duas situações em que NÃO houve execução de verdade:
            # - `started is None`: a ferramenta não rodou (barrada pela trava
            #   de loop ou servida do cache) — quem relata é `tool_blocked`;
            # - `notice_kind`: o "resultado" é o aviso da trava.
            # Sem esta saída, o chat mostrava "leu X (0.0s)" (às vezes sem
            # nem o alvo) igualzinho a uma leitura real, e o loop ficava
            # invisível para quem estava olhando.
            return

        took = round(time.time() - started, 1)
        texto = tool_text(name, target, done=True, took=took)
        detail = brief(result, 120)
        self.send(
            "tool_done",
            name=name,
            target=target,
            detail=detail,
            took=took,
            text=texto,
            log=f"{texto} | resultado={detail}",
        )

    # Como cada tipo de barreira aparece no chat.
    KIND_LABEL: dict[str, str] = {
        "repetido": "repetido",
        "releitura": "releitura em círculo",
        "duplicado": "resultado duplicado",
        "cache": "do cache",
    }

    def tool_blocked(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        kind: str = "repetido",
    ) -> None:
        """A ferramenta NÃO rodou (hook `on_tool_skip` do Agent).

        Aparece no chat como `repetido: lendo agent.py:520-559` — é o sinal de
        que o modelo está tentando fazer de novo o que já fez, que é o
        sintoma dos loops de iteração.
        """
        target = tool_target(name, arguments)
        rotulo = self.KIND_LABEL.get(kind, kind)
        texto = f"{rotulo}: {tool_text(name, target)}".strip()

        self.send(
            "tool_blocked",
            name=name,
            target=target,
            kind=kind,
            text=texto,
            log=(
                f"{name} NAO EXECUTOU ({kind}) | alvo={target or '-'} | "
                f"args={brief(arguments or {}, 120)}"
            ),
        )

    def round_start(self, agent: str, round_no: int) -> None:
        self.child(agent).send(
            "round",
            round=round_no,
            log=f"entra na rodada {round_no}",
        )
