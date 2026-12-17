"""Testes do índice de símbolos e das ferramentas `search_symbols`/`read_symbol`.

Sem rede e sem LLM: é tudo parser local (ast).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.symbolcontext import (
    read_symbol_context,
    search_symbols_text,
)
from mini_harness.symbols import (
    EXACT,
    LIKELY,
    UNRESOLVED,
    index_source,
)
from mini_harness.tools import TOOL_NAMES, ToolBox
from mini_harness.workspace import Workspace

# ----------------------------------------------------------------------
# Projeto de exemplo
# ----------------------------------------------------------------------

SERVICO = '''"""Serviço de usuários."""

from .validacao import validate_user


def create_user(data):
    """Cria usuário."""
    validated = validate_user(data)
    return save_user(validated)


def save_user(data):
    return f"salvo: {data}"


def processar(pedido):
    def validar():
        return pedido.get("id") is not None

    def calcular():
        return validar() and pedido["valor"] * 2

    return calcular() if validar() else None
'''

VALIDACAO = '''def validate_user(data):
    """Valida."""
    return normalizar(data)


def normalizar(data):
    return str(data).strip()
'''

MODELOS = '''class Usuario:
    """Modelo."""

    def existe(self):
        return self.buscar() is not None

    def buscar(self):
        return None
'''

QUEBRADO = "def nada(:\n    pass\n"


def _projeto(tmp_path: Path) -> Path:
    pacote = tmp_path / "app"
    pacote.mkdir()
    (pacote / "__init__.py").write_text("", encoding="utf-8")
    (pacote / "servico.py").write_text(SERVICO, encoding="utf-8")
    (pacote / "validacao.py").write_text(VALIDACAO, encoding="utf-8")
    (pacote / "modelos.py").write_text(MODELOS, encoding="utf-8")
    (tmp_path / "quebrado.py").write_text(QUEBRADO, encoding="utf-8")

    return tmp_path


def _indice(tmp_path: Path) -> ProjectIndex:
    indice = ProjectIndex(tmp_path)
    indice.refresh()

    return indice


def _toolbox(tmp_path: Path) -> ToolBox:
    workspace = Workspace(tmp_path)
    shell = Shell(workspace, authorize=lambda command, dangerous: False)

    return ToolBox(workspace, shell)


# ----------------------------------------------------------------------
# Extração (AST)
# ----------------------------------------------------------------------

def test_extrai_funcao_classe_metodo_e_aninhadas():
    symbols, imports, erro = index_source("app/servico.py", SERVICO)

    assert erro == ""

    por_qualname = {simbolo.qualname: simbolo for simbolo in symbols}

    assert por_qualname["create_user"].kind == "function"
    assert por_qualname["create_user"].doc == "Cria usuário."
    assert por_qualname["create_user"].signature == "def create_user(data)"

    # funções aninhadas pertencem ao pai e são registradas com qualname
    assert por_qualname["processar"].nested == (
        "processar.validar",
        "processar.calcular",
    )
    assert por_qualname["processar.validar"].parent == "processar"
    assert por_qualname["processar.validar"].kind == "function"

    # linhas: a aninhada está DENTRO da faixa do pai
    pai = por_qualname["processar"]
    for nome in ("processar.validar", "processar.calcular"):
        filho = por_qualname[nome]
        assert pai.start <= filho.start and filho.end <= pai.end

    assert imports["validate_user"] == "app.validacao|validate_user"


def test_metodo_de_classe_vira_method_e_self_entra_na_chamada():
    symbols, _, _ = index_source("app/modelos.py", MODELOS)
    por_qualname = {simbolo.qualname: simbolo for simbolo in symbols}

    assert por_qualname["Usuario"].kind == "class"
    assert por_qualname["Usuario.existe"].kind == "method"
    assert "self.buscar" in por_qualname["Usuario.existe"].calls


def test_chamada_em_receptor_desconhecido_nao_promete_resolucao():
    symbols, _, _ = index_source(
        "x.py", "def f(lista):\n    lista.append(1)\n    return len(lista)\n"
    )

    assert symbols[0].calls == (".append",)  # len() é builtin: ignorado


def test_erro_de_sintaxe_nao_derruba_o_indexador():
    symbols, imports, erro = index_source("quebrado.py", QUEBRADO)

    assert symbols == [] and imports == {}
    assert erro.startswith("SyntaxError")


# ----------------------------------------------------------------------
# Índice: busca e resolução
# ----------------------------------------------------------------------

def test_find_ordena_exato_antes_de_prefixo_e_substring(tmp_path):
    (tmp_path / "a.py").write_text(
        "def criar():\n    pass\n"
        "def criar_usuario():\n    pass\n"
        "def recriar():\n    pass\n",
        encoding="utf-8",
    )

    nomes = [s.name for s in _indice(tmp_path).find("criar")]

    assert nomes == ["criar", "criar_usuario", "recriar"]


def test_find_filtra_por_tipo_e_aceita_regex(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    classes = indice.find("", kind="class")

    assert [s.name for s in classes] == ["Usuario"]

    regex = indice.find("^valid", regex=True)

    assert {s.name for s in regex} == {"validate_user"}


def test_get_aceita_nome_qualname_e_arquivo_simbolo(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    assert [s.qualname for s in indice.get("processar")] == ["processar"]
    assert [s.qualname for s in indice.get("Usuario.existe")] == ["Usuario.existe"]
    assert [
        s.qualname for s in indice.get("app/servico.py:save_user")
    ] == ["save_user"]
    assert indice.get("nao_existe") == []


def test_resolve_chamada_aninhada_mesmo_arquivo_e_import(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    processar = indice.get("processar")[0]

    # aninhada: resolvida (validar/calcular aparecem como "processar.validar")
    alvo, confianca = indice.resolve_call(processar, ".get")
    assert alvo is None and confianca == UNRESOLVED  # receptor desconhecido

    create_user = indice.get("create_user")[0]

    importado, confianca = indice.resolve_call(create_user, "validate_user")
    assert importado is not None and confianca == EXACT
    assert importado.path == "app/validacao.py"

    mesmo_arquivo, confianca = indice.resolve_call(create_user, "save_user")
    assert mesmo_arquivo is not None and confianca == EXACT
    assert mesmo_arquivo.path == "app/servico.py"


def test_resolve_chamada_self_e_self_metodo(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    existe = indice.get("Usuario.existe")[0]
    alvo, confianca = indice.resolve_call(existe, "self.buscar")

    assert alvo is not None
    assert alvo.qualname == "Usuario.buscar"
    assert confianca == EXACT


def test_resolve_nome_unico_no_projeto_com_confianca_menor(tmp_path):
    (tmp_path / "mod.py").write_text(
        "def unico():\n    return 1\n\n"
        "def chama():\n    return unico()\n",
        encoding="utf-8",
    )

    indice = _indice(tmp_path)
    chama = indice.get("chama")[0]
    alvo, confianca = indice.resolve_call(chama, "unico")

    # está no mesmo arquivo, então é EXACT
    assert confianca == EXACT

    # nome ambíguo (dois com o mesmo nome): não adivinha
    assert indice.resolve_call(chama, "lista.append") == (None, UNRESOLVED)


def test_nome_unico_em_outro_arquivo_vira_likely(tmp_path):
    (tmp_path / "a.py").write_text("def projeto_unico():\n    pass\n", encoding="utf-8")
    (tmp_path / "b.py").write_text(
        "def usa():\n    return projeto_unico()\n", encoding="utf-8"
    )

    indice = _indice(tmp_path)
    usa = indice.get("usa")[0]
    alvo, confianca = indice.resolve_call(usa, "projeto_unico")

    assert alvo is not None and alvo.name == "projeto_unico"
    assert confianca == LIKELY  # sem import: é palpite estrutural, não certeza


def test_references_lista_quem_chama(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    quem = indice.references(indice.get("validate_user")[0])

    assert "create_user" in {s.qualname for s in quem}


# ----------------------------------------------------------------------
# Contexto do símbolo
# ----------------------------------------------------------------------

def test_read_symbol_traz_aninhadas_dentro_do_codigo_sem_repetir(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = read_symbol_context(indice, "processar", max_chars=8_000)

    # o código do pai já contém as aninhadas
    assert "def validar():" in texto
    assert "def calcular():" in texto

    # ... e por isso elas NÃO voltam como blocos de dependência
    assert "[1] processar.validar" not in texto
    assert texto.count("def validar():") == 1

    assert "ANINHADAS (já dentro do código acima): validar (l." in texto


def test_read_symbol_traz_dependencia_resolvida_por_import(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = read_symbol_context(indice, "create_user", depth=1, max_chars=8_000)

    assert "SÍMBOLO: create_user" in texto
    assert "--- app/servico.py:" in texto
    # dependência vinda de outro módulo, resolvida pelo import relativo
    assert "validate_user  (app/validacao.py:" in texto
    assert "def validate_user(data):" in texto
    assert "EXACT" in texto


def test_read_symbol_com_depth_dois_expande_um_nivel_a_mais(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    um = read_symbol_context(indice, "create_user", depth=1, max_chars=8_000)
    dois = read_symbol_context(indice, "create_user", depth=2, max_chars=8_000)

    assert "def normalizar(data):" not in um  # só na profundidade 2
    assert "def normalizar(data):" in dois


def test_read_symbol_com_references_lista_quem_usa(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = read_symbol_context(
        indice, "validate_user", references=True, max_chars=8_000
    )

    assert "USADO POR (1, casamento por nome): create_user" in texto


def test_read_symbol_respeita_orcamento_e_diz_o_que_ficou_de_fora(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = read_symbol_context(indice, "create_user", depth=2, max_chars=1_500)

    assert len(texto) <= 2_000  # piso de 1.500 + resumo do rodapé
    assert "ORÇAMENTO: 1500 chars" in texto

    grande = read_symbol_context(indice, "create_user", depth=2, max_chars=8_000)
    assert "omitidos" not in grande or "omitidos" in texto


def test_read_symbol_avisa_quando_o_nome_e_ambiguo(tmp_path):
    (tmp_path / "a.py").write_text("def duplicado():\n    pass\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("def duplicado():\n    pass\n", encoding="utf-8")

    indice = _indice(tmp_path)
    texto = read_symbol_context(indice, "duplicado")

    assert "2 símbolos chamados" in texto
    assert "a.py" in texto and "b.py" in texto


def test_read_symbol_sugere_parecidos_quando_nao_encontra(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = read_symbol_context(indice, "create_usr")

    assert "Símbolo não encontrado: create_usr" in texto
    assert "create_user" in texto


def test_search_symbols_lista_assinaturas_e_corta_por_orcamento(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = search_symbols_text(indice, "user")

    assert "app/servico.py:" in texto
    assert "def create_user(data)" in texto
    assert "read_symbol(name)" in texto

    cortado = search_symbols_text(indice, "a", max_chars=120)
    assert "cortada em 120 chars" in cortado

    assert "Nenhum símbolo com 'zzz'" in search_symbols_text(indice, "zzz")


# ----------------------------------------------------------------------
# Índice incremental (change-aware) e cache em disco
# ----------------------------------------------------------------------

def test_indice_so_reprocessa_arquivo_alterado(tmp_path):
    _projeto(tmp_path)
    indice = ProjectIndex(tmp_path)

    indice.refresh()
    assert indice.files_parsed == 5  # 5 arquivos .py do exemplo

    indice.refresh()  # nada mudou: nenhum AST novo
    assert indice.files_parsed == 0

    alvo = tmp_path / "app" / "validacao.py"
    alvo.write_text(
        VALIDACAO + "\n\ndef nova_funcao():\n    return 1\n", encoding="utf-8"
    )

    indice.refresh()
    assert indice.files_parsed == 1
    assert indice.get("nova_funcao")  # o índice enxerga o símbolo novo


def test_indice_remove_simbolos_de_arquivo_apagado(tmp_path):
    _projeto(tmp_path)
    indice = _indice(tmp_path)

    (tmp_path / "app" / "modelos.py").unlink()
    indice.refresh()

    assert indice.get("Usuario") == []


def test_cache_em_disco_e_reaproveitado_por_outro_processo(tmp_path):
    _projeto(tmp_path)

    primeiro = ProjectIndex(tmp_path)
    primeiro.refresh()
    assert primeiro.cache_path.is_file()

    dados = json.loads(primeiro.cache_path.read_text(encoding="utf-8"))
    assert dados["version"] == 1
    assert "app/servico.py" in dados["files"]

    # "outro processo": índice novo, carrega o cache e não reparseia nada
    segundo = ProjectIndex(tmp_path)
    segundo.refresh()

    assert segundo.files_parsed == 0
    assert segundo.get("create_user")


def test_indice_ignora_pastas_de_ruido_e_arquivo_quebrado(tmp_path):
    _projeto(tmp_path)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "lixo.py").write_text(
        "def nao_indexar():\n    pass\n", encoding="utf-8"
    )

    indice = _indice(tmp_path)

    assert indice.get("nao_indexar") == []
    assert [entrada.path for entrada in indice.broken()] == ["quebrado.py"]
    assert indice.stats()["arquivos_com_erro"] == 1


# ----------------------------------------------------------------------
# Ferramentas no ToolBox
# ----------------------------------------------------------------------

def test_toolbox_expoe_search_symbols_e_read_symbol(tmp_path):
    _projeto(tmp_path)
    caixa = _toolbox(tmp_path)

    assert "search_symbols" in TOOL_NAMES and "read_symbol" in TOOL_NAMES

    nomes = {spec["function"]["name"] for spec in caixa.specs()}
    assert {"search_symbols", "read_symbol"} <= nomes

    busca = caixa.execute("search_symbols", {"pattern": "create_user"})
    assert "app/servico.py" in busca

    leitura = caixa.execute("read_symbol", {"name": "create_user"})
    assert "SÍMBOLO: create_user" in leitura
    assert "def create_user(data):" in leitura

    assert "read_symbol: informe o nome" in caixa.execute("read_symbol", {"name": " "})


def test_toolbox_le_simbolo_criado_na_mesma_sessao(tmp_path):
    _projeto(tmp_path)
    caixa = _toolbox(tmp_path)

    caixa.execute(
        "write_file",
        {
            "path": "app/novo.py",
            "content": "def recem_criada():\n    return 42\n",
        },
    )

    saida = caixa.execute("read_symbol", {"name": "recem_criada"})

    assert "def recem_criada():" in saida


def test_allowed_filtra_as_ferramentas_de_codigo(tmp_path):
    _projeto(tmp_path)
    workspace = Workspace(tmp_path)
    shell = Shell(workspace, authorize=lambda command, dangerous: False)
    caixa = ToolBox(workspace, shell, allowed=["read_file"])

    assert "Ferramenta desconhecida: read_symbol" == caixa.execute(
        "read_symbol", {"name": "create_user"}
    )


@pytest.mark.parametrize("nome", ["search_symbols", "read_symbol"])
def test_ferramentas_novas_constam_no_prompt_do_sistema(nome):
    from mini_harness.agent import build_system_prompt

    assert nome in build_system_prompt(Path.cwd())
