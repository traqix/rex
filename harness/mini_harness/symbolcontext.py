"""Monta o contexto de UM símbolo: código + aninhadas + dependências + orçamento.

É a peça que responde, numa única chamada de ferramenta, o que hoje custa
várias voltas ao modelo ("onde está X?", "o que tem dentro de X?", "o que X
chama?", "quem usa X?") — com deduplicação e um teto de caracteres.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from .codeindex import ProjectIndex
from .symbols import EXACT, Symbol

# Teto padrão do pacote de contexto (alinhado a HARNESS_MAX_TOOL_CHARS).
DEFAULT_CONTEXT_CHARS = 8_000

# Piso prático: cabeçalho + assinatura + rodapé já ocupam ~1.000 chars.
MIN_CONTEXT_CHARS = 1_500

# Quantas chamadas não resolvidas aparecem no rodapé (só informativo).
MAX_UNRESOLVED_SHOWN = 12

# Quantos itens as listas do rodapé mostram (elas também gastam contexto).
MAX_REFERENCES_SHOWN = 8
MAX_OMITTED_SHOWN = 6

# Espaço reservado no orçamento para o resumo final (orçamento + omitidos).
RESUMO_RESERVE = 300


def _code_block(symbol: Symbol, code: str) -> str:
    return f"--- {symbol.path}:{symbol.span} ---\n{code}"


def _dependencias(
    index: ProjectIndex,
    alvo: Symbol,
    *,
    depth: int,
    vistos: set[tuple[str, str]],
) -> tuple[list[tuple[Symbol, str, str]], list[str]]:
    """BFS nas chamadas do alvo: [(símbolo, confiança, origem)], [não resolvidas]."""
    encontrados: list[tuple[Symbol, str, str]] = []
    nao_resolvidas: list[str] = []
    fila: list[tuple[Symbol, int]] = [(alvo, 0)]

    while fila:
        atual, nivel = fila.pop(0)

        if nivel >= max(1, depth):
            continue

        for chamada in atual.calls:
            simbolo, confianca = index.resolve_call(atual, chamada)

            if simbolo is None:
                if nivel == 0 and chamada not in nao_resolvidas:
                    nao_resolvidas.append(chamada)
                continue

            chave = (simbolo.path, simbolo.qualname)

            if chave in vistos:
                continue

            vistos.add(chave)
            encontrados.append((simbolo, confianca, atual.qualname))

            if confianca == EXACT:
                fila.append((simbolo, nivel + 1))

    return encontrados, nao_resolvidas


def read_symbol_context(
    index: ProjectIndex,
    name: str,
    *,
    depth: int = 1,
    references: bool = False,
    max_chars: int = DEFAULT_CONTEXT_CHARS,
) -> str:
    """Contexto de um símbolo, pronto para entrar no prompt."""
    consulta = (name or "").strip()

    if not consulta:
        return "read_symbol: informe o nome de uma função, método ou classe."

    candidatos = index.get(consulta)

    if not candidatos:
        parecidos = index.find(consulta, limit=8)

        if not parecidos:
            return (
                f"Símbolo não encontrado: {consulta}. "
                "Use search_symbols(pattern) para procurar."
            )

        linhas = [f"Símbolo não encontrado: {consulta}. Parecidos:"]

        for item in parecidos:
            linhas.append(f"- {item.qualname}  ({item.path}:{item.span})")

        return "\n".join(linhas)

    if len(candidatos) > 1:
        linhas = [
            f"{len(candidatos)} símbolos chamados {consulta!r}. "
            "Repita com o nome qualificado:"
        ]

        for item in candidatos[:10]:
            linhas.append(f"- {item.qualname}  ({item.path}:{item.span})")

        return "\n".join(linhas)

    alvo = candidatos[0]
    aninhadas = index.nested_of(alvo)
    # O que já vem dentro do código do alvo não volta como dependência.
    vistos: set[tuple[str, str]] = {(alvo.path, alvo.qualname)}

    for item in aninhadas:
        vistos.add((item.path, item.qualname))

    dependencias, nao_resolvidas = _dependencias(
        index, alvo, depth=depth, vistos=vistos
    )

    # ---- cabeçalho ----------------------------------------------------
    cabecalho = [
        f"SÍMBOLO: {alvo.qualname}  ({alvo.kind})",
        f"ARQUIVO: {alvo.path}  linhas {alvo.span}",
    ]

    if alvo.signature:
        cabecalho.append(f"ASSINATURA: {alvo.signature}")

    if aninhadas:
        lista = ", ".join(
            f"{item.name} (l.{item.start}-{item.end})" for item in aninhadas
        )
        cabecalho.append(f"ANINHADAS (já dentro do código abaixo): {lista}")

    if alvo.doc:
        cabecalho.append(f"DOC: {alvo.doc}")

    texto_cabecalho = "\n".join(cabecalho)

    # ---- rodapé (montado ANTES: é ele que diz o que ficou de fora) -----
    # Piso: cabeçalho + assinatura + rodapé já são ~1.000 chars; abaixo disso
    # não sobra código nenhum para o modelo ler.
    orcamento = max(MIN_CONTEXT_CHARS, int(max_chars))
    rodape: list[str] = []

    if nao_resolvidas:
        mostradas = nao_resolvidas[:MAX_UNRESOLVED_SHOWN]
        resto = len(nao_resolvidas) - len(mostradas)
        texto = ", ".join(mostradas) + (f" (+{resto})" if resto > 0 else "")
        rodape.append(
            "NÃO RESOLVIDAS (receptor desconhecido, biblioteca ou nome ambíguo "
            f"— fora do contexto): {texto}"
        )

    if references:
        usados_por = index.references(alvo)

        if usados_por:
            # Orçamento apertado é para código, não para lista de nomes.
            limite_refs = MAX_REFERENCES_SHOWN if orcamento >= 3_500 else 3
            mostrados = usados_por[:limite_refs]
            sobra_refs = len(usados_por) - len(mostrados)
            lista = ", ".join(
                f"{item.qualname} ({item.path}:{item.span})" for item in mostrados
            )
            if sobra_refs > 0:
                lista += f" (+{sobra_refs})"
            rodape.append(f"USADO POR ({len(usados_por)}, casamento por nome): {lista}")
        else:
            rodape.append("USADO POR: nenhuma chamada encontrada no índice.")

    # Reserva: o resumo final (orçamento + omitidos) é limitado por construção.
    reserva = sum(len(linha) + 1 for linha in rodape) + RESUMO_RESERVE
    limite_codigo = max(300, orcamento - len(texto_cabecalho) - reserva)

    partes = [texto_cabecalho]
    usados = len(texto_cabecalho)
    omitidos: list[str] = []

    codigo = index.source(alvo)
    bloco = _code_block(alvo, codigo)
    sobra = limite_codigo - usados

    # A função-alvo nunca é trocada por dependência: se não couber, corta o
    # fim do código e diz exatamente de onde continuar lendo.
    if len(bloco) > sobra:
        corte = max(0, sobra - 220)
        pedaco = codigo[:corte].rsplit("\n", 1)[0]
        proxima = alvo.start + pedaco.count("\n") + 1
        bloco = (
            _code_block(alvo, pedaco)
            + f"\n… (cortado em {corte} chars; continua em {alvo.path} linha "
            f"{proxima} — use read_file(path, offset={proxima}, limit=))"
        )

    partes.append(bloco)
    usados += len(bloco)

    # ---- dependências -------------------------------------------------
    if dependencias:
        titulo_dep = (
            f"--- DEPENDÊNCIAS ({depth} nível(is)) — "
            f"{len(dependencias)} símbolo(s), sem repetir ---"
        )
        partes.append(titulo_dep)
        usados += len(titulo_dep)

        for indice, (simbolo, confianca, origem) in enumerate(dependencias, 1):
            corpo = index.source(simbolo)
            via = "chamada direta" if confianca == EXACT else "nome único no projeto"
            titulo = (
                f"[{indice}] {simbolo.qualname}  ({simbolo.path}:{simbolo.span}, "
                f"{confianca} — {via} a partir de {origem})"
            )
            bloco_dep = f"{titulo}\n{corpo}"

            if usados + len(bloco_dep) > limite_codigo:
                omitidos.append(f"{simbolo.qualname} ({simbolo.path}:{simbolo.span})")
                continue

            partes.append(bloco_dep)
            usados += len(bloco_dep)

    # ---- resumo -------------------------------------------------------
    resumo = f"ORÇAMENTO: {orcamento} chars | usados ~{usados}"

    if omitidos:
        mostrados = omitidos[:MAX_OMITTED_SHOWN]
        sobra_om = len(omitidos) - len(mostrados)
        texto = ", ".join(mostrados) + (f" (+{sobra_om})" if sobra_om > 0 else "")
        resumo += (
            f" | omitidos {len(omitidos)}: {texto} — chame read_symbol(nome) "
            "individualmente ou aumente max_chars"
        )

    rodape.append(resumo)
    partes.append("\n".join(rodape))

    return "\n\n".join(partes)


def search_symbols_text(
    index: ProjectIndex,
    pattern: str,
    *,
    kind: str | None = None,
    regex: bool = False,
    limit: int = 25,
    max_chars: int = 4_000,
) -> str:
    """Lista compacta de símbolos (`arquivo:linhas  kind  assinatura  — doc`)."""
    achados = index.find(pattern, kind=kind, regex=regex, limit=max(1, limit))

    if not achados:
        return (
            f"Nenhum símbolo com {pattern!r}."
            + (" Use regex=True para padrão." if not regex else "")
        )

    linhas: list[str] = []
    usados = 0

    for simbolo in achados:
        linha = f"- {simbolo.header()}"

        if usados + len(linha) > max_chars:
            linhas.append(f"… (lista cortada em {max_chars} chars; refine o pattern)")
            break

        linhas.append(linha)
        usados += len(linha) + 1

    total = index.stats().get("simbolos", 0)
    linhas.append(
        f"({len(linhas)} de {total} símbolos indexados — "
        "use read_symbol(name) para ver o código)"
    )

    return "\n".join(linhas)
