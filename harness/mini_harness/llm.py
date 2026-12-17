"""Adaptador do cliente OpenRouter (API compatível com OpenAI)."""

from __future__ import annotations

from typing import Any, Optional, Protocol


class LLMError(RuntimeError):
    """Falha ao consultar o modelo."""


class LLM(Protocol):
    """Contrato mínimo consumido pelo `Agent`."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8000,
    ) -> dict[str, Any]:
        """Devolve a mensagem do assistente já em formato de dicionário."""
        ...


def normalize_assistant_message(message: Any) -> dict[str, Any]:
    """Reduz a mensagem do SDK ao formato mínimo aceito de volta na API.

    Mantém apenas `role`, `content` e `tool_calls`, garantindo que
    `content` exista (a API recusa a chave ausente ao reenviar o histórico).
    """
    content = getattr(message, "content", None)

    data: dict[str, Any] = {
        "role": getattr(message, "role", None) or "assistant",
        "content": content or "",
    }

    tool_calls = getattr(message, "tool_calls", None) or []
    if tool_calls:
        data["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in tool_calls
        ]

    return data


def _int_or_none(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def extract_usage(response: Any) -> dict[str, int]:
    """Lê os contadores de tokens da resposta (dict ou objeto do SDK).

    Inclui `cached_tokens` quando o provedor informa (OpenAI/OpenRouter põem
    em `usage.prompt_tokens_details.cached_tokens`; outros no topo do
    `usage`): é o que permite medir se o cache de prompt está batendo.
    """
    usage = getattr(response, "usage", None)

    if usage is None and isinstance(response, dict):
        usage = response.get("usage")

    if usage is None:
        return {}

    data: dict[str, int] = {}

    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = _int_or_none(
            usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        )

        if value is not None:
            data[key] = value

    cached = _cached_tokens(usage)

    if cached is not None:
        data["cached_tokens"] = cached

    return data


def _cached_tokens(usage: Any) -> Optional[int]:
    """`cached_tokens` em qualquer dos dois formatos conhecidos."""
    direto = _int_or_none(
        usage.get("cached_tokens")
        if isinstance(usage, dict)
        else getattr(usage, "cached_tokens", None)
    )

    if direto is not None:
        return direto

    details = (
        usage.get("prompt_tokens_details")
        if isinstance(usage, dict)
        else getattr(usage, "prompt_tokens_details", None)
    )

    if details is None:
        return None

    return _int_or_none(
        details.get("cached_tokens")
        if isinstance(details, dict)
        else getattr(details, "cached_tokens", None)
    )


class OpenRouterLLM:
    """Cliente real. A importação do SDK é tardia (testes não precisam dele)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout: float = 120.0,
        max_retries: int = 2,
        client: Optional[Any] = None,
    ) -> None:
        self.model = model

        if client is not None:
            self._client = client
            return

        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - depende do ambiente
            raise LLMError(
                "Pacote 'openai' não instalado. Rode: pip install openai"
            ) from exc

        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
        )

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8000,
    ) -> dict[str, Any]:
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                max_tokens=max_tokens,
            )
        except Exception as exc:
            raise LLMError(f"Falha na chamada ao modelo: {exc}") from exc

        try:
            message = response.choices[0].message
        except (AttributeError, IndexError, TypeError) as exc:
            raise LLMError("Resposta do modelo sem 'choices[0].message'.") from exc

        data = normalize_assistant_message(message)
        usage = extract_usage(response)

        if usage:
            data["usage"] = usage

        return data
