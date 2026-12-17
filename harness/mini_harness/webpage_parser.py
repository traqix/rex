"""Nucleo puro de extracao de HTML para o harness (somente stdlib).

Transforma HTML cru em texto util: remove
<script>/<style>/<noscript>/<svg>/<nav>/<footer>/<aside>/comentarios,
decodifica entidades, monta markdown leve, coleta links e devolve o
conteudo em blocos numeraveis. NAO usa rede: e a parte testavel offline.

A capa publica (fetch/web_fetch/format_for_llm/guarda SSRF) vive em
`mini_harness.webpage`. A separacao existe para respeitar o teto de
600 linhas por arquivo do projeto.
"""

from __future__ import annotations

import dataclasses
import html as html_lib
import logging
import re
import urllib.parse
from html.parser import HTMLParser

LOGGER_NAME = "mini-harness"

# Onde o HTML cru baixado é guardado (o contexto recebe só o extrato).
WEBFETCH_DIR = ".mini-harness/webfetch"

DEFAULT_BLOCK_TARGET = 700
MAX_LINKS = 60
MAX_TITLE_CHARS = 200
MAX_PRE_CHARS = 4_000

log = logging.getLogger(LOGGER_NAME + ".web")

# tags cujo conteudo e ruido e deve ser descartado inteiro (nao geram texto
# nem links). ATENCAO: tags void (meta/link/embed) nao tem </fechamento>, por
# isso NAO podem entrar no contador de profundidade - ver VOID_TAGS.
SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "template",
        "canvas",
        "iframe",
        "object",
        "embed",
        "form",
        "button",
        "select",
        "option",
        "textarea",
        "meta",
        "link",
    }
)

# tags de "moldura" da pagina: o texto e descartado, mas os links <a> dentro
# delas ainda sao coletados (menu pode conter "proximo", indice, etc.)
BOILERPLATE_TAGS = frozenset({"nav", "footer", "aside"})

# tags sem fechamento: nunca mexem no contador de profundidade
VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

# tags que comecam um bloco novo de texto
LEVEL_TAGS = frozenset(
    {
        "p",
        "div",
        "section",
        "article",
        "main",
        "header",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "ul",
        "ol",
        "dl",
        "dt",
        "dd",
        "tr",
        "table",
        "thead",
        "tbody",
        "blockquote",
        "figure",
        "figcaption",
        "pre",
        "address",
    }
)

KIND_BY_TAG = {
    "h1": "h1",
    "h2": "h2",
    "h3": "h3",
    "h4": "h4",
    "h5": "h5",
    "h6": "h6",
    "li": "li",
    "dt": "li",
    "dd": "li",
    "pre": "pre",
    "blockquote": "quote",
    "figcaption": "p",
}

SKIP_LINK_SCHEMES = ("javascript:", "mailto:", "tel:", "data:", "#")

WS_RE = re.compile(r"\s+")


def clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


@dataclasses.dataclass
class ExtractedPage:
    url: str
    title: str
    blocks: list  # list[tuple[str, str]] -> (kind, texto)
    links: list  # list[tuple[str, str]]  -> (rotulo, url absoluta)
    removed_chars: int
    text: str = ""

    @property
    def n_chars(self) -> int:
        return len(self.text)


# --------------------------------------------------------------------------
# extrator (html.parser)
# --------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    def __init__(self, url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = url
        self.blocks: list[tuple[str, str]] = []
        self.links: list[tuple[str, str]] = []
        self.title = ""
        self.removed_chars = 0

        self._skip_depth = 0
        self._boiler_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_pre = 0
        self._buf: list[str] = []
        self._kind = "p"
        self._anchor: dict | None = None
        self._seen_links: set[str] = set()

    # -- buffer ----------------------------------------------------------
    def _flush(self) -> None:
        if self._in_pre:
            texto = "".join(self._buf)
            self._buf = []
            texto = texto.strip("\n")
            if texto.strip():
                self.blocks.append(("pre", clip(texto, MAX_PRE_CHARS)))
            return
        texto = WS_RE.sub(" ", "".join(self._buf)).strip()
        self._buf = []
        if texto:
            self.blocks.append((self._kind, texto))

    # -- links -----------------------------------------------------------
    def _add_link(self, anchor: dict) -> None:
        href = (anchor.get("href") or "").strip()
        if not href or href.lower().startswith(SKIP_LINK_SCHEMES):
            return
        absoluta = urllib.parse.urljoin(self.base_url, href)
        absoluta = absoluta.split("#", 1)[0]
        esquema = urllib.parse.urlsplit(absoluta).scheme.lower()
        if esquema not in {"http", "https"}:
            return
        if absoluta in self._seen_links:
            return
        rotulo = WS_RE.sub(" ", "".join(anchor.get("text") or [])).strip()
        self._seen_links.add(absoluta)
        self.links.append((clip(rotulo, 120), absoluta))

    # -- eventos ---------------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            if not self._skip_depth and not self._boiler_depth and tag in {"br", "hr"}:
                self._flush()
            return
        if tag in SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        dados = {nome.lower(): (valor or "") for nome, valor in attrs}
        if tag == "a":
            # links de nav/footer continuam uteis ("proximo", indice, docs)
            self._anchor = {"href": dados.get("href", ""), "text": []}
            return
        if tag in BOILERPLATE_TAGS:
            if not self._boiler_depth:
                self._flush()
            self._boiler_depth += 1
            return
        if self._boiler_depth:
            return
        if tag == "title":
            self._in_title = True
            self._title_parts = []
            return
        if tag == "pre":
            self._flush()
            self._in_pre += 1
            self._kind = "pre"
            return
        if tag in {"br", "hr"}:
            self._flush()
            return
        if tag in LEVEL_TAGS:
            self._flush()
            self._kind = KIND_BY_TAG.get(tag, "p")
            return

    def handle_startendtag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in {"br", "hr"} and not self._skip_depth:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in BOILERPLATE_TAGS:
            self._boiler_depth = max(0, self._boiler_depth - 1)
            if not self._boiler_depth:
                self._flush()
            return
        if tag == "a":
            if self._anchor is not None:
                self._add_link(self._anchor)
                self._anchor = None
            return
        if self._boiler_depth:
            return
        if tag == "title":
            if self._in_title:
                self._in_title = False
                self.title = clip(
                    WS_RE.sub(" ", "".join(self._title_parts)).strip(),
                    MAX_TITLE_CHARS,
                )
            return
        if tag in {"td", "th"}:
            if self._buf and not self._buf[-1].endswith(" | "):
                self._buf.append(" | ")
            return
        if tag == "pre":
            self._flush()
            self._in_pre = max(0, self._in_pre - 1)
            self._kind = "p"
            return
        if tag in LEVEL_TAGS or tag in {"br", "hr"}:
            self._flush()
            self._kind = "p"

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            self.removed_chars += len(data)
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._anchor is not None:
            self._anchor["text"].append(data)
        if self._boiler_depth:
            self.removed_chars += len(data)
            return
        if self._in_pre:
            self._buf.append(data)
            return
        pedaco = WS_RE.sub(" ", data)
        if not pedaco.strip():
            if self._buf and not self._buf[-1].endswith(" "):
                self._buf.append(" ")
            return
        self._buf.append(pedaco)

    def handle_comment(self, data: str) -> None:
        self.removed_chars += len(data)

    def close(self) -> None:  # nao deixa o parser reclamar de "unclosed"
        super().close()
        self._flush()


