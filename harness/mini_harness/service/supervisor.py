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


from .manager_common import (
    ReloadResult,
    WorkerCancelled,
    WorkerError,
    WorkerProcess,
    WorkerTimeout,
)

class WorkerManager:
    """Dono do worker ativo: serializa turnos e troca de versão.

    Dois locks separados, de propósito:

    - `_job_lock`: segurado durante um turno inteiro (pode durar minutos).
      Quem quer rodar outro turno espera aqui, em fila.
    - `_state_lock`: curto, só protege os campos que `status()` lê — por
      isso `/health` e `/status` respondem na hora, mesmo com turno longo
      em andamento.

    Política de repetição: só morte inesperada do worker sobe outro e repete
    o job. Timeout **não** repete (as ferramentas já podem ter agido) e
    cancelamento não repete nunca.
    """

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        env: dict[str, str] | None = None,
        start_timeout: float = 30.0,
        call_timeout: float = 86400.0,
        queue_timeout: float = 0.0,
        logger: Any = None,
        workspace: Path | None = None,
    ) -> None:
        self.argv = list(argv)
        self.cwd = Path(cwd)
        self.env = env
        self.workspace = Path(workspace) if workspace else self.cwd
        self.start_timeout = float(start_timeout)
        self.call_timeout = float(call_timeout)
        # Prazo da FILA (esperar um turno em andamento terminar). 0 = usa o
        # `call_timeout` (= turn_timeout, horas) — ou seja, espera quase
        # infinita; `HARNESS_QUEUE_TIMEOUT` põe um teto e devolve 504 claro.
        self.queue_timeout = float(queue_timeout or 0.0)
        self.logger = logger

        self._job_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._worker: WorkerProcess | None = None
        self._running_job: dict[str, Any] | None = None
        self._cancel_requested = threading.Event()

        self.service_started_at = time.time()
        self.reloads = 0
        self.retries = 0  # quantas vezes um job foi repetido por queda do worker
        self.last_reload_at: float | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    # Registro
    # ------------------------------------------------------------------

    def _log(self, level: str, message: str, *args: Any) -> None:
        if self.logger is not None:
            getattr(self.logger, level)(message, *args)

    def _record_error(self, error: Any) -> None:
        with self._state_lock:
            self.last_error = str(error)

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------

    def _spawn(self) -> WorkerProcess:
        worker = WorkerProcess(self.argv, self.cwd, env=self.env)
        worker.start(self.start_timeout)
        worker.ping(self.start_timeout)
        return worker

    def _swap_worker(self, new: WorkerProcess) -> WorkerProcess | None:
        with self._state_lock:
            old = self._worker
            self._worker = new
        return old

    def _drop_worker(
        self,
        worker: WorkerProcess | None,
        *,
        graceful: bool = True,
        timeout: float = 5.0,
    ) -> None:
        if worker is None:
            return

        with self._state_lock:
            if self._worker is worker:
                self._worker = None

        worker.close(timeout=timeout, graceful=graceful)

    def _ensure_worker(self) -> WorkerProcess:
        worker = self._worker

        if worker is not None and worker.alive:
            return worker

        if worker is not None:
            self._drop_worker(worker)

        new = self._spawn()
        self._swap_worker(new)
        self._log("info", "worker iniciado pid=%s", new.pid)
        return new

    def start(self) -> dict[str, Any]:
        with self._job_lock:
            worker = self._spawn()
            self._swap_worker(worker)
            with self._state_lock:
                self.last_error = None
            self._log(
                "info",
                "worker iniciado pid=%s modelo=%s plugin=%s",
                worker.pid,
                (worker.ready or {}).get("model"),
                (worker.ready or {}).get("plugin"),
            )
            return worker.ready or {}

    def stop(self) -> None:
        with self._state_lock:
            worker = self._worker
            self._worker = None

        if worker is not None:
            worker.close()

    def reload(self, wait_timeout: float = 0.0) -> ReloadResult:
        """Sobe um worker novo; só troca depois do handshake + ping.

        `wait_timeout` diz quanto esperar por um turno em andamento. Com 0
        (padrão) devolve na hora com `busy=True` se houver turno rodando.
        """
        started = time.time()

        acquired = (
            self._job_lock.acquire(timeout=wait_timeout)
            if wait_timeout > 0
            else self._job_lock.acquire(blocking=False)
        )

        if not acquired:
            return ReloadResult(
                False,
                error="ocupado: turno em andamento",
                duration=time.time() - started,
                busy=True,
            )

        try:
            old = self._worker

            try:
                new = self._spawn()
            except Exception as exc:
                self._record_error(exc)
                self._log("error", "reload falhou: %s", exc)
                return ReloadResult(
                    False, error=str(exc), duration=time.time() - started
                )

            self._swap_worker(new)

            with self._state_lock:
                self.reloads += 1
                self.last_reload_at = time.time()
                self.last_error = None

            if old is not None:
                old.close()

            return ReloadResult(True, pid=new.pid, duration=time.time() - started)
        finally:
            self._job_lock.release()

    def call(
        self, payload: dict[str, Any], timeout: float | None = None
    ) -> dict[str, Any]:
        """Envia um job (ver política de repetição na docstring da classe)."""
        limit = self.call_timeout if timeout is None else float(timeout)
        job_id = payload.get("id")
        session = payload.get("session_id")

        # A fila de turnos também tem prazo: sem ele, um turno preso deixava o
        # segundo cliente esperando no lock para sempre (conexão aberta, nenhum
        # log, nenhum 504). `queue_timeout` (HARNESS_QUEUE_TIMEOUT) é o teto
        # próprio da espera na fila — separado do prazo do turno em si.
        fila = self.queue_timeout if self.queue_timeout > 0 else limit

        if not self._job_lock.acquire(timeout=fila):
            self._record_error(f"fila do turno ({fila:.0f}s)")
            raise WorkerTimeout(
                f"fila: outro turno em andamento há mais de {fila:.0f}s; "
                "este job não chegou a rodar (use --workers N para turnos em "
                "paralelo ou aguarde)"
            )

        try:
            self._cancel_requested.clear()
            worker = self._ensure_worker()
            worker.clear_progress()  # andamento do turno anterior não vale mais
            self._mark_running(job_id, session)

            try:
                return worker.call(payload, limit)

            except WorkerTimeout:
                self._record_error(f"timeout do turno ({limit:.0f}s)")
                # worker travado: mata direto para o 504 não esperar desligamento
                self._drop_worker(worker, graceful=False, timeout=2.0)
                self._log(
                    "warning",
                    "turno %s passou de %ss: worker descartado, job NAO repetido",
                    job_id,
                    limit,
                )
                raise

            except WorkerError as first_error:
                if self._cancel_requested.is_set():
                    self._cancel_requested.clear()
                    self._drop_worker(worker, graceful=False, timeout=2.0)
                    self._log("warning", "turno %s cancelado pelo usuário", job_id)
                    raise WorkerCancelled("turno cancelado pelo usuário") from None

                self._record_error(first_error)
                self._log(
                    "warning",
                    "worker caiu durante o turno (%s); subindo outro e repetindo",
                    first_error,
                )
                self._drop_worker(worker, graceful=False, timeout=1.0)

                with self._state_lock:
                    self.retries += 1

                worker = self._ensure_worker()
                self._mark_running(job_id, session)

                try:
                    return worker.call(payload, limit)
                except WorkerError as second_error:
                    if self._cancel_requested.is_set():
                        self._cancel_requested.clear()
                        self._drop_worker(worker, graceful=False, timeout=2.0)
                        raise WorkerCancelled(
                            "turno cancelado pelo usuário"
                        ) from None

                    self._drop_worker(worker, graceful=False, timeout=1.0)
                    raise second_error

            finally:
                self._clear_running()
        finally:
            self._job_lock.release()

    def cancel(
        self, *, session_id: str | None = None, timeout: float = 5.0
    ) -> bool:
        """Interrompe o turno em andamento, se houver.

        `session_id` restringe o cancelamento: se o turno rodando é de outra
        sessão, devolve False e não mata nada. Derruba o worker preso (é o
        que destrava o `call` que está esperando) e garante que o job não
        seja repetido.
        """
        with self._state_lock:
            running = self._running_job
            worker = self._worker

        if running is None:
            return False

        if session_id is not None and running.get("session") not in (None, session_id):
            self._log(
                "warning",
                "cancelamento ignorado: turno em andamento é de outra sessão (%s)",
                running.get("session"),
            )
            return False

        self._cancel_requested.set()
        self._log("warning", "cancelamento solicitado")

        if worker is not None:
            worker.close(timeout=2.0, graceful=False)

        deadline = time.time() + timeout

        while time.time() < deadline:
            with self._state_lock:
                if self._running_job is None:
                    break
            time.sleep(0.05)

        return True

    # ------------------------------------------------------------------
    # Controle de turno em andamento
    # ------------------------------------------------------------------

    def _mark_running(self, job_id: Any, session: Any = None) -> None:
        with self._state_lock:
            self._running_job = {
                "id": job_id,
                "session": session,
                "started_at": time.time(),
            }

    def _clear_running(self) -> None:
        with self._state_lock:
            self._running_job = None

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def kill_worker(self, timeout: float = 2.0) -> None:
        """Derruba o worker atual (simula queda; usado em testes/recuperação)."""
        with self._state_lock:
            worker = self._worker
            self._worker = None

        if worker is not None:
            worker.close(timeout=timeout, graceful=False)

    def status(self) -> dict[str, Any]:
        """Leitura rápida: não espera turno em andamento."""
        with self._state_lock:
            worker = self._worker
            running = self._running_job
            ready = (worker.ready if worker else None) or {}
            job = (
                {
                    "id": running.get("id"),
                    "session": running.get("session"),
                    "elapsed": round(time.time() - running["started_at"], 2),
                    "progress": (worker.last_progress() if worker else None),
                    "steps": (worker.progress_steps() if worker else []),
                }
                if running
                else None
            )
            entry = {
                "slot": 0,
                "alive": bool(worker and worker.alive),
                "pid": worker.pid if worker else None,
                "worker_started_at": worker.started_at if worker else None,
                "plugin": ready.get("plugin"),
                "model": ready.get("model"),
                "job": job,
            }

            return {
                "alive": entry["alive"],
                "pid": entry["pid"],
                "worker_started_at": entry["worker_started_at"],
                "service_uptime": round(time.time() - self.service_started_at, 2),
                "workspace": str(self.workspace),
                "reloads": self.reloads,
                "retries": self.retries,
                "last_reload_at": self.last_reload_at,
                "last_error": self.last_error,
                "plugin": entry["plugin"],
                "model": entry["model"],
                "job": job,
                "max_workers": 1,
                "workers": [entry],
            }
