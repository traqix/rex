"""Especificações (formato OpenAI) e despacho das ferramentas do agente."""

from __future__ import annotations

import copy
from typing import Any, Callable, Iterable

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
        "Lista arquivos e diretórios.",
        {"path": {"type": "string"}},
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
        "Lê um arquivo de texto.",
        {"path": {"type": "string"}},
        ["path"],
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


class ToolBox:
    """Liga as especificações das ferramentas ao workspace e ao shell."""

    def __init__(
        self,
        workspace: Workspace,
        shell: Shell,
        *,
        allowed: Iterable[str] | None = None,
    ) -> None:
        self.workspace = workspace
        self.shell = shell
        self.allowed = set(allowed) if allowed is not None else None

        self._handlers: dict[str, Callable[..., str]] = {
            "list_files": lambda path=".": workspace.list_files(path),
            "create_directory": self._create_directory,
            "read_file": lambda path: workspace.read_file(path),
            "write_file": lambda path, content: workspace.write_file(path, content),
            "edit_file": lambda path, old_text, new_text: workspace.edit_file(
                path, old_text, new_text
            ),
            "run_command": lambda command: shell.run(command).to_text(),
        }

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

    def specs(self) -> list[dict[str, Any]]:
        """Cópia das especificações, para o modelo não mutar as originais."""
        specs = copy.deepcopy(list(TOOL_SPECS))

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
        except WorkspaceError as exc:
            return str(exc)
        except TypeError as exc:
            return f"Argumentos inválidos para {name}: {exc}"
        except Exception as exc:  # rede de segurança
            return f"Erro na ferramenta {name}: {exc}"
