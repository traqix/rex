"""Interactive client commands, parser, and terminal loop."""


from __future__ import annotations

import argparse
from typing import Callable, Optional

from . import __version__
from .chatinput import describe_message, read_message
from .cli import EXIT_COMMANDS, configure_console

from .client_api import DEFAULT_URL, ServiceClient, ServiceError
from .client_progress import ProgressPrinter, _describe_worker, git_summary

HELP_TEXT = (
    "Comandos locais:\n"
    "  /exit            - sair\n"
    "  /status          - estado do serviço, do worker e do turno em andamento\n"
    "  /reload [wait]   - hot reload do worker (wait = segundos esperando turno)\n"
    "  /new             - nova sessão (o histórico/canal antigos ficam na anterior)\n"
    "  /auto [on|off]   - liberar comandos comuns neste chat\n"
    "  /danger [on|off] - com /auto, liberar também comandos perigosos\n"
    "  /model [nome]    - trocar o modelo dos próximos turnos (off = usar o do serviço)\n"
    "  /cancel          - cancelar o turno em andamento\n"
    "  /history         - mostrar histórico da sessão\n"
    "  /channel         - mostrar o canal da equipe (mensagens entre agentes)\n"
    "  /clear           - limpar histórico, canal e memória dos agentes\n"
    "  /help            - esta ajuda\n"
    "\n"
    "Entrada:\n"
    "  · Cole várias linhas de uma vez: viram UMA mensagem só.\n"
    "  · Bloco controlado: comece com \"\"\" (ou ''' ou ```) e feche com a mesma cerca.\n"
    "  · Continuação: termine a linha com \\ para digitar a próxima.\n"
    "  · Comandos (/...) só valem quando a mensagem tem uma linha só.\n"
    "  · Ctrl+C com a linha vazia cancela a digitação; /exit (ou Ctrl+Z) sai."
)

def _toggle(current: bool, argument: str) -> bool:
    argument = argument.strip().lower()

    if argument in ("on", "1", "true", "ligar", "sim"):
        return True
    if argument in ("off", "0", "false", "desligar", "nao", "não"):
        return False

    return not current

