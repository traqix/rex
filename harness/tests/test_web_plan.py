"""Plano web determinístico: URL citada no pedido é baixada ANTES da 1ª volta.

Nada aqui usa rede: `urllib.request.urlopen` devolve uma página falsa e o DNS
resolve para um IP público fixo. O que se garante:

- `urls_in` extrai a URL do pedido (sem pontuação colada) e não repete;
- `plan_web` devolve o texto já filtrado (sem script/style/nav/footer) e, sem
  URL no pedido, volta VAZIO sem tocar a rede;
- o harness anexa o extrato em `messages[0]` antes da primeira chamada ao
  modelo, com as métricas `web_plan*`;
- falha de rede vira uma linha no prompt (o modelo sabe que foi tentado) e
  não derruba o turno;
- `MINI_HARNESS_WEB=off` desliga tudo (nenhuma rede);
- o HTML cru fica em `.mini-harness/webfetch/` (mesmo do `web_fetch`).
"""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from mini_harness import webpage, webplan
from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.webplan import WEB_PLAN_CHARS, plan_web, urls_in
from mini_harness.workspace import Workspace

PAGINA = """<!doctype html>
<html><head>
<title>Doc Oficial</title>
<meta charset="utf-8">
<style>.x{color:#f00}</style>
<script>var LIXO_JS = "NAO_PODE_APARECER";</script>
</head>
<body>
<nav>MENU_DE_NAVEGACAO</nav>
<article>
<h1>Ouro do Pedido</h1>
<p>O harness baixa a URL citada antes de gastar uma volta com a LLM.</p>
<p>Segundo paragrafo: orcamento de blocos e links.</p>
</article>
<footer>RODAPE_COM_LIXO</footer>
</body></html>
"""


class _Resposta:
    def __init__(self, corpo: bytes, *, status=200, charset="utf-8", url=None):
        self._corpo = corpo
        self.status = status
        self._charset = charset
        self._url = url or "https://exemplo.org/doc"
        self.headers = self

    def get_content_type(self):
        return "text/html"

    def get_content_charset(self):
        return self._charset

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
    """Rede falsa: DNS público fake + urlopen devolvendo `PAGINA`."""
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )

    def falso_urlopen(pedido, timeout=None, **kwargs):
        url = getattr(pedido, "full_url", str(pedido))
        return _Resposta(PAGINA.encode("utf-8"), url=url)

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)
    return falso_urlopen


def _toolbox(root) -> ToolBox:
    workspace = Workspace(root)
    return ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))


class _LLM:
    """LLM simulado: guarda o prompt de sistema de cada chamada."""

    def __init__(self, prompts: list[str]) -> None:
        self.prompts = prompts

    def complete(self, messages, tools, max_tokens=8000):
        self.prompts.append(messages[0]["content"])
        return {"role": "assistant", "content": "entendido"}


def _agent(root, prompts: list[str]):
    workspace = Workspace(root)
    toolbox = ToolBox(
        workspace, Shell(workspace), symbol_index=ProjectIndex(root)
    )
    agent = Agent(
        _LLM(prompts),
        toolbox,
        build_system_prompt(root),
        context_builder=toolbox.build_context,
    )
    return agent, toolbox


# ----------------------------------------------------------------------
# Detecção da URL no pedido
# ----------------------------------------------------------------------


def test_urls_in_extrai_sem_pontuacao_colada_e_sem_repetir():
    assert urls_in("veja https://exemplo.org/guia.") == ["https://exemplo.org/guia"]
    assert urls_in("(leia http://exemplo.org/a)") == ["http://exemplo.org/a"]
    assert urls_in("https://x.org/a e https://x.org/a") == ["https://x.org/a"]
    assert urls_in("sem link aqui, so texto") == []
    assert urls_in("") == []
    assert urls_in(None) == []


def test_urls_in_respeita_o_limite_de_urls():
    consulta = " ".join(f"https://x.org/{n}" for n in range(1, 6))

    assert len(urls_in(consulta, limit=2)) == 2
    assert len(urls_in(consulta)) == webplan.MAX_PLAN_URLS


# ----------------------------------------------------------------------
# Plano (offline, sem agente)
# ----------------------------------------------------------------------


def test_plan_web_sem_url_volta_vazio_sem_tocar_a_rede():
    def fetch_proibido(url):  # pragma: no cover - se rodar, falha o teste
        raise AssertionError("não deveria baixar nada sem URL no pedido")

    vazio = plan_web("oi, pode me ajudar com um texto?", fetch=fetch_proibido)

    assert vazio.text == ""
    assert vazio.matched is False
    assert vazio.urls == ()


def test_plan_web_entrega_so_o_texto_filtrado(site):
    plano = plan_web("leia https://exemplo.org/doc e implemente")

    assert plano.matched is True
    assert plano.urls == ("https://exemplo.org/doc",)
    assert plano.chars == len(plano.text)

    # o ouro
    assert "Ouro do Pedido" in plano.text
    assert "antes de gastar uma volta com a LLM" in plano.text
    assert "§1" in plano.text
    assert "PÁGINA(S) WEB CITADA(S)" in plano.text

    # o ruído fora
    assert "NAO_PODE_APARECER" not in plano.text  # <script>
    assert "color:#f00" not in plano.text  # <style>
    assert "MENU_DE_NAVEGACAO" not in plano.text  # <nav>
    assert "RODAPE_COM_LIXO" not in plano.text  # <footer>
    assert "<script" not in plano.text


