"""Loop do agente: conversa com o modelo e executa ferramentas."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .llm import LLM
from .tools import ToolBox

STOP_COMPLETED = "completed"
STOP_MAX_TURNS = "max_turns"
STOP_LLM_ERROR = "llm_error"

OnAssistant = Callable[[str], None]
OnToolResult = Callable[[str, str], None]
OnError = Callable[[Exception], None]
OnIteration = Callable[[int], None]
OnToolCall = Callable[[str, dict[str, Any]], None]


def build_system_prompt(workspace_root: str | Path) -> str:
    """Prompt de sistema com o contrato de trabalho do agente."""
    return f"""Você é um agente de programação autônomo, semelhante ao Claude Code.

Seu workspace é:
{Path(workspace_root).resolve()}

SISTEMA OPERACIONAL: {_platform_label()}.
TERMINAL: PowerShell.

FERRAMENTAS:
- list_files: listar arquivos.
- create_directory: criar diretórios.
- read_file: ler arquivos.
- write_file: criar ou sobrescrever arquivos.
- edit_file: editar trechos específicos.
- run_command: executar comandos PowerShell.

REGRAS DE TRABALHO:
1. Antes de modificar um projeto, inspecione sua estrutura.
2. Leia os arquivos relevantes antes de editá-los.
3. Prefira edit_file para alterações pequenas.
4. Use write_file para arquivos novos ou reescritas completas.
5. Crie diretórios quando necessário.
6. Use comandos compatíveis com Windows PowerShell.
7. Depois de modificar código, execute testes quando apropriado.
8. Analise erros reais e tente corrigi-los.
9. Nunca afirme que executou algo sem receber o resultado.
10. Não apague arquivos nem faça operações destrutivas.
11. Trabalhe somente dentro do workspace.
12. Faça várias chamadas de ferramentas quando necessário.
13. Não pare depois de criar um arquivo se a tarefa exigir testes.
14. Seja objetivo nas explicações.
15. Não invente conteúdo de arquivos.

Você tem acesso às ferramentas, não ao computador diretamente.
Para realizar qualquer ação, solicite a ferramenta correspondente.
"""


def brief(value: Any, limit: int = 160) -> str:
    """Texto em uma linha só, truncado — para log e linha de progresso."""
    text = " ".join(str(value).split())

    if len(text) <= limit:
        return text

    return text[: limit - 1] + "…"


def _platform_label() -> str:
    import platform

    system = platform.system()
    if system == "Windows":
        return "Windows 10/11"
    return system or "desconhecido"


@dataclass
class RunResult:
    """Resumo de uma rodada de conversa."""

    turns: int
    final_message: str
    stopped_reason: str
    tool_calls: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.stopped_reason == STOP_COMPLETED


class Agent:
    """Conversa com o modelo e executa as ferramentas pedidas por ele."""

    def __init__(
        self,
        llm: LLM,
        toolbox: ToolBox,
        system_prompt: str,
        *,
        max_turns: int | None = None,
        max_tokens: int = 8000,
        on_assistant: Optional[OnAssistant] = None,
        on_tool_result: Optional[OnToolResult] = None,
        on_error: Optional[OnError] = None,
        on_iteration: Optional[OnIteration] = None,
        on_tool_call: Optional[OnToolCall] = None,
    ) -> None:
        self.llm = llm
        self.toolbox = toolbox
        self.system_prompt = system_prompt

        # `None` (padrão) = sem limite de iterações. Um inteiro positivo limita.
        self.max_turns = int(max_turns) if max_turns and int(max_turns) > 0 else None
        self.max_tokens = int(max_tokens)
        self.on_assistant = on_assistant
        self.on_tool_result = on_tool_result
        self.on_error = on_error
        # Andamento (usado pelo serviço para o cliente mostrar progresso).
        self.on_iteration = on_iteration
        self.on_tool_call = on_tool_call

        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]

    # ------------------------------------------------------------------
    # Histórico
    # ------------------------------------------------------------------

    def reset(self) -> None:
        """Descarta o histórico, mantendo apenas o prompt de sistema."""
        self.messages = [
            {"role": "system", "content": self.system_prompt}
        ]

    # ------------------------------------------------------------------
    # Loop
    # ------------------------------------------------------------------

    def run(self, user_message: str) -> RunResult:
        text = (user_message or "").strip()

        if not text:
            raise ValueError("Mensagem do usuário vazia.")

        self.messages.append({"role": "user", "content": text})

        executed: list[str] = []
        last_text = ""
        usage: dict[str, int] = {}
        turn = 0

        def add_usage(message: dict[str, Any]) -> None:
            counters = message.get("usage")

            if not isinstance(counters, dict):
                return

            for key, value in counters.items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value

        while True:
            if self.max_turns is not None and turn >= self.max_turns:
                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_MAX_TURNS,
                    tool_calls=executed,
                    usage=usage,
                )

            turn += 1

            if self.on_iteration:
                try:
                    self.on_iteration(turn)
                except Exception:  # progresso nunca derruba o loop
                    pass

            try:
                message = self.llm.complete(
                    self.messages, self.toolbox.specs(), self.max_tokens
                )
            except Exception as exc:
                if self.on_error:
                    self.on_error(exc)
                return RunResult(
                    turns=turn,
                    final_message=f"Falha ao consultar o modelo: {exc}",
                    stopped_reason=STOP_LLM_ERROR,
                    tool_calls=executed,
                    usage=usage,
                )

            add_usage(message)

            self.messages.append(self._clean_assistant(message))

            content = message.get("content") or ""
            if content:
                last_text = content
                if self.on_assistant:
                    self.on_assistant(content)

            calls = message.get("tool_calls") or []
            if not calls:
                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_COMPLETED,
                    tool_calls=executed,
                    usage=usage,
                )

            for call in calls:
                call_id, name, raw_arguments = self._read_call(call)
                arguments, parse_error = self._parse_arguments(raw_arguments)

                if parse_error:
                    result = f"Argumentos inválidos (JSON): {parse_error}"
                else:
                    if self.on_tool_call:
                        try:
                            self.on_tool_call(name, arguments)
                        except Exception:  # progresso nunca derruba o loop
                            pass

                    result = self.toolbox.execute(name, arguments)

                executed.append(name)

                if self.on_tool_result:
                    self.on_tool_result(name, result)

                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": str(result),
                    }
                )

    # ------------------------------------------------------------------
    # Normalização
    # ------------------------------------------------------------------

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
