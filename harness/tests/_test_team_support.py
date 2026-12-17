"""Testes do multi-agente: canal (todos/subconjunto) + equipe + worker."""

from __future__ import annotations

import json

import sys

import types

from pathlib import Path

import pytest

from mini_harness.bus import ALL, Channel, ChannelError, Message

from mini_harness.service.worker import PluginError, Runner

from mini_harness.shell import Shell

from mini_harness.team import (
    DEFAULT_TEAM,
    STOP_COMPLETED,
    STOP_MAX_ROUNDS,
    AgentSpec,
    Team,
    team_system_prompt,
    trim_history,
)

from mini_harness.tools import BUS_TOOL_NAMES, TOOL_NAMES, ToolBox

from mini_harness.workspace import Workspace

HARNESS_DIR = Path(__file__).resolve().parent.parent

PLUGIN = HARNESS_DIR / "plugins" / "agent_plugin.py"

class ScriptedLLM:
    """LLM falso: devolve respostas pré-definidas, na ordem."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, messages, tools, max_tokens=8000):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": [spec["function"]["name"] for spec in tools],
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

def says(text: str, *calls: dict) -> dict:
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = list(calls)
    return message

def user_texts(call: dict) -> str:
    return "\n".join(
        m.get("content", "") for m in call["messages"] if m.get("role") == "user"
    )

def make_toolbox(tmp_path, bus=None, agent_name=None, allowed=None) -> ToolBox:
    workspace = Workspace(tmp_path)
    return ToolBox(
        workspace,
        Shell(workspace, authorize=lambda command, dangerous: False),
        bus=bus,
        agent_name=agent_name,
        allowed=allowed,
    )

def make_team(tmp_path, scripts: dict[str, ScriptedLLM], **kwargs):
    specs = kwargs.pop(
        "specs",
        (
            AgentSpec("dev", "desenvolvedor"),
            AgentSpec("qa", "testador"),
            AgentSpec("revisor", "revisor"),
        ),
    )

    team = Team(
        specs,
        workspace=tmp_path,
        llm_factory=lambda spec: scripts[spec.name],
        approver=lambda command, dangerous: False,
        **kwargs,
    )
    return team

def _config(tmp_path: Path):
    from mini_harness.config import Config

    return Config(workspace=tmp_path, api_key="chave-teste", model="modelo-teste")

__all__ = [name for name in globals() if not name.startswith('__')]