def test_plan_web_respeita_o_orcamento_de_caracteres(site):
    plano = plan_web("leia https://exemplo.org/doc", max_chars=1_200)

    assert plano.chars <= 1_200 + len("\n[plano web cortado pelo orçamento]")
    assert plano.text


def test_plan_web_avisa_quando_o_orcamento_nao_cabe_nem_o_cabecalho(site):
    plano = plan_web("leia https://exemplo.org/doc", max_chars=webplan.MIN_URL_CHARS)

    assert plano.truncated is True
    assert plano.urls == ()  # não baixou: não havia orçamento


def test_plan_web_com_orcamento_zero_nao_baixa(site):
    """Sem orçamento para o corpo, o plano volta só com o cabeçalho avisando."""
    plano = plan_web("leia https://exemplo.org/a https://exemplo.org/b", max_chars=0)

    assert plano.chars <= webplan.WEB_PLAN_CHARS
    assert plano.truncated is True
    assert plano.urls == ()  # não gastou rede com o orçamento tomado
    assert "PÁGINA(S) WEB CITADA(S)" in plano.text


def test_plan_web_falha_de_rede_vira_linha_no_texto():
    def fetch_que_falha(url):
        raise webpage.WebFetchError("http 404 em https://exemplo.org/x")

    plano = plan_web("leia https://exemplo.org/x", fetch=fetch_que_falha)

    assert plano.matched is True
    assert plano.urls == ()
    assert plano.errors
    assert "[web_plan] falha ao baixar https://exemplo.org/x" in plano.text
    assert "404" in plano.text


def test_plan_web_baixa_no_maximo_duas_urls(site):
    consulta = " ".join(
        f"https://exemplo.org/{indice}" for indice in ("a", "b", "c", "d")
    )

    plano = plan_web(consulta)

    assert len(plano.urls) <= webplan.MAX_PLAN_URLS


def test_kill_switch_desliga_o_plano_sem_rede(monkeypatch):
    monkeypatch.setenv(webpage.WEB_ENV, "off")

    def fetch_proibido(url):  # pragma: no cover
        raise AssertionError("não deveria baixar com MINI_HARNESS_WEB=off")

    plano = plan_web("leia https://exemplo.org/doc", fetch=fetch_proibido)

    assert plano.text == ""
    assert plano.matched is False


# ----------------------------------------------------------------------
# Integração com o turno: o extrato entra em messages[0] antes da 1ª volta
# ----------------------------------------------------------------------


def test_agente_anexa_o_extrato_antes_da_primeira_volta(tmp_path, site):
    prompts: list[str] = []
    agent, _toolbox_ = _agent(tmp_path, prompts)

    resultado = agent.run("leia https://exemplo.org/doc e resuma")

    assert resultado.stopped_reason == "completed"
    assert prompts, "o LLM nem foi chamado"
    assert "Ouro do Pedido" in prompts[0]
    assert "NAO_PODE_APARECER" not in prompts[0]
    assert resultado.metrics["web_plan"] == 1
    assert resultado.metrics["web_plan_urls"] == 1
    assert resultado.metrics["web_plan_chars"] > 0
    # nada foi pedido ao modelo antes do extrato estar no contexto
    assert resultado.metrics["tool_executions"] == 0


def test_agente_nao_toca_a_rede_quando_o_pedido_nao_cita_url(tmp_path, monkeypatch):
    def urlopen_proibido(pedido, *a, **k):  # pragma: no cover
        raise AssertionError("não deveria haver rede sem URL no pedido")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen_proibido)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    prompts: list[str] = []
    agent, _toolbox_ = _agent(tmp_path, prompts)

    resultado = agent.run("explique o mecanismo de indexação")

    assert resultado.stopped_reason == "completed"
    assert resultado.metrics["web_plan"] == 0
    assert "PÁGINA(S) WEB CITADA(S)" not in prompts[0]


def test_agente_sobrevive_a_url_bloqueada_pela_guarda_ssrf(tmp_path, monkeypatch):
    def urlopen_proibido(pedido, *a, **k):  # pragma: no cover
        raise AssertionError("a guarda SSRF deveria barrar antes da rede")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen_proibido)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    prompts: list[str] = []
    agent, _toolbox_ = _agent(tmp_path, prompts)

    resultado = agent.run("o serviço está em http://127.0.0.1:8765/health, o que é?")

    assert resultado.stopped_reason == "completed"
    assert "[web_plan] falha ao baixar" in prompts[0]
    assert resultado.metrics["web_plan"] == 1
    assert resultado.metrics["web_plan_urls"] == 0


def test_agente_grava_o_html_cru_em_webfetch(tmp_path, site):
    prompts: list[str] = []
    agent, _toolbox_ = _agent(tmp_path, prompts)

    agent.run("leia https://exemplo.org/doc")

    arquivos = list((tmp_path / ".mini-harness" / "webfetch").glob("*.html"))
    assert len(arquivos) == 1

    cru = arquivos[0].read_text(encoding="utf-8")
    assert "NAO_PODE_APARECER" in cru  # o bruto guarda o que foi filtrado
    assert "Ouro do Pedido" in prompts[0]  # e o prompt recebe só o ouro


def test_plano_web_usa_o_mesmo_orcamento_do_contexto(tmp_path, site):
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))

    plano = toolbox.web_plan("leia https://exemplo.org/doc")

    assert plano.chars <= WEB_PLAN_CHARS
    assert plano.text
