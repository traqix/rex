"""Equipe de agentes no terminal (multi-agente + canal de mensagens).

Uso (a partir da pasta `harness`):

    python team.py "crie um script que soma dois números" --auto
    python team.py "revise api/main.py" --agents dev,qa,revisor --max-rounds 8

Cada agente tem seu próprio histórico e fala com os colegas pelo canal:
para um (`to=['qa']`), para alguns (`to=['qa','revisor']`) ou para todos
(`to=['*']`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS_DIR))

from mini_harness import __version__  # noqa: E402
from mini_harness.cli import configure_console, make_approver  # noqa: E402
from mini_harness.config import Config, ConfigError  # noqa: E402
from mini_harness.llm import OpenRouterLLM  # noqa: E402
from mini_harness.team import DEFAULT_TEAM, AgentSpec, Team  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="team",
        description="Equipe de agentes do Mini Harness (canal de mensagens).",
    )
    parser.add_argument(
        "--version", action="version", version=f"mini-harness {__version__}"
    )
    parser.add_argument("task", nargs="*", help="Tarefa para a equipe.")
    parser.add_argument(
        "--auto", action="store_true", help="Autoriza automaticamente comandos comuns."
    )
    parser.add_argument("--workspace", default=None)
    parser.add_argument(
        "--agents",
        default="dev,revisor",
        help="Nomes separados por vírgula (padrão: dev,revisor).",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=0,
        help="Máximo de rodadas da equipe; 0 = sem limite (padrão: sem limite).",
    )
    return parser


def build_specs(names: str) -> tuple[AgentSpec, ...]:
    """Converte `--agents dev,qa` em papéis (usa os do catálogo padrão)."""
    catalog = {spec.name: spec for spec in DEFAULT_TEAM}
    specs: list[AgentSpec] = []

    for raw in names.split(","):
        name = raw.strip()

        if not name:
            continue

        specs.append(
            catalog.get(name)
            or AgentSpec(name=name, role=f"agente {name}", instructions="")
        )

    return tuple(specs)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)

    task = " ".join(args.task).strip()

    if not task:
        print('ERRO: informe a tarefa. Exemplo: python team.py "liste os arquivos"')
        return 2

    workspace = (
        Path(args.workspace).resolve() if args.workspace else HARNESS_DIR.parent
    )

    try:
        config = Config.load(workspace=workspace)
    except ConfigError as exc:
        print(f"ERRO: {exc}")
        return 1

    specs = build_specs(args.agents)

    if not specs:
        print("ERRO: --agents vazio.")
        return 2

    team = Team(
        specs,
        workspace=workspace,
        llm_factory=lambda spec: OpenRouterLLM(
            api_key=config.api_key,
            model=config.model,
            base_url=config.base_url,
            timeout=config.timeout,
            max_retries=config.max_retries,
        ),
        approver=make_approver(args.auto or config.auto_approve),
        max_rounds=args.max_rounds if args.max_rounds > 0 else None,
        agent_max_turns=config.max_turns,
    )

    print("\n" + "=" * 60)
    print(" MINI HARNESS — equipe")
    print("=" * 60)
    print(f"Modelo: {config.model}")
    print(f"Workspace: {workspace}")
    print(f"Agentes: {', '.join(spec.name for spec in specs)}")
    print(f"Comandos: {'AUTO' if args.auto or config.auto_approve else 'CONFIRMAÇÃO'}")
    print("=" * 60)

    result = team.run(task)

    print("\n" + "=" * 60)
    print(f" Rodadas: {result.rounds} | parada: {result.stopped_reason}")
    print("=" * 60)
    print(" Canal:")
    print(result.transcript or "(canal vazio)")
    print("=" * 60)

    for name, run_result in result.results.items():
        print(f"\n[{name}] ({run_result.stopped_reason})")
        print(run_result.final_message or "(sem resposta)")

    return 0 if result.completed else 1


if __name__ == "__main__":
    raise SystemExit(main())
