"""Pré-leitura estrutural por AST antes da primeira volta ao modelo.

O contexto lexical (`retrieval.py`) só encontra algo quando o pedido cita um
nome de arquivo ou de símbolo que existe de fato. Num pedido genérico ("como
funciona o mecanismo X") ele volta com **0 símbolos** e o modelo entra em modo
"metralhadora": dezenas de `read_file` no mesmo arquivo, cada um custando uma
volta inteira ao LLM (e com ~90% de linhas repetidas).

Este módulo fecha esse buraco sem gastar token e sem depender de o modelo
escolher a ferramenta certa:

- `looks_like_code_inspection(query)`: heurística local (verbo de inspeção +
  sinal de código) que reconhece a tarefa.
- `plan_inspection(index, query)`: ranqueia símbolos do índice — **incluindo
  funções aninhadas** (`symbols.py`) — e monta o código de cada um com
  `read_symbol_context`, dentro de um orçamento de caracteres.
- `prefetch_reads(plan, coverage)`: faixas que o plano já entregou e que ainda
  não estão na cobertura de leitura (`readplan.py`, junto com a leitura dos
  arquivos `.py` citados pelo nome no pedido). O harness registra essas faixas
  na mesma cobertura usada por `read_file`, então a leitura repetida é barrada
  **antes** de o modelo gastar a volta pedindo.

Nada aqui chama o LLM nem executa ferramenta: é algoritmo determinístico.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .codeindex import ProjectIndex
from .symbolcontext import read_symbol_context
from .symbols import Symbol, show_in_map
from .astrank import (
    MIN_SCORE as MIN_SCORE,
    _rank_symbols as _rank_symbols,
    _raridade as _raridade,
    _terms as _terms,
)

# Teto padrão do plano (alinhado ao contexto local pré-carregado).
DEFAULT_PLAN_CHARS = 6_000

# Quantos símbolos o plano detalha (com código) e quantos ganham "USADO POR".
MAX_PLAN_SYMBOLS = 8
MAX_PLAN_REFERENCES = 2

# OUTLINE primeiro: nomes (nome+assinatura+doc+linhas) de até MAX_OUTLINE_SYMBOLS
# candidatos entram ANTES do código; o corpo só vem para os MAX_BODY_SYMBOLS
# melhores. Nome custa ~1/15 de um corpo e deixa o modelo escolher o que abrir
# com `read_symbol(name)` — em vez de receber o palpite do ranking inteiro.
MAX_OUTLINE_SYMBOLS = 20
MAX_BODY_SYMBOLS = 2

# Fatia do orçamento reservada ao outline (o resto é código).
OUTLINE_SHARE = 0.34

# Sem casamento lexical nenhum, o plano vira uma listagem compacta do índice.
MAX_MAP_SYMBOLS = 30

# Piso do orçamento por símbolo: cabeçalho + assinatura + rodapé do
# `read_symbol_context` já gastam ~1.000 chars.
MIN_SYMBOL_CHARS = 1_500

_CODE_RANGE = re.compile(r"--- ([^\r\n:]+):(\d+)-(\d+) ---")
_PY_PATH = re.compile(r"[\w./\\-]+\.py\b", re.IGNORECASE)
_SNAKE = re.compile(r"\b_?[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+")
_CAMEL = re.compile(r"\b[a-z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*\b")
_PRIVATE = re.compile(r"\b_[A-Za-z][A-Za-z0-9_]*\b")
_DOTTED = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b")

# Extensões que NÃO são código: "README.md" sozinho não faz do pedido uma
# inspeção de código (senão o plano entraria em pergunta sobre documentação).
_NON_CODE_EXT = frozenset(
    """md txt json yml yaml toml ini cfg csv log lock xml html css pdf png
    jpg jpeg gif svg zip tar gz""".split()
)

# Pedido em forma de pergunta: quase toda inspeção de código chega assim
# ("como o X monta Y?", "quem chama Z?"), sem o verbo "explicar/analisar".
_QUESTION = re.compile(
    r"(?:\bcomo\b|\bonde\b|\bpor que\b|\bporqu[eê]\b|\bquem\b|\bqual\b|\bquais\b"
    r"|\bo que\b|\bcad[eê]\b|\?)",
    re.IGNORECASE,
)

# Verbos/pedidos de inspeção ou explicação de código. As raízes aceitam as
# trocas ortográficas da conjugação (`explicar`/`explique`, `identificar`/
# `identifique`, `descobrir`/`descubra`).
_INSPECTION_VERBS = re.compile(
    r"(?:\bcomo funciona\w*"
    r"|\bonde (?:est[aá]|fica|ficam|est[aã]o)\b"
    r"|\bo que (?:faz|fazem|[eé])\b"
    r"|\b(?:expli[qc]|analis|investig|entend|descrev|document|revis|mape|"
    r"rastre|localiz|desco|descu|identifi[qc]|procur|busc|encontr|mostr|"
    r"verific|chec|confer|audit|examin|inspecion|usad[oa]s?|usando)\w*"
    r")",
    re.IGNORECASE,
)

# Sinais de que o pedido fala de código (e não de conversa solta).
_CODE_KEYWORDS = re.compile(
    r"(?:\bfun[cç][aã]o\b|\bfun[cç][oõ]es\b|\bclasse\b|\bclasses\b"
    r"|\bm[eé]todo\w*|\bm[oó]dulo\w*|\barquivo\w*|\bc[oó]digo\b"
    r"|\bs[ií]mbolo\w*|\baninhad[ao]s?\b|\bimport\w*|\bdef\b"
    r"|\bscript\b|\btestes?\b|\bpytest\b|\bast\b|\bgrafo\b"
    r"|\bassinatura\b|\bpar[aâ]metro\w*|\bretorno\b|\bdocstring\b"
    r"|\bimplementa[cç][aã]o\b|\bmecanismo\b|\blinhas?\b|\brefator\w*"
    r"|\bchamadas?\b|\binspe[cç][aã]o\b|\b[ií]ndice\b|\bcobertura\b"
    r"|\bcontexto\b|\bplano\b|\bharness\b|\bservi[cç]o\b)",
    re.IGNORECASE,
)



def outline_block(
    symbols: Iterable[Symbol], *, max_chars: int
) -> tuple[str, tuple[str, ...]]:
    """Lista compacta de símbolos (`arquivo:linhas  kind  assinatura  — doc`).

    Nenhum código aqui: é o que o modelo lê para decidir QUAL corpo pedir com
    `read_symbol(name)`. Custa ~100 chars por símbolo contra ~1.500 do corpo.
    Devolve `(texto, arquivos)`; `("", ())` quando não cabe nenhum.
    """
    linhas: list[str] = []
    arquivos: list[str] = []
    usados = 0
    fora = 0
    teto = max(120, int(max_chars))

    for symbol in symbols:
        linha = f"- {symbol.header()}"

        if symbol.nested:
            linha += f"  [aninhadas: {', '.join(symbol.nested[:6])}]"

        if usados + len(linha) > teto:
            fora += 1
            continue

        linhas.append(linha)
        usados += len(linha) + 1

        if symbol.path not in arquivos:
            arquivos.append(symbol.path)

    if not linhas:
        return "", ()

    cabeca = (
        "OUTLINE (nomes+assinatura+doc, SEM código — "
        "use read_symbol(nome) para o corpo):"
    )
    texto = cabeca + "\n" + "\n".join(linhas)

    if fora:
        texto += (
            f"\n… (+{fora} candidato(s) fora do orçamento; "
            "refine com search_symbols(pattern))"
        )

    return texto, tuple(arquivos)


@dataclass(frozen=True)
class InspectionPlan:
    """Resultado do planejamento estrutural (sem LLM).

    `ranges` são as faixas `path linha-inicial linha-final` cujo código entrou
    **inteiro** no texto — o que foi cortado pelo orçamento nunca conta como
    entregue.
    """

    text: str = ""
    symbols: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    ranges: tuple[tuple[str, int, int], ...] = ()
    matched: bool = False

    @property
    def chars(self) -> int:
        return len(self.text)

    def as_dict(self) -> dict[str, object]:
        return {
            "chars": self.chars,
            "symbols": list(self.symbols),
            "files": list(self.files),
            "ranges": [list(item) for item in self.ranges],
            "matched": self.matched,
        }


# ----------------------------------------------------------------------
# Detecção da tarefa
# ----------------------------------------------------------------------

def _strong_code_reference(texto: str) -> bool:
    """O pedido cita algo que só existe em código (arquivo `.py`, `snake_case`,
    `camelCase`, atributo `obj._x`, nome `_privado`)?

    É o sinal forte: com ele, uma PERGUNTA já basta para caracterizar inspeção
    ("como o harness monta TOOL_SPECS?"). Sem ele, só palavras-chave genéricas
    ("arquivo", "função") entram, e aí é preciso também um verbo de inspeção.
    """
    if _PY_PATH.search(texto) or _SNAKE.search(texto) or _CAMEL.search(texto):
        return True

    if _PRIVATE.search(texto):
        return True

    for achado in _DOTTED.finditer(texto):
        sufixo = achado.group(0).rsplit(".", 1)[-1].lower()
        if sufixo not in _NON_CODE_EXT:
            return True

    return False


def looks_like_code_inspection(query: str) -> bool:
    """O pedido é "olhe/explique este código"? (heurística local, sem índice)

    Exige as duas pontas:

    - **evidência de código**: referência forte (arquivo `.py`, `snake_case`,
      `camelCase`, atributo `obj._x`, nome `_privado`) ou palavra-chave de
      código (`função`, `arquivo`, `índice`, `contexto`, `plano`, ...);
    - **intenção**: verbo de inspeção/explicação (`explique`, `verifique`,
      `quem chama`, `usado`) **ou** forma de pergunta (`como`, `onde`, `por
      que`, `quem`, `qual`, `?`).

    Assim "como o harness expõe TOOL_SPECS?" e "explique process_request em
    pkg/service.py" disparam, enquanto conversa solta ("oi, pode me ajudar?",
    "escreva um poema sobre o mar") e pergunta sobre documentação sem código
    ("nesse README.md explica como instalar?") não.
    """
    texto = (query or "").strip()

    if len(texto) < 6:
        return False

    evidencia = _strong_code_reference(texto) or bool(_CODE_KEYWORDS.search(texto))

    if not evidencia:
        return False

    return bool(
        _INSPECTION_VERBS.search(texto) or _QUESTION.search(texto)
    )


def _map_chunk(
    index: ProjectIndex, *, limit: int
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Listagem compacta do índice quando nenhum termo do pedido casou.

    É o piso arquitetural: mesmo sem pista lexical o modelo recebe os nomes
    (com as aninhadas) em vez de descobrir o projeto por tentativa e erro.
    Agrupa por arquivo começando pelos que têm mais símbolos — em ordem
    alfabética, um projeto grande mostraria só a primeira pasta.
    """
    por_arquivo: dict[str, list[Symbol]] = {}

    for symbol in index.symbols():
        if not show_in_map(symbol):
            continue
        por_arquivo.setdefault(symbol.path, []).append(symbol)

    ordem = sorted(por_arquivo, key=lambda path: (-len(por_arquivo[path]), path))
    linhas = [
        "SÍMBOLOS DO ÍNDICE (nenhum termo do pedido casou com um nome; "
        "aninhadas entre colchetes; arquivos com mais símbolos primeiro)"
    ]
    arquivos: list[str] = []
    nomes: list[str] = []
    mostrados = 0
    arquivos_fora = 0
    teto = max(1, limit)

    for posicao, path in enumerate(ordem):
        if mostrados >= teto:
            arquivos_fora = len(ordem) - posicao
            break

        simbolos = sorted(por_arquivo[path], key=lambda item: item.start)
        filhos = [item for item in simbolos if item.parent]
        de_topo = [item for item in simbolos if not item.parent] or simbolos
        linhas.append(f"- {path}  ({len(simbolos)} símbolo(s))")
        arquivos.append(path)

        for symbol in de_topo:
            if mostrados >= teto:
                linhas.append("    … (demais símbolos do arquivo fora do orçamento)")
                break

            aninhadas = [
                f"{item.name} l.{item.start}-{item.end}"
                for item in filhos
                if symbol.start <= item.start and item.end <= symbol.end
            ]
            sufixo = (
                f"  [aninhadas: {', '.join(aninhadas)}]" if aninhadas else ""
            )
            linhas.append(
                f"    {symbol.name}  {symbol.kind}  "
                f"l.{symbol.start}-{symbol.end}{sufixo}"
            )
            nomes.append(symbol.qualname)
            mostrados += 1

    total = index.stats().get("simbolos", 0)
    linhas.append(
        f"({mostrados} de {total} símbolo(s) em {len(arquivos)} de "
        f"{len(ordem)} arquivo(s)"
        + (f"; +{arquivos_fora} arquivo(s) fora da lista" if arquivos_fora else "")
        + "; use search_symbols(pattern) p/ achar e read_symbol(name) p/ o código)"
    )

    return "\n".join(linhas), tuple(arquivos), tuple(nomes)


