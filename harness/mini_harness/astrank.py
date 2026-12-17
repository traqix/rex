"""Ranking de símbolos do plano estrutural (AST) — peso por raridade.

Separado de `astplan.py` para o módulo do plano caber no teto de 600 linhas do
projeto. Aqui fica só a pontuação: tokens do pedido, variantes de nome, tokens
de caminho, raridade (IDF suave) e a seleção dos símbolos mais prováveis —
funções aninhadas incluídas, com `skip` para o que já está no prompt.

Nada aqui chama LLM nem executa ferramenta: é algoritmo determinístico.
"""

from __future__ import annotations

import re
from pathlib import Path

from .codeindex import ProjectIndex
from .symbols import Symbol

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")

# Palavras que aparecem no pedido mas não são nome de símbolo: se entrassem no
# ranking, casariam com o docstring de meio projeto.
_STOP_WORDS = frozenset(
    """a ao aos as com como da das de do dos e em entre esse essa esta este eu
    foi isso ja mais mas meu minha nao nos nossa o os ou para pela pelo por que
    quero se sem sobre tarefa tenho um uma voce vou
    funcionar funciona explica explicar explique explicacao analise analisar
    investigue investigar entender entenda descreva descrever documente
    revisar revise mapear mapeie rastrear localize localizar descubra descobrir
    identifique identificar procure procurar busque buscar encontre encontrar
    mostre mostrar veja ver
    arquivo arquivos codigo funcao funcoes classe classes metodo metodos modulo
    modulos simbolo simbolos mecanismo mecanismos linha linhas
    codigos fonte projeto projetos tudo todos parte partes trecho trechos
    explique-me favor preciso gostaria queria ajude ajudar
    """.split()
)

# Tokens curtos que são nome técnico de verdade: sem eles, `ast`, `json` e
# `pkg` caem no filtro de tamanho e o pedido fica sem termo útil.
_SHORT_CODE_TERMS = frozenset("""api ast cfg cli css csv ctx doc env err git hex
    html http idx ini json log max min msg pkg ref req res run sql src std str
    sys tag tmp toml txt url utf venv xml yaml""".split())

MAX_QUERY_TERMS = 8


# ----------------------------------------------------------------------
# Plano
# ----------------------------------------------------------------------

def _terms(query: str) -> list[str]:
    """Identificadores distintivos do pedido (o resto é ruído em português).

    Contam como pista, mesmo sendo curtos: siglas (`AST`), nomes técnicos
    conhecidos (`ast`, `json`, `pkg`), `snake_case`/`camelCase` e palavras >= 7.
    """
    terms: list[str] = []

    for token in _IDENTIFIER.findall(query or ""):
        baixo = token.lower()

        if baixo in _STOP_WORDS:
            continue

        sigla = len(token) >= 2 and token.isupper()
        tecnico = baixo in _SHORT_CODE_TERMS

        if not (sigla or tecnico) and len(token) < 4:
            continue

        if (
            not sigla
            and not tecnico
            and "_" not in token
            and not any(char.isupper() for char in token[1:])
            and len(token) < 7
        ):
            continue

        if token not in terms:
            terms.append(token)

    return terms[:MAX_QUERY_TERMS]


def _name_variants(name: str, qualname: str) -> tuple[set[str], set[str]]:
    """Nome/qualname em minúsculas, aceitando o privado sem o `_` inicial.

    O pedido diz `read_symbol` e o símbolo indexado é `ToolBox._read_symbol`:
    sem essa tolerância, justamente as funções internas ficariam de fora.
    """
    nomes = {name.lower()}
    qualnames = {qualname.lower()} if qualname else set()

    if name.startswith("_"):
        nomes.add(name.lower().lstrip("_"))

    if qualname:
        prefixo, _, ultimo = qualname.rpartition(".")
        if ultimo.startswith("_"):
            limpo = ultimo.lower().lstrip("_")
            qualnames.add(f"{prefixo.lower()}.{limpo}" if prefixo else limpo)

    return nomes, qualnames


def _path_tokens(path: str) -> set[str]:
    """Tokens do caminho inteiro (pastas e arquivo), em minúsculas.

    `mini_harness/astplan.py` → {"mini", "harness", "astplan", "py"}. É o que
    permite ao pedido citar a pasta ("no harness") e alcançar o arquivo.
    """
    tokens: set[str] = set()

    for parte in re.split(r"[\\/]", path or ""):
        tokens.update(
            token.lower() for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", parte)
        )

    return tokens


# Piso de pontuação para o símbolo entrar no plano com código.
MIN_SCORE = 10

# Corpus mínimo para medir frequência: em índice pequeno (projeto de teste com
# 2 símbolos) todo termo pareceria universal e o casamento por arquivo morreria.
MIN_CORPUS = 8


