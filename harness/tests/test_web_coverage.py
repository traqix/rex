"""Cobertura de URL: o extrato já entregue não volta inteiro ao prompt.

Tudo offline: `urllib.request.urlopen` devolve uma página falsa e o DNS
resolve para um IP público fixo.

O que se garante:

- `normalize_url`/`web_key` canônicos: fragmento fora, host minúsculo, :443
  e :80 implícitos fora, caminho vazio vira `/`;
- `deliveries_from_text` lê `[web_plan] url=…` + `blocos=N entregues=M`;
- `record_delivery` grava a faixa 1..entregues sob a chave `web:<url>`;
- entrega PARCIAL não barra (falta conteúdo), entrega TOTAL barra;
- `web_plan` + `web_fetch` da MESMA URL no mesmo turno: a 2ª chamada volta
  `LEITURA BLOQUEADA` e a página é baixada UMA vez;
- `web_fetch` de OUTRA URL continua funcionando;
- `read_map` (persistido entre turnos) não leva chaves `web:`.
"""

from __future__ import annotations

import urllib.request

import pytest

from mini_harness import webpage, webcoverage
from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.readmap import from_coverage
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

PAGINA = """<!doctype html>
<html><head><title>Doc</title><meta charset="utf-8"></head>
<body><article>
<h1>Ouro da Pagina</h1>
<p>Paragrafo um do conteudo relevante.</p>
<p>Paragrafo dois do conteudo relevante.</p>
</article></body></html>
"""


class _Resposta:
    def __init__(self, corpo: bytes, *, url="https://exemplo.org/doc"):
        self._corpo = corpo
        self.status = 200
        self._url = url
        self.headers = self

    def get_content_type(self):
        return "text/html"

    def get_content_charset(self):
        return "utf-8"

    def geturl(self):
        return self._url

    def read(self, n=-1):
        return self._corpo if n is None or n < 0 else self._corpo[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture()
def site(monkeypatch):
    """Rede falsa; conta quantas vezes a página foi baixada."""
    chamadas: list[str] = []

    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )

    def falso_urlopen(pedido, timeout=None, **kwargs):
        url = getattr(pedido, "full_url", str(pedido))
        chamadas.append(url)
        return _Resposta(PAGINA.encode("utf-8"), url=url)

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)
    return chamadas


class _ToolLLM:
    """LLM simulado: 1ª volta pede `web_fetch`, 2ª volta responde texto.

    Guarda o prompt de sistema (`prompts`) E o último resultado de ferramenta
    visto (`resultados`): o extrato do `web_fetch` chega como `role: tool`, não
    no prompt de sistema.
    """

    def __init__(self, prompts: list[str], url: str) -> None:
        self.prompts = prompts
        self.url = url
        self.volta = 0

    def complete(self, messages, tools, max_tokens=8000):
        self.prompts.append(messages[0]["content"])
        self.volta += 1

        if self.volta == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "web_fetch",
                            "arguments": '{"url": "%s"}' % self.url,
                        },
                    }
                ],
            }

        return {"role": "assistant", "content": "resumido"}


def _agent(root, prompts: list[str], url: str = "https://exemplo.org/doc"):
    """Agente + `resultados`: o que cada ferramenta devolveu (`role: tool`)."""
    workspace = Workspace(root)
    toolbox = ToolBox(
        workspace, Shell(workspace), symbol_index=ProjectIndex(root)
    )
    agent = Agent(
        _ToolLLM(prompts, url),
        toolbox,
        build_system_prompt(root),
        context_builder=toolbox.build_context,
    )
    resultados: list[str] = []
    agent.on_tool_result = lambda name, result: resultados.append(str(result))
    agent.resultados = resultados
    return agent, toolbox


# ----------------------------------------------------------------------
# Normalização da chave
# ----------------------------------------------------------------------


def test_normalize_url_tira_fragmento_e_porta_implicita():
    assert (
        webcoverage.normalize_url("HTTPS://Exemplo.ORG:443/a#pedaco")
        == "https://exemplo.org/a"
    )
    assert (
        webcoverage.normalize_url("http://exemplo.org:80")
        == "http://exemplo.org/"
    )
    assert (
        webcoverage.normalize_url("http://exemplo.org:8080/x?y=1")
        == "http://exemplo.org:8080/x?y=1"
    )
    assert webcoverage.normalize_url("") == ""


def test_web_key_tem_prefixo_e_ignora_diferencas_de_forma():
    assert webcoverage.web_key("https://exemplo.org/doc") == (
        "web:https://exemplo.org/doc"
    )
    assert webcoverage.web_key("https://exemplo.org/doc#fim") == (
        webcoverage.web_key("https://exemplo.org/doc")
    )


