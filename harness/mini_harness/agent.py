"""Loop do agente: conversa com o modelo e executa ferramentas."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .llm import LLM
from .tools import ToolBox

STOP_COMPLETED = "completed"
STOP_MAX_TURNS = "max_turns"
STOP_LLM_ERROR = "llm_error"
# Paradas "macias": o turno termina com uma resposta explicando o motivo
# (não é falha — o serviço devolve isso como turno concluído).
STOP_READ_ONLY = "read_only_limit"
STOP_STALLED = "stalled"
STOP_DEADLINE = "deadline"

SOFT_STOPS = frozenset({STOP_READ_ONLY, STOP_STALLED, STOP_DEADLINE})

# Orçamento de contexto (ver Config.max_tool_chars / Config.tool_keep_full).
TOOL_KEEP_FULL = 4

# Depois de N iterações só lendo/listando, sem escrever/editar nada nem rodar
# comando, o agente recebe um aviso para sair do loop de leitura.
READ_ONLY_NUDGE_AFTER = 12

# Ferramentas que mudam algum estado (o resto é leitura).
WRITE_TOOLS = frozenset({"write_file", "edit_file", "create_directory", "run_command"})

# Parada dura do turno quando só há leitura (conta iterações seguidas de
# leitura depois do primeiro aviso: 12 + 12).
READ_ONLY_HARD_STOP = 2 * READ_ONLY_NUDGE_AFTER

# Iterações seguidas sem informação nova (ferramenta repetida ou comando
# bloqueado) antes de parar — é o que evita 100 iterações sem efeito.
STALL_LIMIT = 6

REPEAT_TOOL_MESSAGE = (
    "Você já chamou {name} com estes mesmos argumentos nesta mensagem e o "
    "resultado está acima no histórico — repetir não muda nada. Use outro "
    "argumento, faça a mudança (write_file/edit_file) ou responda ao usuário."
)

DUPLICATE_RESULT_MESSAGE = (
    "Resultado idêntico ao de uma chamada anterior nesta mensagem ({name}): "
    "nada mudou. Não repita — faça a mudança (write_file/edit_file) ou "
    "responda ao usuário."
)

# Comando que roda sem imprimir nada devolve sempre o mesmo
# "EXIT CODE: 0 / STDOUT vazio / STDERR vazio": isso não é "repetido".
TRIVIAL_SHELL_RESULT_CHARS = 40


def _is_trivial_result(text: str) -> bool:
    return text.startswith("EXIT CODE:") and len(text) <= TRIVIAL_SHELL_RESULT_CHARS

READ_ONLY_STOP_MESSAGE = (
    "Parei: foram {turns} iterações seguidas só lendo/listando, sem nenhuma "
    "escrita, edição ou comando que mudasse algo. Diga o que já apurou e o "
    "que falta decidir — ou faça a mudança na próxima mensagem."
)

STALLED_STOP_MESSAGE = (
    "Parei: {turns} iterações seguidas sem informação nova (ferramenta "
    "repetida ou comando bloqueado). O que já foi apurado está no histórico; "
    "diga o que falta ou peça autorização para o comando bloqueado."
)

DEADLINE_STOP_MESSAGE = (
    "Parei antes do limite de tempo do turno para não ser cortado no meio. "
    "O que já foi feito está no histórico — peça para continuar de onde parou."
)

READ_ONLY_NUDGE_MESSAGE = (
    "AVISO: você já fez {turns} iterações só lendo/inspecionando, sem nenhuma "
    "escrita, edição ou comando. Pare de reler: faça a mudança agora "
    "(write_file/edit_file/create_directory/run_command) ou responda ao "
    "usuário explicando o que falta."
)


def _with_note(last_text: str, note: str) -> str:
    """Junta o que o modelo já disse com a explicação da parada."""
    texto = (last_text or "").strip()

    return f"{texto}\n\n{note}" if texto else note


def clip_tool_output(text: str, limit: int | None) -> str:
    """Limita o resultado que entra no contexto (o resto vira aviso)."""
    if not limit or limit <= 0 or len(text) <= limit:
        return text

    return text[:limit] + f"\n… (truncado: {len(text) - limit} caracteres omitidos)"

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
16. Não releia o mesmo arquivo com os mesmos argumentos: o resultado já está
    no histórico — repetir só gasta contexto.
17. Se já leu o suficiente para decidir, aja: escreva ou edite a mudança
    agora, antes de abrir mais arquivos.
18. Se algo deu errado ou travou, diga/escreva o que falhou (arquivo, erro,
    o que vai fazer) em vez de continuar lendo sem produzir mudança.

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
        max_tool_chars: int | None = None,
        tool_keep_full: int = TOOL_KEEP_FULL,
        deadline: float | None = None,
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
        # Orçamento de contexto: quanto de cada resultado de ferramenta entra
        # no prompt e quantos ficam inteiros (os antigos viram stub).
        self.max_tool_chars = int(max_tool_chars) if max_tool_chars else None
        self.tool_keep_full = max(0, int(tool_keep_full))
        # `time.monotonic()` em que o turno deve parar (None = sem prazo).
        # Assim o agente fecha com uma resposta em vez de ser morto pelo
        # timeout do serviço (504) no meio do trabalho.
        self.deadline = deadline
        self.on_assistant = on_assistant
        self.on_tool_result = on_tool_result
        self.on_error = on_error
        # Andamento (usado pelo serviço para o cliente mostrar progresso).
        self.on_iteration = on_iteration
        self.on_tool_call = on_tool_call

        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]

        # Qual ferramenta gerou cada `role: tool` (tool_call_id -> nome), para
        # o stub dos resultados antigos dizer o que foi omitido.
        self._tool_names: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Histórico
    # ------------------------------------------------------------------

    def reset(self) -> None:
        """Descarta o histórico, mantendo apenas o prompt de sistema."""
        self.messages = [
            {"role": "system", "content": self.system_prompt}
        ]
        self._tool_names.clear()

    # ------------------------------------------------------------------
    # Orçamento de contexto
    # ------------------------------------------------------------------

    def _stub_old_tool_results(self) -> None:
        """Troca resultados antigos de ferramenta por um stub de uma linha.

        Só os últimos `tool_keep_full` ficam inteiros. Sem isso, um turno com
        muitas iterações carrega no contexto todo o conteúdo já lido (um
        `read_file` pode trazer centenas de KB) a cada nova chamada ao modelo.
        """
        if self.tool_keep_full <= 0:
            return

        indices = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "tool"
        ]

        antigos = indices[: max(0, len(indices) - self.tool_keep_full)]

        for index in antigos:
            message = self.messages[index]
            conteudo = message.get("content") or ""

            if conteudo.startswith("[resultado antigo"):
                continue

            ident = message.get("tool_call_id") or ""
            nome = self._tool_names.get(ident, "ferramenta")
            message["content"] = (
                f"[resultado antigo de {nome} omitido — {len(conteudo)} "
                f"caracteres; chame {nome} de novo se precisar]"
            )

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
        # Trava de loop: mesma ferramenta com os mesmos argumentos não roda
        # duas vezes dentro da mesma mensagem.
        seen_calls: set[tuple[str, str]] = set()
        # Resultados já devolvidos nesta mensagem (digest -> nome da ferramenta):
        # o mesmo texto de novo = nenhuma informação nova.
        seen_results: dict[str, str] = {}
        read_only = 0
        nudged = False
        stalled = 0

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

            # Prazo do turno: melhor fechar com resposta do que ser morto pelo
            # timeout do serviço (o worker é descartado e a resposta se perde).
            if self.deadline is not None and time.monotonic() >= self.deadline:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(last_text, DEADLINE_STOP_MESSAGE),
                    stopped_reason=STOP_DEADLINE,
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

            novo = False  # esta iteração trouxe alguma informação nova?

            for call in calls:
                call_id, name, raw_arguments = self._read_call(call)
                arguments, parse_error = self._parse_arguments(raw_arguments)

                if parse_error:
                    result = f"Argumentos inválidos (JSON): {parse_error}"
                else:
                    chave = (name, json.dumps(arguments, sort_keys=True, default=str))

                    if chave in seen_calls:
                        # Loop de releitura: devolve o aviso em vez de repetir
                        # a ferramenta (o resultado anterior já está no
                        # histórico).
                        result = REPEAT_TOOL_MESSAGE.format(name=name)
                    else:
                        seen_calls.add(chave)

                        if self.on_tool_call:
                            try:
                                self.on_tool_call(name, arguments)
                            except Exception:  # progresso nunca derruba o loop
                                pass

                        result = self.toolbox.execute(name, arguments)

                        texto = str(result)
                        digest = hashlib.sha1(
                            texto.encode("utf-8", errors="replace")
                        ).hexdigest()

                        if not _is_trivial_result(texto) and digest in seen_results:
                            # Comando diferente, resultado idêntico: nada de
                            # novo (ex.: mesmo arquivo relido, mesmo comando
                            # bloqueado de novo).
                            result = DUPLICATE_RESULT_MESSAGE.format(name=name)
                        else:
                            seen_results[digest] = name
                            novo = True

                executed.append(name)

                if name in WRITE_TOOLS:
                    read_only = 0
                else:
                    read_only += 1

                if self.on_tool_result:
                    self.on_tool_result(name, result)

                self._tool_names[call_id] = name

                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": clip_tool_output(str(result), self.max_tool_chars),
                    }
                )

                # Contexto sob controle: só os últimos `tool_keep_full`
                # resultados ficam inteiros dentro do turno.
                self._stub_old_tool_results()

            # Insistiu só em leitura? Um aviso, uma vez, para não ficar em
            # loop de reler sem nunca escrever.
            if (
                not nudged
                and read_only >= READ_ONLY_NUDGE_AFTER
                and self.messages[-1].get("role") == "tool"
            ):
                nudged = True
                self.messages.append(
                    {
                        "role": "user",
                        "content": READ_ONLY_NUDGE_MESSAGE.format(turns=turn),
                    }
                )

            # Nada novo nesta iteração (repetida ou bloqueada)? Conta e, se
            # insistir, para o turno com uma resposta em vez de insistir 100x.
            stalled = 0 if novo else stalled + 1

            if stalled >= STALL_LIMIT:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, STALLED_STOP_MESSAGE.format(turns=stalled)
                    ),
                    stopped_reason=STOP_STALLED,
                    tool_calls=executed,
                    usage=usage,
                )

            # Passou do teto duro de leitura: fecha aqui (o aviso já foi dado).
            if read_only >= READ_ONLY_HARD_STOP:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, READ_ONLY_STOP_MESSAGE.format(turns=turn)
                    ),
                    stopped_reason=STOP_READ_ONLY,
                    tool_calls=executed,
                    usage=usage,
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
