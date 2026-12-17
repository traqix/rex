"""Testes do índice de símbolos e das ferramentas `search_symbols`/`read_symbol`.

Sem rede e sem LLM: é tudo parser local (ast).
"""

from __future__ import annotations

import json

from pathlib import Path

import pytest

from mini_harness.codeindex import ProjectIndex

from mini_harness.shell import Shell

from mini_harness.symbolcontext import (
    read_symbol_context,
    search_symbols_text,
)

from mini_harness.symbols import (
    EXACT,
    LIKELY,
    UNRESOLVED,
    index_source,
)

from mini_harness.tools import TOOL_NAMES, ToolBox

from mini_harness.workspace import Workspace

SERVICO = '''"""Serviço de usuários."""

from .validacao import validate_user


def create_user(data):
    """Cria usuário."""
    validated = validate_user(data)
    return save_user(validated)


def save_user(data):
    return f"salvo: {data}"


def processar(pedido):
    def validar():
        return pedido.get("id") is not None

    def calcular():
        return validar() and pedido["valor"] * 2

    return calcular() if validar() else None
'''

VALIDACAO = '''def validate_user(data):
    """Valida."""
    return normalizar(data)


def normalizar(data):
    return str(data).strip()
'''

MODELOS = '''class Usuario:
    """Modelo."""

    def existe(self):
        return self.buscar() is not None

    def buscar(self):
        return None
'''

QUEBRADO = "def nada(:\n    pass\n"

def _projeto(tmp_path: Path) -> Path:
    pacote = tmp_path / "app"
    pacote.mkdir()
    (pacote / "__init__.py").write_text("", encoding="utf-8")
    (pacote / "servico.py").write_text(SERVICO, encoding="utf-8")
    (pacote / "validacao.py").write_text(VALIDACAO, encoding="utf-8")
    (pacote / "modelos.py").write_text(MODELOS, encoding="utf-8")
    (tmp_path / "quebrado.py").write_text(QUEBRADO, encoding="utf-8")

    return tmp_path

def _indice(tmp_path: Path) -> ProjectIndex:
    indice = ProjectIndex(tmp_path)
    indice.refresh()

    return indice

def _toolbox(tmp_path: Path) -> ToolBox:
    workspace = Workspace(tmp_path)
    shell = Shell(workspace, authorize=lambda command, dangerous: False)

    return ToolBox(workspace, shell)

__all__ = [name for name in globals() if not name.startswith('__')]
