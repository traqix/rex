"""Loop do agente: conversa com o modelo e executa ferramentas."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .llm import LLM
from .tools import ToolBox

STOP_COMPLETED = "completed"
STOP_MAX_TURNS = "max_turns"
STOP_LLM_ERROR = "llm_error"
# Parada "macias": o turno termina com uma resposta explicando o motivo
# (não é falha — o serviço devolve isso como turno concluído).
STOP_DEADLINE = "deadline"
STOP_STAGNATED = "stagnated"
STOP_TURN_CEILING = "turn_ceiling"
STOP_TOKEN_BUDGET = "token_budget"
STOP_CALL_BUDGET = "call_budget"

SOFT_STOPS = frozenset(
    {STOP_DEADLINE, STOP_STAGNATED, STOP_TURN_CEILING, STOP_TOKEN_BUDGET, STOP_CALL_BUDGET}
)

# Orçamento de contexto (ver Config.max_tool_chars / Config.tool_keep_full).
TOOL_KEEP_FULL = 4

# Teto de caracteres do contexto de UM turno (fora o prompt de sistema). É o
# freio de emergência: num turno longo, o contexto é redistribuído para não
# reenviar centenas de KB ao modelo a cada iteração. 0 = sem teto.
CONTEXT_BUDGET = 40_000

# Argumentos maiores que isso (conteúdo de write_file, listas de batch) viram
# stub quando a mensagem já está fora da janela — o conteúdo está no disco
# (resultado da ferramenta), não precisa voltar inteiro em cada chamada.
ARG_STUB_THRESHOLD = 600

# Marca dos resultados já compactados (usada para não recomputar e para
# permitir reler o que saiu do contexto).
STUB_PREFIX = "[resultado antigo"

# Mensagem que substitui os argumentos de uma chamada antiga e volumosa.
OMITTED_ARGS = (
    '{{"omitido": "argumentos de {name} omitidos do contexto '
    '({chars} caracteres)"}}'
)

# Nada aqui limita iterações: o agente roda até o modelo responder sem
# ferramenta (ou até `max_turns`, se alguém definir). As travas abaixo são só
# de repetição — servem para não gastar duas vezes o mesmo token — mais o
# freio de estagnação (STAGNATION_LIMIT), que fecha o turno quando as voltas
# param de trazer informação nova.

REPEAT_TOOL_MESSAGE = (
    "Você já chamou {name} com estes mesmos argumentos nesta mensagem e o "
    "resultado está acima no histórico — repetir não muda nada. Use outro "
    "argumento, faça a mudança (write_file/edit_file) ou responda ao usuário."
)

DUPLICATE_RESULT_MESSAGE = (
    "Resultado idêntico ao de uma chamada anterior nesta mensagem ({name}): "
    "nada mudou. Siga com outra ação ou responda ao usuário."
)

STALE_TOOL_MESSAGE = (
    "Você já releu {name} com estes mesmos argumentos nesta mensagem e o "
    "resultado voltou a sair do contexto — reler de novo não acrescenta nada. "
    "Se precisa de um trecho específico, chame com outros argumentos "
    "(read_file com offset/limit, search_text com pattern) ou faça a mudança "
    "(write_file/edit_file) e responda ao usuário."
)

# Cache de resultados já vistos pelo modelo. Replays são permitidos quando a
# compactação removeu o conteúdo, mas o cache tem limites de memória.
MAX_CACHED_TOOL_RESULTS = 64
MAX_CACHED_TOOL_CHARS = 8 * 1024 * 1024

# Voltas seguidas sem NENHUMA informação nova (só avisos de repetição/duplicado):
# freio para o turno terminar com uma resposta em vez de ser cancelado no meio.
# 0 = sem freio.
STAGNATION_LIMIT = 10

STAGNATION_STOP_MESSAGE = (
    "Parei porque as últimas voltas não trouxeram dados novos nem uma ação "
    "que alterasse o trabalho. O que já foi feito continua no histórico; "
    "peça para continuar de onde parou."
)

# Sem teto de iterações por padrão. `max_turns`/`turn_ceiling` continuam
# disponíveis como limites explícitos; estagnação barra apenas ciclos sem
# informação ou ação nova.
TURN_CEILING: int | None = None

TURN_CEILING_MESSAGE = (
    "Parei no teto de {limit} voltas deste turno para não rodar em círculo. "
    "O que já foi feito está no histórico — peça para continuar de onde parou "
    "(ou defina HARNESS_MAX_TURNS para um limite próprio)."
)
TOKEN_BUDGET_MESSAGE = (
    "Parei ao atingir o orçamento de {limit} tokens neste turno. "
    "O histórico e o trabalho concluído foram preservados."
)
CALL_BUDGET_MESSAGE = (
    "Parei ao atingir o limite de {limit} chamadas ao modelo neste turno. "
    "O histórico e o trabalho concluído foram preservados."
)

# Avisos de loop: prefixo -> tipo. Servem para o andamento do turno (chat/log)
# dizer "repetido: lendo X" em vez de um "leu X (0.0s)" que esconde o loop.
_LOOP_NOTICES: tuple[tuple[str, str], ...] = (
    ("repetido", REPEAT_TOOL_MESSAGE.split("{name}")[0]),
    ("releitura", STALE_TOOL_MESSAGE.split("{name}")[0]),
    ("duplicado", DUPLICATE_RESULT_MESSAGE.split("{name}")[0]),
)


def notice_kind(result: str) -> str:
    """Que aviso de loop é este resultado ('repetido'/'releitura'/'duplicado').

    '' quando é um resultado normal de ferramenta.
    """
    texto = str(result or "")

    for tipo, prefixo in _LOOP_NOTICES:
        if texto.startswith(prefixo):
            return tipo

    return ""


# Comando que roda sem imprimir nada devolve sempre o mesmo
# "EXIT CODE: 0 / STDOUT vazio / STDERR vazio": isso não é "repetido".
TRIVIAL_SHELL_RESULT_CHARS = 40


def _is_trivial_result(text: str) -> bool:
    return text.startswith("EXIT CODE:") and len(text) <= TRIVIAL_SHELL_RESULT_CHARS

DEADLINE_STOP_MESSAGE = (
    "Parei antes do limite de tempo do turno para não ser cortado no meio. "
    "O que já foi feito está no histórico — peça para continuar de onde parou."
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
# Chamada BARrada pela trava de loop: (ferramenta, argumentos, tipo do aviso).
OnToolSkip = Callable[[str, dict[str, Any], str], None]
OnError = Callable[[Exception], None]
OnIteration = Callable[[int], None]
OnToolCall = Callable[[str, dict[str, Any]], None]


def build_system_prompt(workspace_root: str | Path) -> str:
    """Prompt de sistema com o contrato de trabalho do agente."""
    return f"""Você é um agente de programação autônomo no terminal.

