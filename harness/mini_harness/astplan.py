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
  não estão na cobertura de leitura. O harness registra essas faixas na mesma
  cobertura usada por `read_file`, então a leitura repetida é barrada **antes**
  de o modelo gastar a volta pedindo.

Nada aqui chama o LLM nem executa ferramenta: é algoritmo determinístico.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .codeindex import ProjectIndex
from .symbolcontext import read_symbol_context
from .symbols import Symbol, show_in_map

# Teto padrão do plano (alinhado ao contexto local pré-carregado).
DEFAULT_PLAN_CHARS = 6_000

# Quantos símbolos o plano detalha (com código) e quantos ganham "USADO POR".
MAX_PLAN_SYMBOLS = 8
MAX_PLAN_REFERENCES = 2

# Sem casamento lexical nenhum, o plano vira uma listagem compacta do índice.
MAX_MAP_SYMBOLS = 30

# Teto de faixas devolvidas para registro na cobertura de leitura.
MAX_PREFETCH_READS = 6

# Piso do orçamento por símbolo: cabeçalho + assinatura + rodapé do
# `read_symbol_context` já gastam ~1.000 chars.
MIN_SYMBOL_CHARS = 1_500

_CODE_RANGE = re.compile(r"--- ([^\r\n:]+):(\d+)-(\d+) ---")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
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


# ----------------------------------------------------------------------
# Plano
# ----------------------------------------------------------------------

def _terms(query: str) -> list[str]:
    """Identificadores distintivos do pedido (o resto é ruído em português).

    Siglas em maiúsculas (`AST`, `SQL`) contam como pista mesmo sendo curtas.
    """
    terms: list[str] = []

    for token in _IDENTIFIER.findall(query or ""):
        if token.lower() in _STOP_WORDS:
            continue

        sigla = len(token) >= 2 and token.isupper()

        if not sigla and len(token) < 4:
            continue

        if (
            not sigla
            and "_" not in token
            and not any(char.isupper() for char in token[1:])
            and len(token) < 7
        ):
            continue

        if token not in terms:
            terms.append(token)

    return terms[:8]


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


def _rank_symbols(
    index: ProjectIndex, query: str, terms: list[str], *, limit: int
) -> list[Symbol]:
    """Símbolos mais prováveis para o pedido (aninhadas incluídas)."""
    lowered = query.lower()
    term_set = {term.lower() for term in terms}
    ranked: list[tuple[int, Symbol]] = []

    for symbol in index.symbols():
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

        symbol_tokens = {
            token.lower()
            for token in _IDENTIFIER.findall(
                f"{symbol.name} {symbol.qualname} {symbol.signature} {symbol.doc}"
            )
        }
        score += 5 * len(term_set & symbol_tokens)

        # O arquivo citado no pedido puxa os vizinhos dele (onde ficam as
        # funções aninhadas e os chamadores próximos).
        if term_set & {
            token.lower() for token in _IDENTIFIER.findall(Path(symbol.path).stem)
        }:
            score += 12

        if score >= 10:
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
) -> InspectionPlan:
    """Plano de leitura para uma tarefa de inspeção de código.

    Com casamento lexical: código dos símbolos mais prováveis (o 1º e o 2º com
    "USADO POR"). Sem casamento: listagem do índice, com as aninhadas.
    """
    consulta = (query or "").strip()

    if not consulta or not index.entries():
        return InspectionPlan()

    orcamento = max(800, int(max_chars))
    terms = _terms(consulta)
    selected = _rank_symbols(index, consulta, terms, limit=max_symbols)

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

    per_symbol = max(
        MIN_SYMBOL_CHARS, orcamento // max(1, min(len(selected), max_symbols))
    )
    chunks: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    for position, symbol in enumerate(selected):
        try:
            excerpt = read_symbol_context(
                index,
                symbol.qualname,
                depth=1,
                references=position < MAX_PLAN_REFERENCES,
                max_chars=per_symbol,
            )
        except Exception:  # índice inconsistente nunca derruba o turno
            continue

        if not excerpt.strip():
            continue

        chunks.append((excerpt, (symbol.path,), (symbol.qualname,)))

    header = (
        "PLANO ESTRUTURAL (AST, sem LLM; validar no código-fonte) — "
        f"{len(chunks)} símbolo(s) para: {', '.join(terms) or consulta[:80]}"
    )
    packed, files, symbols, ranges = _pack(header, chunks, max_chars=orcamento)

    return InspectionPlan(
        text=packed, symbols=symbols, files=files, ranges=ranges, matched=True
    )


# ----------------------------------------------------------------------
# Cobertura de leitura
# ----------------------------------------------------------------------

def coverage_key(path: str) -> str:
    """Mesma normalização usada por `AgentReadMixin._coverage_path`."""
    normalized = str(path or "").replace("\\", "/")

    while normalized.startswith("./"):
        normalized = normalized[2:]

    return normalized.casefold()


def _covered(
    coverage: dict[str, list[tuple[int, int]]], path: str, start: int, end: int
) -> bool:
    return any(
        old_start <= start and old_end >= end
        for old_start, old_end in coverage.get(coverage_key(path), [])
    )


def prefetch_reads(
    plan: InspectionPlan,
    coverage: dict[str, list[tuple[int, int]]],
    *,
    max_reads: int = MAX_PREFETCH_READS,
) -> list[dict[str, object]]:
    """Faixas que o plano já entregou e que ainda não estão na cobertura.

    O harness registra essas faixas na mesma cobertura usada por `read_file`:
    o trecho já está no prompt, então pedi-lo de novo é volta perdida.
    """
    pendentes: list[dict[str, object]] = []

    for path, start, end in plan.ranges:
        if end < start or _covered(coverage, path, start, end):
            continue

        pendentes.append({"path": path, "start": int(start), "end": int(end)})

        if len(pendentes) >= max(1, int(max_reads)):
            break

    return pendentes
