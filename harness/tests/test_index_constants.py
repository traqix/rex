"""Constantes e tabelas de módulo no índice AST (`kind="constant"`).

Um módulo que é basicamente DADO (`TOOL_SPECS = (...)`, `TOOL_NAMES = ...`) não
tinha símbolo nenhum: `search_symbols`, `read_symbol` e o plano estrutural não
tinham como servi-lo, então o modelo relia o arquivo inteiro com `read_file`,
faixa por faixa — uma volta ao modelo por leitura.
"""

from __future__ import annotations

import json

from mini_harness.astplan import plan_inspection
from mini_harness.codeindex import ProjectIndex
from mini_harness.projectmap import project_map_text
from mini_harness.symbolcontext import read_symbol_context, search_symbols_text
from mini_harness.symbols import index_source, show_in_map
from mini_harness.tools import ToolBox
from mini_harness.shell import Shell
from mini_harness.workspace import Workspace

TABELA = '''"""Schemas das ferramentas."""

from __future__ import annotations


def _spec(nome, descricao):
    """Monta um schema."""
    return {"name": nome, "description": descricao}


TOOL_SPECS = (
    _spec("read_file", "le um arquivo"),
    _spec("write_file", "grava um arquivo"),
)

LIMITE = 10

TOOL_NAMES = tuple(spec["name"] for spec in TOOL_SPECS)


class Caixa:
    """Classe com atributo de classe (nao e constante de modulo)."""

    PADRAO = 3

    def metodo(self):
        local = 1
        return local + self.PADRAO
'''


def _indice(tmp_path):
    (tmp_path / "specs.py").write_text(TABELA, encoding="utf-8")
    indice = ProjectIndex(tmp_path)
    indice.refresh()
    return indice


def test_tabela_de_modulo_vira_simbolo_constant_com_faixa_de_linhas():
    symbols, _, erro, _ = index_source("specs.py", TABELA)

    assert erro == ""

    por_nome = {simbolo.name: simbolo for simbolo in symbols}

    tabela = por_nome["TOOL_SPECS"]

    assert tabela.kind == "constant"
    assert tabela.qualname == "TOOL_SPECS"
    assert tabela.end > tabela.start  # bloco de várias linhas
    assert "2 itens" in tabela.signature

    # a chamada a `_spec` dentro da tabela aparece para o grafo
    assert "_spec" in tabela.calls
    # o import do módulo não polui os símbolos
    assert "annotations" not in por_nome


def test_constante_de_uma_linha_existe_mas_nao_polui_o_mapa():
    symbols, _, _, _ = index_source("specs.py", TABELA)
    por_nome = {simbolo.name: simbolo for simbolo in symbols}

    assert por_nome["LIMITE"].kind == "constant"
    assert por_nome["LIMITE"].signature == "LIMITE = 10"

    # tabela = orientação; `LIMITE = 10` só aparece em busca por nome
    assert show_in_map(por_nome["TOOL_SPECS"]) is True
    assert show_in_map(por_nome["LIMITE"]) is False
    assert show_in_map(por_nome["_spec"]) is True

def test_atributo_de_classe_e_variavel_local_ficam_de_fora():
    symbols, _, _, _ = index_source("specs.py", TABELA)

    nomes = {simbolo.qualname for simbolo in symbols}

    assert "PADRAO" not in nomes
    assert "local" not in nomes
    assert "Caixa.PADRAO" not in nomes
    assert "Caixa.metodo" in nomes

def test_read_symbol_devolve_a_tabela_com_a_dependencia_resolvida(tmp_path):
    indice = _indice(tmp_path)

    texto = read_symbol_context(indice, "TOOL_SPECS", max_chars=8_000)

    assert "SÍMBOLO: TOOL_SPECS  (constant)" in texto
    assert "TOOL_SPECS = (" in texto
    assert "_spec(\"read_file\", \"le um arquivo\")" in texto
    # a chamada a `_spec` foi resolvida no mesmo arquivo
    assert "DEPENDÊNCIAS" in texto and "def _spec(nome, descricao):" in texto

def test_search_symbols_encontra_pela_constante(tmp_path):
    indice = _indice(tmp_path)

    texto = search_symbols_text(indice, "TOOL_")

    assert "specs.py:" in texto
    assert "constant  TOOL_SPECS" in texto
    assert "constant  TOOL_NAMES" in texto

def test_project_map_lista_a_tabela_e_omite_constante_de_uma_linha(tmp_path):
    indice = _indice(tmp_path)

    texto = project_map_text(indice, max_chars=8_000)

    # funções/classes primeiro, depois as tabelas; constante de uma linha
    # (`LIMITE`, `TOOL_NAMES`) fica fora do mapa e aparece em search_symbols
    assert "specs.py: _spec, Caixa, TOOL_SPECS" in texto
    assert "LIMITE" not in texto

def test_cache_da_versao_2_e_descartado_e_reindexado(tmp_path):
    (tmp_path / "specs.py").write_text(TABELA, encoding="utf-8")
    cache = tmp_path / ".mini-harness" / "index.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps({"version": 2, "files": {"specs.py": {"symbols": []}}}),
        encoding="utf-8",
    )

    indice = ProjectIndex(tmp_path)
    indice.refresh()

    # índice antigo não sobrevive: o arquivo é reprocessado e a tabela aparece
    assert indice.files_parsed == 1
    assert indice.get("TOOL_SPECS")

def test_plano_estrutural_entrega_a_tabela_em_uma_leitura(tmp_path):
    indice = _indice(tmp_path)

    plano = plan_inspection(indice, "onde fica TOOL_SPECS?")

    assert plano.matched is True
    assert "TOOL_SPECS" in plano.symbols
    assert "TOOL_SPECS = (" in plano.text
    assert any(path == "specs.py" for path, _, _ in plano.ranges)

def test_toolbox_expoe_a_constante_para_read_symbol(tmp_path):
    _indice_outro = _indice(tmp_path)
    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))

    saida = caixa.execute("read_symbol", {"name": "TOOL_NAMES"})

    assert "SÍMBOLO: TOOL_NAMES  (constant)" in saida
    assert "TOOL_NAMES = tuple(" in saida
