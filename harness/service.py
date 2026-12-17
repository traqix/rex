"""Serviço em background do Skynet (processo estável + hot reload).

Uso (a partir da pasta `harness`):

    python service.py                 # HTTP em 127.0.0.1:8765, vigia ligado
    python service.py --llm fake      # worker simulado (sem rede/API key)
    python service.py --no-watch      # sem hot reload automático
    python service.py --port 9000

Arquitetura:
    cliente (chat)  --HTTP-->  serviço (este processo, nunca reinicia)
                                  │  sessões + histórico
                                  └─ worker (subprocesso, descartável)
                                        └─ mini_harness + plugins/

Quando o vigia detecta mudança estável em `plugins/` ou `mini_harness/`,
o serviço sobe um worker novo e só troca depois do handshake + ping. Se o
código novo estiver quebrado, o worker antigo continua atendendo.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS_DIR))

from mini_harness import __version__  # noqa: E402
from mini_harness.cli import configure_console, setup_logging  # noqa: E402
from mini_harness.config import Config, ConfigError  # noqa: E402
from mini_harness.service.manager import (  # noqa: E402
    Watcher,
    WorkerManager,
    WorkerPool,
    reload_when_idle,
)
from mini_harness.service.server import SessionStore, run_server  # noqa: E402

DEFAULT_PORT = 8765
DEFAULT_PLUGIN = HARNESS_DIR / "plugins" / "agent_plugin.py"
WATCH_PATHS = (HARNESS_DIR / "plugins", HARNESS_DIR / "mini_harness")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="service",
        description="Serviço em background do Skynet (chat + hot reload).",
    )
    parser.add_argument(
        "--version", action="version", version=f"mini-harness {__version__}"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--workspace",
        default=None,
        help="Workspace dos agentes (padrão: pasta pai do harness).",
    )
    parser.add_argument("--plugin", default=str(DEFAULT_PLUGIN))
    parser.add_argument(
        "--llm",
        default="openrouter",
        choices=("openrouter", "fake"),
        help="'fake' usa worker simulado, sem rede e sem API key.",
    )
    parser.add_argument(
        "--debounce",
        type=float,
        default=0.75,
        help="Segundos de estabilidade antes de disparar o hot reload.",
    )
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument(
        "--no-watch", action="store_true", help="Desliga o hot reload automático."
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Teto de iterações por turno; 0 = sem limite (padrão do .env).",
    )
    parser.add_argument(
        "--turn-timeout",
        type=float,
        default=None,
        help="Segundos máximos por turno (padrão: HARNESS_TURN_TIMEOUT ou 86400.0).",
    )
    parser.add_argument(
        "--sessions-dir",
        default=None,
        help="Onde persistir as sessões (padrão: <workspace>/.mini-harness/sessions).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help=(
            "Quantos workers em paralelo (padrão: 1 = turnos serializados). "
            "Com N>1, sessões diferentes podem rodar turnos ao mesmo tempo."
        ),
    )
    parser.add_argument(
        "--log-level",
        default="warning",
        choices=("critical", "error", "warning", "info", "debug"),
    )
    return parser


def _force_line_buffering() -> None:
    """Logs aparecem na hora mesmo com stdout redirecionado para arquivo."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)

    if reconfigure is None:
        return

    try:
        reconfigure(line_buffering=True)
    except Exception:
        pass


def build_worker_argv(
    workspace: Path, plugin: Path, llm: str, max_turns: int | None = None
) -> list[str]:
    argv = [
        sys.executable,
        "-m",
        "mini_harness.service.worker",
        "--workspace",
        str(workspace),
        "--plugin",
        str(plugin),
        "--llm",
        llm,
    ]

    if max_turns is not None:
        argv += ["--max-turns", str(max_turns)]

    return argv


