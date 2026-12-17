"""Diagnóstico visível: resposta vazia diz o motivo, turno falho entra no
histórico, e o freio de estagnação é configurável (`HARNESS_STAGNATION_LIMIT`).

Cada teste aqui cobre um "trancamento" do DIAGRAMA-COMUNICACAO.md:

- B1: resposta vazia sem motivo na tela (parecia travamento);
- A6: turno não concluído (HTTP 502) apagava a resposta do histórico;
- B4: estagnação fixa em 10 voltas, sem como desligar.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from mini_harness.agent import STOP_COMPLETED, STOP_STAGNATED
from mini_harness.agent.constants import STAGNATION_LIMIT
from mini_harness.cli import build_agent
from mini_harness.client_repl import chat_repl
from mini_harness.config import Config
from mini_harness.llm import OpenRouterLLM, extract_finish_reason
from mini_harness.service.server import SessionStore, create_app

from ._test_mini_harness_support import ScriptedLLM, _chamada, make_agent
from ._test_service_support import FakeManager


def _config(tmp_path, **env):
    ambiente = {"OPENROUTER_API_KEY": "x"}
    ambiente.update(env)
    return Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ=ambiente,
    )


# ----------------------------------------------------------------------
# B1 — cliente explica a resposta vazia
# ----------------------------------------------------------------------

def test_cliente_explica_resposta_vazia_com_o_motivo():
    class Stub:
        url = "http://teste"

        def create_session(self):
            return "s1"

        def status(self):
            return {"workspace": None}

        def send(self, session_id, message, **kwargs):
            return {
                "reply": "",
                "stopped_reason": "completed",
                "events": [],
                "usage": {},
            }

    impresso: list[str] = []
    entradas = iter(["oi", "/exit"])

    assert (
        chat_repl(Stub(), read=lambda prompt: next(entradas), out=impresso.append)
        == 0
    )

    vazias = [linha for linha in impresso if "(resposta vazia)" in linha]
    assert vazias, impresso
    assert "completed" in vazias[0]


def test_cliente_nao_mexe_com_resposta_normal():
    class Stub:
        url = "http://teste"

        def create_session(self):
            return "s1"

        def status(self):
            return {"workspace": None}

        def send(self, session_id, message, **kwargs):
            return {"reply": "Feito.", "events": [], "usage": {}}

    impresso: list[str] = []
    entradas = iter(["faz", "/exit"])

    assert (
        chat_repl(Stub(), read=lambda prompt: next(entradas), out=impresso.append)
        == 0
    )

    assert any(linha.strip() == "Feito." for linha in impresso)
    assert not any("(resposta vazia)" in linha for linha in impresso)


# ----------------------------------------------------------------------
# B4 — estagnação configurável
# ----------------------------------------------------------------------

def test_config_le_harness_stagnation_limit(tmp_path):
    assert _config(tmp_path).stagnation_limit == STAGNATION_LIMIT
    assert _config(tmp_path, HARNESS_STAGNATION_LIMIT="30").stagnation_limit == 30
    assert _config(tmp_path, HARNESS_STAGNATION_LIMIT="0").stagnation_limit == 0
    # negativo vira 0 (desligado), nunca "fecha em toda volta"
    assert _config(tmp_path, HARNESS_STAGNATION_LIMIT="-5").stagnation_limit == 0


def test_build_agent_repassa_o_limite_de_estagnacao(tmp_path):
    config = _config(tmp_path, HARNESS_STAGNATION_LIMIT="30")

    agent = build_agent(
        config,
        llm=ScriptedLLM(),
        approver=lambda command, dangerous: False,
        out=lambda mensagem: None,
    )

    assert agent.stagnation_limit == 30


def _agente_repetindo(tmp_path, vezes: int, **kwargs):
    (tmp_path / "a.txt").write_text("oi", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": "a.txt"}, ident=f"c{indice}")
        for indice in range(vezes)
    ]
    respostas.append({"role": "assistant", "content": "fim"})

    return make_agent(tmp_path, *respostas, **kwargs)


def test_estagnacao_padrao_fecha_o_turno(tmp_path):
    agent, _ = _agente_repetindo(tmp_path, STAGNATION_LIMIT + 4)

    resultado = agent.run("leia a.txt")

    assert resultado.stopped_reason == STOP_STAGNATED
    assert resultado.turns <= STAGNATION_LIMIT + 2


def test_estagnacao_zero_nao_fecha_o_turno(tmp_path):
    agent, _ = _agente_repetindo(tmp_path, 14, stagnation_limit=0)

    resultado = agent.run("leia a.txt")

    assert resultado.stopped_reason == STOP_COMPLETED


def test_stagnation_limit_none_usa_a_constante(tmp_path):
    agent, _ = _agente_repetindo(tmp_path, STAGNATION_LIMIT + 4, stagnation_limit=None)

    resultado = agent.run("leia a.txt")

    assert resultado.stopped_reason == STOP_STAGNATED


# ----------------------------------------------------------------------
# A6 — turno não concluído entra no histórico
# ----------------------------------------------------------------------

class _ManagerFalho(FakeManager):
    def __init__(self, reply: str = "resposta parcial") -> None:
        super().__init__()
        self.reply = reply

    def call(self, payload, timeout=None):
        self.jobs.append(payload)
        return {
            "type": "result",
            "id": payload.get("id"),
            "ok": False,
            "reply": self.reply,
            "events": [],
            "usage": {},
            "error": "llm_error: modelo caiu",
        }


def test_turno_nao_concluido_entra_no_historico_e_ainda_devolve_502():
    store = SessionStore()
    client = TestClient(create_app(_ManagerFalho(), sessions=store))
    session_id = client.post("/sessions").json()["session_id"]

    resposta = client.post(f"/sessions/{session_id}/messages", json={"message": "faz"})

    assert resposta.status_code == 502

    historico = client.get(f"/sessions/{session_id}").json()["history"]
    assert [item["role"] for item in historico] == ["user", "assistant"]
    assert historico[0]["content"] == "faz"
    assert historico[1]["content"] == "resposta parcial"


def test_turno_nao_concluido_sem_resposta_grava_o_motivo():
    store = SessionStore()
    client = TestClient(create_app(_ManagerFalho(reply=""), sessions=store))
    session_id = client.post("/sessions").json()["session_id"]

    resposta = client.post(f"/sessions/{session_id}/messages", json={"message": "faz"})

    assert resposta.status_code == 502

    historico = client.get(f"/sessions/{session_id}").json()["history"]
    assert historico[-1]["role"] == "assistant"
    assert historico[-1]["content"] == "[turno não concluído: llm_error: modelo caiu]"


# ----------------------------------------------------------------------
# Resposta vazia de verdade: corte no teto de tokens (finish_reason=length)
# ----------------------------------------------------------------------

def test_llm_expoe_finish_reason():
    from types import SimpleNamespace

    message = SimpleNamespace(role="assistant", content="", tool_calls=None)
    choice = SimpleNamespace(message=message, finish_reason="length")
    response = SimpleNamespace(choices=[choice], usage=None)
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: response)
        )
    )

    llm = OpenRouterLLM(api_key="k", model="m", client=client)

    saida = llm.complete([{"role": "user", "content": "oi"}], [], 100)

    assert saida["finish_reason"] == "length"
    assert extract_finish_reason(response) == "length"
    # sem `finish_reason` na resposta, a chave nem aparece (não polui a API)
    assert extract_finish_reason(SimpleNamespace(choices=[])) == ""


def test_resposta_cortada_no_teto_de_tokens_vira_parada_explicada(tmp_path):
    from mini_harness.agent import STOP_LLM_TRUNCATED

    agent, _ = make_agent(
        tmp_path,
        {"role": "assistant", "content": "", "finish_reason": "length"},
        max_tokens=8000,
    )

    resultado = agent.run("escreva um arquivo")

    assert resultado.stopped_reason == STOP_LLM_TRUNCATED
    assert "HARNESS_MAX_TOKENS" in resultado.final_message
    assert "8000" in resultado.final_message


def test_resposta_vazia_sem_corte_tambem_explica(tmp_path):
    from mini_harness.agent import STOP_EMPTY_REPLY

    agent, _ = make_agent(
        tmp_path,
        {"role": "assistant", "content": "", "finish_reason": "stop"},
    )

    resultado = agent.run("escreva um arquivo")

    assert resultado.stopped_reason == STOP_EMPTY_REPLY
    assert resultado.final_message.strip() != ""
    assert "sem texto" in resultado.final_message


def test_resposta_com_texto_continua_completed(tmp_path):
    agent, _ = make_agent(
        tmp_path,
        {"role": "assistant", "content": "Feito.", "finish_reason": "stop"},
    )

    resultado = agent.run("faz")

    assert resultado.stopped_reason == STOP_COMPLETED
    assert resultado.final_message == "Feito."


def test_parada_por_corte_nao_vira_502_no_servico():
    """Corte de tokens é parada 'macia': o chat recebe o texto explicando."""
    from mini_harness.agent import STOP_LLM_TRUNCATED
    from mini_harness.agent.constants import SOFT_STOPS

    assert STOP_LLM_TRUNCATED in SOFT_STOPS


# ----------------------------------------------------------------------
# Sem limite de tokens + o que o provedor mandou quando vem vazio
# ----------------------------------------------------------------------

def test_max_tokens_padrao_e_sem_limite(tmp_path):
    assert _config(tmp_path).max_tokens == 0
    assert _config(tmp_path, HARNESS_MAX_TOKENS="2000").max_tokens == 2000
    assert _config(tmp_path, HARNESS_MAX_TOKENS="0").max_tokens == 0


def test_llm_nao_manda_max_tokens_quando_limite_e_zero():
    from types import SimpleNamespace

    capturado: dict = {}
    message = SimpleNamespace(role="assistant", content="ok", tool_calls=None)
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=None,
    )

    def create(**kwargs):
        capturado.clear()
        capturado.update(kwargs)
        return response

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    llm = OpenRouterLLM(api_key="k", model="m", client=client)

    llm.complete([{"role": "user", "content": "oi"}], [], 0)
    assert "max_tokens" not in capturado

    llm.complete([{"role": "user", "content": "oi"}], [], 500)
    assert capturado["max_tokens"] == 500


def test_llm_anexa_diagnostico_quando_resposta_vem_vazia():
    from types import SimpleNamespace

    message = SimpleNamespace(
        role="assistant",
        content="",
        tool_calls=None,
        reasoning_content="pensei muito nisso",
    )
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=42, total_tokens=52)
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=usage,
        model="provedor/modelo-x",
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: response))
    )
    llm = OpenRouterLLM(api_key="k", model="m", client=client)

    data = llm.complete([{"role": "user", "content": "oi"}], [], 0)

    diag = data["empty_diagnostics"]
    assert diag["reasoning_chars"] == len("pensei muito nisso")
    assert diag["completion_tokens"] == 42
    assert diag["model"] == "provedor/modelo-x"
    assert diag["finish_reason"] == "stop"


def test_resposta_vazia_diz_o_que_o_provedor_mandou(tmp_path):
    from mini_harness.agent import STOP_EMPTY_REPLY

    agent, _ = make_agent(
        tmp_path,
        {
            "role": "assistant",
            "content": "",
            "finish_reason": "stop",
            "empty_diagnostics": {
                "finish_reason": "stop",
                "reasoning_chars": 1200,
                "completion_tokens": 42,
                "model": "provedor/modelo-x",
            },
        },
    )

    resultado = agent.run("escreva")

    assert resultado.stopped_reason == STOP_EMPTY_REPLY
    for trecho in (
        "reasoning_chars=1200",
        "completion_tokens=42",
        "model=provedor/modelo-x",
        "finish_reason=stop",
    ):
        assert trecho in resultado.final_message, resultado.final_message
