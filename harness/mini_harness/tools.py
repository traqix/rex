"""Especificações (formato OpenAI) e despacho das ferramentas do agente."""

from __future__ import annotations

import copy
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .bus import Channel, ChannelError
from .shell import Shell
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
        "Lista arquivos e diretórios. Use recursive/pattern em vez de "
        "Get-ChildItem -Recurse no shell.",
        {
            "path": {"type": "string"},
            "recursive": {
                "type": "boolean",
                "description": "Desce em subpastas (devolve caminhos relativos).",
            },
            "pattern": {
                "type": "string",
                "description": "Filtro por nome, estilo glob: *.py, test_*",
            },
        },
        ["path"],
    ),
    _spec(
        "create_directory",
        "Cria diretórios, inclusive estruturas aninhadas.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _spec(
        "read_file",
        "Lê um arquivo de texto. Sem offset/limit devolve o arquivo inteiro; "
        "com eles devolve as linhas numeradas (use para arquivos grandes em "
        "vez de Get-Content -TotalCount no shell).",
        {
            "path": {"type": "string"},
            "offset": {
                "type": "integer",
                "description": "Primeira linha (1-based).",
            },
            "limit": {
                "type": "integer",
                "description": "Quantas linhas ler a partir de offset.",
            },
        },
        ["path"],
    ),
    _spec(
        "search_text",
        "Busca um texto ou regex em um arquivo ou pasta (substitui "
        "Select-String/findstr: uma chamada em vez de uma por arquivo). "
        "Devolve 'caminho:linha: texto'; context=N inclui N linhas antes e "
        "depois de cada ocorrência.",
        {
            "pattern": {"type": "string", "description": "Texto ou regex."},
            "path": {"type": "string", "description": "Arquivo ou pasta (padrão: .)."},
            "max_results": {"type": "integer"},
            "ignore_case": {"type": "boolean"},
            "context": {
                "type": "integer",
                "description": "Linhas de contexto antes/depois de cada achado.",
            },
        },
        ["pattern"],
    ),
    _spec(
        "read_files",
        "Lê VÁRIOS arquivos numa chamada só (agrupa as leituras que seriam "
        "N idas ao modelo). Cada arquivo vem com '=== caminho ==='; limit é o "
        "teto de linhas por arquivo (padrão 120).",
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
        "Substitui um trecho exato de um arquivo existente. "
        "O trecho antigo precisa ser único.",
        {
            "path": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
        },
        ["path", "old_text", "new_text"],
    ),
    _spec(
        "run_command",
        "Executa um comando PowerShell no diretório do projeto.",
        {"command": {"type": "string"}},
        ["command"],
    ),
)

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
    ) -> None:
        self.workspace = workspace
        self.shell = shell
        self.allowed = set(allowed) if allowed is not None else None
        self.bus = bus
        self.agent_name = agent_name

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

        return texto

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
            return str(handler(**args))
        except (WorkspaceError, ChannelError) as exc:
            return str(exc)
        except TypeError as exc:
            return f"Argumentos inválidos para {name}: {exc}"
        except Exception as exc:  # rede de segurança
            return f"Erro na ferramenta {name}: {exc}"
