"""Plano de leitura entregue ANTES da 1ª volta ao modelo (sem LLM).

Duas coisas moram aqui, e as duas existem para o modelo não ter que descobrir o
código por conta própria:

1. **Arquivo citado no pedido** (`plan_named_files`): se o pedido nomeia um
   `.py` que existe, o harness lê o arquivo ele mesmo — numerado, com o mapa de
   símbolos do que faltar — e devolve as faixas entregues em `ranges`. Medido
   antes desta correção: com `tools.py` citado pelo nome, o prompt recebia **0
   de 481 linhas** (o contexto lexical gastava o teto de 6.000 chars em busca
   textual) e o modelo ia buscar o arquivo em 26 voltas, cada uma reenviando o
   prompt inteiro.
2. **Cobertura e prefetch** (`coverage_key`, `prefetch_reads`): o que o plano
   entregou entra na mesma cobertura usada por `read_file`, então pedir de novo
   aquele trecho é barrado antes de gastar uma volta.

Nada aqui chama LLM nem executa ferramenta: é algoritmo determinístico. O
plano estrutural por AST (`InspectionPlan`, `plan_inspection`) continua em
`astplan.py`; este módulo depende dele, não o contrário.
"""

from __future__ import annotations

import re
from typing import Callable

from .astplan import InspectionPlan
from .codeindex import ProjectIndex
from .workspace import WorkspaceError

# Caminho com extensão `.py` citado no texto do pedido.
_PY_PATH = re.compile(r"[\w./\\-]+\.py\b", re.IGNORECASE)

# Teto de faixas devolvidas para registro na cobertura de leitura.
MAX_PREFETCH_READS = 6

# Teto do bloco "arquivo citado no pedido": o harness lê o arquivo `.py` que o
# pedido nomeia ANTES da 1ª volta ao modelo. O contexto lexical tem teto de
# 6.000 chars e é gasto em busca textual — medido: `tools.py` citado pelo nome
# entrava com **0 de 481 linhas**, e o modelo ia buscar o arquivo em 26 voltas,
# cada uma reenviando o prompt inteiro. 40.000 chars cabem um módulo inteiro já
# numerado (`tools.py` = 20,6k) e o começo do próximo; como o bloco vai para
# `messages[0]`, a compactação do turno NUNCA o apaga.
FILE_PLAN_CHARS = 40_000

# Quantos arquivos citados entram no bloco (o resto continua sob demanda).
MAX_FILE_PLAN_FILES = 3

# Cabeçalho de faixa devolvido por `Workspace.read_file` (`linhas X-Y de Z`).
_RANGE_HEADER = re.compile(r"\[([^\]\r\n]+): linhas (\d+)-(\d+) de (\d+)\]")


# ----------------------------------------------------------------------
# Arquivos citados no pedido (aquisição pelo harness, sem LLM)
# ----------------------------------------------------------------------

def named_python_paths(
    workspace, query: str, *, limit: int = MAX_FILE_PLAN_FILES
) -> list[str]:
    """Caminhos `.py` citados no pedido que existem de fato no workspace.

    Só aceita o que resolve para um arquivo real dentro do workspace: um nome
    parecido com caminho (`JobService.py`) não vira leitura de disco.
    """
    paths: list[str] = []

    for match in _PY_PATH.finditer(query or ""):
        raw = match.group(0).replace("\\", "/")

        while raw.startswith("./"):
            raw = raw[2:]

        try:
            resolved = workspace.resolve(raw)
        except WorkspaceError:
            continue

        if not resolved.is_file():
            continue

        relative = str(workspace.relative(resolved)).replace("\\", "/")

        if relative not in paths:
            paths.append(relative)

        if len(paths) >= max(1, int(limit)):
            break

    return paths


