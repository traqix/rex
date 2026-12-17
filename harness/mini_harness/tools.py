"""Especificações (formato OpenAI) e despacho das ferramentas do agente."""

from __future__ import annotations

import copy
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable

from .bus import Channel, ChannelError
from .codeindex import ProjectIndex
from .projectmap import DEFAULT_MAP_CHARS, project_map_text
from .retrieval import ContextPack, ContextPlanner
from .shell import Shell
from .symbolcontext import read_symbol_context, search_symbols_text
from .workspace import Workspace, WorkspaceError


def _spec(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOL_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        "list_files",
        "Lista arquivos/diretórios (use em vez de Get-ChildItem no shell).",
        {
            "path": {"type": "string"},
            "recursive": {
                "type": "boolean",
                "description": "Desce em subpastas.",
            },
            "pattern": {
                "type": "string",
                "description": "Filtro por nome: *.py, test_*",
            },
        },
        ["path"],
    ),
    _spec(
        "create_directory",
        "Cria diretórios, inclusive aninhados.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _spec(
        "read_file",
        "Lê um arquivo. Sem offset/limit traz o arquivo inteiro; com eles traz "
        "a faixa numerada (use em arquivo grande).",
        {
            "path": {"type": "string"},
            "offset": {"type": "integer", "description": "1ª linha (1-based)."},
            "limit": {"type": "integer", "description": "Linhas a ler."},
        },
        ["path"],
    ),
    _spec(
        "search_text",
        "Busca texto/regex em arquivo ou pasta (em vez de Select-String/"
        "findstr). Devolve 'caminho:linha: texto'; context=N traz N linhas "
        "antes e depois de cada ocorrência.",
        {
            "pattern": {"type": "string", "description": "Texto ou regex."},
            "path": {"type": "string", "description": "Arquivo ou pasta (padrão: .)."},
            "max_results": {"type": "integer"},
            "ignore_case": {"type": "boolean"},
            "context": {"type": "integer", "description": "Linhas de contexto."},
        },
        ["pattern"],
    ),
    _spec(
        "project_map",
        "Mapa do projeto pelo índice: pastas, arquivos com os símbolos de topo, "
        "imports locais, entradas e testes. Use na 1ª volta em vez de listar "
        "pastas e abrir arquivos para se localizar.",
        {
            "path": {"type": "string", "description": "subpasta (padrão: raiz)"},
            "max_chars": {"type": "integer"},
        },
        [],
    ),
    _spec(
        "search_symbols",
        "Procura funções/métodos/classes no índice do projeto (AST), por nome "
        "— sem abrir arquivo.",
        {
            "pattern": {"type": "string", "description": "Nome ou pedaço do nome."},
            "kind": {"type": "string", "description": "function|method|class"},
            "max_results": {"type": "integer"},
        },
        ["pattern"],
    ),
    _spec(
        "read_symbol",
        "Lê UMA função/classe pelo NOME: o código (aninhadas inclusas) + as "
        "dependências locais que ela chama + quem a usa. Use ANTES de "
        "read_file para 'onde está / como funciona X'.",
        {
            "name": {"type": "string", "description": "nome ou Classe.metodo"},
            "depth": {"type": "integer", "description": "níveis (1 = diretas)"},
            "references": {"type": "boolean", "description": "lista quem chama"},
            "max_chars": {"type": "integer"},
        },
        ["name"],
    ),
    _spec(
        "inspect_code",
        "Localiza um pedido no c\u00f3digo e devolve, numa s\u00f3 opera\u00e7\u00e3o, s\u00edmbolos, "
        "fun\u00e7\u00f5es aninhadas, depend\u00eancias, linhas relevantes e testes prov\u00e1veis. "
        "Use quando a busca exigir mais de uma etapa.",
        {
            "query": {"type": "string", "description": "S\u00edmbolo, identificador, arquivo, erro ou stack trace."},
            "max_chars": {"type": "integer", "description": "Or\u00e7amento da resposta local."},
        },
        ["query"],
    ),
    _spec(
        "read_files",
        "Lê VÁRIOS arquivos numa chamada (evita N voltas ao modelo). Cada um "
        "vem como '=== caminho ==='; limit = linhas por arquivo (padrão 120).",
        {
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Caminhos dos arquivos.",
            },
            "limit": {"type": "integer"},
        },
        ["paths"],
    ),
    _spec(
        "write_file",
        "Cria ou sobrescreve um arquivo de texto.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _spec(
        "edit_file",
        "Substitui um trecho exato (old_text precisa ser único) por new_text.",
        {
            "path": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
        },
        ["path", "old_text", "new_text"],
    ),
    _spec(
        "run_command",
        "Executa um comando PowerShell no workspace (para rodar/testar; para "
        "ler use read_file/search_text).",
        {"command": {"type": "string"}},
        ["command"],
    ),
    _spec(
        "batch",
        "Executa VÁRIAS ferramentas em ordem numa única chamada, sem volta "
        "extra ao modelo (use sempre que houver 2+ operações independentes). "
        "Cada item é {tool, args}; devolve o resultado de cada um por índice.",
        {
            "calls": {
                "type": "array",
                "description": "Lista de operações: [{\"tool\": nome, "
                "\"args\": {...}}, ...]",
                "items": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string"},
                        "args": {"type": "object"},
                    },
                    "required": ["tool"],
                },
            }
        },
        ["calls"],
    ),
)

