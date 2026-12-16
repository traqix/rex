"""Canal de mensagens entre agentes: para todos ou só para alguns.

Entregas são resolvidas no envio: `"*"` vira a lista explícita de todos os
participantes (exceto o remetente). Cada participante tem seu próprio
cursor de leitura, então ler mensagens não "rouba" as dos colegas.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable

ALL = "*"


class ChannelError(RuntimeError):
    """Erro previsto do canal (vira texto de ferramenta para o agente)."""


@dataclass(frozen=True)
class Message:
    id: int
    sender: str
    recipients: tuple[str, ...]
    content: str
    created_at: float = field(default_factory=time.time)

    def line(self) -> str:
        return (
            f"#{self.id} {self.sender} -> {', '.join(self.recipients)}: {self.content}"
        )

    def as_event(self) -> dict:
        return {
            "type": "channel",
            "id": self.id,
            "sender": self.sender,
            "recipients": list(self.recipients),
            "content": self.content,
        }


class Channel:
    """Canal com histórico e cursor de leitura por participante."""

    def __init__(self, participants: Iterable[str] = ()) -> None:
        self._participants: list[str] = []
        self._cursors: dict[str, int] = {}
        self._messages: list[Message] = []

        for name in participants:
            self.register(name)

    # ------------------------------------------------------------------
    # Participantes
    # ------------------------------------------------------------------

    def register(self, name: str) -> None:
        name = (name or "").strip()

        if not name:
            raise ChannelError("Nome de participante vazio.")

        if name in self._participants:
            raise ChannelError(f"Participante já registrado: {name}")

        self._participants.append(name)
        self._cursors[name] = 0

    @property
    def participants(self) -> tuple[str, ...]:
        return tuple(self._participants)

    def __contains__(self, name: str) -> bool:
        return name in self._participants

    # ------------------------------------------------------------------
    # Envio
    # ------------------------------------------------------------------

    def resolve_recipients(self, sender: str, recipients) -> tuple[str, ...]:
        """Traduz `to` (str, lista ou "*") para a lista final de destinatários."""
        if sender not in self._participants:
            raise ChannelError(f"Remetente não registrado: {sender}")

        if recipients is None:
            raw = [ALL]
        elif isinstance(recipients, str):
            raw = [item for item in recipients.split(",") if item.strip()] or [ALL]
        else:
            raw = list(recipients)

        items = [str(item).strip() for item in raw if str(item).strip()]

        if not items:
            raise ChannelError(
                "Informe ao menos um destinatário (ou ['*'] para todos)."
            )

        if ALL in items:
            targets = [name for name in self._participants if name != sender]

            if not targets:
                raise ChannelError("Não há outros participantes no canal.")

            return tuple(targets)

        resolved: list[str] = []

        for name in items:
            if name not in self._participants:
                raise ChannelError(f"Participante desconhecido: {name}")

            if name not in resolved:
                resolved.append(name)

        return tuple(resolved)

    def send(self, sender: str, recipients, content: str) -> Message:
        content = (content or "").strip()

        if not content:
            raise ChannelError("Mensagem vazia.")

        targets = self.resolve_recipients(sender, recipients)

        message = Message(
            id=len(self._messages) + 1,
            sender=sender,
            recipients=targets,
            content=content,
        )
        self._messages.append(message)
        return message

    # ------------------------------------------------------------------
    # Leitura
    # ------------------------------------------------------------------

    def inbox(self, name: str) -> list[Message]:
        """Mensagens ainda não lidas por `name` (não avança o cursor)."""
        if name not in self._participants:
            raise ChannelError(f"Participante desconhecido: {name}")

        cursor = self._cursors[name]

        return [
            message
            for message in self._messages
            if message.id > cursor and name in message.recipients
        ]

    def drain(self, name: str) -> list[Message]:
        """Entrega as mensagens não lidas e avança o cursor de `name`."""
        pending = self.inbox(name)

        if pending:
            self._cursors[name] = pending[-1].id

        return pending

    def has_pending(self) -> bool:
        """Existe mensagem não lida para algum participante?"""
        return any(self.inbox(name) for name in self._participants)

    def pending_for(self, name: str) -> bool:
        return bool(self.inbox(name))

    def history(self) -> list[Message]:
        return list(self._messages)

    def transcript(self) -> str:
        if not self._messages:
            return "(canal vazio)"

        return "\n".join(message.line() for message in self._messages)
