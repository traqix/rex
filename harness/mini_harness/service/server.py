"""Serviço HTTP: sessões de chat + supervisão do worker."""

from __future__ import annotations

import sys
import threading
import time
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from .protocol import MSG_JOB


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    auto: bool = False


class SessionStore:
    """Histórico de conversa por sessão.

    Vive no serviço (não no worker), por isso sobrevive a qualquer reload.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, list[dict[str, str]]] = {}
        self._created: dict[str, float] = {}

    def create(self, session_id: str | None = None) -> str:
        sid = session_id or uuid.uuid4().hex[:12]

        with self._lock:
            self._sessions[sid] = []
            self._created[sid] = time.time()

        return sid

    def sessions(self) -> list[str]:
        with self._lock:
            return list(self._sessions)

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._sessions

    def history(self, session_id: str) -> list[dict[str, str]] | None:
        with self._lock:
            history = self._sessions.get(session_id)
            return list(history) if history is not None else None

    def append(self, session_id: str, role: str, content: str) -> None:
        with self._lock:
            if session_id not in self._sessions:
                raise KeyError(session_id)
            self._sessions[session_id].append({"role": role, "content": content})

    def clear(self, session_id: str) -> bool:
        with self._lock:
            if session_id not in self._sessions:
                return False
            self._sessions[session_id] = []
            return True


def create_app(manager: Any, *, sessions: SessionStore | None = None) -> FastAPI:
    """Monta a API. `manager` é qualquer objeto com call/reload/status."""
    store = sessions or SessionStore()

    app = FastAPI(title="Mini Harness Service", version="0.2.0")
    app.state.manager = manager
    app.state.sessions = store

    @app.get("/health")
    def health() -> dict[str, Any]:
        worker = manager.status()
        return {
            "status": "ok" if worker.get("alive") else "degraded",
            "worker": worker,
        }

    @app.get("/status")
    def service_status() -> dict[str, Any]:
        return manager.status()

    @app.post("/reload")
    def reload_worker() -> dict[str, Any]:
        result = manager.reload()
        payload = {
            "reloaded": result.reloaded,
            "pid": result.pid,
            "error": result.error,
            "duration": round(result.duration, 3),
        }

        if not result.reloaded:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=payload
            )

        return payload

    @app.post("/sessions", status_code=status.HTTP_201_CREATED)
    def create_session() -> dict[str, str]:
        return {"session_id": store.create()}

    @app.get("/sessions")
    def list_sessions() -> dict[str, Any]:
        return {"sessions": store.sessions()}

    @app.get("/sessions/{session_id}")
    def session_detail(session_id: str) -> dict[str, Any]:
        history = store.history(session_id)

        if history is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessão não encontrada: {session_id}",
            )

        return {"session_id": session_id, "history": history}

    @app.delete("/sessions/{session_id}/history")
    def clear_history(session_id: str) -> dict[str, Any]:
        if not store.clear(session_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessão não encontrada: {session_id}",
            )

        return {"session_id": session_id, "cleared": True}

    @app.post("/sessions/{session_id}/messages")
    def send_message(session_id: str, payload: MessageIn) -> dict[str, Any]:
        history = store.history(session_id)

        if history is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessão não encontrada: {session_id}",
            )

        text = payload.message.strip()

        if not text:
            raise HTTPException(
                status_code=422,
                detail="message não pode ser vazio.",
            )

        job = {
            "type": MSG_JOB,
            "id": uuid.uuid4().hex,
            "message": text,
            "history": history,
            "options": {"auto": payload.auto},
        }

        try:
            result = manager.call(job)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Worker indisponível: {exc}",
            ) from None

        if not result.get("ok"):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Turno não concluído: {result.get('error') or 'desconhecido'}",
            )

        reply = result.get("reply") or ""
        store.append(session_id, "user", text)
        store.append(session_id, "assistant", reply)

        worker = manager.status()

        return {
            "session_id": session_id,
            "reply": reply,
            "events": result.get("events", []),
            "worker_pid": worker.get("pid"),
        }

    return app


def run_server(
    manager: Any,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    log_level: str = "warning",
) -> int:
    """Sobe o servidor HTTP (uvicorn). Retorna código de saída."""
    try:
        import uvicorn
    except ImportError:
        print(
            "ERRO: uvicorn não instalado. Rode: pip install uvicorn",
            file=sys.stderr,
        )
        return 1

    uvicorn.run(
        create_app(manager),
        host=host,
        port=port,
        log_level=log_level,
    )
    return 0
