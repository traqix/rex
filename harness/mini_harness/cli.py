"""Interface de terminal do harness."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .agent import (
    SOFT_STOPS,
    Agent,
    STOP_LLM_ERROR,
    STOP_MAX_TURNS,
    build_system_prompt,
)
from .chatinput import describe_message, read_message
from .config import Config, ConfigError, HARNESS_DIR
from .llm import LLM, OpenRouterLLM
from .shell import Shell
from .toolview import tool_target, tool_text
from .tools import ToolBox
from .workspace import Workspace

LOG_DIR_NAME = ".mini-harness"
LOGGER_NAME = "mini-harness"

EXIT_COMMANDS = ("/exit", "/quit", "sair", "exit")


# ----------------------------------------------------------------------
# Argumentos
# ----------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent",
        description="Skynet: agente de programação no terminal.",
    )

    parser.add_argument(
        "--version", action="version", version=f"mini-harness {__version__}"
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--auto",
        action="store_true",
        help="Autoriza automaticamente comandos comuns.",
    )
    mode.add_argument(
        "--ask",
        action="store_true",
        help="Pede autorização para cada comando (padrão).",
    )

    parser.add_argument(
        "--workspace",
        default=None,
        help="Diretório de trabalho do agente (padrão: diretório atual).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Modelo OpenRouter (padrão: variável MODEL ou o padrão interno).",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help=(
            "Máximo de iterações por mensagem; 0 = sem limite "
            "(padrão: sem limite, ou HARNESS_MAX_TURNS do .env)."
        ),
    )

    return parser


# ----------------------------------------------------------------------
# Logging
# ----------------------------------------------------------------------

def setup_logging(
    workspace: Path,
    *,
    level: int = logging.INFO,
    logger_name: str = LOGGER_NAME,
) -> Path:
    """Configura log em arquivo rotativo + console. Devolve o caminho do log."""
    log_dir = Path(workspace) / LOG_DIR_NAME / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "agent.log"

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.DEBUG)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(level)

    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False

    return log_path


# ----------------------------------------------------------------------
# Autorização de comandos
# ----------------------------------------------------------------------

def make_approver(
    auto: bool,
    *,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> Callable[[str, bool], bool]:
    """Cria o aprovador usado pelo `Shell`.

    `auto` libera comandos comuns, mas nunca os classificados como
    perigosos: nesses casos sempre pergunta.
    """

    def approve(command: str, dangerous: bool) -> bool:
        out("\n" + "=" * 55)
        out(" COMANDO SOLICITADO")
        out("=" * 55)
        out(command)
        out("=" * 55)

        if dangerous:
            out("ATENÇÃO: comando classificado como perigoso.")

        if auto and not dangerous:
            out("[AUTO] Autorizado automaticamente.")
            return True

        answer = ask("Executar? [s/N]: ").strip().lower()
        return answer in ("s", "sim", "y", "yes")

    return approve


# ----------------------------------------------------------------------
# Montagem do agente
# ----------------------------------------------------------------------

def build_agent(
    config: Config,
    *,
    llm: Optional[LLM] = None,
    approver: Optional[Callable[[str, bool], bool]] = None,
    out: Callable[[str], None] = print,
    logger: Optional[logging.Logger] = None,
) -> Agent:
    """Monta workspace, shell, toolbox e agente a partir da configuração."""
    workspace = Workspace(
        config.workspace,
        max_read_bytes=config.max_read_bytes,
        max_write_bytes=config.max_write_bytes,
        max_result_chars=config.max_tool_chars,
    )

    shell = Shell(
        workspace,
        timeout=config.command_timeout,
        authorize=approver,
    )

    toolbox = ToolBox(
        workspace, shell, context_outline=config.context_outline
    )

    if llm is None:
        llm = OpenRouterLLM(
            api_key=config.api_key,
            model=config.model,
            base_url=config.base_url,
            timeout=config.timeout,
            max_retries=config.max_retries,
            provider_error_retries=config.provider_error_retries,
            provider_error_wait=config.provider_error_wait,
            rate_limit_wait=config.rate_limit_wait,
            rate_limit_retries=config.rate_limit_retries,
        )

    def on_assistant(content: str) -> None:
        out("\n" + content)

    def on_tool_result(name: str, result: str) -> None:
        if logger:
            logger.info("TOOL RESULT: %s", name)
            logger.debug("TOOL OUTPUT: %s", result)

    def on_tool_skip(name: str, arguments: dict, kind: str) -> None:
        # Chamada barrada pela trava de loop: mostra a linha no terminal
        # ("repetido: lendo agent.py:520-559") em vez de deixar o loop mudo.
        alvo = tool_target(name, arguments)
        out(f"  · {kind}: {tool_text(name, alvo)}".rstrip())

        if logger:
            logger.info("TOOL BLOQUEADO (%s): %s %s", kind, name, alvo)

    def on_error(error: Exception) -> None:
        if logger:
            logger.error("LLM ERROR: %s", error)

    return Agent(
        llm,
        toolbox,
        build_system_prompt(config.workspace),
        max_turns=config.max_turns,
        max_turn_tokens=config.max_turn_tokens,
        max_model_calls=config.max_model_calls,
        turn_ceiling=config.turn_ceiling,
        max_tokens=config.max_tokens,
        max_tool_chars=config.max_tool_chars,
        tool_keep_full=config.tool_keep_full,
        context_budget=config.context_budget,
        read_marathon_limit=config.read_marathon_limit,
        stagnation_limit=config.stagnation_limit,
        context_builder=toolbox.build_context,
        on_assistant=on_assistant,
        on_tool_result=on_tool_result,
        on_tool_skip=on_tool_skip,
        on_error=on_error,
    )


# ----------------------------------------------------------------------
# Terminal
# ----------------------------------------------------------------------

def repl(
    agent: Agent,
    *,
    model: str,
    workspace: Path,
    auto: bool,
    log_path: Path | None = None,
    read: Callable[[str], str] = input,
    has_pending: Optional[Callable[[], bool]] = None,
    out: Callable[[str], None] = print,
) -> int:
    """Loop de conversa com o usuário. Devolve o código de saída."""
    out("\n" + "=" * 60)
    out(" MINI HARNESS")
    out("=" * 60)
    out(f"Modelo: {model}")
    out(f"Workspace: {workspace}")
    out(f"Modo: {'AUTO' if auto else 'CONFIRMAÇÃO'}")
    if log_path:
        out(f"Log: {log_path}")
    out("=" * 60)
    out("")
    out("Comandos locais:")
    out("  /exit  - sair")
    out("  /clear - limpar histórico")
    out("  /logs  - mostrar caminho do log")
    out("  /help  - mostrar esta ajuda")
    out("")
    out("Entrada: cole várias linhas (vira uma mensagem só); bloco com \"\"\"…\"\"\";")
    out("continuação com \\ no fim da linha; Ctrl+C cancela a linha; /exit sai.")

    while True:
        try:
            entry = read_message(
                "\nVocê > ",
                read=read,
                has_pending=has_pending,
                out=out,
            )
        except EOFError:
            out("\nSkynet encerrado.")
            return 0
        except KeyboardInterrupt:
            out("\n(Ctrl+C cancela a linha; use /exit ou Ctrl+Z para sair)")
            continue

        text = (entry or "").strip()

        if not text:
            continue

        multilinha = "\n" in text

        if multilinha:
            out(f"  · {describe_message(text)}")

        command = "" if multilinha else text.lower()

        if command in EXIT_COMMANDS:
            out("Skynet encerrado.")
            return 0

        if command == "/clear":
            agent.reset()
            out("Histórico limpo.")
            continue

        if command == "/logs":
            out(str(log_path) if log_path else "Log não configurado.")
            continue

        if command == "/help":
            out("Comandos locais: /exit, /clear, /logs, /help")
            continue

        result = agent.run(text)

        if result.metrics:
            out(
                f"  [harness] LLM {result.metrics.get('llm_calls', 0)} chamadas; "
                f"leituras {result.metrics.get('read_requests', 0)}; "
                f"linhas novas {result.metrics.get('read_lines_unique', 0)}, "
                f"sobrepostas {result.metrics.get('read_lines_overlap', 0)}; "
                f"contexto inicial {result.metrics.get('context_chars', 0)} chars"
            )
            # O mesmo resumo na linha do log: sem ele não dá para distinguir
            # "tarefa longa" de laço (voltas repetidas, revivências de cache,
            # chamadas barradas) olhando o histórico depois.
            logger = logging.getLogger(LOGGER_NAME)
            logger.info(
                "TURNO ok | voltas=%s parada=%s | tokens=%s | metrics=%s",
                result.turns,
                result.stopped_reason,
                result.usage.get("total_tokens", 0),
                result.metrics,
            )

        if result.stopped_reason == STOP_MAX_TURNS:
            out(
                "\nLimite de iterações atingido "
                "(use --max-turns 0 para rodar sem limite)."
            )
        elif result.stopped_reason == STOP_LLM_ERROR:
            out("\n" + result.final_message)
        elif result.stopped_reason in SOFT_STOPS:
            # só-leitura / estagnado / prazo: a resposta já explica a parada
            out("\n" + result.final_message)


def configure_console() -> None:
    """Ajusta o console do Windows para UTF-8 (acentuação correta).

    Sem isso, textos com acento saem com caracteres trocados quando o
    console usa a página de código legada (cp850/cp1252).
    """
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:  # console sem janela, permissões etc.
            pass

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is None:
            continue

        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada: lê argumentos, monta tudo e abre o terminal."""
    configure_console()
    args = build_parser().parse_args(argv)

    workspace = (
        Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()
    )

    try:
        config = Config.load(
            workspace=workspace,
            env_file=Path(workspace) / ".env"
            if args.workspace
            else HARNESS_DIR / ".env",
        )
    except ConfigError as exc:
        print(f"ERRO: {exc}")
        return 1

    if args.max_turns is not None:
        # 0 (ou negativo) = sem limite; precisa de replace porque
        # with_overrides ignora None.
        config = replace(
            config, max_turns=args.max_turns if args.max_turns > 0 else None
        )

    # --auto liga; --ask desliga mesmo que o .env ligue (HARNESS_AUTO_APPROVE).
    auto_mode = args.auto or (config.auto_approve and not args.ask)

    config = config.with_overrides(
        model=args.model,
        auto_approve=auto_mode,
    )

    log_path = setup_logging(workspace)
    logger = logging.getLogger(LOGGER_NAME)
    logger.info("SESSION START | modelo=%s | workspace=%s", config.model, workspace)

    approver = make_approver(auto_mode)

    try:
        agent = build_agent(config, approver=approver, logger=logger)
    except Exception as exc:
        logger.exception("FALHA AO MONTAR O AGENTE")
        print(f"ERRO: {exc}")
        return 1

    code = repl(
        agent,
        model=config.model,
        workspace=workspace,
        auto=auto_mode,
        log_path=log_path,
    )

    logger.info("SESSION END | code=%s", code)
    return code
