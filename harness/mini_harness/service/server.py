"""Serviço HTTP: sessões de chat + supervisão do worker."""

from __future__ import annotations

import copy
import json
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from .manager import WorkerCancelled, WorkerTimeout
from .protocol import MSG_JOB
from ..history import drop_leading_non_user, slide_in_blocks

SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


def _tail_history(
    history: list[dict[str, str]], limit: int
) -> list[dict[str, str]]:
    """Cauda do histórico do chat, cortada em blocos e alinhada em `user`.

    Mantém o payload do job (serviço -> worker) previsível: o histórico
    completo continua guardado em `/sessions/{id}`, mas o modelo só vê a
    cauda. O corte é em blocos (ver `history.slide_in_blocks`) para o prefixo
    do prompt ficar estável entre turnos e o cache do provedor bater.
    """
    if limit <= 0 or len(history) <= limit:
        return list(history)

    return drop_leading_non_user(slide_in_blocks(history, limit))


def _log_preview(value: Any, limit: int = 200) -> str:
    """Texto em uma linha só (quebras viram espaço), truncado.

    Sem isso um resultado multi-linha de ferramenta quebraria o formato do
    log — cada linha do conteúdo apareceria sem timestamp.
    """
    texto = " ".join(str(value).split())

    if len(texto) <= limit:
        return texto

    return texto[: limit - 1] + "…"


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    auto: bool = False
    allow_dangerous: bool = False
    model: str | None = None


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
    # Resíduo do que já foi lido na sessão (arquivo → faixas de linhas). Vive
    # aqui porque o histórico do chat só guarda user/assistant: sem isto o
    # modelo relê tudo em cada turno (ver `readmap`).
    read_map: dict[str, list[list[int]]] = field(default_factory=dict)


