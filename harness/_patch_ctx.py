"""Reescreve o trecho de orçamento de `read_symbol_context`.

Ordem nova: monta o RODAPÉ primeiro (é previsível), reserva o espaço dele e
só então gasta o resto com cabeçalho + código do alvo + dependências.
"""

from pathlib import Path

NOVO = '''    # ---- cabeçalho ----------------------------------------------------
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

    texto_cabecalho = "\\n".join(cabecalho)

    # ---- rodapé (montado ANTES: é ele que diz o que ficou de fora) -----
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
            mostrados = usados_por[:MAX_REFERENCES_SHOWN]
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
    orcamento = max(500, int(max_chars))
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
        pedaco = codigo[:corte].rsplit("\\n", 1)[0]
        proxima = alvo.start + pedaco.count("\\n") + 1
        bloco = (
            _code_block(alvo, pedaco)
            + f"\\n… (cortado em {corte} chars; continua em {alvo.path} linha "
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
            bloco_dep = f"{titulo}\\n{corpo}"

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
    partes.append("\\n".join(rodape))

    return "\\n\\n".join(partes)


'''

path = Path(__file__).resolve().parent / "mini_harness" / "symbolcontext.py"
texto = path.read_text(encoding="utf-8")

inicio = texto.find("    # ---- cabeçalho")
fim = texto.find("def search_symbols_text")

assert inicio > 0 and fim > inicio, (inicio, fim)

path.write_text(texto[:inicio] + NOVO + texto[fim:], encoding="utf-8")
print("trecho substituído;", len(NOVO), "chars novos")
