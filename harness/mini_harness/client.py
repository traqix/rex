"""Cliente de chat do serviço: só conversa HTTP, não conhece o modelo.

O worker pode estar sendo trocado (hot reload) quando uma mensagem chega.
Por isso o cliente repete a requisição enquanto o serviço estiver
indisponível ou reiniciando — o chat continua aberto e a próxima resposta
já vem da versão nova.

O turno em si roda numa thread: enquanto ele roda o terminal mostra o que o
agente está fazendo ("leu shell.py", "escreveu nota.txt", "pensando
(iteração 4)") e Ctrl+C cancela o turno no serviço.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .chatinput import describe_message, read_message
from .cli import EXIT_COMMANDS, configure_console

DEFAULT_URL = "http://127.0.0.1:8765"

# Códigos em que vale a pena tentar de novo (worker trocando, sobrecarga...).
# 502/504/409 ficam de fora: são respostas semânticas do serviço (turno
# falhou, tempo esgotado, reload recusado) e repetir só faria o cliente
# esperar à toa — no caso de 504, poderia até reexecutar o turno.
RETRY_STATUS = frozenset({425, 429, 503})


class ServiceError(RuntimeError):
    """Falha ao falar com o serviço."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def request_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    method: str | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """GET/POST JSON com urllib (sem dependências extras)."""
    data = None
    headers = {"Accept": "application/json"}

    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method=method or ("POST" if payload is not None else "GET"),
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ServiceError(
            f"HTTP {exc.code}: {detail[:300]}",
            status_code=exc.code,
            retryable=exc.code in RETRY_STATUS,
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        raise ServiceError(f"Serviço inacessível: {exc}", retryable=True) from None

    return json.loads(body) if body.strip() else {}


class ServiceClient:
    """Cliente HTTP do serviço, com espera/retry embutida."""

    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        transport: Callable[..., dict[str, Any]] = request_json,
        retry_delay: float = 0.5,
        max_wait: float = 120.0,
        request_timeout: float = 900.0,
        out: Callable[[str], None] = print,
    ) -> None:
        self.url = url.rstrip("/")
        self._transport = transport
        self.retry_delay = float(retry_delay)
        self.max_wait = float(max_wait)
        self.request_timeout = float(request_timeout)
        self._out = out

    def _call(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        method: str | None = None,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        deadline = time.time() + self.max_wait
        announced = False

        while True:
            try:
                return self._transport(
                    f"{self.url}{path}", payload, method=method, timeout=timeout
                )
            except ServiceError as exc:
                if not exc.retryable or time.time() >= deadline:
                    raise

                if not announced:
                    self._out(
                        f"[cliente] serviço ocupado/reiniciando ({exc}); aguardando..."
                    )
                    announced = True

                time.sleep(self.retry_delay)

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return self._call("/health")

    def status(self) -> dict[str, Any]:
        return self._call("/status")

    def progress_snapshot(self, timeout: float = 3.0) -> dict[str, Any]:
        """`/status` sem retry — para o heartbeat do chat nunca travar."""
        try:
            return self._transport(f"{self.url}/status", None, timeout=timeout) or {}
        except Exception:
            return {}

    def create_session(self) -> str:
        return self._call("/sessions", {}, method="POST")["session_id"]

    def history(self, session_id: str) -> list[dict[str, str]]:
        return self._call(f"/sessions/{session_id}")["history"]

    def clear_history(self, session_id: str) -> None:
        self._call(f"/sessions/{session_id}/history", method="DELETE")

    def channel(self, session_id: str) -> dict[str, Any]:
        """Estado do canal da equipe (mensagens + cursores) da sessão."""
        return self._call(f"/sessions/{session_id}/channel")

    def reload(self, wait: float = 0.0) -> dict[str, Any]:
        path = f"/reload?wait={wait}" if wait else "/reload"
        return self._call(path, {}, method="POST")

    def cancel(self, session_id: str) -> bool:
        """Pede o cancelamento do turno em andamento."""
        result = self._call(f"/sessions/{session_id}/cancel", {}, method="POST")
        return bool(result.get("cancelled"))

    def send(
        self,
        session_id: str,
        message: str,
        *,
        auto: bool = False,
        allow_dangerous: bool = False,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        progress: Optional[Callable[[float], None]] = None,
        poll_interval: float = 5.0,
    ) -> dict[str, Any]:
        """Envia a mensagem e devolve a resposta do turno.

        A requisição roda numa thread para o terminal continuar vivo:
        `progress(segundos)` é chamado a cada `poll_interval` enquanto
        espera. Ctrl+C interrompe a espera (o chamador deve pedir `cancel`).
        """
        payload: dict[str, Any] = {"message": message, "auto": auto}

        if allow_dangerous:
            payload["allow_dangerous"] = True
        if model:
            payload["model"] = model

        limit = self.request_timeout if timeout is None else float(timeout)
        outcome: dict[str, Any] = {}

        def run() -> None:
            try:
                outcome["result"] = self._call(
                    f"/sessions/{session_id}/messages", payload, timeout=limit
                )
            except BaseException as exc:  # devolve o erro para a thread principal
                outcome["error"] = exc

        thread = threading.Thread(target=run, name="harness-send", daemon=True)
        started = time.monotonic()
        thread.start()

        while thread.is_alive():
            thread.join(timeout=poll_interval if progress else 0.2)

            if progress and thread.is_alive():
                progress(time.monotonic() - started)

        if "error" in outcome:
            raise outcome["error"]

        return outcome["result"]


# ----------------------------------------------------------------------
# Terminal
# ----------------------------------------------------------------------

def _describe_worker(status: dict[str, Any]) -> str:
    state = "ativo" if status.get("alive") else "PARADO"
    text = (
        f"worker={state} pid={status.get('pid')} reloads={status.get('reloads')} "
        f"uptime={status.get('service_uptime')}s"
    )

    job = status.get("job")

    if job:
        text += f" | turno em andamento há {job.get('elapsed')}s"

        progress = job.get("progress") or {}
        if progress.get("text"):
            text += f" | {progress['text']}"

    return text


class ProgressPrinter:
    """Mostra o que o agente está FAZENDO, não um cronômetro solto.

    O turno é uma requisição HTTP só, então nada chega ao chat até o fim.
    A cada batida o cliente lê o `/status` (leitura rápida, não espera o
    turno) e imprime o que o worker informou:

      · lendo harness/mini_harness/shell.py
      · leu harness/mini_harness/shell.py (0.1s)
      · escreveu teste.txt (0.0s)

    Quando não há passo novo, repete a **atividade atual** (não "trabalhando
    há Ns"), e só a cada `quiet_interval` segundos — durante uma chamada
    longa ao modelo aparece `· pensando (iteração 4) — 10s`, que é o que
    mostra que o turno está vivo e onde ele está.
    """

    def __init__(
        self,
        client: "ServiceClient",
        session_id: str,
        out: Callable[[str], None],
        *,
        quiet_interval: float = 10.0,
    ) -> None:
        self.client = client
        self.session_id = session_id
        self.out = out
        self.seen = 0  # maior `seq` já impresso
        self.quiet_interval = float(quiet_interval)
        self.last_printed = 0.0  # segundos do turno na última linha impressa
        # Passos idênticos em sequência são agrupados antes de sair na tela
        # ("· executou comando X (4x)") em vez de virar 4 linhas repetidas.
        self._buffer_text = ""
        self._buffer_count = 0

    def _flush(self) -> None:
        if not self._buffer_text:
            return

        sufixo = f" ({self._buffer_count}x)" if self._buffer_count > 1 else ""
        self.out(f"  · {self._buffer_text}{sufixo}")
        self._buffer_text = ""
        self._buffer_count = 0

    def flush(self) -> None:
        """Imprime o que ficou pendente (chamado no fim do turno)."""
        self._flush()

    def _job(self) -> dict[str, Any]:
        # `progress_snapshot` não repete em caso de falha: o heartbeat nunca
        # pode travar o chat esperando o serviço voltar.
        leitor = getattr(self.client, "progress_snapshot", None)

        if callable(leitor):
            return (leitor() or {}).get("job") or {}

        return (self.client.status() or {}).get("job") or {}

    def tick(self, seconds: float) -> None:
        job: dict[str, Any] = {}

        try:
            job = self._job() or {}
        except Exception:  # heartbeat nunca derruba o chat
            job = {}

        if job.get("session") not in (None, self.session_id):
            job = {}

        printed = False

        for step in job.get("steps") or []:
            try:
                seq = int(step.get("seq") or 0)
            except (TypeError, ValueError):
                continue

            if seq <= self.seen:
                continue

            self.seen = seq
            texto = str(step.get("text") or "").strip()

            if not texto:
                continue

            agente = f"{step.get('agent')} · " if step.get("agent") else ""
            linha = f"{agente}{texto}"

            if linha == self._buffer_text:
                self._buffer_count += 1
            else:
                self._flush()
                self._buffer_text = linha
                self._buffer_count = 1

            printed = True

        if printed:
            # Passo novo já mostra que o agente está andando: não repete.
            self.last_printed = seconds
            return

        # Sem passo novo: repete a ATIVIDADE (não um cronômetro solto) e só
        # de tempos em tempos, para não inundar o chat.
        if seconds - self.last_printed < self.quiet_interval:
            return

        self._flush()
        self.last_printed = seconds
        atividade = str((job.get("progress") or {}).get("text") or "").strip()
        self.out(f"  · {atividade or 'aguardando o modelo'} — {seconds:.0f}s")


def git_summary(workspace: str | Path | None) -> str:
    """Resumo curto do git do workspace: 'main, limpo' / 'main, 2 alterados'.

    Devolve "" quando não é um repositório git ou o git não está disponível.
    Funciona também em repositório sem commits (usa symbolic-ref).
    """
    if not workspace:
        return ""

    def _git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )

    try:
        dentro = _git("rev-parse", "--is-inside-work-tree")

        if dentro.returncode != 0 or dentro.stdout.strip() != "true":
            return ""

        branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        nome = branch.stdout.strip() if branch.returncode == 0 else ""

        if not nome:
            simbolica = _git("symbolic-ref", "--short", "HEAD")
            nome = simbolica.stdout.strip() if simbolica.returncode == 0 else ""

        status = _git("status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return ""

    nome = nome or "?"
    alteracoes = len([l for l in (status.stdout or "").splitlines() if l.strip()])

    if alteracoes:
        return f"{nome}, {alteracoes} alteração(ões) não commitada(s)"

    return f"{nome}, limpo"


def _toggle(current: bool, argument: str) -> bool:
    argument = argument.strip().lower()

    if argument in ("on", "1", "true", "ligar", "sim"):
        return True
    if argument in ("off", "0", "false", "desligar", "nao", "não"):
        return False

    return not current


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
            out("\nMini Harness encerrado.")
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
            out("Mini Harness encerrado.")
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

            out("\n" + (result.get("reply") or "(resposta vazia)"))

        except ServiceError as exc:
            out(f"\nERRO: {exc}")

        except KeyboardInterrupt:
            out("\nInterrompido.")
            return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="client",
        description="Chat do Mini Harness (cliente do serviço em background).",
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
        default=900.0,
        help="Segundos máximos por turno antes de desistir (padrão: 900).",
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


if __name__ == "__main__":
    raise SystemExit(main())
