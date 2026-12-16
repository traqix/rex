"""Cliente de chat do serviço: só conversa HTTP, não conhece o modelo.

O worker pode estar sendo trocado (hot reload) quando uma mensagem chega.
Por isso o cliente repete a requisição enquanto o serviço estiver
indisponível ou reiniciando — o chat continua aberto e a próxima resposta
já vem da versão nova.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

from .cli import EXIT_COMMANDS, configure_console

DEFAULT_URL = "http://127.0.0.1:8765"

# Códigos em que vale a pena tentar de novo (worker trocando, sobrecarga...).
# 502/409 ficam de fora: são respostas semânticas do serviço (turno falhou,
# reload recusado) e repetir só faria o cliente esperar à toa.
RETRY_STATUS = frozenset({425, 429, 503, 504})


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
        out: Callable[[str], None] = print,
    ) -> None:
        self.url = url.rstrip("/")
        self._transport = transport
        self.retry_delay = float(retry_delay)
        self.max_wait = float(max_wait)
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

    def create_session(self) -> str:
        return self._call("/sessions", {}, method="POST")["session_id"]

    def history(self, session_id: str) -> list[dict[str, str]]:
        return self._call(f"/sessions/{session_id}")["history"]

    def clear_history(self, session_id: str) -> None:
        self._call(f"/sessions/{session_id}/history", method="DELETE")

    def channel(self, session_id: str) -> dict[str, Any]:
        """Estado do canal da equipe (mensagens + cursores) da sessão."""
        return self._call(f"/sessions/{session_id}/channel")

    def reload(self) -> dict[str, Any]:
        return self._call("/reload", {}, method="POST")

    def send(
        self,
        session_id: str,
        message: str,
        *,
        auto: bool = False,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        return self._call(
            f"/sessions/{session_id}/messages",
            {"message": message, "auto": auto},
            timeout=timeout,
        )


# ----------------------------------------------------------------------
# Terminal
# ----------------------------------------------------------------------

def _describe_worker(status: dict[str, Any]) -> str:
    state = "ativo" if status.get("alive") else "PARADO"
    return (
        f"worker={state} pid={status.get('pid')} reloads={status.get('reloads')} "
        f"uptime={status.get('service_uptime')}s"
    )


def chat_repl(
    client: ServiceClient,
    *,
    auto: bool = False,
    read: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> int:
    """Chat no terminal. Devolve o código de saída."""
    try:
        session_id = client.create_session()
    except ServiceError as exc:
        out(f"ERRO: não consegui falar com o serviço em {client.url}: {exc}")
        out("Dica: inicie o serviço com 'python service.py' noutro terminal.")
        return 1

    out("\n" + "=" * 60)
    out(" MINI HARNESS — chat (serviço em background)")
    out("=" * 60)
    out(f"Serviço: {client.url}")
    out(f"Sessão: {session_id}")
    out(f"Modo: {'AUTO' if auto else 'CONFIRMAÇÃO (comandos bloqueados)'}")
    out("=" * 60)
    out("")
    out("Comandos locais:")
    out("  /exit    - sair")
    out("  /status  - estado do serviço e do worker")
    out("  /reload  - pedir hot reload do worker")
    out("  /history - mostrar histórico da sessão")
    out("  /channel - mostrar o canal da equipe (mensagens entre agentes)")
    out("  /clear   - limpar histórico, canal e memória dos agentes")
    out("  /help    - esta ajuda")

    while True:
        try:
            entry = read("\nVocê > ")
        except (EOFError, KeyboardInterrupt):
            out("\nMini Harness encerrado.")
            return 0

        text = (entry or "").strip()

        if not text:
            continue

        command = text.lower()

        if command in EXIT_COMMANDS:
            out("Mini Harness encerrado.")
            return 0

        if command == "/help":
            out(
                "Comandos locais: /exit, /status, /reload, /history, /channel, "
                "/clear, /help"
            )
            continue

        try:
            if command == "/status":
                out(_describe_worker(client.status()))
                continue

            if command == "/reload":
                result = client.reload()
                out(
                    f"reload: novo worker pid={result.get('pid')} "
                    f"em {result.get('duration')}s"
                )
                continue

            if command == "/history":
                history = client.history(session_id)

                if not history:
                    out("(histórico vazio)")
                else:
                    for item in history:
                        out(f"{item['role']}: {item['content']}")

                continue

            if command == "/channel":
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

            if command == "/clear":
                client.clear_history(session_id)
                out("Histórico limpo (chat, canal e memória dos agentes).")
                continue

            result = client.send(session_id, text, auto=auto)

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
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Deixa o serviço executar comandos comuns (perigosos seguem bloqueados).",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=120.0,
        help="Segundos que o cliente espera o serviço responder (padrão: 120).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)

    client = ServiceClient(args.url, max_wait=args.wait)
    return chat_repl(client, auto=args.auto)


if __name__ == "__main__":
    raise SystemExit(main())