def _pack(
    header: str,
    chunks: list[tuple[str, tuple[str, ...], tuple[str, ...]]],
    *,
    max_chars: int,
) -> tuple[str, tuple[str, ...], tuple[str, ...], tuple[tuple[str, int, int], ...]]:
    """Junta os blocos respeitando o orçamento; só faixas inteiras contam."""
    parts: list[str] = []
    files: list[str] = []
    symbols: list[str] = []
    ranges: set[tuple[str, int, int]] = set()
    seen: set[str] = set()
    used = len(header) + 2

    for text, source_files, source_symbols in chunks:
        if not text or text in seen:
            continue

        seen.add(text)
        remaining = max_chars - used

        if remaining <= 0:
            break

        if len(text) > remaining:
            marker = "\n[plano estrutural cortado pelo orçamento]"
            parts.append(text[: max(0, remaining - len(marker))].rsplit("\n", 1)[0] + marker)
            used = max_chars
            break

        parts.append(text)
        used += len(text) + 2

        # Código cortado pelo próprio `read_symbol` não é cobertura: o modelo
        # não viu as linhas que faltam.
        if "cortado em " not in text and "continua em " not in text:
            for match in _CODE_RANGE.finditer(text):
                ranges.add((
                    match.group(1).replace("\\", "/"),
                    int(match.group(2)),
                    int(match.group(3)),
                ))

        for path in source_files:
            if path and path not in files:
                files.append(path)

        for symbol in source_symbols:
            if symbol and symbol not in symbols:
                symbols.append(symbol)

    if not parts:
        return "", (), (), ()

    result = header + "\n\n" + "\n\n".join(parts)

    if len(result) > max_chars:
        result = result[:max_chars]

    return result, tuple(files), tuple(symbols), tuple(sorted(ranges))


