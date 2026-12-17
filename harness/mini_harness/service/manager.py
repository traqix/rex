"""Supervisão do worker: processo estável + hot reload com rollback.

O serviço HTTP nunca reinicia. Quem muda de versão é o worker, que é
descartável: um novo é iniciado, precisa responder ao handshake e ao ping,
e só então substitui o antigo. Se o código novo estiver quebrado, o antigo
continua atendendo.
"""

from __future__ import annotations

import hashlib
import queue
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .protocol import (
    MSG_EOF,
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

# Ruído que o vigia ignora.
IGNORED_PARTS = frozenset({"__pycache__", ".git", ".mini-harness", ".pytest_cache"})
WATCHED_SUFFIXES = frozenset(
    {".py", ".json", ".toml", ".ini", ".txt", ".md", ".yaml", ".yml"}
)

# Quantos passos do turno ficam disponíveis em `/status` (o cliente imprime
# os novos pelo `seq`; é só o andamento, não o histórico).
MAX_PROGRESS_STEPS = 40


class WorkerError(RuntimeError):
    """O worker não respondeu, morreu ou não subiu."""


class WorkerTimeout(WorkerError):
    """O turno estourou o tempo limite (worker pode ter executado parte)."""


class WorkerCancelled(WorkerError):
    """O turno foi cancelado a pedido do usuário."""


def _fingerprint(path: Path) -> tuple[int, int, str]:
    """(mtime_ns, tamanho, digest do conteúdo).

    O digest é necessário porque gravações rápidas do editor podem manter
    mtime e tamanho iguais — sem ele o vigia perderia a mudança.
    """
    info = path.stat()
    digest = hashlib.blake2b(path.read_bytes(), digest_size=8).hexdigest()
    return (info.st_mtime_ns, info.st_size, digest)


def scan_paths(paths: Iterable[Path]) -> dict[str, tuple[int, int, str]]:
    """Instantâneo dos arquivos vigiados."""
    snapshot: dict[str, tuple[int, int, str]] = {}

    for base in paths:
        base = Path(base)

        if base.is_file():
            candidates: Iterable[Path] = [base]
        elif base.is_dir():
            candidates = base.rglob("*")
        else:
            continue

        for path in candidates:
            if not path.is_file():
                continue
            if any(part in IGNORED_PARTS for part in path.parts):
                continue
            if path.suffix.lower() not in WATCHED_SUFFIXES:
                continue

            try:
                snapshot[str(path.resolve())] = _fingerprint(path)
            except OSError:
                # arquivo sendo escrito/removido: ignora nesta rodada
                continue

    return snapshot


class WorkerProcess:
    """Um worker (subprocesso) e o canal JSON-lines com ele."""

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        self.argv = list(argv)
        self.cwd = Path(cwd)
        self.env = env

        self._process: subprocess.Popen | None = None
        self._messages: queue.Queue = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None
        self._lock = threading.Lock()

        self.ready: dict[str, Any] | None = None
        self.started_at: float | None = None

        # Andamento do turno (lista, não só o último): o cliente usa `seq`
        # para imprimir cada passo novo ("leu X", "escreveu Y") sem repetir.
        self._progress_lock = threading.Lock()
        self._progress: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Leitura em threads (pipes não têm select no Windows)
    # ------------------------------------------------------------------

    def _pump_stdout(self, stream) -> None:
        try:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    message = decode(line)
                except ProtocolError as exc:
                    self._messages.put({"type": MSG_ERROR, "error": str(exc)})
                    continue

                if message.get("type") == MSG_PROGRESS:
                    # Andamento não entra na fila de respostas: guarda na lista
                    # para `status()` (o cliente imprime os passos novos) e
                    # segue lendo.
                    with self._progress_lock:
                        self._progress.append(message)
                        del self._progress[:-MAX_PROGRESS_STEPS]
                    continue

                self._messages.put(message)
        finally:
            self._messages.put({"type": MSG_EOF})

    def last_progress(self) -> dict[str, Any] | None:
        """Último andamento do turno (para diagnóstico no `/status`)."""
        with self._progress_lock:
            return dict(self._progress[-1]) if self._progress else None

    def progress_steps(self) -> list[dict[str, Any]]:
        """Todos os passos do turno em andamento (o cliente imprime os novos)."""
        with self._progress_lock:
            return [dict(item) for item in self._progress]

    def clear_progress(self) -> None:
        with self._progress_lock:
            self._progress = []

    def _pump_stderr(self, stream) -> None:
        for line in stream:
            self._stderr.append(line.rstrip())

    # ------------------------------------------------------------------
    # Ciclo de vida
    # ------------------------------------------------------------------

    def start(self, timeout: float = 30.0) -> dict[str, Any]:
        try:
            self._process = subprocess.Popen(
                self.argv,
                cwd=str(self.cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self.env,
            )
        except OSError as exc:
            raise WorkerError(f"falha ao iniciar o worker: {exc}") from exc

        threading.Thread(
            target=self._pump_stdout, args=(self._process.stdout,), daemon=True
        ).start()
        self._stderr_thread = threading.Thread(
            target=self._pump_stderr, args=(self._process.stderr,), daemon=True
        )
        self._stderr_thread.start()

        ready = self._await(MSG_READY, timeout)
        self.ready = ready
        self.started_at = time.time()
        return ready

    def _wait_exit(self, grace: float = 2.0) -> None:
        """Espera o processo sair e o pump de stderr drenar.

        Sem isso a mensagem de erro podia sair sem o stderr do worker (a
        thread de leitura ainda não tinha consumido as linhas).
        """
        process = self._process

        if process is not None:
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass

        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=grace)

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def stderr_tail(self, lines: int = 12) -> str:
        return " | ".join(list(self._stderr)[-lines:]) or "(sem stderr)"

    # ------------------------------------------------------------------
    # Protocolo
    # ------------------------------------------------------------------

    def _await(
        self,
        kind: str,
        timeout: float,
        *,
        expect_id: str | None = None,
    ) -> dict[str, Any]:
        deadline = time.time() + timeout
        last_error: str | None = None

        while True:
            remaining = deadline - time.time()

            if remaining <= 0:
                raise WorkerTimeout(
                    f"timeout de {timeout:.0f}s esperando '{kind}' do worker "
                    f"(último erro: {last_error}); stderr: {self.stderr_tail()}"
                )

            try:
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                raise WorkerTimeout(
                    f"timeout de {timeout:.0f}s esperando '{kind}' do worker; "
                    f"stderr: {self.stderr_tail()}"
                ) from None

            msg_kind = message.get("type")

            if msg_kind == MSG_EOF:
                self._wait_exit()
                code = self._process.poll() if self._process else "?"
                raise WorkerError(
                    f"worker encerrou (exit code {code}) esperando '{kind}'; "
                    f"stderr: {self.stderr_tail()}"
                )

            if msg_kind == MSG_ERROR:
                # Erro de protocolo: registra e segue esperando a resposta certa.
                last_error = str(message.get("error"))
                continue

            if msg_kind == kind and (
                expect_id is None or message.get("id") == expect_id
            ):
                return message

    def call(self, payload: dict[str, Any], timeout: float = 180.0) -> dict[str, Any]:
        payload = dict(payload)

        if payload.get("type") == MSG_JOB:
            expected_kind = MSG_RESULT
        else:
            expected_kind = MSG_PONG

        expected_id = payload.get("id")

        with self._lock:
            if not self.alive:
                raise WorkerError("worker não está rodando")

            try:
                self._process.stdin.write(encode(payload) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise WorkerError(f"falha ao escrever no worker: {exc}") from exc

            return self._await(expected_kind, timeout, expect_id=expected_id)

    def ping(self, timeout: float = 10.0) -> bool:
        marker = f"ping-{time.time_ns()}"
        self.call({"type": MSG_PING, "id": marker}, timeout=timeout)
        return True

    def close(self, timeout: float = 5.0, *, graceful: bool = True) -> None:
        """Encerra o worker.

        `graceful=True` pede `shutdown` e espera; `graceful=False` mata
        direto (usado quando o worker está travado por timeout/cancelamento —
        esperar o desligamento educado dele só atrasaria a resposta).
        """
        process = self._process

        if process is None:
            return

        if process.poll() is None:
            if graceful:
                try:
                    process.stdin.write(encode({"type": MSG_SHUTDOWN}) + "\n")
                    process.stdin.flush()
                except (OSError, ValueError):
                    pass

                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    graceful = False  # cai para o caminho rápido abaixo

            if not graceful:
                process.terminate()

                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    process.kill()

        self._process = None


@dataclass(frozen=True)
class ReloadResult:
    reloaded: bool
    pid: int | None = None
    error: str | None = None
    duration: float = 0.0
    at: float = field(default_factory=time.time)
    busy: bool = False  # True = havia turno em andamento e `wait_timeout` esgotou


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
        logger: Any = None,
        workspace: Path | None = None,
    ) -> None:
        self.argv = list(argv)
        self.cwd = Path(cwd)
        self.env = env
        self.workspace = Path(workspace) if workspace else self.cwd
        self.start_timeout = float(start_timeout)
        self.call_timeout = float(call_timeout)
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
        # log, nenhum 504).
        if not self._job_lock.acquire(timeout=limit):
            self._record_error(f"fila do turno ({limit:.0f}s)")
            raise WorkerTimeout(
                f"outro turno em andamento há mais de {limit:.0f}s; "
                "este job não chegou a rodar"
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
        logger: Any = None,
        workspace: Path | None = None,
    ) -> None:
        count = max(1, int(workers))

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
        index = self._acquire(limit)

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
