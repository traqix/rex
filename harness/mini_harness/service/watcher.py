"""Supervisão do worker: processo estável + hot reload com rollback.

O serviço HTTP nunca reinicia. Quem muda de versão é o worker, que é
descartável: um novo é iniciado, precisa responder ao handshake e ao ping,
e só então substitui o antigo. Se o código novo estiver quebrado, o antigo
continua atendendo.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable


from .manager_common import ReloadResult, scan_paths
from .supervisor import WorkerManager

def reload_when_idle(
    manager: WorkerManager,
    *,
    wait_timeout: float = 1.0,
    max_wait: float = 300.0,
    logger: Any = None,
) -> ReloadResult:
    """Recarrega o worker esperando um turno em andamento terminar.

    Usado pelo vigia: em vez de perder o reload (ou interromper o turno),
    tenta de novo até o turno acabar. Se o turno passar de `max_wait`,
    desiste e devolve `busy=True` (o próximo salvamento tenta de novo).
    """
    deadline = time.time() + max(0.0, float(max_wait))
    result = manager.reload(wait_timeout=wait_timeout)

    while result.busy and time.time() < deadline:
        result = manager.reload(wait_timeout=wait_timeout)

    if result.busy and logger is not None:
        logger.warning(
            "hot reload adiado: turno em andamento há mais de %.0fs", max_wait
        )

    return result

class Watcher:
    """Vigia arquivos e avisa quando o conteúdo muda e estabiliza.

    "Hot reload não a cada alteração": só dispara quando o instantâneo fica
    igual por `debounce` segundos, ou seja, quando o editor terminou de
    gravar. Mudanças em cascata reiniciam a janela.
    """

    def __init__(
        self,
        paths: Iterable[Path],
        *,
        on_change: Callable[[], None],
        debounce: float = 0.75,
        interval: float = 0.25,
        logger: Any = None,
    ) -> None:
        self.paths = [Path(path) for path in paths]
        self.on_change = on_change
        self.debounce = float(debounce)
        self.interval = float(interval)
        self.logger = logger

        self._lock = threading.Lock()
        self._applied = scan_paths(self.paths)
        self._pending: dict[str, tuple[int, int, str]] | None = None
        self._pending_since: float | None = None

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.triggers = 0

    def poll_once(self, now: float | None = None) -> bool:
        """Uma verificação; devolve True se disparou `on_change`."""
        moment = time.time() if now is None else now
        current = scan_paths(self.paths)

        with self._lock:
            if current == self._applied:
                self._pending = None
                self._pending_since = None
                return False

            if self._pending is None or current != self._pending:
                # Ainda mudando: reinicia a janela de estabilidade.
                self._pending = current
                self._pending_since = moment
                return False

            assert self._pending_since is not None
            if moment - self._pending_since < self.debounce:
                return False

            self._applied = current
            self._pending = None
            self._pending_since = None
            self.triggers += 1

        self.on_change()
        return True

    def start(self) -> None:
        if self._thread is not None:
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="harness-watcher", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll_once()
            except Exception as exc:
                # O vigia nunca deve morrer por causa de uma verificação.
                if self.logger is not None:
                    self.logger.warning("falha no vigia: %s", exc)
                continue

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()

        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
