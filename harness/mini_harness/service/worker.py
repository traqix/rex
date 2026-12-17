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
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import IO, Any

from ..agent import SOFT_STOPS, Agent, brief, build_system_prompt, notice_kind
from ..bus import Channel
from ..codeindex import ProjectIndex
from ..config import Config
from ..llm import OpenRouterLLM
from ..shell import DENIED_AUTO_OFF, DENIED_DANGEROUS, Shell
from ..team import AgentSpec, Team, trim_history
from ..toolview import TOOL_VERB_DONE, TOOL_VERB_NOW, tool_target, tool_text
from ..tools import ToolBox
from ..workspace import Workspace
from .protocol import (
    MSG_BYE,
    MSG_ERROR,
    MSG_JOB,
    MSG_PING,
    MSG_PONG,
    MSG_PROGRESS,
    MSG_READY,
    MSG_RESULT,
    MSG_SHUTDOWN,
    ProtocolError,
    decode,
    encode,
)


class PluginError(RuntimeError):
    """Plugin ausente ou inválido."""


# Margem (segundos) antes do `turn_timeout` em que o agente fecha o turno
# sozinho. Sem isso o supervisor mata o worker (HTTP 504) e a resposta se
# perde — o agente terminando antes, o que ele já apurou é salvo.
TURN_MARGIN = 25.0


def turn_deadline(turn_timeout: float) -> float:
    """`time.monotonic()` em que o agente deve parar (folga para responder)."""
    return time.monotonic() + max(5.0, float(turn_timeout) - TURN_MARGIN)


def policy(auto: bool, allow_dangerous: bool):
    """Aprovador e explicação da negativa para turnos que vêm do serviço.

    No serviço não há terminal para perguntar: comandos comuns passam com
    `auto`; os perigosos só com `allow_dangerous` explícito, nunca sozinhos.
    A negativa devolve um texto acionável (o modelo precisa saber que basta
    pedir /auto on em vez de tentar de novo às cegas).
    """

    def approve(command: str, dangerous: bool) -> bool:
        return auto and (not dangerous or allow_dangerous)

    def deny_message(command: str, dangerous: bool) -> str:
        return DENIED_DANGEROUS if (auto and dangerous) else DENIED_AUTO_OFF

    return approve, deny_message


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


def setup_worker_logging(workspace: Path) -> logging.Logger:
    """Log do worker no MESMO arquivo do serviço — só arquivo, nunca console.

    O stdout do worker é o protocolo JSON-lines: um handler de console ali
    quebraria a conversa com o supervisor. Escrevendo no arquivo, o
    `ANDAMENTO ...` de cada passo do turno aparece em tempo real no
    `.mini-harness/logs/agent.log`, que é onde dá para acompanhar o que o
    agente está fazendo.
    """
    logger = logging.getLogger("harness.worker")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    log_dir = Path(workspace) / ".mini-harness" / "logs"

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            log_dir / "agent.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
    except OSError:  # sem log não impedir o trabalho
        logger.addHandler(logging.NullHandler())
        return logger

    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.setLevel(logging.DEBUG)
    logger.addHandler(handler)

    return logger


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
        first_line = last_user.splitlines()[0] if last_user else ""

        used_tool = any(m.get("role") == "tool" for m in messages[last_index:])

        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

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
                "usage": usage,
            }

        return {
            "role": "assistant",
            "content": f"echo: {first_line} | sys:{tag}",
            "usage": usage,
        }


# `TOOL_VERB_NOW` / `TOOL_VERB_DONE` / `tool_target` / `tool_text` vêm de
# `mini_harness.toolview` (importados no topo): o rótulo do passo — incluindo
# a faixa de linhas lida e o que um `batch` vai executar — é o mesmo no
# serviço e no CLI.


