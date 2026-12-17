"""Teste opcional contra o OpenRouter real.

Desligado por padrão (o modelo é sempre simulado nos outros testes).
Para rodar:

    $env:HARNESS_LIVE = "1"; python -m pytest -q -m live

Gasta alguns tokens — serve para validar chave/modelo/endpoint antes de
confiar no harness.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mini_harness.config import Config, ConfigError
from mini_harness.service.worker import Runner

pytestmark = pytest.mark.live

HARNESS_DIR = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(
    os.getenv("HARNESS_LIVE") != "1",
    reason="defina HARNESS_LIVE=1 para chamar o provedor real",
)
def test_chamada_real_ao_modelo():
    try:
        config = Config.load(workspace=HARNESS_DIR.parent)
    except ConfigError as exc:  # pragma: no cover - depende do ambiente
        pytest.skip(str(exc))

    runner = Runner(
        workspace=HARNESS_DIR.parent,
        config=config,
        plugin_path=HARNESS_DIR / "plugins" / "agent_plugin.py",
        fake_llm=False,
    )

    result = runner.handle(
        {
            "id": "live-1",
            "message": "Responda apenas: ok",
            "history": [],
            "options": {"auto": False},
        }
    )

    assert result["ok"] is True, result
    assert result["reply"].strip()
    assert result["usage"].get("total_tokens", 0) > 0
