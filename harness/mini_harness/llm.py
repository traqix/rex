"""Adaptador do cliente OpenRouter (API compatível com OpenAI)."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional, Protocol

logger = logging.getLogger("mini-harness")


class LLMError(RuntimeError):
    """Falha ao consultar o modelo."""


def is_bad_request_error(exc: BaseException) -> bool:
    """400 do provedor (`BadRequestError` do SDK ou equivalente).

    O OpenRouter devolve 400 "Provider returned error" quando o provedor
    upstream falha — overload, resposta inválida ou histórico longo
    demais. Detecta sem importar o SDK (que o llm.py só carrega ao criar
    o cliente real): a exceção real carrega `status_code == 400`, e os
    clientes falsos dos testes usam o mesmo atributo ou o nome da classe.
    """
    if getattr(exc, "status_code", None) == 400:
        return True

    return type(exc).__name__ == "BadRequestError"


def is_rate_limit_error(exc: BaseException) -> bool:
    """429 do provedor (`RateLimitError` do SDK ou equivalente)."""
    if getattr(exc, "status_code", None) == 429:
        return True

    return type(exc).__name__ == "RateLimitError"


def retry_after_seconds(exc: BaseException) -> Optional[float]:
    """Segundos do header `Retry-After`, quando o provedor manda."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)

    if headers is None:
        return None

    try:
        raw = headers.get("retry-after")
    except AttributeError:
        return None

    if raw is None:
        return None

    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None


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


def extract_finish_reason(response: Any) -> str:
    """`finish_reason` da primeira escolha ('stop', 'length', ...).

    É o que diz se a resposta foi CORTADA pelo teto de tokens (`length`).
    Antes nada no harness lia isso (só o `mini_code.py` legado): uma resposta
    truncada chegava ao agente como sucesso com texto vazio.
    """
    choices = getattr(response, "choices", None)

    if choices is None and isinstance(response, dict):
        choices = response.get("choices")

    if not choices:
        return ""

    first = choices[0]
    value = (
        first.get("finish_reason")
        if isinstance(first, dict)
        else getattr(first, "finish_reason", None)
    )

    return str(value or "")


def _reasoning_text(message: Any) -> str:
    """Texto de raciocínio que o provedor devolveu fora de `content`.

    Modelos de raciocínio (via OpenRouter) podem vir com `reasoning`,
    `reasoning_content` ou `reasoning_details`; o conteúdo disso é o que
    "sumiu" quando `content` chega vazio e o turno fica sem resposta.
    """
    funcionou: list[str] = []

    for nome in ("reasoning", "reasoning_content", "reasoning_details"):
        valor = (
            message.get(nome)
            if isinstance(message, dict)
            else getattr(message, nome, None)
        )
        if not valor:
            continue
        if isinstance(valor, str):
            funcionou.append(valor)
        elif isinstance(valor, (list, tuple)):
            for item in valor:
                if isinstance(item, str):
                    funcionou.append(item)
                elif isinstance(item, dict):
                    texto = item.get("text") or item.get("summary") or ""
                    if isinstance(texto, str):
                        funcionou.append(texto)

    return "".join(funcionou)


