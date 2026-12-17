"""Página web citada no pedido, baixada e filtrada ANTES da 1ª volta ao modelo.

`web_fetch` (ferramenta) só ajuda quando o modelo decide chamar. Quando o
pedido do usuário já traz a URL — "leia https://... e implemente" — o harness
não tem por que esperar: ele baixa, filtra (ver `webpage`) e injeta o extrato
em `messages[0]`, onde a compactação do turno não apaga. É o mesmo desenho do
`astplan.plan_inspection` e do `readplan.plan_named_files`: aquisição pelo
harness, não pelo modelo.

Nada aqui chama LLM: é rede + algoritmo determinístico. O parser/filtro mora
em `webpage_parser.py`; a rede e a guarda SSRF em `webpage.py`.

Kill switch: `MINI_HARNESS_WEB=off` faz o plano voltar vazio (nenhuma rede).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from . import webpage

# URL http(s) citada no texto do pedido. Para antes de espaço e de fechamento
# de markdown/pontuação: "veja https://x.org/a)." não vira URL com ")".
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)

# Pontuação que costuma vir colada no fim da URL dentro de uma frase.
_PONTUACAO_FINAL = ".,;:!?*"

# Teto do bloco injetado no prompt (alinhado ao contexto local pré-carregado).
WEB_PLAN_CHARS = 6_000

# Quantas URLs do pedido são baixadas já na 1ª volta (o resto: `web_fetch`).
MAX_PLAN_URLS = 2

# Orçamento mínimo por URL para a rede valer a pena.
MIN_URL_CHARS = 600


@dataclass(frozen=True)
class WebPlan:
    """Resultado determinístico: o texto pronto e o que foi baixado."""

    text: str = ""
    urls: tuple[str, ...] = ()
    chars: int = 0
    matched: bool = False
    truncated: bool = False
    errors: tuple[str, ...] = ()


def urls_in(query: str, *, limit: int = MAX_PLAN_URLS) -> list[str]:
    """URLs http(s) citadas no pedido, sem pontuação colada e sem repetição."""
    achadas: list[str] = []

    for match in _URL.finditer(query or ""):
        alvo = match.group(0).rstrip(_PONTUACAO_FINAL)

        # parêntese/colchete de fechamento desbalanceado é da frase, não da URL
        for abre, fecha in (("(", ")"), ("[", "]")):
            while alvo.endswith(fecha) and alvo.count(fecha) > alvo.count(abre):
                alvo = alvo[:-1]

        if not alvo or alvo in achadas:
            continue

        achadas.append(alvo)

        if len(achadas) >= max(1, int(limit)):
            break

    return achadas


def plan_web(
    query: str,
    *,
    max_chars: int = WEB_PLAN_CHARS,
    focus: str | None = None,
    fetch: Callable[[str], Any] | None = None,
    raw_saver: Callable[[str, Any], str] | None = None,
) -> WebPlan:
    """Baixa e filtra as URLs citadas no pedido (sem LLM).

    `fetch` e `raw_saver` são injetáveis para teste offline: por padrão usa
    `webpage.fetch` (rede de verdade) e não grava o HTML cru. Devolve `text`
    pronto para `messages[0]`; falha de rede vira uma linha no texto (para o
    modelo saber que a URL foi tentada e não repetir a chamada), não exceção.
    """
    alvos = urls_in(query)

    if not alvos or not webpage.web_enabled():
        return WebPlan()

    orcamento = max(MIN_URL_CHARS, int(max_chars))
    baixar = fetch or webpage.fetch
    header = (
        "PÁGINA(S) WEB CITADA(S) NO PEDIDO (baixadas e filtradas pelo harness, "
        "sem LLM; o HTML cru fica em .mini-harness/webfetch/ se precisar do que "
        "ficou de fora):"
    )
    parts: list[str] = [header]
    usados = len(header) + 2
    baixadas: list[str] = []
    erros: list[str] = []
    truncado = False

    for alvo in alvos:
        restante = orcamento - usados

        if restante < MIN_URL_CHARS:
            truncado = True
            break

        try:
            page = baixar(alvo)
            doc = webpage.extract(page.text, page.final_url or alvo)
        except webpage.WebFetchError as exc:
            erros.append(f"{alvo}: {exc}")
            linha = f"[web_plan] falha ao baixar {alvo}: {exc}"
            parts.append(linha)
            usados += len(linha) + 2
            continue
        except Exception as exc:  # rede exótica nunca derruba o turno
            erros.append(f"{alvo}: {exc}")
            linha = f"[web_plan] falha ao baixar {alvo}: {exc}"
            parts.append(linha)
            usados += len(linha) + 2
            continue

        bloco = webpage.format_for_llm(
            doc,
            page=page,
            max_chars=max(MIN_URL_CHARS, restante - 120),
            focus=focus,
            label="web_plan",
        )
        baixadas.append(alvo)

        if raw_saver is not None:
            try:
                salvo = raw_saver(alvo, page)
            except Exception:
                salvo = ""

            if salvo:
                bloco += f"\n[html cru: {salvo}]"

        parts.append(bloco)
        usados += len(bloco) + 2

    texto = "\n\n".join(parts)

    if len(texto) > orcamento:
        texto = texto[:orcamento] + "\n[plano web cortado pelo orçamento]"
        truncado = True

    return WebPlan(
        text=texto,
        urls=tuple(baixadas),
        chars=len(texto),
        matched=True,
        truncated=truncado,
        errors=tuple(erros),
    )
