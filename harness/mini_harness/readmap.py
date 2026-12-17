"""Mapa do que a sessão já leu — sobrevive ao corte do histórico.

O serviço guarda no histórico só pares `user`/`assistant`: os `role: tool`
somem entre turnos (`trim_history`), então no turno seguinte o modelo não sabe
o que já leu e relê tudo do zero — foi o `erro1.txt`: "oi, tudo bem" → 9
voltas, 22 leituras, 1.115 linhas sobrepostas.

Aqui fica o resíduo compacto disso: arquivo → faixas de linhas entregues.

    {"harness/mini_harness/tools.py": [[1, 472]]}

Funções puras (`from_coverage`, `merge`, `digest_text`): nada de LLM, nada de
disco — dá para testar offline.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

# Tetos do que fica guardado/dito ao modelo (chars e não tokens: é o que o
# orçamento do harness usa em todo lugar).
MAX_FILES = 20
MAX_RANGES_PER_FILE = 4
MAX_DIGEST_CHARS = 900
MAX_STORED_FILES = 40


def _merge_ranges(ranges: Iterable[Sequence[int]]) -> list[tuple[int, int]]:
    """Faixas ordenadas e fundidas (`1-3` + `3-8` → `1-8`)."""
    limpos = sorted(
        (int(item[0]), int(item[1]))
        for item in ranges
        if len(item) >= 2 and int(item[1]) >= int(item[0])
    )
    fundido: list[tuple[int, int]] = []

    for inicio, fim in limpos:
        if fundido and inicio <= fundido[-1][1] + 1:
            fundido[-1] = (fundido[-1][0], max(fundido[-1][1], fim))
        else:
            fundido.append((inicio, fim))

    return fundido


def _ordered_map(
    acumulado: Mapping[str, Sequence[Sequence[int]]], *, limite: int
) -> dict[str, list[list[int]]]:
    itens: list[tuple[int, str, list[tuple[int, int]]]] = []

    for path, ranges in (acumulado or {}).items():
        if isinstance(ranges, dict):
            ranges = ranges.values()
        fundido = _merge_ranges(ranges or ())

        if not fundido:
            continue

        total = sum(fim - inicio + 1 for inicio, fim in fundido)
        itens.append((total, str(path).replace("\\", "/"), fundido))

    # Arquivo com mais linhas entregues primeiro; empate pelo nome (estável).
    itens.sort(key=lambda item: (-item[0], item[1]))

    return {
        path: [list(par) for par in fundido[:MAX_RANGES_PER_FILE]]
        for _, path, fundido in itens[: max(1, int(limite))]
    }


def from_coverage(
    coverage: Mapping[str, Sequence[Sequence[int]]] | None,
) -> dict[str, list[list[int]]]:
    """Cobertura de UM turno (`path → [(ini, fim)]`) → read_map compacto.

    Chaves `web:...` (cobertura de páginas, ver `webcoverage`) ficam de fora:
    o `read_map` descreve ARQUIVOS já lidos e é persistido entre turnos; uma
    URL com "faixas 1-12" ali viraria um arquivo inexistente no resumo.
    """
    arquivos = {
        path: ranges
        for path, ranges in (coverage or {}).items()
        if not str(path).startswith("web:")
    }
    return _ordered_map(arquivos, limite=MAX_FILES)


def merge(
    *maps: Mapping[str, Sequence[Sequence[int]]] | None,
) -> dict[str, list[list[int]]]:
    """Junta read_maps de turnos diferentes (faixas somadas por arquivo)."""
    acumulado: dict[str, list[tuple[int, int]]] = {}

    for mapa in maps:
        for path, ranges in (mapa or {}).items():
            if isinstance(ranges, dict):
                ranges = ranges.values()
            chave = str(path).replace("\\", "/")
            acumulado.setdefault(chave, []).extend(
                (int(item[0]), int(item[1])) for item in (ranges or ()) if len(item) >= 2
            )

    return _ordered_map(acumulado, limite=MAX_STORED_FILES)


def digest_text(
    read_map: Mapping[str, Any] | None, *, max_chars: int = MAX_DIGEST_CHARS
) -> str:
    """Bloco de prompt com o que já foi lido (`""` quando não há nada)."""
    if not read_map:
        return ""

    cabeca = (
        "JÁ LIDO NESTA SESSÃO (turnos anteriores; não releia o que está aqui — "
        "use read_file(offset, limit) ou search_text só para o que faltar):"
    )
    linhas = [cabeca]
    usados = len(cabeca) + 1
    mostrados = 0
    fora = 0

    for path, ranges in read_map.items():
        faixas = ", ".join(
            f"{inicio}-{fim}" if inicio != fim else str(inicio)
            for inicio, fim in (ranges or [])
        )
        linha = f"- {path}: {faixas}" if faixas else f"- {path}"

        if usados + len(linha) + 1 > max_chars or mostrados >= MAX_FILES:
            fora += 1
            continue

        linhas.append(linha)
        usados += len(linha) + 1
        mostrados += 1

    if fora:
        linhas.append(f"(+{fora} arquivo(s) já lidos fora deste resumo)")

    return "\n".join(linhas)
