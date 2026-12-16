"""Serviço em background do Mini Harness.

- protocol: mensagens JSON-lines entre supervisor e worker.
- worker: subprocesso que atende os jobs do chat (sem estado).
- manager: supervisão do worker (hot reload com rollback) + vigia de arquivos.
- server: API HTTP (sessões, mensagens, status, reload manual).
"""

from .manager import ReloadResult, Watcher, WorkerError, WorkerManager
from .protocol import ProtocolError, decode, encode
from .server import SessionStore, create_app

__all__ = [
    "ProtocolError",
    "ReloadResult",
    "SessionStore",
    "Watcher",
    "WorkerError",
    "WorkerManager",
    "create_app",
    "decode",
    "encode",
]
