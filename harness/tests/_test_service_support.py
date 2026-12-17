"""Testes do serviço em background (worker, supervisor, API, cliente).

Sem rede: o worker roda com `--llm fake`. Alguns testes sobem subprocessos
reais do worker e usam o TestClient do FastAPI para o HTTP.
"""

from __future__ import annotations

import json

import re

import shutil

import subprocess

import sys

import threading

import time

import types

from io import StringIO

from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from mini_harness.client import ProgressPrinter, ServiceClient, ServiceError, chat_repl

from mini_harness.config import Config

from mini_harness.service.manager import (
    ReloadResult,
    Watcher,
    WorkerCancelled,
    WorkerError,
    WorkerManager,
    WorkerPool,
    WorkerTimeout,
    reload_when_idle,
    scan_paths,
)

from mini_harness.service.protocol import (
    MSG_BYE,
    MSG_ERROR,
    MSG_JOB,
    MSG_PONG,
    MSG_PROGRESS,
    MSG_READY,
    MSG_RESULT,
    ProtocolError,
    decode,
    encode,
)

from mini_harness.service.server import SessionStore, create_app

from mini_harness.service.worker import (
    FakeLLM,
    PluginError,
    Progress,
    Runner,
    load_plugin,
    serve,
)

from mini_harness.shell import DENIED_AUTO_OFF, DENIED_DANGEROUS, Shell

from mini_harness.tools import ToolBox

from mini_harness.workspace import Workspace

HARNESS_DIR = Path(__file__).resolve().parent.parent

PLUGIN = HARNESS_DIR / "plugins" / "agent_plugin.py"

PLUGIN_V1 = 'EXTRA_PROMPT = "MARCA V1"\nTOOLS = None\nMODEL = None\n'

PLUGIN_V2 = 'EXTRA_PROMPT = "MARCA V2"\nTOOLS = None\nMODEL = None\n'

class FakeRunner:
    def __init__(self) -> None:
        self.jobs: list[dict] = []

    def handle(self, job: dict, progress=None) -> dict:
        self.jobs.append(job)

        if job.get("message") == "explode":
            raise RuntimeError("boom")

        if progress is not None and job.get("message") == "progresso":
            progress.send("llm", text="pensando (iteração 1)")
            progress.send("tool_done", text="escreveu saida.txt (0.1s)", name="write_file")

        return {
            "type": MSG_RESULT,
            "id": job.get("id"),
            "ok": True,
            "reply": f"eco: {job.get('message')}",
            "events": [],
        }

def run_serve(lines: list[str]):
    stdin = StringIO("\n".join(lines) + "\n")
    stdout = StringIO()
    runner = FakeRunner()
    serve(stdin, stdout, runner)
    messages = [
        decode(line) for line in stdout.getvalue().splitlines() if line.strip()
    ]
    return messages, runner

def make_config(tmp_path: Path) -> Config:
    return Config(workspace=tmp_path, api_key="chave-teste", model="modelo-teste")

def worker_argv(tmp_path: Path, plugin: Path = PLUGIN, llm: str = "fake") -> list[str]:
    return [
        sys.executable,
        "-m",
        "mini_harness.service.worker",
        "--workspace",
        str(tmp_path),
        "--plugin",
        str(plugin),
        "--llm",
        llm,
    ]

def job(message: str, job_id: str = "j1", session: str | None = None) -> dict:
    payload = {
        "type": MSG_JOB,
        "id": job_id,
        "message": message,
        "history": [],
        "options": {"auto": False},
    }

    if session:
        payload["session_id"] = session

    return payload