def chat_repl(
    client: ServiceClient,
    *,
    auto: Optional[bool] = None,
    allow_dangerous: bool = False,
    model: Optional[str] = None,
    progress_interval: float = 2.5,
    read: Callable[[str], str] = input,
    has_pending: Optional[Callable[[], bool]] = None,
    out: Callable[[str], None] = print,
) -> int:
    """Chat no terminal. Devolve o código de saída.

    `auto=None` herda o padrão do serviço (`HARNESS_AUTO_APPROVE`), que o
    cliente lê em `/status`; `/auto on|off` no prompt sempre manda.
    """
    try:
        session_id = client.create_session()
    except ServiceError as exc:
        out(f"ERRO: não consegui falar com o serviço em {client.url}: {exc}")
        out("Dica: inicie o serviço com 'python service.py' noutro terminal.")
        return 1

    danger_enabled = bool(allow_dangerous)
    model_override = (model or "").strip() or None

    out("\n" + "=" * 60)
    out(" MINI HARNESS — chat (serviço em background)")
    out("=" * 60)
    out(f"Serviço: {client.url}")
    out(f"Sessão: {session_id}")

    try:
        status = client.status()
    except Exception:  # status é só cortesia no banner
        status = {}

    workspace = status.get("workspace") if isinstance(status, dict) else None

    if workspace:
        resumo = git_summary(workspace)
        out(f"Workspace: {workspace}" + (f" (git: {resumo})" if resumo else ""))

    servico_auto = bool(status.get("auto_approve")) if isinstance(status, dict) else False
    auto_enabled = auto if auto is not None else servico_auto

    origem = ""
    if auto is None and servico_auto:
        origem = " (padrão do serviço: HARNESS_AUTO_APPROVE)"

    out(f"Modo: {'AUTO' if auto_enabled else 'CONFIRMAÇÃO (comandos bloqueados)'}{origem}")
    out(f"Perigosos: {'liberados (/danger)' if danger_enabled else 'bloqueados'}")
    if model_override:
        out(f"Modelo: {model_override} (override)")
    out("Durante o turno: Ctrl+C cancela o turno (o chat continua aberto).")
    out("=" * 60)
    out("")
    out(HELP_TEXT)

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

        command = text.lower()
        name, _, argument = text.partition(" ")
        name = "" if multilinha else name.lower()

        if command in EXIT_COMMANDS and not multilinha:
            out("Skynet encerrado.")
            return 0

        if name == "/help":
            out(HELP_TEXT)
            continue

        if name == "/auto":
            auto_enabled = _toggle(auto_enabled, argument)
            out(f"Modo auto: {'ON' if auto_enabled else 'OFF'}")
            continue

        if name == "/danger":
            danger_enabled = _toggle(danger_enabled, argument)
            out(
                f"Comandos perigosos: {'LIBERADOS (cuidado)' if danger_enabled else 'bloqueados'}"
            )
            continue

        if name == "/model":
            model_override = (argument or "").strip() or None

            if model_override and model_override.lower() in ("off", "padrao", "padrão"):
                model_override = None

            out(
                f"Modelo dos próximos turnos: {model_override or 'padrão do serviço'}"
            )
            continue

        try:
            if name == "/status":
                out(_describe_worker(client.status()))
                continue

            if name == "/reload":
                wait = 0.0

                try:
                    wait = float(argument) if argument.strip() else 0.0
                except ValueError:
                    wait = 0.0

                result = client.reload(wait)

                if result.get("reloaded"):
                    out(
                        f"reload: novo worker pid={result.get('pid')} "
                        f"em {result.get('duration')}s"
                    )
                else:
                    out(f"reload recusado: {result.get('detail') or result}")

                continue

            if name == "/new":
                session_id = client.create_session()
                out(f"Nova sessão: {session_id}")
                continue

            if name == "/cancel":
                cancelled = client.cancel(session_id)
                out(
                    "Cancelamento enviado."
                    if cancelled
                    else "Nenhum turno em andamento."
                )
                continue

            if name == "/history":
                history = client.history(session_id)

                if not history:
                    out("(histórico vazio)")
                else:
                    for item in history:
                        out(f"{item['role']}: {item['content']}")

                continue

            if name == "/channel":
                canal = client.channel(session_id)
                mensagens = canal.get("messages") or []

                if not mensagens:
                    out("(canal vazio)")
                else:
                    for item in mensagens:
                        para = ", ".join(item.get("recipients") or [])
                        out(
                            f"#{item.get('id')} {item.get('sender')} -> {para}: "
                            f"{item.get('content')}"
                        )

                continue

            if name == "/clear":
                client.clear_history(session_id)
                out("Histórico limpo (chat, canal e memória dos agentes).")
                continue

            printer = ProgressPrinter(client, session_id, out)

            try:
                result = client.send(
                    session_id,
                    text,
                    auto=auto_enabled,
                    allow_dangerous=danger_enabled,
                    model=model_override,
                    progress=(
                        printer.tick if progress_interval > 0 else None
                    ),
                )

                printer.flush()
            except KeyboardInterrupt:
                cancelled = client.cancel(session_id)
                out(
                    "\nTurno cancelado."
                    if cancelled
                    else "\nEspera interrompida (nenhum turno no serviço)."
                )
                continue

            for event in result.get("events") or []:
                kind = event.get("type")

                if kind == "channel":
                    para = ", ".join(event.get("recipients") or [])
                    out(
                        f"  ↳ canal: {event.get('sender')} -> {para}: "
                        f"{event.get('content')}"
                    )
                else:
                    agente = event.get("agent")
                    prefixo = f"{agente} · " if agente else ""
                    out(
                        f"  · ferramenta {prefixo}{event.get('name')}: "
                        f"{str(event.get('result'))[:200]}"
                    )

            usage = result.get("usage") or {}

            if usage.get("total_tokens"):
                cache = usage.get("cached_tokens")
                prompt = usage.get("prompt_tokens", 0) or 0
                detalhe_cache = f", cache {cache}" if cache else ""

                if cache and prompt:
                    detalhe_cache += f" ({round(100 * cache / prompt)}%)"

                out(
                    f"  · uso: {usage.get('total_tokens')} tokens "
                    f"(prompt {prompt}{detalhe_cache}"
                    f" / completion {usage.get('completion_tokens', 0)})"
                )

            metrics = result.get("metrics") or {}
            if metrics:
                out(
                    f"  [harness] LLM {metrics.get('llm_calls', 0)} chamadas; "
                    f"ferramentas {metrics.get('tool_calls', 0)} pedidas/"
                    f"{metrics.get('tool_executions', 0)} executadas; "
                    f"leituras {metrics.get('read_requests', 0)}; "
                    f"linhas pedidas {metrics.get('read_lines_requested', 0)}, "
                    f"linhas novas {metrics.get('read_lines_unique', 0)}, "
                    f"sobrepostas {metrics.get('read_lines_overlap', 0)}; "
                    f"contexto inicial {metrics.get('context_chars', 0)} chars "
                    f"({metrics.get('context_symbols', 0)} s\u00edmbolos, "
                    f"{metrics.get('context_files', 0)} arquivos)"
                )

            reply = str(result.get("reply") or "")

            if reply.strip():
                out("\n" + reply)
            else:
                # Resposta vazia sem motivo na tela parecia travamento do
                # harness: agora o turno diz COMO terminou (`stopped_reason`).
                motivo = str(result.get("stopped_reason") or "desconhecido")
                out(f"\n(resposta vazia) [turno terminou como {motivo}]")

        except ServiceError as exc:
            out(f"\nERRO: {exc}")

        except KeyboardInterrupt:
            out("\nInterrompido.")
            return 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="client",
        description="Chat do Skynet (cliente do serviço em background).",
    )
    parser.add_argument(
        "--version", action="version", version=f"mini-harness {__version__}"
    )
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument(
        "--auto",
        action="store_true",
        help=(
            "Deixa o serviço executar comandos comuns. Sem esta opção vale o "
            "padrão do serviço (HARNESS_AUTO_APPROVE)."
        ),
    )
    parser.add_argument(
        "--danger",
        action="store_true",
        help="Com --auto, libera também comandos perigosos (use com cuidado).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Modelo para os turnos (padrão: o do serviço).",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=120.0,
        help="Segundos que o cliente espera o serviço responder (padrão: 120).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=0.0,
        help=(
            "Segundos máximos de espera por um turno (padrão: 0 = sem prazo; "
            "Ctrl+C cancela no serviço). Com prazo, se estourar o cliente "
            "procura a resposta no histórico antes de desistir."
        ),
    )
    return parser

def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)

    client = ServiceClient(
        args.url, max_wait=args.wait, request_timeout=args.timeout
    )
    return chat_repl(
        client,
        # Sem --auto o modo vem do serviço (HARNESS_AUTO_APPROVE); /auto on|off
        # no prompt continua mandando.
        auto=True if args.auto else None,
        allow_dangerous=args.danger,
        model=args.model,
    )
