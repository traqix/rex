"""Autoteste offline e CLI de debug de mini_harness.webpage.

Separado da capa para respeitar o teto de 600 linhas por arquivo.
Sem rede: tudo roda contra fixtures HTML locais e hosts bloqueados.
"""

from __future__ import annotations

import logging
import os
import sys

from .webpage import (
    DEFAULT_MAX_CHARS,
    WEB_ENV,
    WebFetchError,
    detect_charset,
    extract,
    fetch,
    format_for_llm,
    host_is_blocked,
    to_blocks,
    validate_url,
    web_fetch,
)

_FIXTURE_ARTIGO = """<!doctype html>
<html lang="pt-br">
<head>
  <meta charset="utf-8">
  <title>Guia de Arquitetura</title>
  <style>.ruido { color:#fff; display:none }</style>
  <script>function rastrear(){ alert("cookies") }</script>
</head>
<body>
  <!-- comentario de build: nao deve aparecer -->
  <nav><a href="/">Inicio</a> <a href="/blog">Blog</a></nav>
  <article>
    <h1>Guia de Arquitetura</h1>
    <p>O extrator remove ruido &amp; entrega somente o <b>ouro</b>&nbsp;do texto.</p>
    <h2>Blocos</h2>
    <ul>
      <li>primeiro item</li>
      <li>segundo item</li>
    </ul>
    <table><tr><th>nome</th><th>valor</th></tr><tr><td>alfa</td><td>1</td></tr></table>
    <p>Veja tambem <a href="/docs/bus">o bus</a> e
       <a href="https://exemplo.org/api?a=1&amp;b=2">a api</a>.</p>
    <pre>def buscar():\n    return "ok"</pre>
  </article>
  <aside>promocao</aside>
  <footer>Todos os direitos reservados</footer>
</body>
</html>
"""


