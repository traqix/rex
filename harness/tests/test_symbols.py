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
    symbols, imports, erro, eh_entrada = index_source("app/servico.py", SERVICO)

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
    symbols, _, _, _ = index_source("app/modelos.py", MODELOS)
    por_qualname = {simbolo.qualname: simbolo for simbolo in symbols}

    assert por_qualname["Usuario"].kind == "class"
    assert por_qualname["Usuario.existe"].kind == "method"
    assert "self.buscar" in por_qualname["Usuario.existe"].calls


def test_chamada_em_receptor_desconhecido_nao_promete_resolucao(tmp_path):
    symbols, _, _, _ = index_source(
        "x.py", "def f(lista):\n    lista.append(1)\n    return len(lista)\n"
    )

    # o receptor entra na chamada e `len()` (builtin) é ignorado
    assert symbols[0].calls == ("lista.append",)

    (tmp_path / "x.py").write_text(
        "def f(lista):\n    lista.append(1)\n    return len(lista)\n",
        encoding="utf-8",
    )
    # e o índice NÃO resolve `lista.append` para um `append` qualquer do projeto
    (tmp_path / "outro.py").write_text(
        "class Coisa:\n    def append(self, item):\n        return item\n",
        encoding="utf-8",
    )

    indice = _indice(tmp_path)
    alvo, confianca = indice.resolve_call(
        indice.get("f")[0], "lista.append"
    )

    assert alvo is None and confianca == UNRESOLVED


def test_erro_de_sintaxe_nao_derruba_o_indexador():
    symbols, imports, erro, eh_entrada = index_source("quebrado.py", QUEBRADO)

    assert symbols == [] and imports == {}
    assert erro.startswith("SyntaxError")
    assert eh_entrada is False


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

    assert {s.name for s in regex} == {"validate_user", "validar"}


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

    # chamada em receptor desconhecido (`pedido.get`): não é resolvida
    alvo, confianca = indice.resolve_call(processar, "pedido.get")
    assert alvo is None and confianca == UNRESOLVED

    create_user = indice.get("create_user")[0]

    importado, confianca = indice.resolve_call(create_user, "validate_user")
    assert importado is not None and confianca == EXACT
    assert importado.path == "app/validacao.py"

    mesmo_arquivo, confianca = indice.resolve_call(create_user, "save_user")
    assert mesmo_arquivo is not None and confianca == EXACT
    assert mesmo_arquivo.path == "app/servico.py"


def test_resolve_chamada_aninhada_do_proprio_simbolo(tmp_path):
    (tmp_path / "m.py").write_text(
        "def externo():\n    return 1\n\n"
        "def processo():\n"
        "    def interno():\n        return externo()\n"
        "    return interno()\n",
        encoding="utf-8",
    )

    indice = _indice(tmp_path)
    processo = indice.get("processo")[0]

    alvo, confianca = indice.resolve_call(processo, "interno")

    assert alvo is not None
    assert alvo.qualname == "processo.interno"
    assert confianca == EXACT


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

    assert "ANINHADAS (já dentro do código abaixo): validar (l." in texto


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

    # não existe símbolo chamado exatamente "user", mas existe "create_user"
    texto = read_symbol_context(indice, "user")

    assert "Símbolo não encontrado: user" in texto
    assert "create_user" in texto

    # nada parecido: aponta para a busca por símbolo
    assert "search_symbols" in read_symbol_context(indice, "zzzzzz")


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
    assert dados["version"] == 2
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


def test_indice_para_no_teto_de_arquivos_sem_percorrer_subarvore(tmp_path):
    for number in range(5):
        (tmp_path / f"mod{number}.py").write_text(
            f"def func_{number}():\n    return {number}\n", encoding="utf-8"
        )
    deep = tmp_path / "z_deep"
    deep.mkdir()
    (deep / "late.py").write_text("def late():\n    pass\n", encoding="utf-8")

    indice = ProjectIndex(tmp_path, max_files=3)
    indice.refresh()

    assert [entry.path for entry in indice.entries()] == ["mod0.py", "mod1.py", "mod2.py"]
    assert indice.directories_scanned == 1
    assert indice.traversal_truncated is True


