"""Extracao de paginas web para o harness (somente stdlib).

Objetivo: antes de gastar contexto com a LLM, transformar HTML cru em texto
util ("o ouro"): remove <script>/<style>/<nav>/<footer>/<aside>/comentarios,
decodifica entidades, monta markdown leve, coleta links e entrega o conteudo
em blocos numerados (§1, §2, ...) para que o orcamento de contexto seja
respeitado sem cortar no meio de uma tag.

Este modulo e a CAPA: rede (fetch/web_fetch), guarda SSRF, charset e a
montagem do texto para o prompt. O parser puro esta em
`mini_harness.webpage_parser` (testavel offline, sem rede).

API publica:
    fetch(url, ...)              -> FetchedPage     (usa rede)
    extract(html_text, url)      -> ExtractedPage   (puro, testavel offline)
    to_blocks(text, target=700)  -> list[str]
    format_for_llm(doc, ...)     -> str             (o que vai para o prompt)
    web_fetch(url, ...)          -> str             (fetch + extract + format)

Autoteste (sem rede):
    python -m mini_harness.webpage --self-test
    python -m mini_harness.webpage --file pagina.html --debug
    python -m mini_harness.webpage --url https://exemplo.org --max-chars 4000

Debug: logs no logger "mini-harness.web" (propaga para "mini-harness").
Desligar tudo: variavel de ambiente MINI_HARNESS_WEB=off.
"""

from __future__ import annotations

import codecs
import dataclasses
import ipaddress
import logging
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from .webpage_parser import (  # noqa: F401  (reexportado como API publica)
    DEFAULT_BLOCK_TARGET,
    LOGGER_NAME,
    MAX_LINKS,
    MAX_PRE_CHARS,
    MAX_TITLE_CHARS,
    WEBFETCH_DIR,
    ExtractedPage,
    clip,
    extract,
    render_document,
    to_blocks,
)

# --------------------------------------------------------------------------
# constantes
# --------------------------------------------------------------------------

WEB_ENV = "MINI_HARNESS_WEB"

DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_BYTES = 1_000_000
DEFAULT_MAX_CHARS = 8_000

USER_AGENT = "mini-harness/1.0 (+agente local; stdlib)"

log = logging.getLogger(LOGGER_NAME + ".web")

META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-:.]+)", re.IGNORECASE
)


class WebFetchError(RuntimeError):
    """Falha de validacao ou de rede em web_fetch."""


@dataclasses.dataclass
class FetchedPage:
    url: str
    final_url: str
    status: int
    content_type: str
    charset: str
    n_bytes: int
    truncated_bytes: bool
    text: str


# --------------------------------------------------------------------------
# utilitarios
# --------------------------------------------------------------------------


def web_enabled() -> bool:
    """Kill switch: MINI_HARNESS_WEB=off/0/false desliga toda saida de rede."""
    raw = os.environ.get(WEB_ENV, "on") or "on"
    return raw.strip().lower() not in {"0", "off", "false", "no", "nao", "não"}


def host_is_blocked(host: str, *, resolve: bool = True) -> tuple[bool, str]:
    """Guarda SSRF: recusa host local, dominio interno e IP nao publico.

    Critico neste projeto porque existe um servico em 127.0.0.1:8765 -
    sem essa guarda, web_fetch("http://127.0.0.1:8765/...") burlaria a API.
    """
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return True, "host vazio"
    if host in {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}:
        return True, "host local proibido"
    for sufixo in (".local", ".internal", ".localhost", ".home.arpa"):
        if host.endswith(sufixo):
            return True, f"dominio interno proibido ({sufixo})"

    literal = host.strip("[]")
    try:
        ip = ipaddress.ip_address(literal)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            return True, f"ip nao publico: {ip}"
        return False, ""

    if not resolve:
        return False, ""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        return True, f"nao resolveu {host}: {exc}"
    for info in infos:
        endereco = str(info[4][0]).split("%")[0]
        try:
            ip = ipaddress.ip_address(endereco)
        except ValueError:
            continue
        if not ip.is_global:
            return True, f"{host} resolve para ip nao publico: {ip}"
    return False, ""


def validate_url(url: str, *, resolve: bool = True) -> urllib.parse.SplitResult:
    parsed = urllib.parse.urlsplit((url or "").strip())
    esquema = parsed.scheme.lower()
    if esquema not in {"http", "https"}:
        raise WebFetchError(
            f"esquema nao permitido: {parsed.scheme!r} (aceito so http/https)"
        )
    host = parsed.hostname
    if not host:
        raise WebFetchError(f"url sem host: {url!r}")
    bloqueado, motivo = host_is_blocked(host, resolve=resolve)
    if bloqueado:
        raise WebFetchError(f"url bloqueada ({motivo}): {url}")
    return parsed


