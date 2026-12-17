"""Serviço em background do Mini Harness.

- protocol: mensagens JSON-lines entre supervisor e worker.
- worker: subprocesso que atende os jobs do chat (sem estado).
- manager: supervisão do worker (hot reload com rollback) + vigia de arquivos.
- server: API HTTP (sessões, mensagens, status, reload manual).
"""

from .manager import (
    ReloadResult,
    Watcher,
    WorkerCancelled,
    WorkerError,
    WorkerManager,
    WorkerPool,
    WorkerTimeout,
    reload_when_idle,
)
from .protocol import ProtocolError, decode, encode
from .server import SessionStore, create_app

__all__ = [
    "ProtocolError",
    "ReloadResult",
    "SessionStore",
    "Watcher",
    "WorkerCancelled",
    "WorkerError",
    "WorkerManager",
    "WorkerPool",
    "WorkerTimeout",
    "create_app",
    "decode",
    "encode",
    "reload_when_idle",
]