# Teto de operações por batch (cada item tem seu próprio resultado).
BATCH_MAX_CALLS = 12

TOOL_NAMES: tuple[str, ...] = tuple(spec["function"]["name"] for spec in TOOL_SPECS)

# Ferramentas extras de quem está numa equipe (canal de mensagens).
BUS_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        "send_message",
        "Envia mensagem pelo canal da equipe para um participante, "
        "para alguns ou para todos (['*']).",
        {
            "to": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Nomes dos destinatários; use ['*'] para todos.",
            },
            "content": {"type": "string"},
        },
        ["to", "content"],
    ),
    _spec(
        "read_messages",
        "Lê as mensagens não lidas que chegaram no canal para você.",
        {},
        [],
    ),
)

BUS_TOOL_NAMES: tuple[str, ...] = tuple(
    spec["function"]["name"] for spec in BUS_SPECS
)

# Comandos de shell que só leem/buscam: existe ferramenta própria para isso.
SHELL_READ_HINT_PATTERN = re.compile(
    r"\b(Get-Content|Select-String|Get-ChildItem|findstr|type|"
    r"Select-Object\s+-First|head|tail)\b",
    re.IGNORECASE,
)

SHELL_READ_HINT = (
    "\n\n[DICA] Para ler ou buscar arquivos use read_file(path, offset, limit), "
    "search_text(pattern, path), read_files(paths) ou list_files(path, "
    "recursive=True): é uma ferramenta só, sem abrir o PowerShell, e pode ir "
    "junto com outras chamadas na MESMA resposta."
)

# Saída de comando acima disso vai para arquivo; o contexto recebe só um resumo.
SHELL_OUTPUT_FILE_THRESHOLD = 2_000
SHELL_HEAD_LINES = 8
SHELL_TAIL_LINES = 25
TOOLOUT_DIR = ".mini-harness/toolout"

# Quantas linhas do delta de um comando repetido voltam para o contexto.
DELTA_TAIL_LINES = 20