def _raridade(documentos: int, total: int) -> float:
    """IDF suave de um termo: 1.0 (único no índice) até 0.25 (universal).

    Sem isso, um termo que aparece em (quase) todo o índice pontua igual a um
    identificador raro. No próprio projeto, `harness` está em 46% dos símbolos:
    peso fixo de pasta fazia todo mundo passar do limiar e o ranking virava
    ordem alfabética.
    """
    if total <= 0 or documentos <= 0:
        return 0.0

    fracao = min(1.0, documentos / max(total, MIN_CORPUS))
    return max(0.25, 1.0 - 0.75 * fracao)


def _symbol_tokens(symbol: Symbol) -> set[str]:
    """Identificadores do símbolo (nome, qualname, assinatura e docstring)."""
    return {
        token.lower()
        for token in _IDENTIFIER.findall(
            f"{symbol.name} {symbol.qualname} {symbol.signature} {symbol.doc}"
        )
    }


def _rank_symbols(
    index: ProjectIndex,
    query: str,
    terms: list[str],
    *,
    limit: int,
    skip: frozenset[str] = frozenset(),
) -> list[Symbol]:
    """Símbolos mais prováveis para o pedido (aninhadas incluídas).

    `skip` são qualnames que JÁ estão no prompt (contexto lexical ou bloco de
    arquivo citado): repetir o mesmo código gastaria tokens duas vezes.
    """
    lowered = query.lower()
    term_set = {term.lower() for term in terms}
    ranked: list[tuple[int, Symbol]] = []

    # Faixas dos símbolos que JÁ estão no prompt: o que estiver dentro delas
    # (as aninhadas, tipicamente) também já foi entregue e não volta.
    ignoradas: list[tuple[str, int, int]] = []

    if skip:
        for symbol in index.symbols():
            if symbol.qualname.lower() in skip:
                ignoradas.append((symbol.path, symbol.start, symbol.end))

    # Quantos símbolos cada termo alcança: é o que dá o peso por raridade.
    total = 0
    frequencia: dict[str, int] = {}

    for symbol in index.symbols():
        total += 1
        # Caminho entra na conta: o bônus de pasta/arquivo só discrimina quando
        # o termo é raro no índice inteiro, não só no nome dos símbolos.
        documentos = _symbol_tokens(symbol) | _path_tokens(symbol.path)
        for termo in term_set & documentos:
            frequencia[termo] = frequencia.get(termo, 0) + 1

    for symbol in index.symbols():
        if skip and symbol.qualname.lower() in skip:
            continue

        if any(
            path == symbol.path and start <= symbol.start and symbol.end <= end
            for path, start, end in ignoradas
        ):
            continue

        nomes, qualnames = _name_variants(symbol.name, symbol.qualname)
        score = 0

        if any(
            re.search(rf"(?<![\w]){re.escape(alvo)}(?![\w])", lowered)
            for alvo in qualnames
        ):
            score += 30
        elif any(
            re.search(rf"(?<![\w]){re.escape(alvo)}(?![\w])", lowered)
            for alvo in nomes
        ):
            score += 22

        score += 5 * len(term_set & _symbol_tokens(symbol))

        # O caminho puxa os vizinhos: o arquivo citado (peso maior, é o alvo
        # explícito) e as pastas (o pedido fala "harness" e quem implementa é
        # `mini_harness/astplan.py`). Começo de token ("ast" → "astplan") vale
        # menos que o casamento exato.
        arquivo = _path_tokens(Path(symbol.path).name)
        pastas = _path_tokens(symbol.path) - arquivo

        for termo in term_set:
            if termo in arquivo:
                base = 12
            elif termo in pastas:
                base = 8
            elif len(termo) >= 3 and any(
                parte.startswith(termo) for parte in arquivo | pastas
            ):
                base = 4
            else:
                continue

            # Termo de pasta que aparece em 46% do índice não distingue nada:
            # o peso cai junto com a raridade em vez de ser fixo.
            peso = int(round(base * _raridade(frequencia.get(termo, 0), total)))
            if peso > 0:
                score += peso

        if score >= MIN_SCORE:
            ranked.append((score, symbol))

    ranked.sort(key=lambda item: (-item[0], item[1].path, item[1].start))

    selected: list[Symbol] = []
    for _, symbol in ranked:
        # Aninhada já vem dentro do código do pai: não repetir.
        if any(
            parent.path == symbol.path
            and parent.start <= symbol.start
            and symbol.end <= parent.end
            for parent in selected
        ):
            continue

        selected.append(symbol)

        if len(selected) >= max(1, limit):
            break

    return selected
