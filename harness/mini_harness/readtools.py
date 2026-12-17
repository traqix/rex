"""Leitura e busca com ANTECIPAÇÃO — o harness adianta o próximo passo.

`ToolBox` só delega para cá (o arquivo de ferramentas passaria do teto de 600
linhas do projeto). A ideia é a mesma nos dois casos: depois de uma leitura ou
busca, o próximo passo do modelo é previsível e barato de fazer localmente —

- `read_file_text`: se o pedido foi uma faixa grande e o arquivo continua depois
  do corte, entrega a MAIOR faixa contígua que cabe no orçamento em vez de
  exatamente `limit` linhas (o modelo não gasta uma volta pedindo "o resto");
  janela pequena é respeitada. Se o arquivo é Python e ainda sobra corte, anexa
  o mapa dos símbolos que faltam (`read_symbol(name)` numa leitura só).
- `search_text_text`: depois das ocorrências anexa o CÓDIGO dos símbolos que as
  contêm (índice AST local) — a volta "read_symbol do que apareceu" deixa de
  existir. As faixas entregues entram na cobertura de leitura, então pedir o
  mesmo trecho depois é barrado.

Nada aqui chama LLM: é leitura de disco + índice `ast`.
"""

from __future__ import annotations

import re

from .symbolcontext import read_symbol_context
from .tool_specs import SEARCH_CODE_MARKER
from .workspace import WorkspaceError

# Quantos símbolos entram no mapa que acompanha uma leitura truncada (a dica
# custa ~50 chars por linha; o resto vira "+N símbolos").
MAX_HINT_SYMBOLS = 12

# Antecipação de leitura: faixa pedida a partir daqui é ampliada até o
# orçamento quando o arquivo continua depois do corte. Janela menor que isso é
# respeitada (ali o modelo quer só o trecho).
AUTO_WIDEN_MIN_LIMIT = 40

# Antecipação de busca: quantos símbolos (e quantos caracteres) vão junto das
# ocorrências do `search_text`.
SEARCH_CODE_SYMBOLS = 2
SEARCH_CODE_CHARS = 6_000


def read_file_text(
    toolbox, path: str, offset: int | None = None, limit: int | None = None
) -> str:
    """`read_file` + ampliação antecipada + mapa de símbolos quando corta."""
    saida = toolbox.workspace.read_file(path, offset=offset, limit=limit)
    saida = _widen_read(toolbox, path, saida, offset, limit)
    dica = symbol_hint(toolbox, path, saida)

    return saida if not dica else f"{saida}\n\n{dica}"


def _widen_read(toolbox, path: str, saida: str, offset, limit) -> str:
    """Amplia a faixa pedida até o orçamento, quando o arquivo continua."""
    if "… continua; use offset=" not in saida:
        return saida

    if limit is not None and int(limit) < AUTO_WIDEN_MIN_LIMIT:
        return saida

    inicio = max(1, int(offset or 1))

    try:
        maior = toolbox.workspace.read_file(
            path,
            offset=inicio,
            limit=None,
            max_chars=toolbox.workspace.max_result_chars,
        )
    except WorkspaceError:
        return saida

    if len(maior) <= len(saida):
        return saida

    pedido = f"offset={inicio}" + (
        "" if limit is None else f", limit={limit}"
    )

    return (
        f"{maior}\n[harness] pedido original: {pedido} — o arquivo continua "
        f"depois do corte, então esta é a maior faixa contígua que cabe no "
        f"orçamento (não precisa pedir as próximas janelas)."
    )


def symbol_hint(toolbox, path: str, saida: str) -> str:
    """Mapa do que FALTA ler no arquivo — só quando a leitura foi cortada."""
    corte = re.search(r"… continua; use offset=(\d+)", saida)

    if corte is None:
        return ""

    workspace = toolbox.workspace

    try:
        alvo = workspace.resolve(path)
    except WorkspaceError:
        return ""

    if not alvo.is_file() or alvo.suffix.lower() != ".py":
        return ""

    relativo = workspace.relative(alvo)
    simbolos = sorted(
        (item for item in toolbox._index().symbols() if item.path == relativo),
        key=lambda item: item.start,
    )

    if not simbolos:
        return ""

    proxima = int(corte.group(1))
    restantes = [item for item in simbolos if item.start >= proxima]
    mostrados = (restantes or simbolos[-MAX_HINT_SYMBOLS:])[:MAX_HINT_SYMBOLS]
    linhas = [
        f"A PARTIR DA LINHA {proxima} — símbolos em {relativo} (read_symbol(name) "
        "traz o código com as aninhadas e as dependências numa leitura só, em "
        "vez de abrir o arquivo de novo):"
    ]

    for item in mostrados:
        linhas.append(f"- {item.qualname}  linhas {item.span}  ({item.kind})")

    resto = len(restantes) - len(mostrados)

    if resto > 0:
        linhas.append(f"(+{resto} símbolo(s): search_symbols(pattern) acha por nome)")

    return "\n".join(linhas)


def search_text_text(
    toolbox,
    pattern: str,
    path: str = ".",
    max_results: int | None = None,
    ignore_case: bool = True,
    context: int = 0,
) -> str:
    """`search_text` + o código dos símbolos que contêm as ocorrências."""
    saida = toolbox.workspace.search_text(
        pattern, path, max_results or 60, ignore_case, context
    )

    return attach_search_code(toolbox, saida)


def attach_search_code(toolbox, saida: str) -> str:
    """Anexa o código dos símbolos que contêm as primeiras ocorrências."""
    if not saida or saida.lower().startswith("nenhuma ocorr"):
        return saida

    ocorrencias: dict[str, list[int]] = {}

    for achado in re.finditer(r"(?:^|\n)([^\r\n:]+\.py):(\d+):", saida):
        caminho = achado.group(1).replace("\\", "/")
        ocorrencias.setdefault(caminho, []).append(int(achado.group(2)))

    if not ocorrencias:
        return saida

    try:
        indice = toolbox._index()
    except Exception:  # índice indisponível nunca derruba a busca
        return saida

    por_caminho: dict[str, list] = {}

    for item in indice.symbols():
        if item.path in ocorrencias and item.kind in {"function", "method"}:
            por_caminho.setdefault(item.path, []).append(item)

    pontuados: dict[str, list] = {}

    for caminho, linhas in ocorrencias.items():
        for linha in linhas:
            contendo = [
                item
                for item in por_caminho.get(caminho, [])
                if item.start <= linha <= item.end
            ]

            if not contendo:
                continue

            alvo = min(contendo, key=lambda item: (item.end - item.start, item.start))
            registro = pontuados.setdefault(alvo.qualname, [alvo, 0])
            registro[1] += 1

    if not pontuados:
        return saida

    escolhidos = sorted(
        pontuados.values(), key=lambda par: (-par[1], par[0].start)
    )[:SEARCH_CODE_SYMBOLS]
    partes: list[str] = []
    usado = 0

    for simbolo, _ in escolhidos:
        restante = SEARCH_CODE_CHARS - usado

        if restante < 800:
            break

        try:
            trecho = read_symbol_context(
                indice,
                simbolo.qualname,
                depth=0,
                references=False,
                max_chars=restante,
            )
        except Exception:
            continue

        if not trecho.strip():
            continue

        partes.append(trecho)
        usado += len(trecho) + 2

    if not partes:
        return saida

    return saida + SEARCH_CODE_MARKER + "\n" + "\n\n".join(partes)