def _self_test() -> int:
    print("== autoteste mini_harness.webpage (sem rede) ==")
    falhas: list[str] = []

    def check(nome: str, condicao: bool, detalhe: str = "") -> None:
        if condicao:
            print(f"  OK    {nome}")
        else:
            print(f"  FALHA {nome} {detalhe}")
            falhas.append(nome)

    # 1) extracao de artigo
    doc = extract(_FIXTURE_ARTIGO, "https://exemplo.org/guia", use_trafilatura=False)
    texto = doc.text
    check("titulo extraido", doc.title == "Guia de Arquitetura", repr(doc.title))
    check("h1/h2 viram markdown", "\n## Blocos" in texto, repr(texto[:120]))
    check("itens de lista", "- primeiro item" in texto)
    check("entidade &amp; decodificada", "ruido & entrega" in texto)
    check("script removido", "rastrear" not in texto and "alert(" not in texto)
    check("style removido", "color:#fff" not in texto)
    check("comentario removido", "comentario de build" not in texto)
    check("nav removida", "Inicio" not in texto)
    check("aside removido", "promocao" not in texto)
    check("footer removido", "direitos reservados" not in texto)
    check("pre preservado", "def buscar():" in texto and '    return "ok"' in texto)
    check("conteudo preservado", "somente o ouro do texto" in texto)
    check("ruido contabilizado", doc.removed_chars > 0, str(doc.removed_chars))

    # 2) links
    urls = [u for _rotulo, u in doc.links]
    check(
        "link relativo -> absoluto",
        "https://exemplo.org/docs/bus" in urls,
        str(urls),
    )
    check(
        "link com query e entidade",
        "https://exemplo.org/api?a=1&b=2" in urls,
        str(urls),
    )
    check(
        "links externos de nav mantidos",
        "https://exemplo.org/blog" in urls,
        str(urls),
    )

    # 3) blocos e orcamento
    blocos = to_blocks(texto)
    check("to_blocks produz blocos", len(blocos) >= 1, str(len(blocos)))
    texto_longo = "\n".join(f"linha {i} " + "x" * 90 for i in range(40))
    check(
        "to_blocks quebra texto longo",
        len(to_blocks(texto_longo)) > 1,
        str(len(to_blocks(texto_longo))),
    )
    saida = format_for_llm(doc, max_chars=300)
    check("format tem cabecalho", saida.startswith("[web_fetch] url="))
    check("format numera blocos §", "§1 " in saida)
    check("format respeita orcamento", len(saida) < 900, str(len(saida)))
    grande = "\n\n".join(f"paragrafo numero {i} " + ("x" * 120) for i in range(40))
    doc_grande = extract("<p>" + grande.replace("\n\n", "</p><p>") + "</p>", "u")
    saida_grande = format_for_llm(doc_grande, max_chars=600)
    check("truncamento avisado", "[truncado:" in saida_grande, saida_grande[-120:])

    # 4) focus
    html_focus = (
        "<p>nada aqui</p><p>nada tambem</p>"
        + "".join(f"<p>enchimento {i}</p>" for i in range(30))
        + "<p>a palavra_chave aparece aqui</p>"
    )
    doc_focus = extract(html_focus, "u")
    saida_focus = format_for_llm(doc_focus, max_chars=500, focus="palavra_chave")
    check("focus traz o bloco certo", "palavra_chave" in saida_focus)

    # 5) charset
    bruto = '<html><head><meta charset="iso-8859-1"></head><body><p>Ação</p></body></html>'
    latin = bruto.encode("latin-1")
    check(
        "detect_charset via meta",
        detect_charset(latin) == "iso-8859-1",
        detect_charset(latin),
    )
    check(
        "decodifica latin-1",
        extract(latin.decode(detect_charset(latin)), "u").text.endswith("Ação"),
    )
    sem_meta = "<html><body><p>Ação</p></body></html>".encode("latin-1")
    check("fallback cp1252", detect_charset(sem_meta) == "cp1252", detect_charset(sem_meta))
    check("bom utf-8", detect_charset(b"\xef\xbb\xbf<p>oi</p>") == "utf-8-sig")

    # 6) guarda SSRF
    bloqueados = [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.0.10",
        "172.16.3.4",
        "169.254.169.254",
        "localhost",
        "::1",
        "0.0.0.0",
        "servico.local",
    ]
    for host in bloqueados:
        bloq, _motivo = host_is_blocked(host, resolve=False)
        check(f"bloqueia {host}", bloq)
    check("libera 8.8.8.8", not host_is_blocked("8.8.8.8", resolve=False)[0])
    check(
        "libera dominio publico (sem DNS)",
        not host_is_blocked("exemplo.org", resolve=False)[0],
    )

    for url_ruim in (
        "file:///C:/Windows/win.ini",
        "ftp://exemplo.org/x",
        "http://127.0.0.1:8765/status",
        "http://localhost:8765/",
        "javascript:alert(1)",
        "nao-e-url",
    ):
        try:
            validate_url(url_ruim, resolve=False)
            check(f"recusa {url_ruim}", False, "nao levantou erro")
        except WebFetchError:
            check(f"recusa {url_ruim}", True)

    # 7) kill switch
    anterior = os.environ.get(WEB_ENV)
    os.environ[WEB_ENV] = "off"
    try:
        try:
            fetch("https://exemplo.org/", timeout=0.1)
            check("kill switch desliga fetch", False, "nao levantou erro")
        except WebFetchError as exc:
            check("kill switch desliga fetch", "desligada" in str(exc), str(exc))
    finally:
        if anterior is None:
            os.environ.pop(WEB_ENV, None)
        else:
            os.environ[WEB_ENV] = anterior

    # 8) robustez
    check("html vazio nao quebra", extract("", "u").text == "")
    check("texto puro funciona", "somente texto" in extract("somente texto simples", "u").text)
    check(
        "html malformado nao quebra",
        extract("<p>aberto <div><span>x", "u").text.strip() != "",
    )
    check(
        "json cru nao quebra",
        extract('{"a": 1, "b": [2, 3]}', "u").text.strip() != "",
    )

    print("== fim ==")
    if falhas:
        print(f"{len(falhas)} FALHA(S): " + ", ".join(falhas))
        return 1
    print("todos os checks passaram")
    return 0


def _cli(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--debug" in argv:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    else:
        logging.basicConfig(level=logging.WARNING)

    if "--self-test" in argv:
        return _self_test()

    def _valor(flag: str, padrao: str | None = None) -> str | None:
        if flag in argv:
            pos = argv.index(flag)
            if pos + 1 < len(argv):
                return argv[pos + 1]
        return padrao

    caminho = _valor("--file")
    url = _valor("--url")
    max_chars = int(_valor("--max-chars", str(DEFAULT_MAX_CHARS)) or DEFAULT_MAX_CHARS)
    focus = _valor("--focus")

    if caminho:
        with open(caminho, "r", encoding="utf-8", errors="replace") as arquivo:
            cru = arquivo.read()
        doc = extract(cru, url or caminho)
        print(format_for_llm(doc, max_chars=max_chars, focus=focus))
        return 0

    if url:
        try:
            print(web_fetch(url, max_chars=max_chars, focus=focus))
        except WebFetchError as exc:
            print(f"ERRO: {exc}", file=sys.stderr)
            return 2
        return 0

    print(__doc__)
    return 1
