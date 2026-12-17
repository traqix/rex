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
from typing import Any, Sequence


from .manager_common import ReloadResult, WorkerTimeout
from .supervisor import WorkerManager

class WorkerPool:
    """Vários workers independentes: turnos de sessões diferentes em paralelo.

    Cada slot é um `WorkerManager` completo (processo próprio, locks
    próprios). Um turno pega o primeiro slot livre; se todos estiverem
    ocupados, espera — ou seja, a concorrência é limitada por `workers`.
    Com `workers=1` o `service.py` continua usando um `WorkerManager` único
    (serializado, sem custo de spawn extra); o pool só entra com N > 1.

    Como o worker é sem estado (sessão/canal/memória vivem no serviço),
    qualquer slot pode atender qualquer sessão.
    """

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        workers: int = 2,
        env: dict[str, str] | None = None,
        start_timeout: float = 30.0,
        call_timeout: float = 86400.0,
        queue_timeout: float = 0.0,
        logger: Any = None,
        workspace: Path | None = None,
    ) -> None:
        count = max(1, int(workers))

        # Prazo da fila: quanto um turno espera por um slot livre. 0 = usa o
        # prazo do turno (horas) — o teto próprio vem de HARNESS_QUEUE_TIMEOUT.
        self.queue_timeout = float(queue_timeout or 0.0)

        self.slots = [
            WorkerManager(
                argv,
                cwd,
                env=env,
                start_timeout=start_timeout,
                call_timeout=call_timeout,
                logger=logger,
                workspace=workspace,
            )
            for _ in range(count)
        ]
        self._slot_locks = [threading.Lock() for _ in self.slots]
        self.workspace = Path(workspace) if workspace else Path(cwd)
        self.service_started_at = time.time()

    # ------------------------------------------------------------------
    # Execução
    # ------------------------------------------------------------------

    def _acquire(self, timeout: float) -> int:
        """Reserva um slot livre — ou estoura em `timeout` segundos.

        Antes era `while True` sem prazo: com todos os slots presos num turno
        longo (ou num worker travado), a requisição ficava pendurada para
        sempre, sem log e sem resposta HTTP.
        """
        deadline = time.time() + max(0.0, float(timeout))

        while True:
            for index, lock in enumerate(self._slot_locks):
                if lock.acquire(blocking=False):
                    return index

            if time.time() >= deadline:
                raise WorkerTimeout(
                    f"nenhum worker livre em {timeout:.0f}s: todos os "
                    f"{len(self.slots)} slots estão com turno em andamento"
                )

            time.sleep(0.02)

    def call(
        self, payload: dict[str, Any], timeout: float | None = None
    ) -> dict[str, Any]:
        limit = self.slots[0].call_timeout if timeout is None else float(timeout)
        fila = self.queue_timeout if self.queue_timeout > 0 else limit
        index = self._acquire(fila)

        try:
            return self.slots[index].call(payload, timeout)
        finally:
            self._slot_locks[index].release()

    def start(self) -> dict[str, Any]:
        ready = [slot.start() for slot in self.slots]
        return ready[0] if ready else {}

    def stop(self) -> None:
        for slot in self.slots:
            slot.stop()

    def kill_worker(self, slot: int = 0, timeout: float = 2.0) -> None:
        self.slots[slot].kill_worker(timeout=timeout)

    def reload(self, wait_timeout: float = 0.0) -> ReloadResult:
        """Recarrega todos os workers; `wait_timeout` é o orçamento total."""
        started = time.time()
        results: list[ReloadResult] = []

        for slot in self.slots:
            restante = (
                max(0.0, started + wait_timeout - time.time())
                if wait_timeout > 0
                else 0.0
            )
            results.append(slot.reload(wait_timeout=restante))

        busy = any(result.busy for result in results)
        erro = next((result.error for result in results if result.error), None)

        return ReloadResult(
            reloaded=all(result.reloaded for result in results),
            pid=next((result.pid for result in results if result.pid), None),
            error=erro or ("ocupado: turno em andamento" if busy else None),
            duration=time.time() - started,
            busy=busy,
        )

    def cancel(
        self, *, session_id: str | None = None, timeout: float = 5.0
    ) -> bool:
        alvos = []

        for slot in self.slots:
            job = slot.status().get("job")

            if job is None:
                continue

            if session_id is not None and job.get("session") not in (None, session_id):
                continue

            alvos.append(slot)

        if not alvos:
            return False

        resultados = [
            slot.cancel(session_id=session_id, timeout=timeout) for slot in alvos
        ]
        return any(resultados)

    # ------------------------------------------------------------------
    # Status agregado
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        statuses = [slot.status() for slot in self.slots]
        workers = [
            {
                "slot": index,
                "alive": status["alive"],
                "pid": status["pid"],
                "plugin": status.get("plugin"),
                "model": status.get("model"),
                "job": status.get("job"),
            }
            for index, status in enumerate(statuses)
        ]
        primeiro = statuses[0] if statuses else {}
        rodando = next((worker["job"] for worker in workers if worker["job"]), None)
        recargas = [s.get("last_reload_at") for s in statuses if s.get("last_reload_at")]

        return {
            "alive": any(worker["alive"] for worker in workers),
            "pid": next((worker["pid"] for worker in workers if worker["pid"]), None),
            "worker_started_at": primeiro.get("worker_started_at"),
            "service_uptime": round(time.time() - self.service_started_at, 2),
            "workspace": str(self.workspace),
            "reloads": sum(status.get("reloads", 0) for status in statuses),
            "retries": sum(status.get("retries", 0) for status in statuses),
            "last_reload_at": max(recargas) if recargas else None,
            "last_error": next(
                (s["last_error"] for s in reversed(statuses) if s.get("last_error")),
                None,
            ),
            "plugin": primeiro.get("plugin"),
            "model": primeiro.get("model"),
            "job": rodando,
            "max_workers": len(self.slots),
            "workers": workers,
        }