def main(argv: list[str] | None = None) -> int:
    configure_console()
    _force_line_buffering()
    args = build_parser().parse_args(argv)

    workspace = (
        Path(args.workspace).resolve() if args.workspace else HARNESS_DIR.parent
    )
    plugin = Path(args.plugin).resolve()

    if not plugin.is_file():
        print(f"ERRO: plugin não encontrado: {plugin}")
        return 1

    try:
        config = Config.load(
            workspace=workspace, require_api_key=args.llm != "fake"
        )
    except ConfigError as exc:
        print(f"ERRO: {exc}")
        return 1

    if args.max_turns is not None:
        max_turns = args.max_turns if args.max_turns > 0 else None
    else:
        max_turns = config.max_turns

    turn_timeout = args.turn_timeout or config.turn_timeout

    # arquivo recebe tudo (DEBUG); o console fica só com avisos/erros do logger
    # — as mensagens amigáveis do serviço saem por print(), sem duplicar.
    log_path = setup_logging(workspace, level=logging.WARNING)
    logger = logging.getLogger("mini-harness")
    logger.info(
        "SERVICE START | workspace=%s | plugin=%s | llm=%s | turn_timeout=%ss "
        "| auto_approve=%s",
        workspace,
        plugin,
        args.llm,
        turn_timeout,
        config.auto_approve,
    )

    argv = build_worker_argv(workspace, plugin, args.llm, max_turns)

    if args.workers > 1:
        manager = WorkerPool(
            argv,
            cwd=HARNESS_DIR,
            workers=args.workers,
            start_timeout=30,
            call_timeout=turn_timeout,
            queue_timeout=config.queue_timeout,
            logger=logger,
            workspace=workspace,
        )
    else:
        manager = WorkerManager(
            argv,
            cwd=HARNESS_DIR,
            start_timeout=30,
            call_timeout=turn_timeout,
            queue_timeout=config.queue_timeout,
            logger=logger,
            workspace=workspace,
        )

    try:
        ready = manager.start()
    except Exception as exc:
        print(f"ERRO: não foi possível iniciar o worker: {exc}")
        logger.error("FALHA AO INICIAR WORKER: %s", exc)
        return 1

    print(
        f"[service] worker pid={ready.get('pid')} modelo={ready.get('model')} "
        f"plugin={ready.get('plugin')}"
    )
    if args.workers > 1:
        print(f"[service] workers em paralelo: {args.workers}")
        logger.info("WORKERS paralelos=%s", args.workers)
    print(f"[service] log: {log_path}")

    store = SessionStore(
        persist_dir=args.sessions_dir
        or (workspace / ".mini-harness" / "sessions")
    )

    watcher = None

    if not args.no_watch:
        def on_change() -> None:
            # Se houver turno em andamento, espera ele acabar (reload não
            # interrompe nem é perdido); desiste depois de ~5 min.
            result = reload_when_idle(
                manager, wait_timeout=1.0, max_wait=300.0, logger=logger
            )

            if result.reloaded:
                print(
                    f"[service] hot reload OK: worker pid={result.pid} "
                    f"em {result.duration:.2f}s"
                )
                logger.info(
                    "HOT RELOAD OK | worker pid=%s em %.2fs",
                    result.pid,
                    result.duration,
                )
            elif result.busy:
                print("[service] hot reload adiado: turno longo em andamento")
            else:
                print(
                    "[service] hot reload FALHOU (worker antigo mantido): "
                    f"{result.error}"
                )

        watcher = Watcher(
            WATCH_PATHS,
            on_change=on_change,
            debounce=args.debounce,
            interval=args.interval,
            logger=logger,
        )
        watcher.start()
        vigiados = ", ".join(str(path) for path in WATCH_PATHS)
        print(f"[service] vigiando: {vigiados}")
        logger.info("WATCH %s", vigiados)

    print(f"[service] ouvindo em http://{args.host}:{args.port}")
    logger.info("SERVICE LISTEN http://%s:%s", args.host, args.port)

    try:
        run_server(
            manager,
            host=args.host,
            port=args.port,
            log_level=args.log_level,
            sessions=store,
            logger=logger,
            history_limit=config.history_limit,
            auto_approve=config.auto_approve,
        )
    except KeyboardInterrupt:
        pass
    finally:
        if watcher is not None:
            watcher.stop()
        manager.stop()
        logger.info("SERVICE END")
        print("[service] encerrado")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
