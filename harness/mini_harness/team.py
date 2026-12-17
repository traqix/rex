"""Equipe de agentes que conversam por um canal (todos ou subconjunto).

Modelo de execução: rodadas. Na primeira, todos os agentes recebem a tarefa.
Nas seguintes, só entra em cena quem tem mensagem não lida no canal. A equipe
termina quando ninguém tem mais nada pendente — ou em `max_rounds`, se um
limite for definido (por padrão não há limite).

Cada agente guarda a própria memória entre turnos do chat (`histories`), e o
canal sobrevive entre turnos via `Channel.to_state()`/`from_state()`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .agent import (
    CONTEXT_BUDGET,
    Agent,
    RunResult,
    TOOL_KEEP_FULL,
    build_system_prompt,
)
from .bus import Channel, Message
from .codeindex import ProjectIndex
from .history import slide_in_blocks
from .shell import Shell
from .tools import ToolBox
from .workspace import MAX_RESULT_CHARS, Workspace

STOP_COMPLETED = "completed"
STOP_MAX_ROUNDS = "max_rounds"
STOP_ROUND_CEILING = "round_ceiling"
STOP_TEAM_STAGNATED = "team_stagnated"
TEAM_STAGNATION_LIMIT = 10

# Teto de segurança de rodadas: vale quando `max_rounds` é None ("sem limite",
# que é o padrão do projeto). Sem ele, dois agentes que trocam mensagens em
# ping-pong (ou um agente que manda mensagem para si mesmo) rodam para sempre:
# a cada rodada alguém tem mensagem não lida e o laço não fecha. 0 = sem teto.
ROUND_CEILING: int | None = None

# Quantas mensagens (user/assistant) da memória de cada agente são mantidas
# entre uma mensagem do chat e outra.
MAX_AGENT_HISTORY = 40


def trim_history(
    messages: Sequence[dict[str, Any]], limit: int = MAX_AGENT_HISTORY
) -> list[dict[str, str]]:
    """Normaliza e limita a memória de um agente.

    Mantém apenas `user`/`assistant` com conteúdo textual — o resto
    (system, tool, chamadas de ferramenta) é reconstruído a cada turno.
    """
    clean: list[dict[str, str]] = []

    for item in messages:
        if not isinstance(item, dict):
            continue

        role = item.get("role")
        content = item.get("content")

        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            clean.append({"role": role, "content": content})

    # Corte em blocos (prefixo estável entre turnos) em vez de 1-em-1.
    return slide_in_blocks(clean, max(1, int(limit)))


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
    histories: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    metrics: dict[str, int] = field(default_factory=dict)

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
        deny_message: Optional[Callable[[str, bool], str]] = None,
        out: Optional[Callable[[str], None]] = None,
        max_rounds: Optional[int] = None,
        round_ceiling: Optional[int] = ROUND_CEILING,
        agent_max_turns: Optional[int] = None,
        read_marathon_limit: Optional[int] = None,
        stagnation_limit: Optional[int] = None,
        context_outline: bool = True,
        max_turn_tokens: Optional[int] = None,
        max_model_calls: Optional[int] = None,
        max_tokens: int = 8000,
        max_tool_chars: Optional[int] = None,
        tool_keep_full: int = TOOL_KEEP_FULL,
        context_budget: Optional[int] = CONTEXT_BUDGET,
        deadline: Optional[float] = None,
        bus: Optional[Channel] = None,
        on_tool_result: Optional[Callable[[str, str, str], None]] = None,
        histories: Optional[dict[str, list[dict[str, str]]]] = None,
        history_limit: int = MAX_AGENT_HISTORY,
        on_progress: Any = None,
        symbol_index: ProjectIndex | None = None,
    ) -> None:
        self.specs = tuple(specs)

        if not self.specs:
            raise ValueError("Equipe sem agentes.")

        names = [spec.name for spec in self.specs]

        if len(set(names)) != len(names):
            raise ValueError(f"Nomes duplicados na equipe: {names}")

        if not all(name.strip() for name in names):
            raise ValueError("Agente sem nome.")

        self.workspace = Workspace(
            workspace,
            max_result_chars=(
                int(max_tool_chars) if max_tool_chars else MAX_RESULT_CHARS
            ),
        )
        self.symbol_index = symbol_index or ProjectIndex(self.workspace.root)
        self.shell = Shell(
            self.workspace, authorize=approver, deny_message=deny_message
        )
        self.bus = bus if bus is not None else Channel(names)

        for name in names:
            if name not in self.bus:
                # Quem entra depois (ex.: equipe mudou no plugin) não deve
                # receber de repente todo o histórico antigo do canal.
                self.bus.register(name, start_after=self.bus.last_id)

        # None (padrão) = sem limite de rodadas; inteiro positivo limita.
        self.max_rounds = (
            int(max_rounds) if max_rounds and int(max_rounds) > 0 else None
        )
        # Teto de segurança usado quando `max_rounds` é None (0 = sem teto).
        self.round_ceiling = max(0, int(round_ceiling or 0))
        self.out = out
        self._tool_cb = on_tool_result
        # Objeto opcional de andamento (ver Progress no worker): pode ser None.
        self._progress = on_progress
        # Um `Progress` filho por agente, reaproveitado: `tool_start` e
        # `tool_done` precisam do MESMO objeto para o cronômetro fechar.
        self._progress_children: dict[str, Any] = {}
        self.history_limit = max(1, int(history_limit))

        self.agents: dict[str, Agent] = {}

        for spec in self.specs:
            toolbox = ToolBox(
                self.workspace,
                self.shell,
                bus=self.bus,
                agent_name=spec.name,
                symbol_index=self.symbol_index,
                context_outline=context_outline,
            )

            agent = Agent(
                llm_factory(spec),
                toolbox,
                team_system_prompt(self.workspace.root, spec, names),
                max_turns=agent_max_turns,
                read_marathon_limit=read_marathon_limit,
                stagnation_limit=stagnation_limit,
                max_turn_tokens=max_turn_tokens,
                max_model_calls=max_model_calls,
                max_tokens=max_tokens,
                max_tool_chars=max_tool_chars,
                tool_keep_full=tool_keep_full,
                context_budget=context_budget,
                deadline=deadline,
                context_builder=toolbox.build_context,
                on_assistant=self._printer(spec.name),
                on_tool_result=self._tool_reporter(spec.name),
                on_iteration=self._progress_reporter(spec.name, "iteration"),
                on_tool_call=self._progress_reporter(spec.name, "tool_start"),
                on_tool_skip=self._progress_reporter(spec.name, "tool_blocked"),
            )

            # Memória vinda de turnos anteriores (chat) deste mesmo agente.
            for item in trim_history(
                (histories or {}).get(spec.name, []), self.history_limit
            ):
                agent.messages.append(dict(item))

            self.agents[spec.name] = agent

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
            if self._progress is not None:
                child = self._progress_child(name)

                if child is not None:
                    child.tool_done(tool, result)

            if self._tool_cb is not None:
                self._tool_cb(name, tool, result)

        return report

    def _progress_child(self, name: str):
        """`Progress` marcado com o nome do agente (None se não houver)."""
        if self._progress is None:
            return None

        cached = self._progress_children.get(name)

        if cached is not None:
            return cached

        child = getattr(self._progress, "child", None)
        resolved = child(name) if callable(child) else self._progress
        self._progress_children[name] = resolved
        return resolved

    def _progress_reporter(
        self, name: str, hook: str
    ) -> Optional[Callable[..., None]]:
        """Adapta `Progress.<hook>` ao formato que o Agent chama."""
        if self._progress is None:
            return None

        def report(*args: Any) -> None:
            child = self._progress_child(name)

            if child is None:
                return

            callback = getattr(child, hook, None)

            if callable(callback):
                callback(*args)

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
        round_no = 0
        stagnant_rounds = 0

        while True:
            if self.max_rounds is not None and round_no >= self.max_rounds:
                break

            # Sem `max_rounds` explícito, o teto de segurança fecha a equipe:
            # sem ele, ping-pong entre agentes (ou mensagem para si mesmo)
            # mantém `has_pending()` verdadeiro para sempre.
            if (
                self.max_rounds is None
                and self.round_ceiling
                and round_no >= self.round_ceiling
            ):
                stopped = STOP_ROUND_CEILING
                break

            round_no += 1
            acted = False
            round_progress = False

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

                child = self._progress_child(spec.name)
                round_start = getattr(child, "round_start", None)

                if callable(round_start):
                    try:
                        round_start(spec.name, round_no)
                    except Exception:  # progresso nunca derruba o turno
                        pass

                result = agent.run(prompt, prepare_context=(round_no == 1))
                results[spec.name] = result
                executed.extend(result.tool_calls)
                round_progress = round_progress or bool(
                    result.metrics.get("progress_events", 0)
                )

            if not acted or not self.bus.has_pending():
                stopped = STOP_COMPLETED
                break
            if round_progress:
                stagnant_rounds = 0
            else:
                stagnant_rounds += 1
                if stagnant_rounds >= TEAM_STAGNATION_LIMIT:
                    stopped = STOP_TEAM_STAGNATED
                    break

        rounds = round_no

        histories = {
            spec.name: trim_history(
                self.agents[spec.name].messages[1:], self.history_limit
            )
            for spec in self.specs
        }
        metrics: dict[str, int] = {}
        for result in results.values():
            for key, value in result.metrics.items():
                metrics[key] = metrics.get(key, 0) + value

        return TeamResult(
            task=task,
            rounds=rounds,
            stopped_reason=stopped,
            messages=self.bus.history(),
            results=results,
            histories=histories,
            metrics=metrics,
        )
