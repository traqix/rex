"""Worker: subprocesso que atende os jobs de conversa do serviço.

Regras do desenho:

- O worker é descartável: não guarda sessão nem histórico. O serviço envia o
  histórico junto de cada job, então trocar o worker não perde conversa.
- O plugin de comportamento é carregado uma única vez, no início do processo.
  Logo, editar plugin/núcleo = subir outro worker. O supervisor só troca se
  o novo provar que está saudável (rollback automático).
- stdout é reservado ao protocolo JSON-lines; diagnóstico vai para stderr.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import IO, Any

from ..agent import Agent, build_system_prompt
from ..config import Config
from ..llm import OpenRouterLLM
from ..shell import Shell
from ..tools import ToolBox
from ..workspace import Workspace
from .protocol import (
    MSG_BYE,
    MSG_ERROR,
    MSG_JOB,
    MSG_PING,
    MSG_PONG,
    MSG_READY,
    MSG_RESULT,
    MSG_SHUTDOWN,
    ProtocolError,
    decode,
    encode,
)


class PluginError(RuntimeError):
    """Plugin ausente ou inválido."""


def load_plugin(path: Path):
    """Carrega o plugin num módulo isolado, sempre a partir do fonte.

    O fonte é lido e compilado direto: sem cache de módulo e sem cache de
    bytecode (__pycache__). Em hot reload o mesmo caminho precisa entregar
    código novo mesmo quando mtime e tamanho coincidem.
    """
    path = Path(path).resolve()

    if not path.is_file():
        raise PluginError(f"Plugin não encontrado: {path}")

    name = f"_harness_plugin_{time.time_ns()}"

    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginError(f"Não foi possível ler o plugin {path.name}: {exc}") from exc

    spec = importlib.util.spec_from_file_location(name, path)

    if spec is None:
        raise PluginError(f"Não foi possível preparar o plugin: {path}")

    plugins_dir = str(path.parent)
    if plugins_dir not in sys.path:
        sys.path.insert(0, plugins_dir)

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module

    try:
        code = compile(source, str(path), "exec")
        exec(code, module.__dict__)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise PluginError(
            f"Plugin inválido ({path.name}): {type(exc).__name__}: {exc}"
        ) from exc

    return module


def configure_stdio() -> None:
    """Garante UTF-8 no protocolo (o supervisor lê e escreve UTF-8)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is None:
            continue

        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


class FakeLLM:
    """LLM determinístico para exercitar o serviço sem rede.

    - mensagem comum -> "echo: <mensagem> | sys:<hash do prompt>"
    - mensagem iniciada por "tool:" -> primeiro chama list_files("."),
      depois responde no mesmo formato.

    O hash do prompt de sistema permite observar mudanças de plugin/prompt.
    """

    def complete(self, messages, tools, max_tokens=8000):
        last_index = 0
        last_user = ""

        for index, message in enumerate(messages):
            if message.get("role") == "user":
                last_index, last_user = index, message.get("content", "")

        system_text = next(
            (m.get("content", "") for m in messages if m.get("role") == "system"),
            "",
        )
        tag = hashlib.sha1(system_text.encode("utf-8")).hexdigest()[:8]

        used_tool = any(m.get("role") == "tool" for m in messages[last_index:])

        if last_user.startswith("tool:") and not used_tool:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "fake-tool-1",
                        "type": "function",
                        "function": {
                            "name": "list_files",
                            "arguments": json.dumps({"path": "."}),
                        },
                    }
                ],
            }

        return {
            "role": "assistant",
            "content": f"echo: {last_user} | sys:{tag}",
        }


