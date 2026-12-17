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