@pytest.fixture
def manager(tmp_path):
    manager = WorkerManager(worker_argv(tmp_path), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    yield manager

    manager.stop()

class FakeManager:
    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self.fail: str | None = None
        self.fail_exc: BaseException | None = None
        self.emit_state = False
        self.reload_result = ReloadResult(True, pid=4242, duration=0.01)
        self.cancel_result = False
        self.cancel_calls = 0
        self.cancel_sessions: list = []

    def call(self, payload, timeout=None):
        self.jobs.append(payload)

        if self.fail_exc is not None:
            raise self.fail_exc

        if self.fail:
            raise WorkerError(self.fail)

        result = {
            "type": MSG_RESULT,
            "id": payload.get("id"),
            "ok": True,
            "reply": f"eco: {payload['message']}",
            "events": [{"type": "tool", "name": "list_files", "result": "ok"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        }

        if self.emit_state:
            previous = (payload.get("channel_state") or {}).get("messages") or []
            next_id = len(previous) + 1
            result["channel_state"] = {
                "participants": ["dev", "qa"],
                "cursors": {"dev": next_id, "qa": next_id},
                "messages": previous
                + [
                    {
                        "id": next_id,
                        "sender": "dev",
                        "recipients": ["qa"],
                        "content": f"msg {next_id} do dev",
                        "created_at": 1.0,
                    }
                ],
            }
            result["histories"] = {
                "dev": [{"role": "user", "content": payload["message"]}]
            }
            result["stopped_reason"] = "completed"

        return result

    def reload(self, wait_timeout: float = 0.0):
        return self.reload_result

    def cancel(self, session_id=None) -> bool:
        self.cancel_calls += 1
        self.cancel_sessions.append(session_id)
        return self.cancel_result

    def status(self):
        return {"alive": True, "pid": 4242, "reloads": 1, "last_error": None}

TEAM_PLUGIN_SRC = '''
import json

TEAM = (("dev", "desenvolvedor"), ("qa", "testador"))
MAX_ROUNDS = 1


class Scripted:
    """Cada agente manda uma mensagem ao colega e conclui (script fixo)."""

    def __init__(self, name):
        self.name = name
        self.turn = 0

    def complete(self, messages, tools, max_tokens=8000):
        self.turn += 1

        if self.turn % 2 == 1:
            outro = "qa" if self.name == "dev" else "dev"
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"{self.name}-{self.turn}",
                    "type": "function",
                    "function": {
                        "name": "send_message",
                        "arguments": json.dumps(
                            {"to": [outro], "content": f"{self.name} fala {self.turn}"}
                        ),
                    },
                }],
            }

        return {
            "role": "assistant",
            "content": f"{self.name} concluiu {self.turn}",
        }


def build_team_llm(config, spec):
    return Scripted(spec.name)
'''

def _cfg(tmp_path: Path, **overrides) -> Config:
    base = Config(workspace=tmp_path, api_key="chave-teste", model="modelo-teste")
    return base.with_overrides(**overrides) if overrides else base

def _llm_plugin(tmp_path: Path, registry_name: str, file_name: str = "plugin.py") -> Path:
    """Plugin cujo `build_llm` devolve o LLM registrado em `sys.modules`."""
    plugin = tmp_path / file_name
    plugin.write_text(
        "import sys\n"
        "def build_llm(config):\n"
        f"    return sys.modules[{registry_name!r}].llm\n",
        encoding="utf-8",
    )
    return plugin

def _register_llm(monkeypatch, name: str, llm) -> None:
    registry = types.ModuleType(name)
    registry.llm = llm
    monkeypatch.setitem(sys.modules, name, registry)

class RecordingLLM:
    """LLM falso que guarda o que recebeu e soma usage por chamada."""

    def __init__(self, *replies, boom: str | None = None) -> None:
        self.replies = list(replies) or [{"role": "assistant", "content": "ok"}]
        self.seen: list[list[dict]] = []
        self.boom = boom

    def complete(self, messages, tools, max_tokens=8000):
        self.seen.append([dict(m) for m in messages])

        if self.boom:
            raise RuntimeError(self.boom)

        if not self.replies:
            raise AssertionError("RecordingLLM: respostas esgotadas")

        item = dict(self.replies.pop(0))
        item.setdefault(
            "usage",
            {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        )
        return item

def _dangerous_script():
    return RecordingLLM(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"command": "Remove-Item .\\alvo.txt"}),
                    },
                }
            ],
        },
        {"role": "assistant", "content": "tentei"},
    )

def _slow_plugin(tmp_path: Path, sleep: float) -> Path:
    plugin = tmp_path / "slow_plugin.py"
    plugin.write_text(
        "import time\n"
        "class Slow:\n"
        "    def __init__(self, model, counter):\n"
        "        self.model = model\n"
        "        self.counter = counter\n"
        "    def complete(self, messages, tools, max_tokens=8000):\n"
        "        with open(self.counter, 'a', encoding='utf-8') as handle:\n"
        "            handle.write('chamada\\n')\n"
        f"        time.sleep({sleep!r})\n"
        "        return {'role': 'assistant', 'content': 'devagar',\n"
        "                'usage': {'total_tokens': 3}}\n"
        "def build_llm(config):\n"
        "    return Slow(config.model, str(config.workspace / 'chamadas.txt'))\n",
        encoding="utf-8",
    )
    return plugin

def _suicide_plugin(tmp_path: Path, die: int) -> Path:
    """Plugin cujo LLM derruba o próprio worker nas `die` primeiras chamadas."""
    plugin = tmp_path / "suicide_plugin.py"
    plugin.write_text(
        "import os\n"
        "class Suicide:\n"
        "    def __init__(self, counter, die):\n"
        "        self.counter = counter\n"
        "        self.die = die\n"
        "    def complete(self, messages, tools, max_tokens=8000):\n"
        "        feitas = 0\n"
        "        if os.path.exists(self.counter):\n"
        "            with open(self.counter, encoding='utf-8') as handle:\n"
        "                feitas = len(handle.read().splitlines())\n"
        "        with open(self.counter, 'a', encoding='utf-8') as handle:\n"
        "            handle.write('chamada\\n')\n"
        "        if feitas < self.die:\n"
        "            os._exit(1)\n"
        "        return {'role': 'assistant', 'content': 'sobrevivi'}\n"
        "def build_llm(config):\n"
        "    return Suicide(str(config.workspace / 'mortes.txt'), %d)\n" % die,
        encoding="utf-8",
    )
    return plugin

def _tentativas(tmp_path: Path) -> list[str]:
    arquivo = tmp_path / "mortes.txt"

    if not arquivo.is_file():
        return []

    return arquivo.read_text(encoding="utf-8").splitlines()

def _pool(tmp_path, sleep: float, workers: int = 2) -> WorkerPool:
    pool = WorkerPool(
        worker_argv(tmp_path, _slow_plugin(tmp_path, sleep), llm="plugin"),
        cwd=HARNESS_DIR,
        workers=workers,
        start_timeout=30,
        call_timeout=30,
    )
    pool.start()
    return pool

def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])

def _command_script(command: str):
    return RecordingLLM(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"command": command}),
                    },
                }
            ],
        },
        {"role": "assistant", "content": "feito"},
    )

def _runner_com_comando(tmp_path, monkeypatch, registry_name: str, command: str) -> Runner:
    _register_llm(monkeypatch, registry_name, _command_script(command))
    plugin = _llm_plugin(tmp_path, registry_name, file_name=f"{registry_name}.py")
    return Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

__all__ = [name for name in globals() if not name.startswith('__')]
