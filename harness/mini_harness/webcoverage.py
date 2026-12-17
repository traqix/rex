"""Cobertura de URL: o extrato já entregue não volta inteiro ao prompt.

`web_plan` injeta o extrato da URL citada em `messages[0]` — bloco que a
compactação do turno (que só troca `role: tool` por stub) nunca apaga.
Registrar essa entrega na cobertura do turno, sob a chave `web:<url>`, faz o
`web_fetch` da MESMA URL ser barrado enquanto aquele extrato continuar
visível, em vez de baixar a página de novo e reenviar o mesmo texto.

Os "números de linha" aqui são BLOCOS `§N`: `blocos=12 entregues=12` significa
página inteira no prompt → 2ª chamada barrada. Entrega parcial (`entregues <
blocos`) NÃO barra: falta conteúdo, e pedir de novo com `focus`/`max_chars`
maior é legítimo.
"""

from __future__ import annotations

import re
import urllib.parse

WEB_PREFIX = "web:"

# Cabeçalho de cada extrato no texto do plano: `[web_plan] url=...`
URL_BLOCK_RE = re.compile(r"\[web_(?:plan|fetch)\] url=(\S+)")

# Linha do cabeçalho com o resultado da seleção de blocos.
DELIVERY_RE = re.compile(r"blocos=(\d+) entregues=(\d+)")


def normalize_url(url: str) -> str:
    """URL canônica para a chave: sem fragmento, host minúsculo, sem :80/:443."""
    bruto = (url or "").strip()

    if not bruto:
        return ""

    partes = urllib.parse.urlsplit(bruto)
    esquema = partes.scheme.lower()
    host = (partes.hostname or "").lower()
    porta = partes.port

    if porta and not (
        (esquema == "http" and porta == 80) or (esquema == "https" and porta == 443)
    ):
        host = f"{host}:{porta}"

    caminho = partes.path or "/"
    query = f"?{partes.query}" if partes.query else ""

    return f"{esquema}://{host}{caminho}{query}"


def web_key(url: str) -> str:
    """Chave da cobertura para uma URL (`web:<url normalizada>`)."""
    return WEB_PREFIX + normalize_url(url)


def _coverage_key(key: str) -> str:
    """Mesma normalização de `AgentReadMixin._coverage_path`."""
    normalizado = str(key or "").replace("\\", "/")

    while normalizado.startswith("./"):
        normalizado = normalizado[2:]

    return normalizado.casefold()


def deliveries_from_text(text: str) -> list[tuple[str, int, int]]:
    """`(url, entregues, total)` de cada extrato presente no texto do plano."""
    achados: list[tuple[str, int, int]] = []
    atual: str | None = None

    for linha in (text or "").splitlines():
        bloco = URL_BLOCK_RE.search(linha)

        if bloco:
            atual = bloco.group(1)
            continue

        entrega = DELIVERY_RE.search(linha)

        if entrega and atual:
            achados.append((atual, int(entrega.group(2)), int(entrega.group(1))))
            atual = None

    return achados


def record_delivery(
    coverage: dict[str, list[tuple[int, int]]],
    totals: dict[str, int] | None,
    url: str,
    entregues: int,
    total: int,
) -> bool:
    """Marca na cobertura do turno os blocos desta URL que foram ao prompt."""
    if not url or total <= 0 or entregues <= 0:
        return False

    chave = _coverage_key(web_key(url))
    fim = max(1, min(int(entregues), int(total)))
    faixas = sorted([*coverage.get(chave, []), (1, fim)])
    mescladas: list[tuple[int, int]] = []

    for inicio, final in faixas:
        if mescladas and inicio <= mescladas[-1][1] + 1:
            mescladas[-1] = (mescladas[-1][0], max(mescladas[-1][1], final))
        else:
            mescladas.append((inicio, final))

    coverage[chave] = mescladas

    if totals is not None:
        totals[chave] = int(total)

    return True


def blocked_message(url: str) -> str:
    """Aviso de URL já entregue (mesmo prefixo da trava de leitura)."""
    return (
        f"LEITURA BLOQUEADA: {url} já foi baixada e o extrato dela está no "
        "contexto atual (bloco PÁGINA(S) WEB CITADA(S) NO PEDIDO, no início do "
        "prompt). Reutilize esse extrato; para outro trecho da mesma página, "
        "chame web_fetch com focus=<termo> ou aumente max_chars."
    )
