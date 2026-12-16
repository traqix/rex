"""Serviço em background do Mini Harness (processo estável + hot reload).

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
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS_DIR))

from mini_harness.cli import configure_console  # noqa: E402
from mini_harness.config import Config, ConfigError  # noqa: E402
from mini_harness.service.manager import Watcher, WorkerManager  # noqa: E402
from mini_harness.service.server import run_server  # noqa: E402

DEFAULT_PORT = 8765
DEFAULT_PLUGIN = HARNESS_DIR / "plugins" / "agent_plugin.py"
WATCH_PATHS = (HARNESS_DIR / "plugins", HARNESS_DIR / "mini_harness")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="service",
        description="Serviço em background do Mini Harness (chat + hot reload).",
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
    workspace: Path, plugin: Path, llm: str
) -> list[str]:
    return [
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

    if args.llm != "fake":
        try:
            Config.load(workspace=workspace)
        except ConfigError as exc:
            print(f"ERRO: {exc}")
            return 1

    manager = WorkerManager(
        build_worker_argv(workspace, plugin, args.llm),
        cwd=HARNESS_DIR,
        start_timeout=30,
    )

    try:
        ready = manager.start()
    except Exception as exc:
        print(f"ERRO: não foi possível iniciar o worker: {exc}")
        return 1

    print(
        f"[service] worker pid={ready.get('pid')} modelo={ready.get('model')} "
        f"plugin={ready.get('plugin')}"
    )

    watcher = None

    if not args.no_watch:
        def on_change() -> None:
            result = manager.reload()

            if result.reloaded:
                print(
                    f"[service] hot reload OK: worker pid={result.pid} "
                    f"em {result.duration:.2f}s"
                )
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
        )
        watcher.start()
        print(
            "[service] vigiando: "
            + ", ".join(str(path) for path in WATCH_PATHS)
        )

    print(f"[service] ouvindo em http://{args.host}:{args.port}")

    try:
        run_server(manager, host=args.host, port=args.port, log_level=args.log_level)
    except KeyboardInterrupt:
        pass
    finally:
        if watcher is not None:
            watcher.stop()
        manager.stop()
        print("[service] encerrado")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