def file_block(
    workspace,
    index: ProjectIndex | None,
    path: str,
    *,
    max_chars: int = FILE_PLAN_CHARS,
    hint_for: Callable[[str, str], str] | None = None,
) -> tuple[str, int, int, list[str]] | None:
    """Lê `path` NUMERADO (formato de `read_file`) e devolve o bloco pronto.

    Devolve `(texto, inicio, final, qualnames)`; só as linhas de `inicio` a
    `final` foram entregues (o resto pode não ter cabido no orçamento) e é isso
    que pode entrar na cobertura de leitura. `None` quando não há o que ler.
    """
    if max_chars <= 400:
        return None

    try:
        texto = workspace.read_file(path, offset=1, limit=None, max_chars=max_chars)
    except WorkspaceError:
        return None

    if not texto.strip():
        return None

    cabecalho = _RANGE_HEADER.search(texto)

    if cabecalho is None:
        return None

    inicio = int(cabecalho.group(2))
    final = int(cabecalho.group(3))
    bloco = texto

    if hint_for is not None:
        dica = hint_for(path, texto)
        if dica:
            bloco = f"{texto}\n\n{dica}"

    symbols: list[str] = []

    if index is not None:
        for symbol in index.symbols():
            if (
                symbol.path == path
                and symbol.end <= final
                and symbol.qualname not in symbols
            ):
                symbols.append(symbol.qualname)

    return bloco, inicio, final, symbols


def plan_named_files(
    workspace,
    index: ProjectIndex | None,
    query: str,
    *,
    max_chars: int = FILE_PLAN_CHARS,
    hint_for: Callable[[str, str], str] | None = None,
) -> InspectionPlan:
    """Lê os `.py` citados pelo nome no pedido — o harness, não o modelo.

    Cada arquivo entra **numerado** (o mesmo formato de `read_file`, para o
    modelo citar linha) e a faixa entregue volta em `ranges`: o harness registra
    na cobertura do turno, então pedir o mesmo trecho é barrado antes de gastar
    uma volta. Arquivo que não couber no orçamento vem cortado no ponto exato,
    com o `offset` de continuação e (quando o índice ajuda) o mapa dos símbolos
    que faltam — só a faixa realmente entregue conta como cobertura.
    """
    paths = named_python_paths(workspace, query)

    if not paths:
        return InspectionPlan()

    orcamento = max(800, int(max_chars))
    header = (
        "ARQUIVO(S) CITADO(S) NO PEDIDO (lidos pelo harness, sem LLM; "
        "validar no código-fonte) — o código abaixo já está no contexto, "
        "não precisa de read_file:"
    )
    parts: list[str] = [header]
    usados = len(header) + 2
    files: list[str] = []
    symbols: list[str] = []
    ranges: set[tuple[str, int, int]] = set()

    for path in paths:
        bloco = file_block(
            workspace,
            index,
            path,
            max_chars=orcamento - usados,
            hint_for=hint_for,
        )

        if bloco is None:
            continue

        texto, inicio, final, encontrados = bloco
        parts.append(texto)
        usados += len(texto) + 2
        files.append(path)
        ranges.add((path, inicio, final))

        for qualname in encontrados:
            if qualname not in symbols:
                symbols.append(qualname)

    if len(parts) == 1:
        return InspectionPlan()

    return InspectionPlan(
        text="\n\n".join(parts),
        symbols=tuple(symbols),
        files=tuple(files),
        ranges=tuple(sorted(ranges)),
        matched=True,
    )


def totals_from_text(text: str) -> dict[str, int]:
    """Total de linhas por arquivo, lido dos cabeçalhos `linhas X-Y de Z`.

    Serve para registrar em `context_totals` o que o harness já entregou: sem
    o total, `read_file(path)` sem `offset/limit` não sabe onde termina e a
    leitura repetida escaparia da trava de cobertura.
    """
    totals: dict[str, int] = {}

    for match in _RANGE_HEADER.finditer(text or ""):
        path = match.group(1).replace("\\", "/")
        total = int(match.group(4))
        if total > totals.get(path, 0):
            totals[path] = total

    return totals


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