class SessionStore:
    """Sessões do chat. Vive no serviço (não no worker).

    Como o estado fica aqui, o worker pode ser trocado a qualquer momento
    (hot reload) sem perder conversa, canal nem memória dos agentes.
    """

    def __init__(self, persist_dir: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, SessionState] = {}
        self._persist_dir = Path(persist_dir) if persist_dir else None

        if self._persist_dir is not None:
            self._persist_dir.mkdir(parents=True, exist_ok=True)
            self._load_all()

    # ------------------------------------------------------------------
    # Persistência (um JSON por sessão; sobrevive a reiniciar o serviço)
    # ------------------------------------------------------------------

    def _path_for(self, session_id: str) -> Path | None:
        if self._persist_dir is None or not SAFE_SESSION_ID.match(session_id):
            return None
        return self._persist_dir / f"{session_id}.json"

    def _load_all(self) -> None:
        assert self._persist_dir is not None

        for path in sorted(self._persist_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue

            if not isinstance(raw, dict):
                continue

            session_id = str(raw.get("session_id") or path.stem)
            history = [
                {"role": item["role"], "content": item["content"]}
                for item in raw.get("history") or []
                if isinstance(item, dict)
                and item.get("role") in ("user", "assistant")
                and isinstance(item.get("content"), str)
            ]
            channel = raw.get("channel") if isinstance(raw.get("channel"), dict) else None
            agent_histories = raw.get("agent_histories")
            agent_histories = agent_histories if isinstance(agent_histories, dict) else {}
            read_map = raw.get("read_map")
            read_map = read_map if isinstance(read_map, dict) else {}

            self._sessions[session_id] = SessionState(
                session_id=session_id,
                created_at=float(raw.get("created_at") or time.time()),
                history=history,
                channel=channel,
                read_map=read_map,
                agent_histories={
                    str(name): [dict(item) for item in items if isinstance(item, dict)]
                    for name, items in agent_histories.items()
                    if isinstance(items, list)
                },
            )

    def _save(self, session: SessionState) -> None:
        target = self._path_for(session.session_id)

        if target is None:
            return

        data = {
            "session_id": session.session_id,
            "created_at": session.created_at,
            "history": session.history,
            "channel": session.channel,
            "agent_histories": session.agent_histories,
            "read_map": session.read_map,
        }

        temp = target.with_name(target.name + ".tmp")

        try:
            temp.write_text(
                json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            temp.replace(target)
        except OSError:
            # persistência é conveniência: falha aqui não derruba o serviço
            pass

    def create(self, session_id: str | None = None) -> str:
        sid = session_id or uuid.uuid4().hex[:12]

        with self._lock:
            session = SessionState(session_id=sid)
            self._sessions[sid] = session
            self._save(session)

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
            self._save(session)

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
                read_map=copy.deepcopy(session.read_map),
            )

    def save_agent_state(
        self,
        session_id: str,
        channel_state: dict[str, Any] | None,
        histories: dict[str, list[dict[str, str]]] | None,
        read_map: dict[str, list[list[int]]] | None = None,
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

            if read_map is not None:
                session.read_map = copy.deepcopy(read_map)

            self._save(session)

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
            session.read_map = {}
            self._save(session)
            return True


def create_app(
    manager: Any,
    *,
    sessions: SessionStore | None = None,
    logger: Any = None,
    history_limit: int = 40,
    auto_approve: bool = False,
) -> FastAPI:
    """Monta a API. `manager` é qualquer objeto com call/reload/status."""
    store = sessions or SessionStore()

    app = FastAPI(title="Skynet Service", version="0.4.0")
    app.state.manager = manager
    app.state.sessions = store
    # Padrão de comandos comuns (HARNESS_AUTO_APPROVE): o cliente lê isso em
    # /status para começar em AUTO sem precisar de --auto em cada chat.
    app.state.auto_approve = bool(auto_approve)

    @app.get("/health")
    def health() -> dict[str, Any]:
        worker = manager.status()
        return {
            "status": "ok" if worker.get("alive") else "degraded",
            "worker": worker,
        }

    @app.get("/status")
    def service_status() -> dict[str, Any]:
        payload = dict(manager.status())
        payload["auto_approve"] = app.state.auto_approve
        return payload

    @app.post("/reload")
    def reload_worker(wait: float = 0.0) -> dict[str, Any]:
        """Recarrega o worker. `wait` = segundos para esperar um turno acabar."""
        result = manager.reload(wait_timeout=wait) if wait > 0 else manager.reload()
        payload = {
            "reloaded": result.reloaded,
            "pid": result.pid,
            "error": result.error,
            "busy": bool(getattr(result, "busy", False)),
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

    @app.post("/sessions/{session_id}/cancel")
    def cancel_session(session_id: str) -> dict[str, Any]:
        """Cancela o turno em andamento (há um worker, logo um turno por vez)."""
        if not store.exists(session_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sessão não encontrada: {session_id}",
            )

        cancelled = (
            bool(manager.cancel(session_id=session_id))
            if hasattr(manager, "cancel")
            else False
        )

        if logger is not None:
            logger.info("CANCEL sessao=%s cancelled=%s", session_id, cancelled)

        return {"session_id": session_id, "cancelled": cancelled}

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
            "session_id": session_id,
            "message": text,
            "history": _tail_history(state.history, history_limit),
            "channel_state": state.channel,
            "histories": state.agent_histories,
            "read_map": state.read_map,
            "options": {
                "auto": payload.auto,
                "allow_dangerous": payload.allow_dangerous,
                "model": (payload.model or "").strip() or None,
            },
        }

        inicio = time.time()

        if logger is not None:
            logger.info(
                "SESSAO %s turno inicio | job=%s auto=%s danger=%s modelo=%s | msg=%s",
                session_id,
                job["id"][:8],
                payload.auto,
                payload.allow_dangerous,
                job["options"]["model"] or "padrão",
                _log_preview(text, 120),
            )

        try:
            result = manager.call(job)
        except WorkerCancelled as exc:
            if logger is not None:
                logger.warning("SESSAO %s turno cancelado (409): %s", session_id, exc)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Turno cancelado: {exc}",
            ) from None
        except WorkerTimeout as exc:
            if logger is not None:
                logger.warning(
                    "SESSAO %s turno 504 (timeout em %.1fs): %s",
                    session_id,
                    time.time() - inicio,
                    exc,
                )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=f"Tempo esgotado: {exc}",
            ) from None
        except Exception as exc:
            if logger is not None:
                logger.error("SESSAO %s turno 503 (worker indisponível): %s", session_id, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Worker indisponível: {exc}",
            ) from None

        reply = str(result.get("reply") or "")
        ok = bool(result.get("ok"))
        error_text = str(result.get("error") or "desconhecido")

        # O turno entra no histórico MESMO quando falha: a resposta que o
        # agente já tinha produzido (ou o motivo) não pode desaparecer junto
        # com o HTTP 502 — sem isso /history ficava sem nada e o próximo turno
        # não sabia o que houve.
        store.append(session_id, "user", text)
        store.append(
            session_id,
            "assistant",
            reply if reply.strip() else f"[turno não concluído: {error_text}]",
        )
        store.save_agent_state(
            session_id,
            result.get("channel_state"),
            result.get("histories"),
            result.get("read_map"),
        )

        if not ok:
            if logger is not None:
                logger.error(
                    "SESSAO %s turno 502 (não concluído em %.1fs): %s",
                    session_id,
                    time.time() - inicio,
                    error_text,
                )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Turno não concluído: {error_text}",
            )

        worker = manager.status()
        events = result.get("events", [])

        if logger is not None:
            for event in events:
                if event.get("type") == "channel":
                    logger.info(
                        "CANAL %s -> %s: %s",
                        event.get("sender"),
                        ", ".join(event.get("recipients") or []),
                        _log_preview(event.get("content")),
                    )
                else:
                    quem = f"{event.get('agent')} " if event.get("agent") else ""
                    logger.info(
                        "TOOL %s%s: %s",
                        quem,
                        event.get("name"),
                        _log_preview(event.get("result")),
                    )
            logger.info(
                "SESSAO %s turno ok em %.1fs | usage=%s metrics=%s",
                session_id,
                time.time() - inicio,
                result.get("usage") or {},
                result.get("metrics") or {},
            )

        return {
            "session_id": session_id,
            "reply": reply,
            "events": events,
            "usage": result.get("usage") or {},
            "metrics": result.get("metrics") or {},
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
    sessions: SessionStore | None = None,
    logger: Any = None,
    history_limit: int = 40,
    auto_approve: bool = False,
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
        create_app(
            manager,
            sessions=sessions,
            logger=logger,
            history_limit=history_limit,
            auto_approve=auto_approve,
        ),
        host=host,
        port=port,
        log_level=log_level,
    )
    return 0
