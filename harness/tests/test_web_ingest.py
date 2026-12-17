"""Ingestão de páginas web: `web_fetch` entrega só o texto útil ("o ouro").

Nada aqui usa rede: `urllib.request.urlopen` é substituído por uma resposta
falsa e o DNS por um IP público fixo. O que se garante:

- a ferramenta está registrada (TOOL_SPECS / ToolBox) e o `batch` a herda;
- HTML cru é FILTRADO (script/style/nav/footer/comentários não viram texto);
- o link relativo vira absoluto e o `href` sobrevive ao boilerplate;
- `max_chars` e `focus` respeitam o orçamento e marcam o truncamento;
- SSRF: 127.0.0.1 / localhost / IP privado são recusados (o harness tem
  serviço em 127.0.0.1:8765 — não pode ser alcançável pela ferramenta);
- o HTML cru é gravado em `.mini-harness/webfetch/` e a URL repetida não
  reenvia a página inteira;
- `MINI_HARNESS_WEB=off` desliga tudo; falha de rede vira texto, não exceção.
"""

from __future__ import annotations

import urllib.request

import pytest

from mini_harness import webpage
from mini_harness.shell import Shell
from mini_harness.tool_specs import TOOL_NAMES, TOOL_SPECS
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

PAGINA = """<!doctype html>
<html><head>
<title>Guia de Extração</title>
<meta charset="utf-8">
<style>body{color:#f00}</style>
<script>var lixo = "NAO_PODE_APARECER";</script>
</head>
<body>
<nav><a href="/indice">Indice do site</a> MENU_DE_NAVEGACAO</nav>
<article>
<h1>Ouro que Interessa</h1>
<p>O harness filtra o HTML antes de gastar contexto com a LLM.</p>
<p>Segundo paragrafo com <a href="outra.html">link relativo</a> e
   <a href="https://exemplo.org/x">link absoluto</a>.</p>
<pre>def ouro():\n    return "texto puro"</pre>
</article>
<footer>RODAPE_COM_LIXO</footer>
<!-- COMENTARIO_INTERNO -->
<aside>BARRA_LATERAL_IGNORADA</aside>
</body></html>
"""


class _Resposta:
    def __init__(self, corpo: bytes, *, status=200, charset="utf-8", url=None):
        self._corpo = corpo
        self.status = status
        self._charset = charset
        self._url = url or "https://exemplo.org/guia"
        self.headers = self

    # -- urllib.response.addinfourl (só o que o fetch usa) ---------------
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


def _toolbox(root) -> ToolBox:
    workspace = Workspace(root)
    return ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))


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


# ----------------------------------------------------------------------
# registro da ferramenta
# ----------------------------------------------------------------------


def test_web_fetch_esta_registrado_em_tool_specs():
    assert "web_fetch" in TOOL_NAMES

    spec = next(
        s for s in TOOL_SPECS if s["function"]["name"] == "web_fetch"
    )
    props = spec["function"]["parameters"]["properties"]

    assert spec["function"]["parameters"]["required"] == ["url"]
    assert set(props) == {"url", "max_chars", "focus"}


