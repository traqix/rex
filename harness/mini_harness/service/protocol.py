"""Protocolo JSON-lines entre o serviço (supervisor) e o worker."""

from __future__ import annotations

import json
from typing import Any

MSG_READY = "ready"
MSG_PING = "ping"
MSG_PONG = "pong"
MSG_JOB = "job"
MSG_PROGRESS = "progress"  # andamento do turno (antes do `result`)
MSG_RESULT = "result"
MSG_ERROR = "error"
MSG_SHUTDOWN = "shutdown"
MSG_BYE = "bye"

# Sintético: fim do stdout do worker (não vem do protocolo).
MSG_EOF = "eof"


class ProtocolError(RuntimeError):
    """Linha fora do protocolo."""


def encode(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def decode(line: str) -> dict[str, Any]:
    try:
        payload = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"JSON inválido: {exc.msg}") from None

    if not isinstance(payload, dict):
        raise ProtocolError("esperado um objeto JSON")

    kind = payload.get("type")
    if not isinstance(kind, str) or not kind:
        raise ProtocolError("mensagem sem 'type'")

    return payload