# ----------------------------------------------------------------------
# Leitura do extrato e gravação da cobertura
# ----------------------------------------------------------------------


def test_deliveries_from_text_le_blocos_e_entregues():
    texto = (
        "[web_plan] url=https://exemplo.org/doc\n"
        "status=200 bytes=100 charset=utf-8 truncado_em_bytes=False\n"
        "blocos=7 entregues=7\n"
        "\n§1 Ouro\n"
    )

    assert webcoverage.deliveries_from_text(texto) == [
        ("https://exemplo.org/doc", 7, 7)
    ]


def test_deliveries_from_text_sem_extrato_volta_vazio():
    assert webcoverage.deliveries_from_text("nada aqui") == []
    assert webcoverage.deliveries_from_text("") == []


def test_record_delivery_mescla_faixas_e_grava_o_total():
    cobertura: dict[str, list[tuple[int, int]]] = {}
    totais: dict[str, int] = {}

    assert webcoverage.record_delivery(
        cobertura, totais, "https://exemplo.org/doc", 3, 10
    )
    assert webcoverage.record_delivery(
        cobertura, totais, "https://exemplo.org/doc", 5, 10
    )

    chave = webcoverage.web_key("https://exemplo.org/doc").casefold()
    assert cobertura[chave] == [(1, 5)]
    assert totais[chave] == 10


def test_record_delivery_recusa_entrega_vazia():
    cobertura: dict[str, list[tuple[int, int]]] = {}

    assert not webcoverage.record_delivery(cobertura, {}, "", 3, 10)
    assert not webcoverage.record_delivery(cobertura, {}, "https://x.org/a", 0, 10)
    assert cobertura == {}


def test_blocked_message_usa_o_prefixo_da_trava_de_leitura():
    assert webcoverage.blocked_message("https://exemplo.org/doc").startswith(
        "LEITURA BLOQUEADA:"
    )


# ----------------------------------------------------------------------
# Turno: web_plan já entregou → web_fetch é barrado
# ----------------------------------------------------------------------


def test_web_fetch_da_url_do_plano_e_barrado_e_a_pagina_baixa_uma_vez(
    tmp_path, site
):
    prompts: list[str] = []
    agent, _toolbox = _agent(tmp_path, prompts)

    resultado = agent.run("leia https://exemplo.org/doc e resuma")

    assert resultado.stopped_reason == "completed"
    assert len(site) == 1, f"a página foi baixada {len(site)} vezes"
    assert resultado.metrics["web_plan"] == 1
    assert resultado.metrics["web_plan_urls"] == 1
    assert resultado.metrics["web_plan_ranges"] >= 1
    assert resultado.metrics["web_fetch_blocked"] >= 1
    assert resultado.metrics["tool_repeats_blocked"] >= 1
    # a página não foi reenviada: o extrato do plano é o que está no prompt
    assert "PÁGINA(S) WEB CITADA(S)" in prompts[-1]
    # e o modelo recebeu a trava, não uma segunda cópia do extrato
    assert any(
        str(item).startswith("LEITURA BLOQUEADA:") for item in agent.resultados
    )
    assert not any("Ouro da Pagina" in str(item) for item in agent.resultados)


def test_web_fetch_de_outra_url_nao_e_barrado(tmp_path, site):
    prompts: list[str] = []
    agent, _toolbox = _agent(tmp_path, prompts, url="https://outro.org/x")

    resultado = agent.run("leia https://exemplo.org/doc e depois a outra")

    assert resultado.stopped_reason == "completed"
    assert resultado.metrics["web_fetch_blocked"] == 0
    assert any("outro.org" in texto for texto in agent.resultados)


def test_web_fetch_sem_plano_baixa_e_funciona(tmp_path, site):
    prompts: list[str] = []
    agent, _toolbox = _agent(tmp_path, prompts)

    resultado = agent.run("resuma esta pagina")

    assert resultado.stopped_reason == "completed"
    assert len(site) == 1
    assert resultado.metrics["web_fetch_blocked"] == 0
    assert any("Ouro da Pagina" in texto for texto in agent.resultados)


# ----------------------------------------------------------------------
# read_map: chave `web:` não vira arquivo no próximo turno
# ----------------------------------------------------------------------


def test_read_map_nao_leva_chaves_web():
    cobertura = {
        "harness/mini_harness/tools.py": [(1, 50)],
        "web:https://exemplo.org/doc": [(1, 12)],
    }

    mapa = from_coverage(cobertura)

    assert "harness/mini_harness/tools.py" in mapa
    assert not any(str(chave).startswith("web:") for chave in mapa)