# --------------------------------------------------------------------------
# renderizacao
# --------------------------------------------------------------------------


def _render_block(kind: str, texto: str) -> str:
    if kind in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return "#" * int(kind[1]) + " " + texto
    if kind == "li":
        return "- " + texto
    if kind == "quote":
        return "> " + texto
    if kind == "pre":
        return "\n".join("    " + linha for linha in texto.splitlines())
    return texto


def render_document(doc: ExtractedPage) -> str:
    linhas: list[str] = []
    if doc.title:
        linhas.append(f"# {doc.title}")
    for kind, texto in doc.blocks:
        pedaco = _render_block(kind, texto)
        if pedaco:
            linhas.append(pedaco)
    return "\n".join(linhas).strip()


def extract(html_text: str, url: str = "", *, use_trafilatura: bool = True) -> ExtractedPage:
    """HTML -> texto util. Puro: nao usa rede, pode rodar em teste offline."""
    html_text = html_text or ""

    if use_trafilatura and html_text:
        texto = _try_trafilatura(html_text, url)
        if texto:
            doc = ExtractedPage(
                url=url, title="", blocks=[("p", t) for t in texto], links=[], removed_chars=0
            )
            doc.text = render_document(doc)
            log.debug("extract via trafilatura url=%s chars=%s", url, doc.n_chars)
            return doc

    parser = _TextExtractor(url)
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:  # HTML malformado nunca pode derrubar o agente
        log.debug("falha ao parsear html url=%s erro=%r", url, exc)
    parser._flush()

    blocks = parser.blocks
    if not blocks and html_text:
        # fallback: tira tags na marra
        cru = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_text)
        cru = re.sub(r"(?s)<[^>]+>", " ", cru)
        cru = WS_RE.sub(" ", html_lib.unescape(cru)).strip()
        if cru:
            blocks = [("p", clip(cru, MAX_PRE_CHARS))]

    doc = ExtractedPage(
        url=url,
        title=parser.title,
        blocks=blocks,
        links=parser.links[:MAX_LINKS],
        removed_chars=parser.removed_chars,
    )
    doc.text = render_document(doc)
    log.debug(
        "extract url=%s blocos=%s links=%s chars=%s ruido_removido=%s",
        url,
        len(doc.blocks),
        len(doc.links),
        doc.n_chars,
        doc.removed_chars,
    )
    return doc


def _try_trafilatura(html_text: str, url: str) -> str:
    """Acelerador opcional: usa trafilatura se estiver instalado."""
    try:
        import importlib.util

        if importlib.util.find_spec("trafilatura") is None:
            return ""
        import trafilatura  # type: ignore

        saida = trafilatura.extract(html_text, url=url or None, include_links=False)
        return (saida or "").strip()
    except Exception as exc:
        log.debug("trafilatura falhou url=%s erro=%r", url, exc)
        return ""


def to_blocks(text: str, *, target: int = DEFAULT_BLOCK_TARGET) -> list[str]:
    """Quebra o texto em blocos de tamanho previsivel (respeita paragrafos)."""
    blocos: list[str] = []
    buf: list[str] = []
    usado = 0
    for linha in (text or "").splitlines():
        if not linha.strip():
            if buf:
                blocos.append("\n".join(buf))
                buf = []
                usado = 0
            continue
        if buf and usado + len(linha) + 1 > target:
            blocos.append("\n".join(buf))
            buf = []
            usado = 0
        buf.append(linha)
        usado += len(linha) + 1
    if buf:
        blocos.append("\n".join(buf))
    return blocos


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
