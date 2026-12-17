"""Testes do pacote `mini_harness`.

Sem rede: o LLM é simulado (`ScriptedLLM`). Os testes de PowerShell e git
executam comandos reais quando o ambiente permite (Windows / git instalado).
"""

from __future__ import annotations

import json

import logging

import shutil

import subprocess

import sys

from pathlib import Path

from types import SimpleNamespace

import pytest

import mini_harness.cli as cli

from mini_harness.agent import (
    STOP_COMPLETED,
    STOP_LLM_ERROR,
    STOP_MAX_TURNS,
    Agent,
    build_system_prompt,
)

from mini_harness.cli import (
    build_agent,
    build_parser,
    make_approver,
    repl,
    setup_logging,
)

from mini_harness.config import Config, ConfigError

from mini_harness.llm import LLMError, OpenRouterLLM

from mini_harness.shell import (
    DENIED_AUTO_OFF,
    DENIED_DANGEROUS,
    DENIED_MESSAGE,
    Shell,
    is_dangerous,
)

from mini_harness.tools import TOOL_NAMES, ToolBox

from mini_harness.workspace import Workspace, WorkspaceError

HARNESS_DIR = Path(__file__).resolve().parent.parent

class ScriptedLLM:
    """LLM falso: devolve respostas pré-definidas, na ordem."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, messages, tools, max_tokens=8000):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
            }
        )

        if not self._responses:
            raise AssertionError("ScriptedLLM: respostas esgotadas")

        item = self._responses.pop(0)

        if isinstance(item, Exception):
            raise item

        return item

def tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }

def make_toolbox(root, authorize=None) -> ToolBox:
    workspace = Workspace(root)
    shell = Shell(workspace, authorize=authorize or (lambda command, dangerous: False))
    return ToolBox(workspace, shell)

def make_agent(root, *responses, authorize=None, **kwargs):
    toolbox = make_toolbox(root, authorize)
    llm = ScriptedLLM(*responses)
    agent = Agent(llm, toolbox, build_system_prompt(root), **kwargs)
    return agent, llm

def _fake_client(message):
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kwargs: SimpleNamespace(
                    choices=[SimpleNamespace(message=message)]
                )
            )
        )
    )

def _chamada(nome: str, argumentos: dict, ident: str = "c"):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": ident,
                "type": "function",
                "function": {"name": nome, "arguments": json.dumps(argumentos)},
            }
        ],
    }

def _textos_de_ferramenta(call) -> list[str]:
    return [m["content"] for m in call["messages"] if m.get("role") == "tool"]

__all__ = [name for name in globals() if not name.startswith('__')]
