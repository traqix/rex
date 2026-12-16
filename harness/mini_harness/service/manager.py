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


class WorkerError(RuntimeError):
    """O worker não respondeu, morreu ou não subiu."""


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

    # ------------------------------------------------------------------
    # Leitura em threads (pipes não têm select no Windows)
    # ------------------------------------------------------------------

    def _pump_stdout(self, stream) -> None:
        try:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    self._messages.put(decode(line))
                except ProtocolError as exc:
                    self._messages.put({"type": MSG_ERROR, "error": str(exc)})
        finally:
            self._messages.put({"type": MSG_EOF})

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
                raise WorkerError(
                    f"timeout de {timeout:.0f}s esperando '{kind}' do worker "
                    f"(último erro: {last_error}); stderr: {self.stderr_tail()}"
                )

            try:
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                raise WorkerError(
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

    def close(self, timeout: float = 5.0) -> None:
        process = self._process

        if process is None:
            return

        if process.poll() is None:
            try:
                process.stdin.write(encode({"type": MSG_SHUTDOWN}) + "\n")
                process.stdin.flush()
            except (OSError, ValueError):
                pass

            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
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


class WorkerManager:
    """Dono do worker ativo: serializa chamadas e troca de versão."""

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        env: dict[str, str] | None = None,
        start_timeout: float = 30.0,
        call_timeout: float = 180.0,
    ) -> None:
        self.argv = list(argv)
        self.cwd = Path(cwd)
        self.env = env
        self.start_timeout = float(start_timeout)
        self.call_timeout = float(call_timeout)

        self._lock = threading.RLock()
        self._worker: WorkerProcess | None = None

        self.service_started_at = time.time()
        self.reloads = 0
        self.last_reload_at: float | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------

    def _spawn(self) -> WorkerProcess:
        worker = WorkerProcess(self.argv, self.cwd, env=self.env)
        worker.start(self.start_timeout)
        worker.ping(self.start_timeout)
        return worker

    def start(self) -> dict[str, Any]:
        with self._lock:
            worker = self._spawn()
            self._worker = worker
            self.last_error = None
            return worker.ready or {}

    def stop(self) -> None:
        with self._lock:
            if self._worker is not None:
                self._worker.close()
                self._worker = None

    def reload(self) -> ReloadResult:
        """Sobe um worker novo; só troca depois do handshake + ping."""
        started = time.time()

        with self._lock:
            old = self._worker

            try:
                new = self._spawn()
            except Exception as exc:
                self.last_error = str(exc)
                return ReloadResult(
                    False, error=str(exc), duration=time.time() - started
                )

            self._worker = new
            self.reloads += 1
            self.last_reload_at = time.time()
            self.last_error = None

            if old is not None:
                old.close()

            return ReloadResult(True, pid=new.pid, duration=time.time() - started)

    def call(
        self, payload: dict[str, Any], timeout: float | None = None
    ) -> dict[str, Any]:
        """Envia um job. Se o worker morrer, sobe outro e repete uma vez."""
        limit = self.call_timeout if timeout is None else float(timeout)

        with self._lock:
            worker = self._worker

            if worker is None or not worker.alive:
                self._worker = self._spawn()
                worker = self._worker

            try:
                return worker.call(payload, limit)
            except WorkerError as first_error:
                self.last_error = str(first_error)
                self._worker = None
                worker.close()

            # Segunda tentativa com worker novo; se falhar de novo, propaga.
            worker = self._spawn()
            self._worker = worker
            return worker.call(payload, limit)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            worker = self._worker
            ready = worker.ready if worker else (None or {})

            return {
                "alive": bool(worker and worker.alive),
                "pid": worker.pid if worker else None,
                "worker_started_at": worker.started_at if worker else None,
                "service_uptime": round(time.time() - self.service_started_at, 2),
                "reloads": self.reloads,
                "last_reload_at": self.last_reload_at,
                "last_error": self.last_error,
                "plugin": (ready or {}).get("plugin"),
                "model": (ready or {}).get("model"),
            }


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
    ) -> None:
        self.paths = [Path(path) for path in paths]
        self.on_change = on_change
        self.debounce = float(debounce)
        self.interval = float(interval)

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
            except Exception:
                # O vigia nunca deve morrer por causa de uma verificação.
                continue

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()

        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