Workspace: {Path(workspace_root).resolve()}
Sistema: {_platform_label()}. Terminal: PowerShell.

FERRAMENTAS: list_files, create_directory, read_file(offset/limit), read_files,
search_text(pattern, path, context), project_map, search_symbols, read_symbol,
inspect_code(query), write_file, edit_file, batch, run_command.

CONTEXTO LOCAL: o Harness pode anexar resultados determinÃ­sticos do Ã­ndice
AST, caminhos/linhas explÃ­citos e busca lexical antes da primeira chamada.
Trate isso como evidÃªncia com origem indicada; busque mais sÃ³ quando faltar
informaÃ§Ã£o para a tarefa.

ECONOMIA (cada ida ao modelo reenvia TODO o contexto — picotar uma operação
por linha é o que estoura crédito e tempo):
- A UNIDADE DE TRABALHO É A VOLTA, NÃO A OPERAÇÃO. Pense no que fazer em
  seguida como um PACOTE e execute-o inteiro numa volta.
- Use `batch` SEMPRE que houver 2+ operações independentes: `batch` recebe
  `calls: [{{"tool": nome, "args": {{...}}}}, ...]` (até 12). Ex.: criar a pasta
  + escrever 3 arquivos + rodar o teste = 1 chamada `batch` — tudo na MESMA resposta,
  não 5 voltas. Só não use quando a operação seguinte depende do resultado da
  anterior.
- Ler/buscar/listar: read_file (offset/limit para faixas), read_files (vários
  arquivos), search_text (context=N traz as linhas vizinhas), list_files
  (recursive/pattern). NÃO use run_command com Get-Content, Select-String,
  Get-ChildItem, type ou findstr — cada um é uma volta a mais e vem com uma
  [DICA] pedindo a ferramenta certa.
- CÓDIGO PYTHON: use `project_map` na 1ª volta para se localizar (pastas,
  arquivos, símbolos de topo, imports locais, entradas e testes), `search_symbols`
  para achar uma função/classe pelo nome e `read_symbol(name, depth=1)` para ver
  o código dela já com as funções aninhadas, as dependências resolvidas e
  (references=True) quem a chama. É uma leitura só, do índice local — não abra
  arquivos inteiros para descobrir onde está algo nem para ver o que uma função
  chama.
- Não releia o mesmo arquivo nem repita comando com os mesmos argumentos: o
  resultado já está no histórico e repetir devolve um aviso, gastando contexto.
  Se o resultado já saiu da janela, peça só o trecho que falta
  (read_file com offset/limit, search_text com pattern) — reler o arquivo
  inteiro de novo, com os mesmos argumentos, é bloqueado.
- Saída grande de comando vem resumida (cabeçalho + últimas linhas + o
  caminho em .mini-harness/toolout/): leia o resto com read_file(offset, limit)
  ou search_text nesse arquivo em vez de rodar o comando de novo.
- Contexto do turno é limitado: resultados antigos de ferramenta viram
  "[resultado antigo de X omitido …]" e só os últimos ficam inteiros. Se
  precisar rever algo, chame a ferramenta de novo.
- Prefira UM comando que faz tudo (`pytest -x -q` uma vez) a vários comandos
  incrementais. run_command serve para executar/testar (pytest, git, python).
- Leia o suficiente para decidir e AJA: 1 listagem + 1 busca bastam para quase
  tudo. Se já sabe o que mudar, escreva agora e leia o resto no mesmo batch.

REGRAS DE TRABALHO:
1. Inspecione a estrutura antes de modificar; leia o arquivo antes de editá-lo.
2. Prefira edit_file (trecho único) para mudanças pequenas; write_file para
   arquivos novos ou reescritas completas. Crie diretórios quando precisar.
