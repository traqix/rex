"""O freio de maratona de leitura é configurável (`HARNESS_READ_MARATHON_LIMIT`).

Antes o valor era só a constante do módulo (16) e não havia como desligar:
um turno que só precisasse ler (ex.: pesquisar/documentar) fechava em 16
voltas com a resposta de parada. Agora:

- `Config.read_marathon_limit` lê `HARNESS_READ_MARATHON_LIMIT` (0 = desliga);
- `Agent(read_marathon_limit=...)` usa esse número (None = constante);
- `marathon_result(limit=...)` só fecha o turno quando `streak >= limit`.
"""

from __future__ import annotations

from mini_harness.agent import STOP_COMPLETED, STOP_READ_MARATHON
from mini_harness.config import Config
from mini_harness.agent.constants import READ_MARATHON_LIMIT
from mini_harness.agent.marathon import marathon_result

from ._test_mini_harness_support import _chamada, make_agent


# ----------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------

def _config(tmp_path, **env):
    ambiente = {"OPENROUTER_API_KEY": "x"}
    ambiente.update(env)
    return Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ=ambiente,
    )


def test_config_le_o_limite_do_ambiente(tmp_path):
    assert _config(tmp_path).read_marathon_limit == READ_MARATHON_LIMIT
    assert _config(tmp_path, HARNESS_READ_MARATHON_LIMIT="60").read_marathon_limit == 60
    assert _config(tmp_path, HARNESS_READ_MARATHON_LIMIT="0").read_marathon_limit == 0
    # negativo não faz sentido: vira 0 (desligado), nunca "fecha sempre".
    assert _config(tmp_path, HARNESS_READ_MARATHON_LIMIT="-3").read_marathon_limit == 0


# ----------------------------------------------------------------------
# marathon_result
# ----------------------------------------------------------------------

def _resultado(streak: int, limit: int | None):
    return marathon_result(
        streak=streak,
        last_text="lendo",
        turns=streak,
        executed=[],
        usage={},
        metrics={},
        limit=limit,
    )


def test_limit_none_usa_a_constante_do_modulo():
    assert _resultado(READ_MARATHON_LIMIT - 1, None) is None
    parada = _resultado(READ_MARATHON_LIMIT, None)
    assert parada is not None and parada.stopped_reason == STOP_READ_MARATHON


def test_limit_zero_desliga_o_freio():
    assert _resultado(500, 0) is None


def test_limit_do_agente_manda_na_mensagem():
    parada = _resultado(7, 7)
    assert parada is not None
    assert "7 voltas" in parada.final_message


# ----------------------------------------------------------------------
# Agent
# ----------------------------------------------------------------------

def _agente_so_leitura(tmp_path, voltas: int, **kwargs):
    for indice in range(voltas):
        (tmp_path / f"f{indice}.txt").write_text(f"c{indice}", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(voltas)
    ] + [{"role": "assistant", "content": "fim"}]

    return make_agent(tmp_path, *respostas, **kwargs)


def test_agente_com_limit_maior_le_mais_voltas(tmp_path):
    agent, _ = _agente_so_leitura(tmp_path, 20, read_marathon_limit=30)

    resultado = agent.run("leia tudo")

    assert resultado.stopped_reason == STOP_COMPLETED
    assert resultado.turns == 21


def test_agente_com_limit_zero_nao_para_por_maratona(tmp_path):
    agent, _ = _agente_so_leitura(tmp_path, 25, read_marathon_limit=0)

    resultado = agent.run("leia tudo")

    assert resultado.stopped_reason == STOP_COMPLETED


def test_agente_sem_parametro_usa_a_constante(tmp_path):
    agent, _ = _agente_so_leitura(tmp_path, READ_MARATHON_LIMIT + 4)

    resultado = agent.run("leia tudo")

    assert resultado.stopped_reason == STOP_READ_MARATHON
    assert resultado.turns == READ_MARATHON_LIMIT