def test_toolbox_despacha_web_fetch_sem_erro_de_desconhecida(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    assert "Ferramenta desconhecida" not in saida
    assert "web_fetch" in saida


def test_batch_herda_web_fetch(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute(
        "batch",
        {
            "calls": [
                {"tool": "web_fetch", "args": {"url": "https://exemplo.org/a"}},
                {"tool": "web_fetch", "args": {"url": "https://exemplo.org/b"}},
            ]
        },
    )

    assert "[1] web_fetch" in saida
    assert "[2] web_fetch" in saida
    assert "Ferramenta desconhecida" not in saida


# ----------------------------------------------------------------------
# o filtro: só o ouro chega ao modelo
# ----------------------------------------------------------------------


def test_html_cru_e_filtrado_antes_de_chegar_ao_modelo(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    # conteúdo real
    assert "Ouro que Interessa" in saida
    assert "filtra o HTML antes de gastar contexto" in saida

    # ruído fora
    assert "NAO_PODE_APARECER" not in saida  # <script>
    assert "color:#f00" not in saida  # <style>
    assert "MENU_DE_NAVEGACAO" not in saida  # <nav>
    assert "RODAPE_COM_LIXO" not in saida  # <footer>
    assert "BARRA_LATERAL_IGNORADA" not in saida  # <aside>
    assert "COMENTARIO_INTERNO" not in saida  # comentário
    assert "<script" not in saida and "<p>" not in saida

    # cabeçalho com o essencial
    assert "titulo=Guia de Extração" in saida
    assert "blocos=" in saida


def test_blocos_numerados_e_links_absolutos(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    assert "§1" in saida
    assert "https://exemplo.org/outra.html" in saida  # relativo -> absoluto
    assert "https://exemplo.org/x" in saida
    assert "Indice do site" in saida  # link do menu ainda serve de navegação


# ----------------------------------------------------------------------
# orçamento: max_chars e focus
# ----------------------------------------------------------------------


def test_max_chars_respeita_o_teto_e_avisa_do_truncamento(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute(
        "web_fetch", {"url": "https://exemplo.org/guia", "max_chars": 600}
    )

    assert len(saida) <= 600 + 400  # + cabeçalho/nota/rodapé de links
    assert "truncado" in saida or "entregues=" in saida


def test_max_chars_acima_do_teto_do_workspace_e_limitado(tmp_path, site):
    caixa = _toolbox(tmp_path)
    teto = caixa.workspace.max_result_chars

    saida = caixa.execute(
        "web_fetch",
        {"url": "https://exemplo.org/guia", "max_chars": teto * 100},
    )

    assert len(saida) <= teto + 400


def test_focus_prioriza_os_blocos_que_citam_o_termo(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute(
        "web_fetch",
        {"url": "https://exemplo.org/guia", "max_chars": 900, "focus": "link"},
    )

    assert "link relativo" in saida


# ----------------------------------------------------------------------
# guarda SSRF (o serviço local não pode ser alcançado pela ferramenta)
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8765/health",
        "http://localhost:8765/health",
        "http://10.0.0.1/admin",
        "http://192.168.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:8765/health",
    ],
)
def test_url_interna_e_recusada_antes_de_qualquer_rede(tmp_path, monkeypatch, url):
    chamadas: list[str] = []

    def falso_urlopen(pedido, *a, **k):
        chamadas.append(str(pedido))
        raise AssertionError("não deveria ter tentado a rede")

    monkeypatch.setattr(urllib.request, "urlopen", falso_urlopen)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    caixa = _toolbox(tmp_path)
    saida = caixa.execute("web_fetch", {"url": url})

    assert "web_fetch falhou" in saida
    assert not chamadas


def test_esquema_que_nao_e_http_e_recusado(tmp_path, monkeypatch):
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    caixa = _toolbox(tmp_path)

    for url in ("file:///C:/Windows/win.ini", "ftp://exemplo.org/x", "gopher://x"):
        assert "web_fetch falhou" in caixa.execute("web_fetch", {"url": url})


def test_url_vazia_devolve_instrucao(tmp_path):
    caixa = _toolbox(tmp_path)

    assert "informe `url`" in caixa.execute("web_fetch", {"url": "  "})


# ----------------------------------------------------------------------
# HTML cru em disco e repetição
# ----------------------------------------------------------------------


def test_html_cru_fica_em_webfetch_e_o_contexto_recebe_so_o_extrato(tmp_path, site):
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    assert ".mini-harness/webfetch/" in saida

    arquivos = list((tmp_path / ".mini-harness" / "webfetch").glob("*.html"))
    assert len(arquivos) == 1

    cru = arquivos[0].read_text(encoding="utf-8")
    assert "NAO_PODE_APARECER" in cru  # o bruto tem tudo
    assert len(cru) > len(saida)  # e é maior que o extrato entregue


def test_url_repetida_nao_reenvia_a_pagina_inteira(tmp_path, site):
    caixa = _toolbox(tmp_path)
    url = "https://exemplo.org/guia"

    primeira = caixa.execute("web_fetch", {"url": url})
    segunda = caixa.execute("web_fetch", {"url": url})

    assert "Ouro que Interessa" in primeira
    assert "[repetido]" in segunda
    assert "Ouro que Interessa" not in segunda
    assert len(segunda) < len(primeira)


# ----------------------------------------------------------------------
# falhas e kill switch
# ----------------------------------------------------------------------


def test_falha_de_rede_vira_texto_e_nao_excecao(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )

    def urlopen_que_falha(pedido, *a, **k):
        raise urllib.error.URLError("sem rota")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen_que_falha)
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    caixa = _toolbox(tmp_path)
    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    assert "web_fetch falhou" in saida
    assert "sem rota" in saida or "falha de rede" in saida


def test_kill_switch_desliga_a_ferramenta(tmp_path, monkeypatch):
    monkeypatch.setenv(webpage.WEB_ENV, "off")

    caixa = _toolbox(tmp_path)
    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/guia"})

    assert "web_fetch falhou" in saida
    assert webpage.WEB_ENV in saida


# ----------------------------------------------------------------------
# charset e página sem conteúdo
# ----------------------------------------------------------------------


def test_charset_do_meta_e_respeitado(tmp_path, monkeypatch):
    html = (
        '<html><head><meta charset="iso-8859-1"></head>'
        "<body><p>ação çãé</p></body></html>"
    )

    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda pedido, *a, **k: _Resposta(
            html.encode("iso-8859-1"), charset=None, url="https://exemplo.org/lat"
        ),
    )
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    caixa = _toolbox(tmp_path)
    saida = caixa.execute("web_fetch", {"url": "https://exemplo.org/lat"})

    assert "ação çãé" in saida


def test_pagina_so_com_script_avisa_que_nao_ha_texto_util(tmp_path, monkeypatch):
    html = "<html><head><script>var a=1</script></head><body></body></html>"

    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda pedido, *a, **k: _Resposta(
            html.encode("utf-8"), url="https://exemplo.org/vazio"
        ),
    )
    monkeypatch.delenv(webpage.WEB_ENV, raising=False)

    caixa = _toolbox(tmp_path)
    doc = webpage.extract(html, "https://exemplo.org/vazio", use_trafilatura=False)

    assert doc.text.strip() == "" or "var a=1" not in doc.text
    # e a ferramenta não explode
    assert "web_fetch" in caixa.execute(
        "web_fetch", {"url": "https://exemplo.org/vazio"}
    )
