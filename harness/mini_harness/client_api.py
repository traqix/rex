"""HTTP service client and session operations."""


from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional


RETRY_STATUS = frozenset({425, 429, 503})

DEFAULT_URL = "http://127.0.0.1:8765"

class ServiceError(RuntimeError):
    """Falha ao falar com o serviço."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        # `True` quando o serviço ACEITOU a conexão e só não respondeu no prazo
        # (turno longo em andamento) — diferente de "serviço fora do ar".
        self.timed_out = timed_out

def _is_timeout(exc: BaseException) -> bool:
    """O erro é timeout de socket (conexão viva, resposta demorando)?"""
    if isinstance(exc, TimeoutError):
        return True

    motivo = getattr(exc, "reason", None)

    return isinstance(motivo, TimeoutError)

def request_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    method: str | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """GET/POST JSON com urllib (sem dependências extras).

    `timeout <= 0` = sem prazo: espera o serviço responder (o Ctrl+C do chat
    cancela o turno do lado do serviço). Assim um turno longo não é confundido
    com "serviço inacessível".
    """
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

    prazo = None if timeout is None or timeout <= 0 else float(timeout)

    try:
        with urllib.request.urlopen(request, timeout=prazo) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ServiceError(
            f"HTTP {exc.code}: {detail[:300]}",
            status_code=exc.code,
            retryable=exc.code in RETRY_STATUS,
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        if _is_timeout(exc):
            raise ServiceError(
                f"tempo esgotado esperando o serviço responder"
                f"{'' if prazo is None else f' ({prazo:g}s)'} — o turno pode "
                "continuar rodando lá; veja /status e /history no chat",
                retryable=False,
                timed_out=True,
            ) from None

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
        request_timeout: float = 0.0,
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
                # `timed_out` nunca é repetido: o serviço aceitou a conexão e
                # ainda está rodando o turno — repetir o POST mandaria a mesma
                # mensagem de novo (dois turnos pagos).
                if not exc.retryable or exc.timed_out or time.time() >= deadline:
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

        `timeout`/`request_timeout` <= 0 = sem prazo (o turno termina quando o
        modelo terminar; Ctrl+C cancela no serviço). Se um prazo for dado e
        estourar, o turno NÃO é perdido: o cliente procura a resposta no
        histórico da sessão antes de desistir.
        """
        payload: dict[str, Any] = {"message": message, "auto": auto}

        if allow_dangerous:
            payload["allow_dangerous"] = True
        if model:
            payload["model"] = model

        limit = self.request_timeout if timeout is None else float(timeout)
        antes = self._history_len(session_id)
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
            erro = outcome["error"]

            if isinstance(erro, ServiceError) and erro.timed_out:
                recuperado = self._recover_turn(session_id, antes)

                if recuperado is not None:
                    return recuperado

            raise erro

        return outcome["result"]

    def _history_len(self, session_id: str) -> int:
        """Quantas mensagens a sessão tem ANTES deste envio (-1 = não deu)."""
        try:
            return len(
                (self._transport(
                    f"{self.url}/sessions/{session_id}", None, timeout=10.0
                ) or {}).get("history")
                or []
            )
        except Exception:
            return -1

    def _recover_turn(self, session_id: str, antes: int) -> dict[str, Any] | None:
        """O turno terminou depois do timeout? Pegue a resposta do histórico.

        Sem isso, um prazo curto no cliente (ou uma queda de rede) fazia a
        resposta do turno se perder mesmo com o serviço tendo concluído o
        trabalho — e o chat mostrava "Serviço inacessível", que ainda por cima
        era mentira: o serviço estava lá, só demorou.
        """
        if antes < 0:
            return None

        try:
            dados = self._transport(
                f"{self.url}/sessions/{session_id}", None, timeout=10.0
            ) or {}
        except Exception:
            return None

        historico = dados.get("history") or []

        if len(historico) <= antes:
            return None

        ultima = historico[-1]

        if str(ultima.get("role") or "") != "assistant":
            return None

        return {
            "session_id": session_id,
            "reply": str(ultima.get("content") or ""),
            "events": [],
            "usage": {},
            "stopped_reason": "recuperado_do_historico",
            "worker_pid": None,
        }