class ToolBox:
    """Liga as especificações das ferramentas ao workspace e ao shell."""

    def __init__(
        self,
        workspace: Workspace,
        shell: Shell,
        *,
        allowed: Iterable[str] | None = None,
        bus: Channel | None = None,
        agent_name: str | None = None,
        symbol_index: ProjectIndex | None = None,
    ) -> None:
        self.workspace = workspace
        self.shell = shell
        self.allowed = set(allowed) if allowed is not None else None
        self.bus = bus
        self.agent_name = agent_name

        # última saída vista por comando, para devolver só o delta na repetição
        self._last_command: dict[str, str] = {}

        # Índice de símbolos (AST): criado na primeira ferramenta de código.
        self._symbol_index: ProjectIndex | None = symbol_index
        self._context_planner: ContextPlanner | None = None
        self._read_interceptor: Callable[[str, dict[str, Any], Callable[[], str]], str] | None = None
        if self._symbol_index is not None:
            self._symbol_index.set_source_reader(workspace.read_text_snapshot)
            workspace.add_change_listener(self._symbol_index.invalidate_path)

        self._handlers: dict[str, Callable[..., str]] = {
            "list_files": lambda path=".", recursive=False, pattern=None: (
                workspace.list_files(path, recursive=recursive, pattern=pattern)
            ),
            "create_directory": self._create_directory,
            "read_file": lambda path, offset=None, limit=None: workspace.read_file(
                path, offset=offset, limit=limit
            ),
            "search_text": lambda pattern, path=".", max_results=None, ignore_case=True, context=0: (
                workspace.search_text(
                    pattern,
                    path,
                    max_results or 60,
                    ignore_case,
                    context,
                )
            ),
            "read_files": lambda paths, limit=120: workspace.read_files(
                paths, limit=limit
            ),
            "write_file": lambda path, content: workspace.write_file(path, content),
            "edit_file": lambda path, old_text, new_text: workspace.edit_file(
                path, old_text, new_text
            ),
            "run_command": self._run_command,
            "batch": self._batch,
            "project_map": self._project_map,
            "search_symbols": self._search_symbols,
            "read_symbol": self._read_symbol,
            "inspect_code": self._inspect_code,
        }

        if bus is not None and agent_name:
            self._handlers["send_message"] = self._send_message
            self._handlers["read_messages"] = self._read_messages

        if self.allowed is not None:
            self._handlers = {
                name: handler
                for name, handler in self._handlers.items()
                if name in self.allowed
            }

    # ------------------------------------------------------------------
    # Código (índice de símbolos)
    # ------------------------------------------------------------------

    def _index(self, *, refresh: bool = True) -> ProjectIndex:
        """Índice de símbolos do workspace, atualizado a cada consulta."""
        if self._symbol_index is None:
            self._symbol_index = ProjectIndex(
                self.workspace.root,
                cache_path=(
                    Path(self.workspace.root) / ".mini-harness" / "index.json"
                ),
                source_reader=self.workspace.read_text_snapshot,
            )
            self.workspace.add_change_listener(self._symbol_index.invalidate_path)

        if refresh:
            self._symbol_index.refresh()

        return self._symbol_index

    def build_context(self, query: str) -> ContextPack:
        """Prepare relevant local code before spending an LLM iteration."""
        if self._context_planner is None:
            self._context_planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=min(6_000, self.workspace.max_result_chars),
            )
        return self._context_planner.prepare(query)

    def _inspect_code(self, query: str, max_chars: int | None = None) -> str:
        if self._context_planner is None:
            self._context_planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=min(6_000, self.workspace.max_result_chars),
            )
        planner = self._context_planner
        if max_chars is not None:
            planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=max(1_000, min(int(max_chars), self.workspace.max_result_chars)),
            )
        pack = planner.prepare(query)
        return pack.text or "Nenhum contexto local espec\u00edfico encontrado. Use search_text ou read_file com um caminho/termo mais preciso."

    def _project_map(self, path: str | None = None, max_chars: int | None = None) -> str:
        return project_map_text(
            self._index(),
            path=path,
            max_chars=int(max_chars or min(DEFAULT_MAP_CHARS, self.workspace.max_result_chars)),
        )

    def _search_symbols(
        self,
        pattern: str,
        kind: str | None = None,
        regex: bool = False,
        max_results: int = 25,
    ) -> str:
        return search_symbols_text(
            self._index(),
            pattern,
            kind=kind,
            regex=bool(regex),
            limit=max(1, int(max_results or 25)),
            max_chars=min(4_000, self.workspace.max_result_chars),
        )

    def _read_symbol(
        self,
        name: str,
        depth: int = 1,
        references: bool = False,
        max_chars: int | None = None,
    ) -> str:
        return read_symbol_context(
            self._index(),
            name,
            depth=max(1, int(depth or 1)),
            references=bool(references),
            max_chars=int(max_chars or self.workspace.max_result_chars),
        )

    def _create_directory(self, path: str) -> str:
        folder = self.workspace.resolve(path)

        if folder.exists() and not folder.is_dir():
            raise WorkspaceError("O destino existe e não é um diretório.")

        folder.mkdir(parents=True, exist_ok=True)
        return f"Diretório criado: {self.workspace.relative(folder)}"

    def _run_command(self, command: str) -> str:
        """Executa no shell, com economia de tokens no resultado.

        - Saída grande (rodou teste, build, listagem enorme) é gravada em
          `.mini-harness/toolout/` e volta só **cabeçalho + primeiras/últimas
          linhas + o caminho do arquivo**: o modelo lê o meio depois com
          `read_file(offset, limit)` ou acha algo com `search_text`, em vez de
          trazer 15 KB de saída por chamada.
        - Comando repetido: se a saída nova começa com a anterior, volta só
          **o delta** (o que apareceu depois), não o texto inteiro de novo.
        - Se o comando era leitura/busca no shell (`Get-Content`,
          `Select-String`, …), vem a [DICA] apontando a ferramenta própria.
        """
        resultado = self.shell.run(command)
        texto = resultado.to_text()

        if (
            resultado.authorized
            and resultado.returncode is not None
            and len(texto) > SHELL_OUTPUT_FILE_THRESHOLD
        ):
            texto = self._save_shell_output(resultado, texto)

        if SHELL_READ_HINT_PATTERN.search(command or ""):
            texto += SHELL_READ_HINT

        return self._shrink_repeat(command, texto)

    def _shrink_repeat(self, command: str, texto: str) -> str:
        """Delta em cima do comando repetido: o que já foi visto não volta."""
        chave = (command or "").strip()
        anterior = self._last_command.get(chave)

        self._last_command[chave] = texto

        if not anterior or not texto.startswith(anterior):
            return texto

        novo = texto[len(anterior):]

        if not novo.strip():
            return (
                f"[repetido] saída idêntica à execução anterior "
                f"({len(anterior)} caracteres) — nada mudou desde então."
            )

        linhas = novo.strip("\n").splitlines()
        return (
            f"[repetido] {len(anterior)} caracteres já vistos foram omitidos; "
            f"abaixo só o que apareceu depois:\n"
            + "\n".join(linhas[-DELTA_TAIL_LINES:])
        )

    def _batch(self, calls: list[dict[str, Any]] | None = None) -> str:
        """N operações numa única volta ao modelo.

        Cada item é `{"tool": nome, "args": {...}}`; o resultado sai
        identificado por índice, então o modelo vê tudo de uma vez em vez de
        gastar uma volta (e um reenvio inteiro de contexto) por operação.
        """
        if not isinstance(calls, list) or not calls:
            return 'batch: informe `calls`, uma lista de {"tool", "args"}.'

        if len(calls) > BATCH_MAX_CALLS:
            return (
                f"batch: no máximo {BATCH_MAX_CALLS} operações por chamada "
                f"(recebi {len(calls)}); divida em pacotes menores."
            )

        partes: list[str] = []

        for indice, item in enumerate(calls, 1):
            if not isinstance(item, dict):
                partes.append(f'[{indice}] inválido: esperado {{"tool", "args"}}')
                continue

            nome = str(item.get("tool") or "")
            args = item.get("args")

            if args is None:
                args = {}

            if nome == "batch":
                partes.append(f"[{indice}] batch não pode chamar batch.")
                continue

            saida = self.execute(nome, args if isinstance(args, dict) else {})
            partes.append(f"[{indice}] {nome} →\n{saida}")

        return "\n\n".join(partes)

    def _save_shell_output(self, resultado, texto: str) -> str:
        """Grava a saída inteira em arquivo e devolve um resumo com o tail."""
        destino = Path(self.workspace.root) / TOOLOUT_DIR

        try:
            destino.mkdir(parents=True, exist_ok=True)
            arquivo = destino / f"out-{time.time_ns()}.txt"
            conteudo = resultado.stdout

            if resultado.stderr:
                conteudo += f"\n[STDERR]\n{resultado.stderr}"

            arquivo.write_text(conteudo, encoding="utf-8")
        except OSError:
            return texto  # sem arquivo, volta o resultado normal

        linhas = texto.splitlines()
        cabeca = "\n".join(linhas[: SHELL_HEAD_LINES])
        rabo = "\n".join(linhas[-SHELL_TAIL_LINES:])
        relativo = self.workspace.relative(arquivo)

        return (
            f"EXIT CODE: {resultado.returncode}\n"
            f"[saída grande: {len(resultado.stdout)} caracteres em "
            f"{len(linhas)} linhas — gravada em {relativo}]\n"
            f"--- primeiras {SHELL_HEAD_LINES} linhas ---\n{cabeca}\n"
            f"--- últimas {SHELL_TAIL_LINES} linhas ---\n{rabo}\n"
            f"[dica] use read_file(path='{relativo}', offset=N, limit=M) para "
            f"o meio ou search_text(pattern, path='{relativo}') para achar algo."
        )

    # ------------------------------------------------------------------
    # Canal (multi-agente)
    # ------------------------------------------------------------------

    def _send_message(self, to=None, content: str = "") -> str:
        message = self.bus.send(self.agent_name, to, content)
        return f"Mensagem #{message.id} enviada para: {', '.join(message.recipients)}"

    def _read_messages(self) -> str:
        pending = self.bus.drain(self.agent_name)

        if not pending:
            return "Nenhuma mensagem nova."

        return "\n".join(f"[#{m.id}] {m.sender}: {m.content}" for m in pending)

    def specs(self) -> list[dict[str, Any]]:
        """Cópia das especificações, para o modelo não mutar as originais."""
        specs = copy.deepcopy(list(TOOL_SPECS))

        if self.bus is not None and self.agent_name:
            specs.extend(copy.deepcopy(list(BUS_SPECS)))

        if self.allowed is not None:
            specs = [
                spec
                for spec in specs
                if spec["function"]["name"] in self.allowed
            ]
        return specs

    @contextmanager
    def intercept_reads(
        self, callback: Callable[[str, dict[str, Any], Callable[[], str]], str]
    ):
        """Apply an agent's per-turn read policy, including reads in batch."""
        previous = self._read_interceptor
        self._read_interceptor = callback
        try:
            yield
        finally:
            self._read_interceptor = previous

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Executa a ferramenta e devolve sempre uma string.

        Erros previstos viram texto para o modelo se recuperar; nunca
        propagam exceção para o loop do agente.
        """
        handler = self._handlers.get(name)

        if handler is None:
            return f"Ferramenta desconhecida: {name}"

        args = arguments or {}

        if not isinstance(args, dict):
            return f"Argumentos inválidos para {name}: esperado um objeto JSON."

        try:
            if name in {"read_file", "read_files"} and self._read_interceptor is not None:
                return str(
                    self._read_interceptor(
                        name,
                        args,
                        lambda: str(handler(**args)),
                    )
                )
            return str(handler(**args))
        except (WorkspaceError, ChannelError) as exc:
            return str(exc)
        except TypeError as exc:
            return f"Argumentos inválidos para {name}: {exc}"
        except Exception as exc:  # rede de segurança
            return f"Erro na ferramenta {name}: {exc}"