3. Use comandos compatíveis com Windows PowerShell.
4. Depois de modificar código, execute os testes e analise os erros reais.
5. Nunca afirme que executou algo sem ter recebido o resultado da ferramenta.
6. Não apague arquivos nem faça operações destrutivas.
7. Trabalhe somente dentro do workspace.
8. Não pare depois de criar um arquivo se a tarefa exigir testes.
9. Seja objetivo nas explicações e não invente conteúdo de arquivos.
10. Se algo falhar ou travar, diga o que falhou (arquivo, erro) e o que vai
    fazer, em vez de continuar lendo sem produzir mudança.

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
    metrics: dict[str, int] = field(default_factory=dict)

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
        context_budget: int | None = CONTEXT_BUDGET,
        deadline: float | None = None,
        stagnation_limit: int | None = STAGNATION_LIMIT,
        turn_ceiling: int | None = TURN_CEILING,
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
        self.max_tokens = int(max_tokens)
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
        # Freio de estagnação: voltas seguidas sem informação nova (0 = sem freio).
        self.stagnation_limit = max(0, int(stagnation_limit or 0))
        # Teto de voltas quando `max_turns` é None (0 = sem teto).
        self.turn_ceiling = max(0, int(turn_ceiling or 0))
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
        # Resultado integral das chamadas que já saíram da janela do contexto.
        # Rever uma chamada stubada devolve ISTO, sem reexecutar a ferramenta:
        # reler o mesmo arquivo do disco daria o mesmo texto e custaria mais
        # uma volta (o modelo relia o mesmo arquivo 5-7 vezes por turno).
        self._result_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._result_cache_versions: dict[
            tuple[str, str], dict[str, tuple[str, tuple[int, ...]]]
        ] = {}
        self._result_cache_chars = 0

    # ------------------------------------------------------------------
    # Histórico
    # ------------------------------------------------------------------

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
        self._result_cache.clear()
        self._result_cache_versions.clear()
        self._result_cache_chars = 0
        self._turn_start = 1

    # ------------------------------------------------------------------
    # Orçamento de contexto
    # ------------------------------------------------------------------

    def _live_tool_results(self) -> int:
        """Quantos resultados de ferramenta ainda estão inteiros no contexto."""
        return sum(
            1
            for message in self.messages
            if message.get("role") == "tool"
            and not str(message.get("content") or "").startswith(STUB_PREFIX)
        )

    def _context_chars(self) -> int:
        """Tamanho do contexto do TURNO (fora o prompt de sistema e o histórico).

        Só conta o que a compactação controla: as mensagens criadas desde a
        última mensagem do usuário. Se o histórico do chat entrasse na conta,
        uma conversa longa (perto de `HARNESS_HISTORY_LIMIT`) estouraria o
        orçamento em toda iteração — e a compactação passaria a apagar
        resultado de ferramenta que o modelo acabou de receber.
        """
        total = 0

        for message in self.messages[self._turn_start :]:
            content = message.get("content")
            if isinstance(content, str):
                total += len(content)

            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                total += len(str(function.get("arguments") or ""))

        return total

    def _result_source_versions(
        self, name: str, arguments: dict[str, Any], content: str
    ) -> dict[str, tuple[str, tuple[int, ...]]] | None:
        """Return file versions that make a cached tool result valid."""
        paths: set[str] = set()
        if name == "read_file":
            if arguments.get("path"):
                paths.add(str(arguments["path"]))
        elif name == "read_files":
            paths.update(str(path) for path in arguments.get("paths", []) if path)
        elif name == "search_text":
            target = str(arguments.get("path") or ".")
            try:
                resolved = self.toolbox.workspace.resolve(target)
            except WorkspaceError:
                return None
            if not resolved.is_file():
                return None
            paths.add(self.toolbox.workspace.relative(resolved))
        elif name in {"read_symbol", "inspect_code"}:
            paths.update(
                match.group(1).replace("\\", "/")
                for match in re.finditer(r"--- ([^\r\n:]+):\d+-\d+ ---", content)
            )
        else:
            return None

        if not paths:
            return None
        versions: dict[str, tuple[str, tuple[int, ...]]] = {}
        for path in paths:
            normalized = path.replace("\\", "/")
            signature = self.toolbox.workspace.file_version(normalized)
            if signature is None:
                return None
            versions[self._coverage_path(normalized)] = (normalized, signature)
        return versions

    def _cache_result(
        self,
        key: tuple[str, str],
        content: str,
        versions: dict[str, tuple[str, tuple[int, ...]]] | None,
    ) -> None:
        if versions is None or len(content) > MAX_CACHED_TOOL_CHARS:
            self._drop_cached_result(key)
            return
        self._drop_cached_result(key)
        self._result_cache[key] = content
        self._result_cache_versions[key] = versions
        self._result_cache_chars += len(content)
        while self._result_cache and (
            len(self._result_cache) > MAX_CACHED_TOOL_RESULTS
            or self._result_cache_chars > MAX_CACHED_TOOL_CHARS
        ):
            oldest = next(iter(self._result_cache))
            self._drop_cached_result(oldest)

    def _drop_cached_result(self, key: tuple[str, str]) -> None:
        old = self._result_cache.pop(key, None)
        if old is not None:
            self._result_cache_chars -= len(old)
        self._result_cache_versions.pop(key, None)

    def _cached_result_is_current(self, key: tuple[str, str]) -> bool:
        versions = self._result_cache_versions.get(key)
        return bool(versions) and all(
            self.toolbox.workspace.file_version(path) == signature
            for path, signature in versions.values()
        )

    def _compact(self, manter: int, proteger_desde: int | None = None) -> None:
        """Compacta o contexto: só os últimos `manter` resultados ficam inteiros.

        A compactação acontece em BLOCOS (ver `_enforce_context`): cortar a
        cada nova iteração mudaria o prefixo do prompt em cada volta e o
        provedor não consegueria reaproveitar nada do cache.

        `proteger_desde` é o índice da primeira mensagem da volta atual: o que
        o modelo ainda NÃO viu nunca vira stub (ver `run`).
        """
        indices = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "tool"
        ]

        for index in indices[: max(0, len(indices) - manter)]:
            if proteger_desde is not None and index >= proteger_desde:
                continue

            message = self.messages[index]
            conteudo = message.get("content") or ""

            if conteudo.startswith(STUB_PREFIX):
                continue

            ident = message.get("tool_call_id") or ""
            nome = self._tool_names.get(ident, "ferramenta")
            chave = self._call_keys.get(ident)

            if chave is not None:
                self._stubbed_keys.add(chave)
                call = self._call_arguments.get(ident)
                if call is not None:
                    self._cache_result(
                        chave, conteudo, self._call_versions.get(ident)
                    )

            message["content"] = (
                f"[resultado antigo de {nome} omitido — {len(conteudo)} "
                f"caracteres; repita a chamada para rever (o resultado sai do "
                f"cache, sem reexecutar a ferramenta), ou use "
                f"read_file com offset/search_text para o trecho específico]"
            )

        self._stub_old_arguments(manter, proteger_desde)

    def _stub_old_arguments(
        self, manter: int, proteger_desde: int | None = None
    ) -> None:
        """Encolhe os argumentos volumosos das chamadas já fora da janela.

        `role: tool` só carrega o RESULTADO. O conteúdo que o modelo escreveu
        (`write_file`/`edit_file`) e as listas de `batch` vêm nos argumentos
        do assistente e ficavam no contexto até o fim do turno — reenviados
        inteiros a cada iteração, mesmo já gravados em disco.
        """
        pendentes = [
            index
            for index, message in enumerate(self.messages)
            if message.get("role") == "assistant" and message.get("tool_calls")
        ]

        for index in pendentes[: max(0, len(pendentes) - manter)]:
            if proteger_desde is not None and index >= proteger_desde:
                continue

            for call in self.messages[index].get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = str(function.get("arguments") or "")

                if len(arguments) <= ARG_STUB_THRESHOLD:
                    continue

                function["arguments"] = OMITTED_ARGS.format(
                    name=function.get("name") or "ferramenta",
                    chars=len(arguments),
                )

    def _enforce_context(self, proteger_desde: int | None = None) -> None:
        """Mantém o contexto do turno sob controle (em blocos, não a cada volta).

        Duas réguas, para não gastar duas vezes o mesmo token:

        - **quantidade**: enquanto houver menos de `keep + bloco` resultados
          inteiros, nada é tocado; passando disso, tudo menos os últimos
          `tool_keep_full` vira stub de uma linha. Como o corte acontece de
          bloco em bloco, o prefixo enviado ao modelo fica estável entre os
          cortes e o cache de prompt continua batendo.
        - **orçamento**: se o total passar de `context_budget` caracteres, a
          janela encolhe (último recurso) até caber.

        `proteger_desde` blinda as mensagens da volta atual (ver `run`).
        """
        if self.tool_keep_full <= 0:
            return

        bloco = max(2, self.tool_keep_full)
        estourou_quantidade = (
            self._live_tool_results() > self.tool_keep_full + bloco
        )
        estourou_orcamento = (
            self.context_budget > 0
            and self._context_chars() > self.context_budget
        )

        if not (estourou_quantidade or estourou_orcamento):
            return

        manter = self.tool_keep_full
        self._compact(manter, proteger_desde)

        # Orçamento estourado: aperta a janela até caber — mas NUNCA abaixo de
        # 1. Zero aqui significava apagar também o resultado que o modelo
        # acabou de receber: ele ficava sem ver nada do que pediu (só o
        # marcador de "omitido") e repetia a chamada para sempre.
        while (
            self.context_budget > 0
            and self._context_chars() > self.context_budget
            and manter > 1
        ):
            manter -= 1
            self._compact(manter, proteger_desde)

    # ------------------------------------------------------------------
    # Loop
    # ------------------------------------------------------------------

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

    @staticmethod
    def _merge_coverage(
        coverage: dict[str, list[tuple[int, int]]], path: str, start: int, end: int
    ) -> None:
        if end < start:
            return
        key = Agent._coverage_path(path)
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
            for old_start, old_end in coverage.get(Agent._coverage_path(path), [])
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
            total = totals.get(Agent._coverage_path(path))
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
            old = coverage.get(Agent._coverage_path(requested_path), [])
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
        old = coverage.get(Agent._coverage_path(path), [])
        lines: list[tuple[int, str]] = []
        for line in result[header.end():].splitlines():
            match = re.match(r"(\d+): (.*)$", line)
            if match:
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
        skipped = int(header.group(3)) - int(header.group(2)) + 1 - len(lines)
        parts = []
        if skipped:
            parts.append(
                f"Linhas já entregues anteriormente ({skipped}) foram omitidas; "
                "abaixo estão somente linhas novas."
            )
        for group in grouped:
            parts.append(
                f"[{path}: linhas {group[0][0]}-{group[-1][0]} de {total}]\n"
                + "\n".join(line for _, line in group)
            )
        return "\n\n".join(parts)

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
            totals[Agent._coverage_path(path)] = total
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
                    Agent._record_metrics(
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
            ranges, visible_totals = Agent._visible_numbered_ranges(result)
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
                    totals[Agent._coverage_path(path)] = total
        elif name == "read_files":
            ranges, visible_totals = Agent._visible_numbered_ranges(result)
            if totals is not None:
                totals.update(visible_totals)
        elif name in {"read_symbol", "inspect_code"}:
            ranges.extend(
                (match.group(1).replace("\\", "/"), int(match.group(2)), int(match.group(3)))
                for match in re.finditer(r"--- ([^\r\n:]+):(\d+)-(\d+) ---", result)
            )
        elif name == "search_text":
            hits: dict[str, set[int]] = {}
            for match in re.finditer(r"(?:^|\n)([^\r\n:]+):(\d+):", result):
                hits.setdefault(match.group(1).replace("\\", "/"), set()).add(int(match.group(2)))
            ranges.extend((path, line, line) for path, lines in hits.items() for line in lines)

        if not ranges:
            return 0 if name == "search_text" and result.lower().startswith("nenhuma ocorr") else None
        metrics["read_requests"] += 1
        new_lines = 0
        for path, start, end in ranges:
            if end < start:
                continue
            metrics["read_lines_requested"] += end - start + 1
            key = Agent._coverage_path(path)
            existing = coverage.setdefault(key, [])
            overlap = 0
            for old_start, old_end in existing:
                overlap += max(0, min(end, old_end) - max(start, old_start) + 1)
            overlap = min(end - start + 1, overlap)
            metrics["read_lines_overlap"] += overlap
            new_for_range = end - start + 1 - overlap
            metrics["read_lines_unique"] += new_for_range
            new_lines += new_for_range
            Agent._merge_coverage(coverage, path, start, end)
            if versions is not None and version_for is not None:
                signature = version_for(path)
                key = Agent._coverage_path(path)
                if signature is not None:
                    versions[key] = signature
        return new_lines

    def run(self, user_message: str, *, prepare_context: bool = True) -> RunResult:
        text = (user_message or "").strip()

        if not text:
            raise ValueError("Mensagem do usuário vazia.")

        # Restore the base prompt before each turn so retrieval from an older
        # task cannot leak into the next task's context.
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = self.system_prompt

        metrics: dict[str, int] = {
            "llm_calls": 0,
            "progress_events": 0,
            "tool_calls": 0,
            "tool_executions": 0,
            "tool_cache_hits": 0,
            "tool_repeats_blocked": 0,
            "read_requests": 0,
            "read_lines_requested": 0,
            "read_lines_unique": 0,
            "read_lines_overlap": 0,
            "search_requests": 0,
            "tool_output_chars": 0,
            "context_chars": 0,
            "context_files": 0,
            "context_symbols": 0,
            "context_search_hits": 0,
            "index_files_parsed": 0,
            "index_directories_scanned": 0,
            "index_traversal_truncated": 0,
            "search_files_scanned": 0,
            "search_bytes_scanned": 0,
            "search_time_ms": 0,
            "search_truncated": 0,
        }
        read_coverage: dict[str, list[tuple[int, int]]] = {}
        read_totals: dict[str, int] = {}
        read_versions: dict[str, tuple[int, ...]] = {}
        context_coverage: dict[str, list[tuple[int, int]]] = {}
        context_totals: dict[str, int] = {}
        if prepare_context and self.context_builder is not None:
            try:
                pack = self.context_builder(text)
                context = str(getattr(pack, "text", pack) or "").strip()
                metrics["index_files_parsed"] = int(
                    getattr(pack, "index_files_parsed", 0) or 0
                )
                metrics["index_directories_scanned"] = int(
                    getattr(pack, "index_directories_scanned", 0) or 0
                )
                metrics["index_traversal_truncated"] = int(
                    bool(getattr(pack, "index_traversal_truncated", False))
                )
                metrics["search_files_scanned"] = int(
                    getattr(pack, "search_files_scanned", 0) or 0
                )
                metrics["search_bytes_scanned"] = int(
                    getattr(pack, "search_bytes_scanned", 0) or 0
                )
                metrics["search_time_ms"] = int(getattr(pack, "search_time_ms", 0) or 0)
                metrics["search_truncated"] = int(
                    bool(getattr(pack, "search_truncated", False))
                )
                for path, start, end in getattr(pack, "read_ranges", ()) or ():
                    self._merge_coverage(context_coverage, path, int(start), int(end))
                    signature = self.toolbox.workspace.file_version(path)
                    if signature is not None:
                        read_versions[self._coverage_path(path)] = signature
                for path, total in getattr(pack, "read_totals", ()) or ():
                    context_totals[self._coverage_path(path)] = int(total)
                if context:
                    self.messages[0]["content"] += "\n\n" + context
                    metrics["context_chars"] = len(context)
                    metrics["context_files"] = len(getattr(pack, "files", ()) or ())
                    metrics["context_symbols"] = len(getattr(pack, "symbols", ()) or ())
                    metrics["context_search_hits"] = int(
                        getattr(pack, "search_hits", 0) or 0
                    )
            except Exception as exc:
                # A local index failure must not prevent the LLM from helping.
                self.messages[0]["content"] += (
                    f"\n\nContexto local indispon\u00edvel nesta tarefa: {exc}"
                )

        self.messages.append({"role": "user", "content": text})
        # O turno começa aqui: o que veio antes é histórico (não é compactado
        # por orçamento, só por quantidade de resultados de ferramenta).
        self._turn_start = len(self.messages) - 1

        executed: list[str] = []
        last_text = ""
        usage: dict[str, int] = {}
        turn = 0
        # Trava de loop: mesma ferramenta com os mesmos argumentos não roda
        # duas vezes dentro da mesma mensagem.
        seen_calls: set[tuple[str, str]] = set()
        read_call_versions: dict[
            tuple[str, str], dict[str, tuple[str, tuple[int, ...]]]
        ] = {}
        # Resultados já devolvidos nesta mensagem (digest -> nome da ferramenta):
        # o mesmo texto de novo = nenhuma informação nova.
        seen_results: dict[str, str] = {}
        # Voltas seguidas sem informação nova (freio de estagnação).
        stagnant = 0

        def add_usage(message: dict[str, Any]) -> None:
            counters = message.get("usage")

            if not isinstance(counters, dict):
                return

            for key, value in counters.items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
            if "total_tokens" not in counters:
                prompt = counters.get("prompt_tokens", 0)
                completion = counters.get("completion_tokens", 0)
                if isinstance(prompt, int) and isinstance(completion, int):
                    usage["total_tokens"] = usage.get("total_tokens", 0) + prompt + completion

        read_policy_state: dict[str, Any] | None = None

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
                    self._stubbed_keys.discard(call_key)
                    self._drop_cached_result(call_key)
                    read_call_versions.pop(call_key, None)
            for call_key, sources in list(self._result_cache_versions.items()):
                old = sources.get(key)
                if old is not None and old[1] != signature:
                    seen_calls.discard(call_key)
                    self._stubbed_keys.discard(call_key)
                    self._drop_cached_result(call_key)

        def intercept_read_file(
            name: str, arguments: dict[str, Any], execute: Callable[[], str]
        ) -> str:
            state = read_policy_state
            if state is not None:
                state["calls"] += 1
            if name == "read_files":
                return intercept_read_files(arguments, execute)
            policy_coverage = state["coverage"] if state is not None else read_coverage
            policy_totals = state["totals"] if state is not None else read_totals
            requested = self._read_file_range(arguments, policy_totals)
            if requested:
                path, start, end = requested
                key = self._coverage_path(path)
                signature = self.toolbox.workspace.file_version(path)
                invalidate_changed_read(path, key, signature)
                if signature is None or read_versions.get(key) != signature:
                    policy_coverage.pop(key, None)
                    policy_totals.pop(key, None)
                if self._fully_covered(policy_coverage, path, start, end):
                    if state is not None:
                        state["blocked"] += 1
                    metrics["tool_repeats_blocked"] += 1
                    line_count = max(0, end - start + 1)
                    metrics["read_requests"] += 1
                    metrics["read_lines_requested"] += line_count
                    metrics["read_lines_overlap"] += line_count
                    if self.on_tool_skip is not None:
                        try:
                            self.on_tool_skip(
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
            filtered = self._filter_read_file_overlap(
                raw, previous_coverage, str(arguments.get("path") or "")
            )
            self._record_metrics(
                "read_file",
                arguments,
                raw,
                metrics,
                read_coverage,
                include_output_chars=False,
                totals=read_totals,
                versions=read_versions,
                version_for=self.toolbox.workspace.file_version,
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
                self._record_metrics(
                    "read_file",
                    arguments,
                    raw,
                    scratch,
                    policy_coverage,
                    include_output_chars=False,
                    totals=policy_totals,
                )
            return filtered

        def intercept_read_files(
            arguments: dict[str, Any], execute: Callable[[], str]
        ) -> str:
            paths = arguments.get("paths")
            if not isinstance(paths, list) or not paths:
                raw = execute()
                metrics["tool_executions"] += 1
                return raw
            state = read_policy_state
            policy_coverage = state["coverage"] if state is not None else read_coverage
            policy_totals = state["totals"] if state is not None else read_totals
            requested: list[tuple[str, int, int]] = []
            for path in paths:
                item = self._read_file_range(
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
                key = self._coverage_path(item[0])
                signature = self.toolbox.workspace.file_version(item[0])
                invalidate_changed_read(item[0], key, signature)
                if signature is None or read_versions.get(key) != signature:
                    policy_coverage.pop(key, None)
                    policy_totals.pop(key, None)
            if requested and len(requested) == len(paths) and all(
                self._fully_covered(policy_coverage, path, start, end)
                for path, start, end in requested
            ):
                if read_policy_state is not None:
                    read_policy_state["blocked"] += 1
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
                filtered = self._filter_read_file_overlap(
                    body, previous_coverage, path
                )
                if body.lower().startswith("(não lido:"):
                    parts.append(f"=== {path} ===\n{body}")
                    continue
                self._record_metrics(
                    "read_file",
                    {"path": path},
                    body,
                    metrics,
                    read_coverage,
                    include_output_chars=False,
                    totals=read_totals,
                    versions=read_versions,
                    version_for=self.toolbox.workspace.file_version,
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
                    self._record_metrics(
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

        while True:
            if self.max_turn_tokens and usage.get("total_tokens", 0) >= self.max_turn_tokens:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, TOKEN_BUDGET_MESSAGE.format(limit=self.max_turn_tokens)
                    ),
                    stopped_reason=STOP_TOKEN_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )
            if self.max_model_calls is not None and turn >= self.max_model_calls:
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, CALL_BUDGET_MESSAGE.format(limit=self.max_model_calls)
                    ),
                    stopped_reason=STOP_CALL_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )
            if self.max_turns is not None and turn >= self.max_turns:
                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_MAX_TURNS,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            # Sem `max_turns` explícito, o teto de segurança encerra o turno
            # mesmo quando o modelo VARIA os argumentos a cada volta — caso em
            # que a estagnação nunca dispara (é o buraco que sobrava).
            if (
                self.max_turns is None
                and self.turn_ceiling
                and turn >= self.turn_ceiling
            ):
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text,
                        TURN_CEILING_MESSAGE.format(limit=self.turn_ceiling),
                    ),
                    stopped_reason=STOP_TURN_CEILING,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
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
                    metrics=metrics,
                )

            turn += 1
            metrics["llm_calls"] += 1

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
                    metrics=metrics,
                )

            add_usage(message)

            calls = message.get("tool_calls") or []
            metrics["tool_calls"] += len(calls)
            if (
                self.max_turn_tokens
                and usage.get("total_tokens", 0) >= self.max_turn_tokens
                and calls
            ):
                content = message.get("content") or ""
                if content:
                    last_text = content
                    if self.on_assistant:
                        self.on_assistant(content)
                return RunResult(
                    turns=turn,
                    final_message=_with_note(
                        last_text, TOKEN_BUDGET_MESSAGE.format(limit=self.max_turn_tokens)
                    ),
                    stopped_reason=STOP_TOKEN_BUDGET,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            self.messages.append(self._clean_assistant(message))

            content = message.get("content") or ""
            if content:
                last_text = content
                if self.on_assistant:
                    self.on_assistant(content)

            if not calls:
                return RunResult(
                    turns=turn,
                    final_message=last_text,
                    stopped_reason=STOP_COMPLETED,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
                )

            # Uma volta sem NENHUMA informação nova é uma volta perdida
            # (só avisos de repetição/duplicado); `stagnant` conta quantas
            # delas aconteceram em seguida.
            sem_novidade = True

            # Onde começa o que esta volta produziu. Compactar daqui para
            # frente apagaria resultados que o modelo ainda nem viu: era o
            # sintoma de "todas as saídas voltaram como [resultado antigo …]"
            # quando uma volta pedia 2+ leituras e o orçamento apertava.
            # O `-1` inclui a mensagem do assistente (os argumentos dela).
            primeira_da_volta = len(self.messages) - 1

            for call in calls:
                call_id, name, raw_arguments = self._read_call(call)
                arguments, parse_error = self._parse_arguments(raw_arguments)
                result_is_novel = False
                metrics_result: str | None = None
                batch_all_reads_blocked = False

                if parse_error:
                    # O erro de JSON é informação nova: o modelo precisa dele
                    # para corrigir a chamada seguinte.
                    result = f"Argumentos inválidos (JSON): {parse_error}"
                    result_is_novel = True
                else:
                    chave = (name, json.dumps(arguments, sort_keys=True, default=str))
                    # A mesma leitura pode ser pedida novamente enquanto o
                    # resultado antigo ainda est\u00e1 vis\u00edvel. Verifique a
                    # vers\u00e3o antes da trava por argumentos: uma edi\u00e7\u00e3o
                    # precisa liberar essa chave mesmo sem compacta\u00e7\u00e3o.
                    previous_sources = read_call_versions.get(chave)
                    if previous_sources and any(
                        self.toolbox.workspace.file_version(path) != signature
                        for path, signature in previous_sources.values()
                    ):
                        seen_calls.discard(chave)
                        self._stubbed_keys.discard(chave)
                        self._drop_cached_result(chave)
                        read_call_versions.pop(chave, None)
                    # Se o resultado saiu do contexto, uma repetição pode
                    # restaurar um snapshot ainda válido ou executar a leitura
                    # de novo caso o arquivo tenha mudado.
                    revivendo = chave in self._stubbed_keys
                    if (
                        revivendo
                        and chave in self._result_cache
                        and not self._cached_result_is_current(chave)
                    ):
                        # O arquivo mudou desde que este resultado foi
                        # compactado. Libera a chamada para ler a versão atual.
                        self._drop_cached_result(chave)
                        self._stubbed_keys.discard(chave)
                        seen_calls.discard(chave)
                        revivendo = False

                    if chave in seen_calls and not revivendo:
                        # Loop de releitura: o resultado ainda está acima no
                        # histórico, então repetir não muda nada.
                        result = self._loop_notice(
                            "repetido", name, arguments, REPEAT_TOOL_MESSAGE
                        )
                        metrics["tool_repeats_blocked"] += 1
                    elif revivendo and chave in self._result_cache:
                        # Restaura o snapshot que saiu do prompt. A versão do
                        # arquivo foi validada acima; a leitura de disco não roda.
                        self._stubbed_keys.discard(chave)
                        seen_calls.add(chave)
                        self._call_keys[call_id] = chave
                        self._call_arguments[call_id] = (name, dict(arguments))
                        self._call_versions[call_id] = dict(
                            self._result_cache_versions[chave]
                        )
                        result = self._result_cache[chave]
                        self._result_cache.move_to_end(chave)
                        metrics["tool_cache_hits"] += 1

                        # Nada foi executado: quem olha o chat precisa ver que
                        # o texto voltou da memória, e não de uma nova leitura.
                        if self.on_tool_skip is not None:
                            try:
                                self.on_tool_skip(name, arguments, "cache")
                            except Exception:  # progresso nunca derruba o loop
                                pass
                    else:
                        self._stubbed_keys.discard(chave)
                        seen_calls.add(chave)
                        self._call_keys[call_id] = chave
                        self._call_arguments[call_id] = (name, dict(arguments))
                        if self.on_tool_call:
                            try:
                                self.on_tool_call(name, arguments)
                            except Exception:  # progresso nunca derruba o loop
                                pass

                        if name in {"read_file", "read_files", "batch"}:
                            visible_coverage, visible_totals = self._visible_read_state(
                                context_coverage, context_totals
                            )
                        else:
                            visible_coverage, visible_totals = {}, {}
                        read_policy_state = {
                            "calls": 0,
                            "blocked": 0,
                            "coverage": visible_coverage,
                            "totals": visible_totals,
                        }
                        try:
                            with self.toolbox.intercept_reads(intercept_read_file):
                                result = self.toolbox.execute(name, arguments)
                        finally:
                            policy_result = read_policy_state
                            read_policy_state = None

                        metrics_result = str(result)
                        batch_calls = arguments.get("calls") if name == "batch" else None
                        if isinstance(batch_calls, list):
                            metrics["tool_executions"] += sum(
                                isinstance(item, dict)
                                and item.get("tool") not in {"batch", "read_file", "read_files"}
                                for item in batch_calls
                            )
                            if (
                                batch_calls
                                and all(
                                    isinstance(item, dict)
                                    and item.get("tool") in {"read_file", "read_files"}
                                    for item in batch_calls
                                )
                                and policy_result
                                and policy_result["calls"] == policy_result["blocked"]
                            ):
                                batch_all_reads_blocked = True
                        elif name not in {"read_file", "read_files"}:
                            metrics["tool_executions"] += 1

                        texto = str(result)
                        source_versions = self._result_source_versions(
                            name, arguments, texto
                        )
                        if source_versions is not None:
                            read_call_versions[chave] = source_versions
                            self._call_versions[call_id] = source_versions
                        else:
                            read_call_versions.pop(chave, None)
                            self._call_versions.pop(call_id, None)
                        digest = hashlib.sha1(
                            texto.encode("utf-8", errors="replace")
                        ).hexdigest()

                        is_file_read = name in {
                            "read_file", "read_files", "read_symbol", "inspect_code", "search_text"
                        }
                        if not revivendo and not is_file_read and (
                            not _is_trivial_result(texto)
                            and digest in seen_results
                        ):
                            # Comando diferente, resultado idêntico: nada de
                            # novo (ex.: mesmo arquivo relido, mesmo comando
                            # bloqueado de novo).
                            result = self._loop_notice(
                                "duplicado", name, arguments, DUPLICATE_RESULT_MESSAGE
                            )
                            metrics["tool_repeats_blocked"] += 1
                        else:
                            seen_results[digest] = name
                            result_is_novel = (
                                not texto.startswith("LEITURA BLOQUEADA:")
                                and not batch_all_reads_blocked
                            )

                executed.append(name)
                new_lines = self._record_metrics(
                    name,
                    arguments,
                    metrics_result if metrics_result is not None else str(result),
                    metrics,
                    read_coverage,
                    totals=read_totals,
                    versions=read_versions,
                    version_for=self.toolbox.workspace.file_version,
                    skip_intercepted_reads=name in {"read_file", "read_files", "batch"},
                )
                if result_is_novel:
                    if name in {"read_file", "read_files", "read_symbol", "search_text"}:
                        no_matches = str(result).lower().startswith("nenhuma ocorr")
                        if (new_lines is None and not no_matches) or (new_lines or 0) > 0:
                            sem_novidade = False
                    elif name == "send_message":
                        # Mensagens coordenam trabalho, mas uma sequência de
                        # mensagens sem leitura/alteração/ação não é progresso
                        # suficiente para manter um loop do agente aberto.
                        pass
                    elif name == "read_messages":
                        if not str(result).startswith("Nenhuma mensagem nova"):
                            sem_novidade = False
                    else:
                        sem_novidade = False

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

            if not sem_novidade:
                metrics["progress_events"] += 1

            # Contexto sob controle: só os últimos `tool_keep_full` resultados
            # ficam inteiros dentro do turno — e UMA vez por volta, depois de
            # todos os resultados dela (compactar no meio da volta, com 2+
            # chamadas na mesma resposta, apagava irmãs ainda não lidas).
            self._enforce_context(proteger_desde=primeira_da_volta)

            stagnant = stagnant + 1 if sem_novidade else 0

            if self.stagnation_limit and stagnant >= self.stagnation_limit:
                # Freio: o turno fecha com uma resposta explicando a parada em
                # vez de rodar em círculo até ser cancelado (era o sintoma de
                # "Turno cancelado." depois de dezenas de releituras).
                return RunResult(
                    turns=turn,
                    final_message=_with_note(last_text, STAGNATION_STOP_MESSAGE),
                    stopped_reason=STOP_STAGNATED,
                    tool_calls=executed,
                    usage=usage,
                    metrics=metrics,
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
