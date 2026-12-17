"""Public Agent object composed from focused context, read, and turn units."""

from __future__ import annotations

from .constants import *

import json
from collections import OrderedDict
from typing import Any, Callable, Optional

from ..llm import LLM
from ..tools import ToolBox
from .context import AgentContextMixin
from .readstate import AgentReadMixin
from .turn import AgentTurnMixin


class Agent(AgentContextMixin, AgentReadMixin, AgentTurnMixin):
    def __init__(
        self,
        llm: LLM,
        toolbox: ToolBox,
        system_prompt: str,
        *,
        max_turns: int | None = None,
        max_tokens: int = 0,
        max_tool_chars: int | None = None,
        tool_keep_full: int = TOOL_KEEP_FULL,
        context_budget: int | None = CONTEXT_BUDGET,
        deadline: float | None = None,
        stagnation_limit: int | None = STAGNATION_LIMIT,
        turn_ceiling: int | None = TURN_CEILING,
        read_marathon_limit: int | None = READ_MARATHON_LIMIT,
        max_turn_tokens: int | None = None,
        max_model_calls: int | None = None,
        context_builder: Optional[Callable[[str], Any]] = None,
        on_assistant: Optional[OnAssistant] = None,
        on_tool_result: Optional[OnToolResult] = None,
        on_error: Optional[OnError] = None,
        on_iteration: Optional[OnIteration] = None,
        on_tool_call: Optional[OnToolCall] = None,
        on_tool_skip: Optional[OnToolSkip] = None,
    ) -> None:
        self.llm = llm
        self.toolbox = toolbox
        self.system_prompt = system_prompt

        # `None` (padrão) = sem limite de iterações. Um inteiro positivo limita.
        self.max_turns = int(max_turns) if max_turns and int(max_turns) > 0 else None
        # 0 = sem limite de tokens por resposta (o provedor decide).
        self.max_tokens = max(0, int(max_tokens))
        # Orçamento de contexto: quanto de cada resultado de ferramenta entra
        # no prompt e quantos ficam inteiros (os antigos viram stub).
        self.max_tool_chars = int(max_tool_chars) if max_tool_chars else None
        self.tool_keep_full = max(0, int(tool_keep_full))
        # Teto de chars do contexto do turno (0/None = sem teto).
        self.context_budget = max(0, int(context_budget)) if context_budget else 0
        # `time.monotonic()` em que o turno deve parar (None = sem prazo).
        # Assim o agente fecha com uma resposta em vez de ser morto pelo
        # timeout do serviço (504) no meio do trabalho.
        self.deadline = deadline
        # Freio de estagnação: voltas seguidas sem informação nova (0 = sem
        # freio). None = usa `STAGNATION_LIMIT` (igual ao freio de maratona).
        self.stagnation_limit = (
            STAGNATION_LIMIT
            if stagnation_limit is None
            else max(0, int(stagnation_limit))
        )
        # Teto de voltas quando `max_turns` é None (0 = sem teto).
        self.turn_ceiling = max(0, int(turn_ceiling or 0))
        # Freio da maratona de leitura (ver `marathon`): voltas SEGUIDAS só
        # lendo/buscando. None = usa `READ_MARATHON_LIMIT`; 0 = desligado.
        self.read_marathon_limit = (
            READ_MARATHON_LIMIT
            if read_marathon_limit is None
            else max(0, int(read_marathon_limit))
        )
        self.max_turn_tokens = (
            int(max_turn_tokens) if max_turn_tokens and int(max_turn_tokens) > 0 else None
        )
        self.max_model_calls = (
            int(max_model_calls) if max_model_calls and int(max_model_calls) > 0 else None
        )
        self.context_builder = context_builder
        self.on_assistant = on_assistant
        self.on_tool_result = on_tool_result
        self.on_error = on_error
        # Andamento (usado pelo serviço para o cliente mostrar progresso).
        self.on_iteration = on_iteration
        self.on_tool_call = on_tool_call
        # Só dispara quando a ferramenta NÃO roda (trava de loop): é o sinal
        # que quem olha o chat precisa ver para perceber um loop de iteração.
        self.on_tool_skip = on_tool_skip

        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]

        # Índice da mensagem do usuário que abriu o turno atual: o orçamento
        # de contexto vale para o turno, não para o histórico do chat.
        self._turn_start = 1

        # Qual ferramenta gerou cada `role: tool` (tool_call_id -> nome), para
        # o stub dos resultados antigos dizer o que foi omitido.
        self._tool_names: dict[str, str] = {}
        # Chave (ferramenta+argumentos) de cada chamada, por tool_call_id, e
        # quais dessas já tiveram o resultado stubado — rever um resultado
        # stubado é permitido; repetir um que está no contexto não.
        self._call_keys: dict[str, tuple[str, str]] = {}
        self._call_arguments: dict[str, tuple[str, dict[str, Any]]] = {}
        self._call_versions: dict[
            str, dict[str, tuple[str, tuple[int, ...]]]
        ] = {}
        self._stubbed_keys: set[tuple[str, str]] = set()
        # Quantas vezes cada resultado já foi "revivido" do cache (ver
        # `AgentTurnMixin.run`): uma revivência é útil, a segunda é laço.
        self._revived: dict[tuple[str, str], int] = {}
        # Resultado integral das chamadas que já saíram da janela do contexto.
        # Rever uma chamada stubada devolve ISTO, sem reexecutar a ferramenta:
        # reler o mesmo arquivo do disco daria o mesmo texto e custaria mais
        # uma volta (o modelo relia o mesmo arquivo 5-7 vezes por turno).
        self._result_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._result_cache_versions: dict[
            tuple[str, str], dict[str, tuple[str, tuple[int, ...]]]
        ] = {}
        self._result_cache_chars = 0

    def reset(self) -> None:
        """Descarta o histórico, mantendo apenas o prompt de sistema."""
        self.messages = [
            {"role": "system", "content": self.system_prompt}
        ]
        self._tool_names.clear()
        self._call_keys.clear()
        self._call_arguments.clear()
        self._call_versions.clear()
        self._stubbed_keys.clear()
        self._revived.clear()
        self._result_cache.clear()
        self._result_cache_versions.clear()
        self._result_cache_chars = 0
        self._turn_start = 1

    @staticmethod
    def _clean_assistant(message: dict[str, Any]) -> dict[str, Any]:
        cleaned: dict[str, Any] = {
            "role": "assistant",
            "content": message.get("content") or "",
        }

        if message.get("tool_calls"):
            cleaned["tool_calls"] = message["tool_calls"]

        return cleaned

    @staticmethod
    def _read_call(call: dict[str, Any]) -> tuple[str, str, str]:
        function = call.get("function") or {}

        return (
            call.get("id") or "",
            function.get("name") or "",
            function.get("arguments") or "",
        )

    @staticmethod
    def _parse_arguments(raw: str) -> tuple[dict[str, Any], Optional[str]]:
        text = (raw or "").strip()

        if not text:
            return {}, None

        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            return {}, f"{exc.msg} (posição {exc.pos})"

        if not isinstance(value, dict):
            return {}, "esperado um objeto JSON"

        return value, None
