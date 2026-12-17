"""Conversation job runner used inside the worker subprocess."""


from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..agent import SOFT_STOPS, Agent, build_system_prompt
from ..bus import Channel
from ..codeindex import ProjectIndex
from ..config import Config
from ..readmap import digest_text, merge as merge_read_maps
from ..llm import OpenRouterLLM
from ..shell import Shell
from ..team import AgentSpec, Team, trim_history
from ..tools import ToolBox
from ..workspace import Workspace
from .protocol import (
    MSG_RESULT,
)

from .progress import Progress
from .worker_support import FakeLLM, PluginError, load_plugin, policy, turn_deadline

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
        self.symbol_index = ProjectIndex(self.workspace_root)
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

    # ------------------------------------------------------------------
    # Equipe (multi-agente + canal)
    # ------------------------------------------------------------------

    def team_specs(self) -> tuple[AgentSpec, ...] | None:
        """Lê `TEAM` do plugin. None = atendimento por um agente só."""
        raw = getattr(self.plugin, "TEAM", None)

        if not raw:
            return None

        specs: list[AgentSpec] = []

        for item in raw:
            if isinstance(item, AgentSpec):
                specs.append(item)
            elif isinstance(item, dict):
                specs.append(AgentSpec(**item))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                specs.append(
                    AgentSpec(
                        name=str(item[0]),
                        role=str(item[1]),
                        instructions=str(item[2]) if len(item) > 2 else "",
                    )
                )
            else:
                raise PluginError(
                    f"Entrada inválida em TEAM: {item!r} "
                    "(use AgentSpec, dict ou (nome, papel[, instruções]))"
                )

        return tuple(specs)

    def _team_llm(self, spec: AgentSpec, model: str | None = None):
        builder = getattr(self.plugin, "build_team_llm", None)

        if callable(builder):
            config = self.config.with_overrides(model=model) if model else self.config
            return builder(config, spec)

        return self._llm_for(model)

    def _llm_for(self, model: str | None):
        """LLM do job: reaproveita o do worker se o modelo não mudou."""
        if self.fake_llm or not model:
            return self.llm

        if model == getattr(self.llm, "model", None):
            return self.llm

        builder = getattr(self.plugin, "build_llm", None)

        if callable(builder):
            return builder(self.config.with_overrides(model=model))

        return OpenRouterLLM(
            api_key=self.config.api_key,
            model=model,
            base_url=self.config.base_url,
            timeout=self.config.timeout,
            max_retries=self.config.max_retries,
        )

    @staticmethod
    @staticmethod
    def _error_text(result: Any) -> str:
        """Erro útil para o cliente: motivo + causa (não só o código)."""
        text = str(getattr(result, "stopped_reason", "erro"))

        final_message = getattr(result, "final_message", "") or ""
        if final_message:
            text = f"{text}: {final_message}"

        return text[:2000]

    def max_rounds(self) -> int | None:
        """`MAX_ROUNDS` do plugin. Ausente, None ou <= 0 = sem limite."""
        raw = getattr(self.plugin, "MAX_ROUNDS", None)

        if raw is None or raw == "":
            return None

        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise PluginError(f"MAX_ROUNDS inválido no plugin: {raw!r}") from None

        return value if value > 0 else None

    def _handle_team(
        self,
        job: dict[str, Any],
        specs: tuple[AgentSpec, ...],
        progress: Progress | None = None,
    ) -> dict[str, Any]:
        options = job.get("options") or {}
        auto = bool(options.get("auto", False))
        allow_dangerous = bool(options.get("allow_dangerous", False))
        model = (options.get("model") or "").strip() or None
        events: list[dict[str, Any]] = []
        progress = progress or Progress()

        def on_tool_result(who: str, tool: str, result: str) -> None:
            events.append(
                {
                    "type": "tool",
                    "agent": who,
                    "name": tool,
                    "result": str(result)[:1000],
                }
            )

        # Canal persistente: o serviço guarda o estado e o devolve a cada job.
        channel_state = job.get("channel_state")
        channel = (
            Channel.from_state(channel_state)
            if channel_state
            else Channel([spec.name for spec in specs])
        )

        approve, deny_message = policy(auto, allow_dangerous)

        team = Team(
            specs,
            workspace=self.workspace_root,
            llm_factory=lambda spec: self._team_llm(spec, model),
            approver=approve,
            deny_message=deny_message,
            max_rounds=self.max_rounds(),
            agent_max_turns=self.config.max_turns,
            read_marathon_limit=self.config.read_marathon_limit,
            stagnation_limit=self.config.stagnation_limit,
            context_outline=self.config.context_outline,
            max_turn_tokens=self.config.max_turn_tokens,
            max_model_calls=self.config.max_model_calls,
            max_tokens=self.config.max_tokens,
            max_tool_chars=self.config.max_tool_chars,
            tool_keep_full=self.config.tool_keep_full,
            context_budget=self.config.context_budget,
            deadline=turn_deadline(self.config.turn_timeout),
            on_tool_result=on_tool_result,
            bus=channel,
            histories=job.get("histories") or {},
            history_limit=self.config.history_limit,
            on_progress=progress,
            symbol_index=self.symbol_index,
        )

        previous_last_id = channel.last_id

        result = team.run(job.get("message") or "")

        # Eventos = só o que é novo neste turno. O transcript completo do
        # canal fica em `channel_state` (visível em GET /sessions/{id}/channel).
        events.extend(
            message.as_event()
            for message in result.messages
            if message.id > previous_last_id
        )

        reply_lines = [
            f"[{name}] {run_result.final_message}"
            for name, run_result in result.results.items()
            if run_result.final_message
        ]
        reply = "\n".join(reply_lines) or "(sem resposta dos agentes)"

        # Parar em max_rounds é fim normal do limite, não falha de turno:
        # a conversa já rendeu respostas e deve aparecer no chat/histórico.
        ok = result.completed or bool(reply_lines)

        usage: dict[str, int] = {}
        for run_result in result.results.values():
            for key, value in (run_result.usage or {}).items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value

        error_text = None
        if not ok:
            error_text = f"{result.stopped_reason}: {reply[:500] or 'sem respostas dos agentes'}"

        return {
            "type": MSG_RESULT,
            "id": job.get("id"),
            "ok": ok,
            "reply": (
                f"(equipe: rodadas={result.rounds}, "
                f"parada={result.stopped_reason})\n{reply}"
            ),
            "events": events,
            "stopped_reason": result.stopped_reason,
            "channel_state": channel.to_state(),
            "histories": result.histories,
            "read_map": merge_read_maps(
                job.get("read_map") or {},
                *(run.read_map for run in result.results.values()),
            ),
            "usage": usage,
            "metrics": result.metrics,
            "error": error_text,
            "worker_pid": os.getpid(),
        }

    def handle(
        self, job: dict[str, Any], progress: Progress | None = None
    ) -> dict[str, Any]:
        progress = progress or Progress()
        specs = self.team_specs()

        if specs:
            return self._handle_team(job, specs, progress)

        options = job.get("options") or {}
        auto = bool(options.get("auto", False))
        allow_dangerous = bool(options.get("allow_dangerous", False))
        model = (options.get("model") or "").strip() or None
        events: list[dict[str, Any]] = []

        workspace = Workspace(
            self.workspace_root,
            max_read_bytes=self.config.max_read_bytes,
            max_write_bytes=self.config.max_write_bytes,
            max_result_chars=self.config.max_tool_chars,
        )

        # No serviço não há terminal para perguntar: comandos comuns passam
        # com `auto`; perigosos só com `allow_dangerous` explícito.
        approve, deny_message = policy(auto, allow_dangerous)
        shell = Shell(
            workspace,
            timeout=self.config.command_timeout,
            authorize=approve,
            deny_message=deny_message,
        )

        toolbox = ToolBox(
            workspace,
            shell,
            allowed=self.allowed_tools(),
            symbol_index=self.symbol_index,
            context_outline=self.config.context_outline,
        )

        def on_tool_result(name: str, result: str) -> None:
            progress.tool_done(name, result)
            events.append(
                {
                    "type": "tool",
                    "name": name,
                    "result": str(result)[:2000],
                }
            )

        # `read_map` = o que a sessão já leu em turnos anteriores. O histórico
        # do chat só guarda user/assistant (os `role: tool` são cortados por
        # `trim_history`), então sem isto o modelo relê tudo do zero.
        read_map_anterior = job.get("read_map") or {}
        digest = digest_text(read_map_anterior)

        def context_with_digest(query: str):
            pack = toolbox.build_context(query)

            if not digest:
                return pack

            texto = (pack.text + "\n\n" + digest) if pack.text else digest
            return replace(pack, text=texto, chars=len(texto))

        agent = Agent(
            self._llm_for(model),
            toolbox,
            self.system_prompt(),
            max_turns=self.config.max_turns,
            read_marathon_limit=self.config.read_marathon_limit,
            stagnation_limit=self.config.stagnation_limit,
            max_turn_tokens=self.config.max_turn_tokens,
            max_model_calls=self.config.max_model_calls,
            max_tokens=self.config.max_tokens,
            max_tool_chars=self.config.max_tool_chars,
            tool_keep_full=self.config.tool_keep_full,
            context_budget=self.config.context_budget,
            deadline=turn_deadline(self.config.turn_timeout),
            context_builder=context_with_digest,
            on_tool_result=on_tool_result,
            on_iteration=progress.iteration,
            on_tool_call=progress.tool_start,
            on_tool_skip=progress.tool_blocked,
        )

        # O modelo vê só as últimas `history_limit` mensagens do chat; o
        # histórico completo continua guardado no serviço (GET /sessions).
        for item in trim_history(
            job.get("history") or [], self.config.history_limit
        ):
            agent.messages.append(dict(item))

        result = agent.run(job.get("message") or "")

        # Parada "macias" (só-leitura, estagnado, prazo do turno) não são falha:
        # o turno termina com uma resposta explicando o motivo.
        ok = result.completed or result.stopped_reason in SOFT_STOPS

        return {
            "type": MSG_RESULT,
            "id": job.get("id"),
            "ok": ok,
            "reply": result.final_message,
            "events": events,
            "usage": result.usage,
            "metrics": result.metrics,
            "stopped_reason": result.stopped_reason,
            "error": None if ok else self._error_text(result),
            "read_map": merge_read_maps(read_map_anterior, result.read_map),
            "worker_pid": os.getpid(),
        }
