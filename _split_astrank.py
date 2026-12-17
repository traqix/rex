"""Separa o ranking por raridade de `astplan.py` em `astrank.py`.

Motivo: `astplan.py` passou de 600 linhas (limite do projeto, cobrado por
`tests/test_packaging.py`). O bloco movido é o que não depende do plano em si:
constantes de tokenização, `_terms`, `_name_variants`, `_path_tokens`,
`_raridade`, `_symbol_tokens` e `_rank_symbols`. `astplan.py` continua
reexportando `_terms`, `_rank_symbols`, `_raridade` e `MIN_SCORE` (o teste
`test_astplan_ranking.py` importa daquele módulo).

Uso: python _split_astrank.py
"""

from __future__ import annotations

import pathlib
import re

PLAN = pathlib.Path("harness/mini_harness/astplan.py")
RANK = pathlib.Path("harness/mini_harness/astrank.py")

linhas = PLAN.read_text(encoding="utf-8").splitlines()


def achar(padrao: str, inicio: int = 0) -> int:
    for indice in range(inicio, len(linhas)):
        if re.match(padrao, linhas[indice]):
            return indice
    raise SystemExit(f"não achei: {padrao}")


# --- blocos de constante que vão para astrank -------------------------
i_ident = achar(r"^_IDENTIFIER = ")
i_stop = achar(r"^# Palavras que aparecem no pedido mas não são nome de símbolo")
i_max_terms = achar(r"^MAX_QUERY_TERMS = ")
fim_const = i_max_terms + 1  # exclusivo

# --- bloco de ranking -------------------------------------------------
i_plano_hdr = achar(r"^# -+$", achar(r"^# Plano$") - 1)
i_rank_fim = achar(r"^def _map_chunk\(")

const_bloco = linhas[i_stop:fim_const]
ident_linha = linhas[i_ident]
ranking = linhas[i_plano_hdr:i_rank_fim]

cabeca = '''"""Ranking de símbolos do plano estrutural (AST) — peso por raridade.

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

'''

corpo = (
    ident_linha
    + "\n\n"
    + "\n".join(const_bloco).rstrip()
    + "\n\n\n"
    + "\n".join(ranking).strip()
    + "\n"
)
RANK.write_text(cabeca + corpo, encoding="utf-8")

# --- reescreve astplan.py ---------------------------------------------
novo = list(linhas)
del novo[i_plano_hdr:i_rank_fim]          # ranking
del novo[i_stop:fim_const]                # stop words / termos curtos / max
del novo[i_ident]                         # _IDENTIFIER

importacao = '''from .astrank import (
    MIN_SCORE as MIN_SCORE,
    _rank_symbols as _rank_symbols,
    _raridade as _raridade,
    _terms as _terms,
)'''

alvo = next(
    i for i, linha in enumerate(novo) if linha.startswith("from .symbols import")
)
novo.insert(alvo + 1, importacao)

PLAN.write_text("\n".join(novo).rstrip() + "\n", encoding="utf-8")

print("astplan.py:", len(novo), "linhas")
print("astrank.py:", len((cabeca + corpo).splitlines()), "linhas")