class Runner:
    """Executa um job de chat com a versão do plugin carregada no início."""

    def __init__(
        self,
        *,
        workspace: Path,
        config: Config,
        plugin_path: Path,
        fake_llm: bool = False,
    ) -> None:
        self.workspace_root = Path(workspace).resolve()
        self.config = config
        self.plugin_path = Path(plugin_path).resolve()
        self.plugin = load_plugin(self.plugin_path)
        self.fake_llm = fake_llm
        self.llm = FakeLLM() if fake_llm else self._build_llm()

    def _build_llm(self):
        builder = getattr(self.plugin, "build_llm", None)

        if callable(builder):
            return builder(self.config)

        return OpenRouterLLM(
            api_key=self.config.api_key,
            model=getattr(self.plugin, "MODEL", None) or self.config.model,
            base_url=self.config.base_url,
            timeout=self.config.timeout,
            max_retries=self.config.max_retries,
        )

    def system_prompt(self) -> str:
        base = build_system_prompt(self.workspace_root)
        extra = (getattr(self.plugin, "EXTRA_PROMPT", "") or "").strip()

        return f"{base}\n{extra}\n" if extra else base

    def allowed_tools(self):
        return getattr(self.plugin, "TOOLS", None)

    def handle(self, job: dict[str, Any]) -> dict[str, Any]:
        events: list[dict[str, Any]] = []
        auto = bool((job.get("options") or {}).get("auto", False))

        workspace = Workspace(
            self.workspace_root,
            max_read_bytes=self.config.max_read_bytes,
            max_write_bytes=self.config.max_write_bytes,
        )

        # No serviço não há terminal para perguntar: comandos perigosos ficam
        # sempre bloqueados; os comuns só passam se o cliente pedir auto.
        shell = Shell(
            workspace,
            timeout=self.config.command_timeout,
            authorize=lambda command, dangerous: auto and not dangerous,
        )

        toolbox = ToolBox(workspace, shell, allowed=self.allowed_tools())

        agent = Agent(
            self.llm,
            toolbox,
            self.system_prompt(),
            max_turns=self.config.max_turns,
            max_tokens=self.config.max_tokens,
            on_tool_result=lambda name, result: events.append(
                {
                    "type": "tool",
                    "name": name,
                    "result": str(result)[:2000],
                }
            ),
        )

        for item in job.get("history") or []:
            role = item.get("role")
            content = item.get("content")

            if role in ("user", "assistant") and isinstance(content, str):
                agent.messages.append({"role": role, "content": content})

        result = agent.run(job.get("message") or "")

        return {
            "type": MSG_RESULT,
            "id": job.get("id"),
            "ok": result.completed,
            "reply": result.final_message,
            "events": events,
            "error": None if result.completed else result.stopped_reason,
            "worker_pid": os.getpid(),
        }


def serve(
    stdin: IO[str],
    stdout: IO[str],
    runner: Runner,
    *,
    ready_info: dict[str, Any] | None = None,
) -> int:
    """Loop do protocolo: uma linha JSON por mensagem."""

    def emit(payload: dict[str, Any]) -> None:
        stdout.write(encode(payload) + "\n")
        stdout.flush()

    info: dict[str, Any] = {"pid": os.getpid()}
    if ready_info:
        info.update(ready_info)
    emit({"type": MSG_READY, **info})

    for line in stdin:
        if not line.strip():
            continue

        try:
            payload = decode(line)
        except ProtocolError as exc:
            emit({"type": MSG_ERROR, "error": str(exc)})
            continue

        kind = payload.get("type")

        if kind == MSG_PING:
            emit({"type": MSG_PONG, "id": payload.get("id")})

        elif kind == MSG_SHUTDOWN:
            emit({"type": MSG_BYE, "id": payload.get("id")})
            break

        elif kind == MSG_JOB:
            try:
                emit(runner.handle(payload))
            except Exception as exc:
                emit(
                    {
                        "type": MSG_RESULT,
                        "id": payload.get("id"),
                        "ok": False,
                        "reply": "",
                        "events": [],
                        "error": f"{type(exc).__name__}: {exc}",
                        "worker_pid": os.getpid(),
                    }
                )
        else:
            emit(
                {
                    "type": MSG_ERROR,
                    "id": payload.get("id"),
                    "error": f"tipo desconhecido: {kind}",
                }
            )

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worker",
        description="Worker do Mini Harness (protocolo JSON-lines em stdin/stdout).",
    )
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--llm", default="openrouter", choices=("openrouter", "fake"))
    parser.add_argument("--env-file", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)

    try:
        config = Config.load(
            workspace=args.workspace,
            env_file=args.env_file,
            require_api_key=args.llm != "fake",
        )
        runner = Runner(
            workspace=Path(args.workspace),
            config=config,
            plugin_path=Path(args.plugin),
            fake_llm=args.llm == "fake",
        )
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    return serve(
        sys.stdin,
        sys.stdout,
        runner,
        ready_info={
            "plugin": runner.plugin_path.name,
            "model": "fake" if args.llm == "fake" else config.model,
            "llm": args.llm,
        },
    )


if __name__ == "__main__":
    raise SystemExit(main())