def empty_diagnostics(message: Any, data: dict[str, Any], response: Any) -> dict[str, Any]:
    """O que o provedor mandou quando a mensagem veio sem texto e sem tool."""
    if data.get("content") or data.get("tool_calls"):
        return {}

    diag: dict[str, Any] = {}
    finish = data.get("finish_reason")

    if finish:
        diag["finish_reason"] = str(finish)

    raciocinio = _reasoning_text(message)

    if raciocinio:
        diag["reasoning_chars"] = len(raciocinio)

    usage = data.get("usage") or {}
    completion = usage.get("completion_tokens")

    if isinstance(completion, int) and completion > 0:
        diag["completion_tokens"] = completion

    model = (
        response.get("model")
        if isinstance(response, dict)
        else getattr(response, "model", None)
    )

    if model:
        diag["model"] = str(model)

    return diag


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
        provider_error_retries: int = 2,
        provider_error_wait: float = 10.0,
        rate_limit_wait: float = 30.0,
        rate_limit_retries: int = 3,
        client: Optional[Any] = None,
    ) -> None:
        self.model = model
        # 400 "Provider returned error" só acontece em modelo ":free"; em
        # modelo pago o 400 é erro de verdade e o retry fica desligado.
        self.free_model = str(model).strip().lower().endswith(":free")
        # Retentativa curta antes de virar LLMError: falha transitória do
        # provedor upstream (overload, resposta inválida, histórico longo).
        self.provider_error_retries = max(0, int(provider_error_retries))
        self.provider_error_wait = max(0.0, float(provider_error_wait))
        # 429 (rate limit): o SDK já tenta `max_retries` vezes com backoff; o
        # que sobra vem para cá e espera `rate_limit_wait` antes de insistir.
        self.rate_limit_wait = max(0.0, float(rate_limit_wait))
        self.rate_limit_retries = max(0, int(rate_limit_retries))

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
        max_tokens: int = 0,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }

        # 0/None = SEM limite: `max_tokens` não vai no pedido e o provedor usa
        # o teto dele. Mandar 8000 cortava respostas de modelo que gasta
        # tokens de raciocínio → `content` vazio e turno sem resposta.
        if isinstance(max_tokens, int) and max_tokens > 0:
            kwargs["max_tokens"] = max_tokens

        attempt = 0
        rate_attempt = 0
        while True:
            try:
                response = self._client.chat.completions.create(**kwargs)
                break
            except Exception as exc:
                # 429 do provedor: espera (respeitando `Retry-After` quando
                # vier) e tenta de novo — é isso que evita perder o turno
                # inteiro por um pico de rate limit.
                if is_rate_limit_error(exc) and rate_attempt < self.rate_limit_retries:
                    rate_attempt += 1
                    espera = retry_after_seconds(exc)
                    if espera is None:
                        espera = self.rate_limit_wait
                    logger.warning(
                        "RATE LIMIT 429 (tentativa %s/%s): esperando %.1fs",
                        rate_attempt,
                        self.rate_limit_retries,
                        espera,
                    )
                    time.sleep(espera)
                    continue

                # 400 "Provider returned error" (falha transitória do
                # upstream) só ganha retentativa em modelo ":free" — em
                # modelo pago aborta na hora, como o 429 pago do
                # mini_code.py. Outros erros (rede, autenticação, 500 já
                # retestado pelo SDK) seguem direto para LLMError.
                if (
                    self.free_model
                    and is_bad_request_error(exc)
                    and attempt < self.provider_error_retries
                ):
                    attempt += 1
                    logger.warning(
                        "PROVIDER ERROR 400 (tentativa %s/%s): %s",
                        attempt,
                        self.provider_error_retries,
                        exc,
                    )
                    time.sleep(self.provider_error_wait)
                    continue

                raise LLMError(f"Falha na chamada ao modelo: {exc}") from exc

        try:
            message = response.choices[0].message
        except (AttributeError, IndexError, TypeError) as exc:
            raise LLMError("Resposta do modelo sem 'choices[0].message'.") from exc

        data = normalize_assistant_message(message)
        usage = extract_usage(response)

        if usage:
            data["usage"] = usage

        finish = extract_finish_reason(response)

        if finish:
            # Fica só nesta mensagem: `Agent._clean_assistant` descarta a chave
            # ao guardar no histórico (a API não aceita `finish_reason`).
            data["finish_reason"] = finish

        diag = empty_diagnostics(message, data, response)

        if diag:
            # Mensagem sem texto e sem tool call: o agente usa isto para dizer
            # O QUE o provedor mandou em vez de "resposta vazia" sem motivo.
            data["empty_diagnostics"] = diag
            logger.warning("RESPOSTA VAZIA do provedor: %s", diag)

        return data
