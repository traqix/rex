"""Configuração do harness: credenciais, modelo e limites de operação."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

from .agent.constants import READ_MARATHON_LIMIT, STAGNATION_LIMIT, TURN_CEILING

DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

# Teto de tentativas do cliente do provedor. O SDK já faz backoff exponencial
# entre tentativas: um número enorme aqui viraria espera sem fim em 429/500
# (o turno parecia travado, sem erro e sem log).
MAX_RETRIES_CAP = 10

# harness/mini_harness/config.py -> harness/
HARNESS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = HARNESS_DIR / ".env"


class ConfigError(RuntimeError):
    """Configuração ausente ou inválida."""


_UNLIMITED_WORDS = frozenset(
    {"", "0", "none", "null", "unlimited", "ilimitado", "sem limite", "inf", "-1"}
)


def _as_limit(source: Mapping[str, str], name: str) -> int | None:
    """Lê um limite opcional: ausente/0/"sem limite" = None (ilimitado)."""
    raw = source.get(name)

    if raw is None or str(raw).strip().lower() in _UNLIMITED_WORDS:
        return None

    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigError(
            f"{name} deve ser um inteiro (0 = sem limite); recebido: {raw!r}"
        ) from None

    return value if value > 0 else None


def _as_int(source: Mapping[str, str], name: str, default: int) -> int:
    raw = source.get(name)
    if raw is None or not str(raw).strip():
        return default

    try:
        return int(str(raw).strip())
    except ValueError:
        raise ConfigError(
            f"{name} deve ser um número inteiro; recebido: {raw!r}"
        ) from None


def _as_retries(source: Mapping[str, str], name: str, default: int) -> int:
    """Tentativas do cliente do provedor: 0..`MAX_RETRIES_CAP`."""
    valor = _as_int(source, name, default)

    return max(0, min(valor, MAX_RETRIES_CAP))


def _as_float(source: Mapping[str, str], name: str, default: float) -> float:
    raw = source.get(name)
    if raw is None or not str(raw).strip():
        return default

    try:
        return float(str(raw).strip())
    except ValueError:
        raise ConfigError(
            f"{name} deve ser um número; recebido: {raw!r}"
        ) from None


_TRUE_WORDS = frozenset({"1", "true", "sim", "on", "yes", "y", "ligado", "ligar"})


def _as_bool(source: Mapping[str, str], name: str, default: bool = False) -> bool:
    """Lê uma chave booleana: ausente/vazio = `default`; o resto é sim/não."""
    raw = source.get(name)

    if raw is None or not str(raw).strip():
        return default

    return str(raw).strip().lower() in _TRUE_WORDS


@dataclass(frozen=True)
class Config:
    """Parâmetros de execução do agente.

    É imutável por design: mudanças pontuais são feitas com
    `dataclasses.replace`.
    """

    workspace: Path
    api_key: str = ""
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    timeout: float = 120.0
    max_retries: int = 2
    # 400 "Provider returned error" (falha transitória do provedor upstream):
    # retentativas extras e espera (s) entre elas antes de virar erro.
    provider_error_retries: int = 2
    provider_error_wait: float = 60.0
    max_turns: int | None = None  # None = sem limite de iterações
    max_turn_tokens: int | None = None  # None/0 = sem limite de tokens por turno
    max_model_calls: int | None = None  # None/0 = sem limite de chamadas por turno
    # Teto de voltas do turno quando `max_turns` é None (0 = sem teto).
    turn_ceiling: int = TURN_CEILING or 0
    # Espera (s) e tentativas extras em erro transitório do provedor (400/429
    # que o SDK não reentrega). Ver `OpenRouterLLM`.
    rate_limit_wait: float = 30.0
    rate_limit_retries: int = 3
    max_tokens: int = 0  # 0 = SEM limite (o harness não manda `max_tokens`)
    max_read_bytes: int = 500_000
    max_write_bytes: int = 500_000
    command_timeout: int = 120
    turn_timeout: float = 86400.0  # tempo máximo de um turno no serviço (s)
    history_limit: int = 40      # mensagens de histórico enviadas ao modelo
    max_tool_chars: int = 16000  # quanto de um resultado de ferramenta entra no contexto
    tool_keep_full: int = 8      # quantos resultados de ferramenta ficam inteiros
    context_budget: int = 600_000  # teto de chars do contexto do turno (0 = sem teto)
    # Voltas SEGUIDAS só lendo/buscando antes de fechar o turno
    # (`READ_MARATHON_LIMIT`); 0 = desligado.
    read_marathon_limit: int = READ_MARATHON_LIMIT
    # Voltas SEGUIDAS sem informação nova antes de fechar o turno
    # (`STAGNATION_LIMIT`); 0 = desligado.
    stagnation_limit: int = STAGNATION_LIMIT
    # Outline primeiro: nomes (nome+assinatura+doc+linhas) dos candidatos antes
    # do código; corpo só dos melhores. False = formato antigo (só corpos).
    context_outline: bool = True
    # Prazo da FILA: quanto um turno espera por um worker livre antes do 504
    # ("fila: outro turno em andamento"). 0 = usa o prazo do turno.
    queue_timeout: float = 300.0
    auto_approve: bool = False

    @classmethod
    def load(
        cls,
        workspace: str | Path | None = None,
        env_file: str | Path | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        require_api_key: bool = True,
    ) -> "Config":
        """Monta a configuração a partir do `.env` e das variáveis de ambiente.

        Precedência: variáveis de ambiente > arquivo `.env` > padrões.

        `environ` permite injetar um ambiente isolado em testes, evitando
        depender do processo atual.
        """
        env_path = Path(env_file) if env_file is not None else DEFAULT_ENV_FILE

        values: dict[str, str] = {}
        if env_path.is_file():
            values.update(
                {
                    key: value
                    for key, value in dotenv_values(env_path).items()
                    if value is not None
                }
            )

        values.update(
            {
                key: str(value)
                for key, value in (environ if environ is not None else os.environ).items()
                if value is not None
            }
        )

        api_key = (values.get("OPENROUTER_API_KEY") or "").strip()
        if require_api_key and not api_key:
            raise ConfigError(
                "OPENROUTER_API_KEY não encontrada. "
                f"Defina-a em {env_path} ou no ambiente."
            )

        root = Path(workspace).resolve() if workspace else Path.cwd().resolve()

        return cls(
            workspace=root,
            api_key=api_key,
            model=(values.get("MODEL") or DEFAULT_MODEL).strip(),
            base_url=(values.get("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL).strip(),
            timeout=_as_float(values, "HARNESS_TIMEOUT", 120.0),
            max_retries=_as_retries(values, "HARNESS_MAX_RETRIES", 2),
            # 400 "Provider returned error": quase sempre transitório — o
            # OpenRouter recomenda tentar de novo antes de desistir do turno.
            provider_error_retries=max(
                0, _as_int(values, "HARNESS_PROVIDER_ERROR_RETRIES", 2)
            ),
            provider_error_wait=max(
                0.0, _as_float(values, "HARNESS_PROVIDER_ERROR_WAIT", 10.0)
            ),
            max_turns=_as_limit(values, "HARNESS_MAX_TURNS"),
            max_turn_tokens=_as_limit(values, "HARNESS_MAX_TURN_TOKENS"),
            max_model_calls=_as_limit(values, "HARNESS_MAX_MODEL_CALLS"),
            turn_ceiling=max(
                0,
                _as_int(values, "HARNESS_TURN_CEILING", TURN_CEILING or 0),
            ),
            rate_limit_wait=max(
                0.0, _as_float(values, "HARNESS_RATE_LIMIT_WAIT", 30.0)
            ),
            rate_limit_retries=max(
                0, _as_int(values, "HARNESS_RATE_LIMIT_RETRIES", 3)
            ),
            # 0 (padrão) = sem limite: o provedor decide; teto baixo era o que
            # cortava a resposta em `finish_reason=length` e virava
            # "(resposta vazia)" sem erro nenhum.
            max_tokens=max(0, _as_int(values, "HARNESS_MAX_TOKENS", 0)),
            max_read_bytes=_as_int(values, "HARNESS_MAX_READ_BYTES", 500_000),
            max_write_bytes=_as_int(values, "HARNESS_MAX_WRITE_BYTES", 500_000),
            command_timeout=_as_int(values, "HARNESS_COMMAND_TIMEOUT", 120),
            turn_timeout=_as_float(values, "HARNESS_TURN_TIMEOUT", 86400.0),
            history_limit=_as_int(values, "HARNESS_HISTORY_LIMIT", 40),
            max_tool_chars=_as_int(values, "HARNESS_MAX_TOOL_CHARS", 16000),
            tool_keep_full=_as_int(values, "HARNESS_TOOL_KEEP_FULL", 8),
            context_budget=_as_int(values, "HARNESS_CONTEXT_BUDGET", 600_000),
            read_marathon_limit=max(
                0,
                _as_int(
                    values, "HARNESS_READ_MARATHON_LIMIT", READ_MARATHON_LIMIT
                ),
            ),
            stagnation_limit=max(
                0,
                _as_int(values, "HARNESS_STAGNATION_LIMIT", STAGNATION_LIMIT),
            ),
            context_outline=_as_bool(values, "HARNESS_CONTEXT_OUTLINE", True),
            queue_timeout=max(0.0, _as_float(values, "HARNESS_QUEUE_TIMEOUT", 300.0)),
            auto_approve=_as_bool(values, "HARNESS_AUTO_APPROVE", False),
        )

    def with_overrides(self, **changes) -> "Config":
        """Retorna uma cópia com campos alterados (ignora valores None)."""
        clean = {key: value for key, value in changes.items() if value is not None}
        return replace(self, **clean) if clean else self