def detect_charset(raw: bytes, default: str = "utf-8") -> str:
    """Descobre o charset: BOM -> <meta charset> -> utf-8 valido -> cp1252."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    cabeca = raw[:4096]
    achado = META_CHARSET_RE.search(cabeca)
    if achado:
        nome = achado.group(1).decode("ascii", "ignore").strip().lower()
        if nome:
            try:
                codecs.lookup(nome)
                return nome
            except LookupError:
                log.debug("charset desconhecido no meta: %r", nome)
    try:
        raw.decode(default)
        return default
    except UnicodeDecodeError:
        return "cp1252"


# --------------------------------------------------------------------------
# renderizacao para o prompt
# --------------------------------------------------------------------------


def _select_blocks(blocks: list[str], *, max_chars: int, focus: str | None = None):
    termo = (focus or "").strip().lower()
    itens = []
    for indice, texto in enumerate(blocks):
        acertos = texto.lower().count(termo) if termo else 0
        itens.append((indice, texto, acertos))
    if termo:
        itens.sort(key=lambda item: (-item[2], item[0]))

    escolhidos: list[tuple[int, str]] = []
    usado = 0
    for indice, texto, _acertos in itens:
        custo = len(texto) + 10
        if usado + custo > max_chars:
            if escolhidos:
                continue
            texto = texto[: max(80, max_chars - 10)]
            custo = len(texto) + 10
        escolhidos.append((indice + 1, texto))
        usado += custo
    escolhidos.sort(key=lambda item: item[0])
    return escolhidos, len(blocks) - len(escolhidos)


def format_for_llm(
    doc: ExtractedPage,
    *,
    page: FetchedPage | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    focus: str | None = None,
    label: str = "web_fetch",
) -> str:
    """Monta o texto que vai para o prompt: cabecalho + blocos § + links.

    `label` e so o rotulo do cabecalho: `web_fetch` quando veio da ferramenta,
    `web_plan` quando o harness baixou a URL citada no pedido.
    """
    corpo = doc.text or render_document(doc)
    blocos = to_blocks(corpo)
    total = len(blocos)
    escolhidos, omitidos = _select_blocks(blocos, max_chars=max_chars, focus=focus)

    cabecalho = [f"[{label}] url={doc.url}"]
    if page is not None:
        cabecalho.append(
            f"status={page.status} bytes={page.n_bytes} charset={page.charset} "
            f"truncado_em_bytes={page.truncated_bytes}"
        )
    if doc.title:
        cabecalho.append(f"titulo={doc.title}")
    cabecalho.append(f"blocos={total} entregues={len(escolhidos)}")

    pedacos = [f"§{indice} {texto}" for indice, texto in escolhidos]
    saida = "\n".join(cabecalho) + "\n\n" + "\n\n".join(pedacos)

    if omitidos:
        saida += (
            f"\n\n[truncado: {len(escolhidos)} de {total} blocos; "
            "aumente max_chars ou passe focus=<termo>]"
        )

    if doc.links:
        sobra = max_chars - len(saida)
        if sobra > 200:
            linhas = [
                f"  {n}. {rotulo or url} -> {url}"
                for n, (rotulo, url) in enumerate(doc.links, 1)
            ]
            saida += ("\n\n[links]\n" + "\n".join(linhas))[:sobra]

    log.debug(
        "format url=%s chars=%s blocos_entregues=%s/%s links=%s",
        doc.url,
        len(saida),
        len(escolhidos),
        total,
        len(doc.links),
    )
    return saida


# --------------------------------------------------------------------------
# rede
# --------------------------------------------------------------------------


def fetch(
    url: str, *, timeout: float = DEFAULT_TIMEOUT, max_bytes: int = DEFAULT_MAX_BYTES
) -> FetchedPage:
    """Baixa a URL respeitando limites. Usa rede: nao chame em teste offline."""
    if not web_enabled():
        raise WebFetchError(f"web desligada por {WEB_ENV}")
    parsed = validate_url(url)
    alvo = parsed.geturl()
    pedido = urllib.request.Request(
        alvo,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    log.debug("fetch url=%s timeout=%s max_bytes=%s", alvo, timeout, max_bytes)
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as resposta:
            status = int(getattr(resposta, "status", 0) or 0)
            bruto = resposta.read(max_bytes + 1)
            ctype = ""
            charset_hint = None
            try:
                ctype = resposta.headers.get_content_type() or ""
                charset_hint = resposta.headers.get_content_charset()
            except Exception:  # headers exoticos
                pass
            final_url = resposta.geturl() or alvo
    except urllib.error.HTTPError as exc:
        raise WebFetchError(f"http {exc.code} em {alvo}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise WebFetchError(f"falha de rede em {alvo}: {exc}") from exc

    truncado = len(bruto) > max_bytes
    if truncado:
        bruto = bruto[:max_bytes]
    charset = charset_hint or detect_charset(bruto)
    try:
        texto = bruto.decode(charset, errors="replace")
    except LookupError:
        charset = "utf-8"
        texto = bruto.decode(charset, errors="replace")

    page = FetchedPage(
        url=url,
        final_url=final_url,
        status=status,
        content_type=ctype,
        charset=charset,
        n_bytes=len(bruto),
        truncated_bytes=truncado,
        text=texto,
    )
    log.debug(
        "fetch ok url=%s status=%s bytes=%s charset=%s truncado=%s",
        alvo,
        status,
        page.n_bytes,
        charset,
        truncado,
    )
    return page


def web_fetch(
    url: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    focus: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> str:
    """Ponto de entrada para a ferramenta: URL -> texto limpo para a LLM."""
    page = fetch(url, timeout=timeout, max_bytes=max_bytes)
    doc = extract(page.text, page.final_url or url)
    return format_for_llm(doc, page=page, max_chars=max_chars, focus=focus)


if __name__ == "__main__":
    from .webpage_selftest import _cli

    raise SystemExit(_cli(sys.argv[1:]))
