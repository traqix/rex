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
from typing import Any, Iterable, Sequence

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

        # `acquire(timeout=...)` em vez de `with`: o lock do worker também tem
        # prazo. Antes, um segundo turno no mesmo worker esperava para sempre
        # (sem 504, sem log) — a fila do `--workers 1` era infinita.
        if not self._lock.acquire(timeout=max(0.1, float(timeout))):
            raise WorkerTimeout(
                f"worker ocupado: outro turno em andamento há mais de "
                f"{timeout:.0f}s (use --workers N)"
            )

        try:
            if not self.alive:
                raise WorkerError("worker não está rodando")

            try:
                self._process.stdin.write(encode(payload) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise WorkerError(f"falha ao escrever no worker: {exc}") from exc

            return self._await(expected_kind, timeout, expect_id=expected_id)
        finally:
            self._lock.release()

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
