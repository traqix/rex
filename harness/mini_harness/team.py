"""Equipe de agentes que conversam por um canal (todos ou subconjunto).

Modelo de execução: rodadas. Na primeira, todos os agentes recebem a tarefa.
Nas seguintes, só entra em cena quem tem mensagem não lida no canal. A equipe
termina quando ninguém tem mais nada pendente (ou em `max_rounds`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .agent import Agent, RunResult, build_system_prompt
from .bus import Channel, Message
from .shell import Shell
from .tools import ToolBox
from .workspace import Workspace

STOP_COMPLETED = "completed"
STOP_MAX_ROUNDS = "max_rounds"


@dataclass(frozen=True)
class AgentSpec:
    """Papel de um agente dentro da equipe."""

    name: str
    role: str
    instructions: str = ""


DEFAULT_TEAM: tuple[AgentSpec, ...] = (
    AgentSpec(
        "dev",
        "desenvolvedor",
        "Implemente as mudanças e rode os testes.",
    ),
    AgentSpec(
        "revisor",
        "revisor de código",
        "Revise o trabalho do dev e aponte problemas pelo canal.",
    ),
)


def team_system_prompt(
    workspace_root: str | Path,
    spec: AgentSpec,
    roster: Sequence[str],
) -> str:
    """Prompt do agente: regras normais + contrato do canal."""
    others = ", ".join(name for name in roster if name != spec.name) or "nenhum"
    instructions = spec.instructions.strip() or "Colabore com a equipe."

    return build_system_prompt(workspace_root) + f"""
EQUIPE (canal de mensagens):
- Você é '{spec.name}', {spec.role}.
- Outros participantes: {others}.
- {instructions}
- Use send_message para falar com um participante (to=['nome']), com
  alguns (to=['a', 'b']) ou com todos (to=['*']).
- Use read_messages para ler o que chegou para você.
- Quando sua parte terminar, responda com um resumo curto do que fez.
"""


@dataclass
class TeamResult:
    """Resultado de uma tarefa executada pela equipe."""

    task: str
    rounds: int
    stopped_reason: str
    messages: list[Message] = field(default_factory=list)
    results: dict[str, RunResult] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.stopped_reason == STOP_COMPLETED

    @property
    def transcript(self) -> str:
        if not self.messages:
            return "(canal vazio)"
        return "\n".join(message.line() for message in self.messages)


class Team:
    """Orquestra agentes com workspace/shell compartilhados e canal próprio."""

    def __init__(
        self,
        specs: Sequence[AgentSpec],
        *,
        workspace: str | Path,
        llm_factory: Callable[[AgentSpec], Any],
        approver: Optional[Callable[[str, bool], bool]] = None,
        out: Optional[Callable[[str], None]] = None,
        max_rounds: int = 6,
        agent_max_turns: int = 8,
        max_tokens: int = 8000,
        bus: Optional[Channel] = None,
        on_tool_result: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self.specs = tuple(specs)

        if not self.specs:
            raise ValueError("Equipe sem agentes.")

        names = [spec.name for spec in self.specs]

        if len(set(names)) != len(names):
            raise ValueError(f"Nomes duplicados na equipe: {names}")

        if not all(name.strip() for name in names):
            raise ValueError("Agente sem nome.")

        self.workspace = Workspace(workspace)
        self.shell = Shell(self.workspace, authorize=approver)
        self.bus = bus if bus is not None else Channel(names)

        for name in names:
            if name not in self.bus:
                self.bus.register(name)

        self.max_rounds = max(1, int(max_rounds))
        self.out = out
        self._tool_cb = on_tool_result

        self.agents: dict[str, Agent] = {}

        for spec in self.specs:
            toolbox = ToolBox(
                self.workspace,
                self.shell,
                bus=self.bus,
                agent_name=spec.name,
            )

            self.agents[spec.name] = Agent(
                llm_factory(spec),
                toolbox,
                team_system_prompt(self.workspace.root, spec, names),
                max_turns=agent_max_turns,
                max_tokens=max_tokens,
                on_assistant=self._printer(spec.name),
                on_tool_result=self._tool_reporter(spec.name),
            )

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------

    def _printer(self, name: str) -> Callable[[str], None]:
        def show(content: str) -> None:
            if self.out is not None:
                self.out(f"\n[{name}] {content}")

        return show

    def _tool_reporter(self, name: str) -> Callable[[str, str], None]:
        def report(tool: str, result: str) -> None:
            if self._tool_cb is not None:
                self._tool_cb(name, tool, result)

        return report

    # ------------------------------------------------------------------
    # Prompts
    # ------------------------------------------------------------------

    def _task_prompt(
        self, spec: AgentSpec, task: str, pending: list[Message]
    ) -> str:
        parts = [
            f"TAREFA (do usuário):\n{task}",
            f"Você é '{spec.name}' ({spec.role}).",
        ]

        if pending:
            parts.append(
                "Mensagens já recebidas no canal:\n"
                + "\n".join(message.line() for message in pending)
            )

        parts.append(
            "Comece pelo que é seu. Use o canal para alinhar com os colegas."
        )

        return "\n\n".join(parts)

    def _inbox_prompt(self, spec: AgentSpec, pending: list[Message]) -> str:
        lines = "\n".join(f"[{m.sender}] {m.content}" for m in pending)

        return (
            "Mensagens recebidas no canal:\n"
            f"{lines}\n\n"
            "Continue a tarefa a partir disso e responda com o que precisa "
            "ser comunicado."
        )

    # ------------------------------------------------------------------
    # Execução
    # ------------------------------------------------------------------

    def run(self, task: str) -> TeamResult:
        task = (task or "").strip()

        if not task:
            raise ValueError("Tarefa vazia.")

        executed: list[str] = []
        results: dict[str, RunResult] = {}
        stopped = STOP_MAX_ROUNDS
        rounds = 0

        for round_no in range(1, self.max_rounds + 1):
            rounds = round_no
            acted = False

            for spec in self.specs:
                agent = self.agents[spec.name]
                pending = self.bus.drain(spec.name)

                if round_no == 1:
                    prompt = self._task_prompt(spec, task, pending)
                elif pending:
                    prompt = self._inbox_prompt(spec, pending)
                else:
                    continue

                acted = True
                result = agent.run(prompt)
                results[spec.name] = result
                executed.extend(result.tool_calls)

            if not acted or not self.bus.has_pending():
                stopped = STOP_COMPLETED
                break

        return TeamResult(
            task=task,
            rounds=rounds,
            stopped_reason=stopped,
            messages=self.bus.history(),
            results=results,
        )
