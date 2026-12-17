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
import os
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any

from ..agent import brief
from ..config import Config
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
from .progress import Progress
from .runner import Runner
from .worker_support import (
    FakeLLM as FakeLLM,
    PluginError as PluginError,
    configure_stdio as configure_stdio,
    load_plugin as load_plugin,
    policy as policy,
    setup_worker_logging as setup_worker_logging,
    turn_deadline as turn_deadline,
)

__all__ = [
    "FakeLLM", "PluginError", "Progress", "Runner", "build_parser",
    "configure_stdio", "load_plugin", "main", "policy", "serve",
    "setup_worker_logging", "turn_deadline",
]




# Margem (segundos) antes do `turn_timeout` em que o agente fecha o turno
# sozinho. Sem isso o supervisor mata o worker (HTTP 504) e a resposta se
# perde — o agente terminando antes, o que ele já apurou é salvo.
TURN_MARGIN = 25.0














# `TOOL_VERB_NOW` / `TOOL_VERB_DONE` / `tool_target` / `tool_text` vêm de
# `mini_harness.toolview` (importados no topo): o rótulo do passo — incluindo
# a faixa de linhas lida e o que um `batch` vai executar — é o mesmo no
# serviço e no CLI.






def serve(
    stdin: IO[str],
    stdout: IO[str],
    runner: Runner,
    *,
    ready_info: dict[str, Any] | None = None,
    logger: Any = None,
) -> int:
    """Loop do protocolo: uma linha JSON por mensagem."""

    write_lock = threading.Lock()

    def emit(payload: dict[str, Any]) -> None:
        # `Progress` pode ser chamado de outra thread (threads da equipe):
        # sem lock, duas linhas podiam sair intercaladas e quebrar o JSON-lines.
        with write_lock:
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
            inicio = time.time()

            if logger is not None:
                logger.info(
                    "WORKER TURNO inicio | job=%s | msg=%s",
                    str(payload.get("id"))[:8],
                    brief(payload.get("message"), 120),
                )

            try:
                progress = Progress(emit, logger=logger)
                resultado = runner.handle(payload, progress)

                if logger is not None:
                    logger.info(
                        "WORKER TURNO fim em %.1fs | ok=%s | reply=%s",
                        time.time() - inicio,
                        resultado.get("ok"),
                        brief(resultado.get("reply"), 120),
                    )

                emit(resultado)
            except Exception as exc:
                if logger is not None:
                    logger.error("WORKER TURNO falhou: %s: %s", type(exc).__name__, exc)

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
    parser.add_argument(
        "--llm",
        default="openrouter",
        choices=("openrouter", "fake", "plugin"),
        help="'fake' = FakeLLM; 'plugin' = usa build_llm/build_team_llm do plugin.",
    )
    parser.add_argument("--env-file", default=None)
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Teto de iterações por turno; 0 = sem limite.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)

    try:
        config = Config.load(
            workspace=args.workspace,
            env_file=args.env_file,
            require_api_key=args.llm == "openrouter",
        )

        if args.max_turns is not None:
            from dataclasses import replace

            config = replace(
                config, max_turns=args.max_turns if args.max_turns > 0 else None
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
        },  # noqa: E501
        logger=setup_worker_logging(Path(args.workspace)),
    )


if __name__ == "__main__":
    raise SystemExit(main())
