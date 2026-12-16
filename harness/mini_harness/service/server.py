"""Serviço HTTP: sessões de chat + supervisão do worker."""

from __future__ import annotations

import copy
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from .protocol import MSG_JOB


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    auto: bool = False


@dataclass
class SessionState:
    """Estado completo de uma sessão (vive no serviço).

    - history: conversa visível no chat (pares user/assistant);
    - channel: estado do canal da equipe (mensagens + cursores);
    - agent_histories: memória de cada agente entre mensagens do chat.
    """

    session_id: str
    created_at: float = field(default_factory=time.time)
    history: list[dict[str, str]] = field(default_factory=list)
    channel: dict[str, Any] | None = None
    agent_histories: dict[str, list[dict[str, str]]] = field(default_factory=dict)


class SessionStore:
    """Sessões do chat. Vive no serviço (não no worker).

    Como o estado fica aqui, o worker pode ser trocado a qualquer momento
    (hot reload) sem perder conversa, canal nem memória dos agentes.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, SessionState] = {}

    def create(self, session_id: str | None = None) -> str:
        sid = session_id or uuid.uuid4().hex[:12]

        with self._lock:
            self._sessions[sid] = SessionState(session_id=sid)

        return sid

    def sessions(self) -> list[str]:
        with self._lock:
            return list(self._sessions)

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._sessions

    def history(self, session_id: str) -> list[dict[str, str]] | None:
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                return None

            return [dict(item) for item in session.history]

    def append(self, session_id: str, role: str, content: str) -> None:
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                raise KeyError(session_id)

            session.history.append({"role": role, "content": content})

    def state(self, session_id: str) -> SessionState | None:
        """Instantâneo da sessão para montar um job (não muta o guardado)."""
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                return None

            return SessionState(
                session_id=session.session_id,
                created_at=session.created_at,
                history=[dict(item) for item in session.history],
                channel=copy.deepcopy(session.channel),
                agent_histories={
                    name: [dict(item) for item in items]
                    for name, items in session.agent_histories.items()
                },
            )

    def save_agent_state(
        self,
        session_id: str,
        channel_state: dict[str, Any] | None,
        histories: dict[str, list[dict[str, str]]] | None,
    ) -> None:
        """Guarda o canal e a memória dos agentes devolvidos pelo worker."""
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                return

            if channel_state is not None:
                session.channel = copy.deepcopy(channel_state)

            if histories is not None:
                session.agent_histories = {
                    str(name): [dict(item) for item in items]
                    for name, items in histories.items()
                }

    def channel(self, session_id: str) -> dict[str, Any] | None:
        """Estado do canal da sessão (None se a sessão não existe)."""
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                return None

            return copy.deepcopy(session.channel)

    def clear(self, session_id: str) -> bool:
        """Limpa chat, canal e memória dos agentes de uma sessão."""
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                return False

            session.history = []
            session.channel = None
            session.agent_histories = {}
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

    @app.get("/sessions/{session_id}/channel")
    def session_channel(session_id: str) -> dict[str, Any]:
        channel = store.channel(session_id)

        if channel is None and not store.exists(session_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessão não encontrada: {session_id}",
            )

        channel = channel or {}

        return {
            "session_id": session_id,
            "participants": channel.get("participants", []),
            "cursors": channel.get("cursors", {}),
            "messages": channel.get("messages", []),
        }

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
        state = store.state(session_id)

        if state is None:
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

        # O job leva o estado da sessão: o worker é sem estado, então é o
        # serviço quem garante a continuidade (canal + memória dos agentes).
        job = {
            "type": MSG_JOB,
            "id": uuid.uuid4().hex,
            "message": text,
            "history": state.history,
            "channel_state": state.channel,
            "histories": state.agent_histories,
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
        store.save_agent_state(
            session_id,
            result.get("channel_state"),
            result.get("histories"),
        )

        worker = manager.status()

        return {
            "session_id": session_id,
            "reply": reply,
            "events": result.get("events", []),
            "stopped_reason": result.get("stopped_reason"),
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