def test_indice_nao_marca_truncamento_se_todos_os_arquivos_cabem_no_teto(tmp_path):
    for number in range(3):
        (tmp_path / f"mod{number}.py").write_text("x = 1\n", encoding="utf-8")

    indice = ProjectIndex(tmp_path, max_files=3)
    indice.refresh()

    assert len(indice.entries()) == 3
    assert indice.traversal_truncated is False


def test_indice_tem_teto_de_diretorios_e_poda_os_ignorados(tmp_path):
    for folder in ("a", "b", ".git", "node_modules"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "module.py").write_text("def item():\n    pass\n", encoding="utf-8")

    indice = ProjectIndex(tmp_path, max_directories=2)
    indice.refresh()

    assert indice.directories_scanned == 2
    assert indice.traversal_truncated is True
    assert all(".git" not in entry.path and "node_modules" not in entry.path for entry in indice.entries())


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


# ----------------------------------------------------------------------
# Project Map
# ----------------------------------------------------------------------

def test_project_map_lista_pastas_arquivos_e_simbolos_de_topo(tmp_path):
    from mini_harness.projectmap import project_map_text

    _projeto(tmp_path)
    indice = _indice(tmp_path)

    texto = project_map_text(indice, max_chars=8_000)

    assert texto.startswith("PROJETO: 5 arquivo(s) .py")
    assert "MÓDULOS" in texto
    assert "app/  (4 arquivo(s)" in texto
    assert "servico.py: create_user, save_user, processar" in texto
    # método de classe e aninhada NÃO viram símbolo de topo
    assert "existe" not in texto.split("IMPORTS LOCAIS")[0]
    assert "1 com erro de sintaxe" in texto  # quebrado.py


def test_project_map_mostra_imports_locais_e_entradas(tmp_path):
    from mini_harness.projectmap import project_map_text

    _projeto(tmp_path)
    (tmp_path / "app" / "main.py").write_text(
        'from .servico import create_user\n\n'
        'if __name__ == "__main__":\n'
        "    print(create_user('x'))\n",
        encoding="utf-8",
    )
    indice = _indice(tmp_path)

    texto = project_map_text(indice, max_chars=8_000)

    assert "IMPORTS LOCAIS" in texto
    assert "-> servico" in texto  # nome relativo (prefixo comum removido)
    assert "ENTRADAS" in texto and "app/main.py" in texto


def test_project_map_resume_testes_em_vez_de_listar_cada_teste(tmp_path):
    from mini_harness.projectmap import project_map_text

    _projeto(tmp_path)
    testes = tmp_path / "tests"
    testes.mkdir()

    for indice_teste in range(3):
        (testes / f"test_{indice_teste}.py").write_text(
            f"def test_a_{indice_teste}():\n    pass\n"
            f"def test_b_{indice_teste}():\n    pass\n",
            encoding="utf-8",
        )

    indice = _indice(tmp_path)
    texto = project_map_text(indice, max_chars=8_000)

    assert "TESTES: 3 em tests" in texto
    # nomes de teste não aparecem no corpo do mapa
    assert "test_a_0" not in texto
    assert "tests/" not in texto.split("MÓDULOS")[1].split("IMPORTS")[0]


def test_project_map_respeita_orcamento_e_aceita_escopo(tmp_path):
    from mini_harness.projectmap import project_map_text

    _projeto(tmp_path)
    indice = _indice(tmp_path)

    curto = project_map_text(indice, max_chars=900)
    assert len(curto) <= 1_100

    focado = project_map_text(indice, path="app", max_chars=8_000)
    assert "(escopo: app)" in focado
    assert "quebrado.py" not in focado

    assert "Nenhum arquivo .py indexado em 'nao/existe'" in project_map_text(
        indice, path="nao/existe"
    )