class Progress:
    """Andamento do turno: vai para o protocolo (o cliente mostra) e para o log.

    Sem isso o turno era uma caixa preta: o chat só mostrava "trabalhando há Ns"
    e o log ficava mudo entre `turno inicio` e `turno ok`.
    """

    def __init__(
        self,
        emit=None,
        *,
        logger=None,
        agent: str = "",
        counter: list[int] | None = None,
    ) -> None:
        self._emit = emit
        self._logger = logger
        self._agent = agent
        # Cronômetro por ferramenta: nome -> (início, alvo)
        self._started: dict[str, tuple[float, str]] = {}
        # Contador compartilhado entre os agentes da equipe (`seq` ordena).
        self._counter = counter if counter is not None else [0]

    def child(self, agent: str) -> "Progress":
        """Mesma saída, marcada com o nome do agente (equipe)."""
        return Progress(
            self._emit,
            logger=self._logger,
            agent=agent,
            counter=self._counter,
        )

    def send(
        self,
        stage: str,
        *,
        text: str | None = None,
        log: str | None = None,
        **info: Any,
    ) -> None:
        # `text` é a frase curta que aparece no chat; `log` é o detalhe maior
        # que vai para o arquivo de log.
        short = text or log or stage

        if self._emit is not None:
            self._counter[0] += 1
            payload: dict[str, Any] = {
                "type": MSG_PROGRESS,
                "stage": stage,
                "agent": self._agent,
                # `text` é o rótulo curto que o serviço mostra no /status.
                "text": short,
                "seq": self._counter[0],
            }
            payload.update(info)

            try:
                self._emit(payload)
            except Exception:  # progresso nunca derruba o turno
                pass

        if self._logger is not None:
            self._logger.info(
                "ANDAMENTO%s | %s",
                f" [{self._agent}]" if self._agent else "",
                log or short,
            )

    # -- ganchos usados pelo Agent/Team ---------------------------------

    def iteration(self, number: int) -> None:
        self.send(
            "llm",
            iteration=number,
            text=f"pensando (iteração {number})",
        )

    def tool_start(self, name: str, arguments: dict[str, Any] | None = None) -> None:
        target = tool_target(name, arguments)
        self._started[name] = (time.time(), target)
        self.send(
            "tool",
            name=name,
            target=target,
            text=tool_text(name, target),
            log=f"{name} inicio | alvo={target or '-'} | args={brief(arguments or {}, 120)}",
        )

    def tool_done(self, name: str, result: str) -> None:
        started, target = self._started.pop(name, (None, ""))

        if started is None or notice_kind(result):
            # Duas situações em que NÃO houve execução de verdade:
            # - `started is None`: a ferramenta não rodou (barrada pela trava
            #   de loop ou servida do cache) — quem relata é `tool_blocked`;
            # - `notice_kind`: o "resultado" é o aviso da trava.
            # Sem esta saída, o chat mostrava "leu X (0.0s)" (às vezes sem
            # nem o alvo) igualzinho a uma leitura real, e o loop ficava
            # invisível para quem estava olhando.
            return

        took = round(time.time() - started, 1)
        texto = tool_text(name, target, done=True, took=took)
        detail = brief(result, 120)
        self.send(
            "tool_done",
            name=name,
            target=target,
            detail=detail,
            took=took,
            text=texto,
            log=f"{texto} | resultado={detail}",
        )

    # Como cada tipo de barreira aparece no chat.
    KIND_LABEL: dict[str, str] = {
        "repetido": "repetido",
        "releitura": "releitura em círculo",
        "duplicado": "resultado duplicado",
        "cache": "do cache",
    }

    def tool_blocked(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        kind: str = "repetido",
    ) -> None:
        """A ferramenta NÃO rodou (hook `on_tool_skip` do Agent).

        Aparece no chat como `repetido: lendo agent.py:520-559` — é o sinal de
        que o modelo está tentando fazer de novo o que já fez, que é o
        sintoma dos loops de iteração.
        """
        target = tool_target(name, arguments)
        rotulo = self.KIND_LABEL.get(kind, kind)
        texto = f"{rotulo}: {tool_text(name, target)}".strip()

        self.send(
            "tool_blocked",
            name=name,
            target=target,
            kind=kind,
            text=texto,
            log=(
                f"{name} NAO EXECUTOU ({kind}) | alvo={target or '-'} | "
                f"args={brief(arguments or {}, 120)}"
            ),
        )

    def round_start(self, agent: str, round_no: int) -> None:
        self.child(agent).send(
            "round",
            round=round_no,
            log=f"entra na rodada {round_no}",
        )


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

        agent = Agent(
            self._llm_for(model),
            toolbox,
            self.system_prompt(),
            max_turns=self.config.max_turns,
            max_turn_tokens=self.config.max_turn_tokens,
            max_model_calls=self.config.max_model_calls,
            max_tokens=self.config.max_tokens,
            max_tool_chars=self.config.max_tool_chars,
            tool_keep_full=self.config.tool_keep_full,
            context_budget=self.config.context_budget,
            deadline=turn_deadline(self.config.turn_timeout),
            context_builder=toolbox.build_context,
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
            "worker_pid": os.getpid(),
        }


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
