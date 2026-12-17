"""Shared setup and fake-model helpers for the worker process."""


from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ..shell import DENIED_AUTO_OFF, DENIED_DANGEROUS

TURN_MARGIN = 25.0


class PluginError(RuntimeError):
    """Plugin ausente ou inválido."""

def turn_deadline(turn_timeout: float) -> float:
    """`time.monotonic()` em que o agente deve parar (folga para responder)."""
    return time.monotonic() + max(5.0, float(turn_timeout) - TURN_MARGIN)

def policy(auto: bool, allow_dangerous: bool):
    """Aprovador e explicação da negativa para turnos que vêm do serviço.

    No serviço não há terminal para perguntar: comandos comuns passam com
    `auto`; os perigosos só com `allow_dangerous` explícito, nunca sozinhos.
    A negativa devolve um texto acionável (o modelo precisa saber que basta
    pedir /auto on em vez de tentar de novo às cegas).
    """

    def approve(command: str, dangerous: bool) -> bool:
        return auto and (not dangerous or allow_dangerous)

    def deny_message(command: str, dangerous: bool) -> str:
        return DENIED_DANGEROUS if (auto and dangerous) else DENIED_AUTO_OFF

    return approve, deny_message

def load_plugin(path: Path):
    """Carrega o plugin num módulo isolado, sempre a partir do fonte.

    O fonte é lido e compilado direto: sem cache de módulo e sem cache de
    bytecode (__pycache__). Em hot reload o mesmo caminho precisa entregar
    código novo mesmo quando mtime e tamanho coincidem.
    """
    path = Path(path).resolve()

    if not path.is_file():
        raise PluginError(f"Plugin não encontrado: {path}")

    name = f"_harness_plugin_{time.time_ns()}"

    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginError(f"Não foi possível ler o plugin {path.name}: {exc}") from exc

    spec = importlib.util.spec_from_file_location(name, path)

    if spec is None:
        raise PluginError(f"Não foi possível preparar o plugin: {path}")

    plugins_dir = str(path.parent)
    if plugins_dir not in sys.path:
        sys.path.insert(0, plugins_dir)

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module

    try:
        code = compile(source, str(path), "exec")
        exec(code, module.__dict__)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise PluginError(
            f"Plugin inválido ({path.name}): {type(exc).__name__}: {exc}"
        ) from exc

    return module

def setup_worker_logging(workspace: Path) -> logging.Logger:
    """Log do worker no MESMO arquivo do serviço — só arquivo, nunca console.

    O stdout do worker é o protocolo JSON-lines: um handler de console ali
    quebraria a conversa com o supervisor. Escrevendo no arquivo, o
    `ANDAMENTO ...` de cada passo do turno aparece em tempo real no
    `.mini-harness/logs/agent.log`, que é onde dá para acompanhar o que o
    agente está fazendo.
    """
    logger = logging.getLogger("harness.worker")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    log_dir = Path(workspace) / ".mini-harness" / "logs"

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            log_dir / "agent.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
    except OSError:  # sem log não impedir o trabalho
        logger.addHandler(logging.NullHandler())
        return logger

    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.setLevel(logging.DEBUG)
    logger.addHandler(handler)

    return logger

def configure_stdio() -> None:
    """Garante UTF-8 no protocolo (o supervisor lê e escreve UTF-8)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is None:
            continue

        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

class FakeLLM:
    """LLM determinístico para exercitar o serviço sem rede.

    - mensagem comum -> "echo: <mensagem> | sys:<hash do prompt>"
    - mensagem iniciada por "tool:" -> primeiro chama list_files("."),
      depois responde no mesmo formato.

    O hash do prompt de sistema permite observar mudanças de plugin/prompt.
    """

    def complete(self, messages, tools, max_tokens=8000):
        last_index = 0
        last_user = ""

        for index, message in enumerate(messages):
            if message.get("role") == "user":
                last_index, last_user = index, message.get("content", "")

        system_text = next(
            (m.get("content", "") for m in messages if m.get("role") == "system"),
            "",
        )
        tag = hashlib.sha1(system_text.encode("utf-8")).hexdigest()[:8]
        first_line = last_user.splitlines()[0] if last_user else ""

        used_tool = any(m.get("role") == "tool" for m in messages[last_index:])

        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        if last_user.startswith("tool:") and not used_tool:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "fake-tool-1",
                        "type": "function",
                        "function": {
                            "name": "list_files",
                            "arguments": json.dumps({"path": "."}),
                        },
                    }
                ],
                "usage": usage,
            }

        return {
            "role": "assistant",
            "content": f"echo: {first_line} | sys:{tag}",
            "usage": usage,
        }
