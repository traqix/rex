"""Regressão do ranking do plano estrutural (AST): peso por raridade.

Antes, termo de pasta presente em (quase) todo o índice pontuava igual a um
identificador raro. No próprio projeto, `harness` aparece em 46% dos símbolos:
quem citava "no harness" fazia todo símbolo passar do limiar e o ranking virava
ordem alfabética, gastando 8 símbolos irrelevantes em vez de cair na listagem
compacta do índice.
"""

from __future__ import annotations

from pathlib import Path

from mini_harness.astplan import (
    MIN_SCORE,
    _rank_symbols,
    _raridade,
    _terms,
    plan_inspection,
)
from mini_harness.codeindex import ProjectIndex


def _indice(path: Path) -> ProjectIndex:
    indice = ProjectIndex(path)
    indice.refresh()
    return indice


def _projeto(path: Path, arquivos: dict[str, str]) -> None:
    for nome, conteudo in arquivos.items():
        alvo = path / nome
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(conteudo, encoding="utf-8")


def test_raridade_penaliza_termo_universal_e_premia_termo_unico():
    assert _raridade(0, 100) == 0.0
    assert _raridade(1, 100) > 0.9
    assert _raridade(100, 100) < 0.3

    # 46% do índice: o caso real de "harness" no próprio projeto.
    raro = _raridade(645, 1406)
    assert raro < 0.7
    # peso de pasta (8) deixa de alcançar o limiar sozinho
    assert int(round(8 * raro)) < MIN_SCORE

    # índice minúsculo (projeto de teste) não pode virar "tudo universal"
    assert _raridade(1, 2) > 0.8


def test_termo_de_pasta_em_todo_o_indice_nao_pontua_sozinho(tmp_path):
    # "harness" só aparece na PASTA (nome do arquivo e dos símbolos são neutros):
    # sem o IDF, o peso fixo de pasta faria os dois símbolos passarem do limiar.
    _projeto(
        tmp_path,
        {
            "harness/a.py": "def zzz_a():\n    return 1\n",
            "harness/b.py": "def zzz_b():\n    return 2\n",
        },
    )
    indice = _indice(tmp_path)
    consulta = "como funciona o harness?"

    assert "harness" in _terms(consulta)

    plano = plan_inspection(indice, consulta)

    assert plano.matched is False
    assert "sem casamento lexical" in plano.text


def test_termo_raro_continua_achando_o_simbolo_certo(tmp_path):
    _projeto(
        tmp_path,
        {
            "harness/nucleo.py": "def calcular_folha(valor):\n    return valor\n",
            "harness/outro.py": "def zzz_a():\n    return 1\n",
        },
    )
    indice = _indice(tmp_path)
    consulta = "como funciona o calcular_folha no harness?"

    selecionados = _rank_symbols(indice, consulta, _terms(consulta), limit=8)
    plano = plan_inspection(indice, consulta)

    assert selecionados[0].name == "calcular_folha"
    assert plano.matched is True
    assert "calcular_folha" in plano.text