def test_project_map_como_ferramenta(tmp_path):
    _projeto(tmp_path)
    caixa = _toolbox(tmp_path)

    assert "project_map" in TOOL_NAMES

    saida = caixa.execute("project_map", {})

    assert "PROJETO:" in saida and "MÓDULOS" in saida
    assert "servico.py" in saida

    escopo = caixa.execute("project_map", {"path": "app", "max_chars": 2_000})
    assert "(escopo: app)" in escopo


# ----------------------------------------------------------------------
# Regressão: o agente NUNCA fica sem ver o resultado que acabou de pedir
# ----------------------------------------------------------------------

def test_historico_grande_nao_apaga_o_resultado_recente(tmp_path):
    """Bug real: com histórico longo, a compactação apagava ATÉ o último resultado.

    Sintoma relatado: "todas as saídas de ferramenta estão sendo substituídas
    por [resultado antigo de X omitido]", inclusive um `echo OK1`. Causa: o
    orçamento contava o histórico do chat e a janela descia até zero.
    """
    from mini_harness.agent import Agent, build_system_prompt

    class LLM:
        def __init__(self, respostas):
            self.respostas = list(respostas)
            self.calls = []

        def complete(self, messages, tools, max_tokens=8000):
            self.calls.append([dict(m) for m in messages])
            return self.respostas.pop(0)

    (tmp_path / "a.txt").write_text("conteudo-a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("conteudo-b", encoding="utf-8")

    def chamada(ident, arquivo):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": ident,
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": arquivo}),
                    },
                }
            ],
        }

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = LLM(
        [
            chamada("c1", "a.txt"),
            chamada("c2", "b.txt"),
            {"role": "assistant", "content": "ok"},
        ]
    )
    agent = Agent(
        llm,
        caixa,
        build_system_prompt(tmp_path),
        max_tool_chars=8_000,
        tool_keep_full=4,
        context_budget=200,  # orçamento minúsculo: força a compactação
    )

    # histórico de chat grande, como numa sessão longa
    for indice in range(10):
        agent.messages.append({"role": "user", "content": f"pergunta {indice} " * 40})
        agent.messages.append({"role": "assistant", "content": f"resposta {indice} " * 40})

    agent.run("leia os dois arquivos")

    ultima = [m for m in llm.calls[-1] if m.get("role") == "tool"]

    # o resultado mais recente SEMPRE chega inteiro ao modelo
    assert ultima[-1]["content"] == "conteudo-b"
    assert not ultima[-1]["content"].startswith("[resultado antigo")


def test_orcamento_nao_conta_o_historico_do_chat(tmp_path):
    """O orçamento vale para o turno: histórico grande não dispara compactação."""
    from mini_harness.agent import Agent, build_system_prompt

    class LLM:
        def __init__(self, respostas):
            self.respostas = list(respostas)
            self.calls = []

        def complete(self, messages, tools, max_tokens=8000):
            self.calls.append([dict(m) for m in messages])
            return self.respostas.pop(0)

    (tmp_path / "a.txt").write_text("conteudo", encoding="utf-8")

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = LLM(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "a.txt"}),
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "ok"},
        ]
    )
    agent = Agent(
        llm,
        caixa,
        build_system_prompt(tmp_path),
        tool_keep_full=4,
        context_budget=5_000,
    )

    # 30 KB de histórico (muito acima do orçamento de 5.000)
    for indice in range(10):
        agent.messages.append({"role": "user", "content": "x" * 1_500})
        agent.messages.append({"role": "assistant", "content": "y" * 1_500})

    agent.run("leia a.txt")

    tools = [m for m in llm.calls[-1] if m.get("role") == "tool"]

    assert tools[-1]["content"] == "conteudo"
    assert len(tools) == 1  # nada foi compactado à toa