def plan_inspection(
    index: ProjectIndex,
    query: str,
    *,
    max_symbols: int = MAX_PLAN_SYMBOLS,
    max_chars: int = DEFAULT_PLAN_CHARS,
    skip: Iterable[str] = (),
    outline: bool = True,
) -> InspectionPlan:
    """Plano de leitura para uma tarefa de inspeção de código.

    Com casamento lexical: OUTLINE (nomes de até MAX_OUTLINE_SYMBOLS
    candidatos) e, só para os MAX_BODY_SYMBOLS primeiros, o código. Sem
    casamento: listagem do índice, com as aninhadas.

    `skip` = qualnames já entregues ao prompt (contexto lexical e/ou arquivo
    citado): ficam de fora para o plano não repetir o mesmo código. Quando o
    único casamento possível já está no prompt, o plano volta vazio — nada de
    listagem genérica no lugar.

    `outline=False` volta ao formato antigo (só corpos, até `max_symbols`).
    """
    consulta = (query or "").strip()

    if not consulta or not index.entries():
        return InspectionPlan()

    orcamento = max(800, int(max_chars))
    terms = _terms(consulta)
    ignorar = frozenset(str(item).lower() for item in skip if item)
    selected = _rank_symbols(
        index, consulta, terms, limit=max_symbols, skip=ignorar
    )

    if not selected and ignorar:
        return InspectionPlan()

    if not selected:
        text, files, symbols = _map_chunk(index, limit=MAX_MAP_SYMBOLS)
        header = (
            "PLANO ESTRUTURAL (AST, sem LLM; validar no código-fonte) — "
            "pedido de inspeção reconhecido, sem casamento lexical"
        )
        packed, files, symbols, ranges = _pack(
            header,
            [(text, files, symbols)],
            max_chars=orcamento,
        )
        return InspectionPlan(
            text=packed, symbols=symbols, files=files, ranges=ranges, matched=False
        )

    chunks: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    gasto_outline = 0

    if outline:
        amplo = _rank_symbols(
            index, consulta, terms, limit=MAX_OUTLINE_SYMBOLS, skip=ignorar
        )
        texto_outline, arquivos_outline = outline_block(
            amplo, max_chars=int(orcamento * OUTLINE_SHARE)
        )

        if texto_outline:
            # Sem `source_symbols`: o outline nomeia, mas não entrega código —
            # `InspectionPlan.symbols` continua sendo só o que veio com corpo.
            chunks.append((texto_outline, arquivos_outline, ()))
            gasto_outline = len(texto_outline) + 2

    corpos = selected[:MAX_BODY_SYMBOLS] if outline else selected
    resto = max(MIN_SYMBOL_CHARS, orcamento - gasto_outline)
    per_symbol = max(MIN_SYMBOL_CHARS, resto // max(1, len(corpos)))

    for position, symbol in enumerate(corpos):
        try:
            excerpt = read_symbol_context(
                index,
                symbol.qualname,
                # `depth=0`: sem puxar dependências para um palpite lexical —
                # quem precisa delas chama read_symbol(name, depth=1).
                depth=0 if outline else 1,
                references=(
                    position == 0 if outline else position < MAX_PLAN_REFERENCES
                ),
                max_chars=per_symbol,
            )
        except Exception:  # índice inconsistente nunca derruba o turno
            continue

        if not excerpt.strip():
            continue

        chunks.append((excerpt, (symbol.path,), (symbol.qualname,)))

    header = (
        "PLANO ESTRUTURAL (AST, sem LLM; validar no código-fonte) — "
        f"{len(corpos)} símbolo(s) com código"
        + (" + outline dos candidatos" if outline else "")
        + f" para: {', '.join(terms) or consulta[:80]}"
    )
    packed, files, symbols, ranges = _pack(header, chunks, max_chars=orcamento)

    return InspectionPlan(
        text=packed, symbols=symbols, files=files, ranges=ranges, matched=True
    )
