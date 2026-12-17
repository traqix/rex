"""Outline primeiro: nomes antes do código.

O pré-carregamento (antes da 1ª volta ao LLM) passou a mandar:

1. OUTLINE — `arquivo:linhas  kind  assinatura  — doc` de até 20 candidatos
   (custa ~100 chars por símbolo contra ~1.500 do corpo);
2. CÓDIGO — só dos `MAX_BODY_SYMBOLS` (2) melhores, com `depth=0` (sem
   puxar dependências para um palpite lexical).

`HARNESS_CONTEXT_OUTLINE=false` (ou `outline=False`) volta ao formato antigo.
Arquivo `.py` citado pelo nome continua sendo lido inteiro (`plan_named_files`).
"""

from __future__ import annotations

from mini_harness.astplan import MAX_BODY_SYMBOLS, plan_inspection
from mini_harness.cli import build_agent
from mini_harness.codeindex import ProjectIndex
from mini_harness.config import Config
from mini_harness.retrieval import ContextPlanner
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

from ._test_mini_harness_support import ScriptedLLM

CONSULTA = "explique processar_pedido, validar_entrada e enfileirar_item"


def _project(root):
    (root / "pkg").mkdir()
    (root / "pkg" / "pedidos.py").write_text(
        "def processar_pedido(valor):\n"
        "    def normalizar():\n"
        "        return valor\n"
        "    return normalizar()\n"
        "\n"
        "def validar_entrada(valor):\n"
        "    return bool(valor)\n"
        "\n"
        "def enfileirar_item(valor):\n"
        "    return [valor]\n",
        encoding="utf-8",
    )


def _index(root):
    index = ProjectIndex(root)
    index.refresh()
    return index


def _config(tmp_path, **env):
    ambiente = {"OPENROUTER_API_KEY": "x"}
    ambiente.update(env)
    return Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ=ambiente,
    )


# ----------------------------------------------------------------------
# Plano AST
# ----------------------------------------------------------------------

def test_plano_traz_outline_dos_candidatos_e_corpo_so_dos_melhores(tmp_path):
    _project(tmp_path)

    plano = plan_inspection(_index(tmp_path), CONSULTA)

    assert "OUTLINE (nomes+assinatura+doc" in plano.text

    # os três candidatos aparecem pelo NOME...
    for nome in ("processar_pedido", "validar_entrada", "enfileirar_item"):
        assert nome in plano.text

    # ...mas o CÓDIGO ("SÍMBOLO: ...") só vem para os melhores
    assert plano.text.count("SÍMBOLO: ") == MAX_BODY_SYMBOLS
    assert len(plano.symbols) == MAX_BODY_SYMBOLS

    # a aninhada aparece no outline do pai e no corpo do pai
    assert "normalizar" in plano.text


def test_outline_false_volta_ao_formato_antigo(tmp_path):
    _project(tmp_path)

    plano = plan_inspection(_index(tmp_path), CONSULTA, outline=False)

    assert "OUTLINE (nomes+assinatura+doc" not in plano.text
    # formato antigo: corpo para os três (teto de 8 símbolos)
    assert plano.text.count("SÍMBOLO: ") == 3
    assert len(plano.symbols) == 3


def test_ranges_do_plano_continuam_sendo_so_do_codigo_entregue(tmp_path):
    _project(tmp_path)

    plano = plan_inspection(_index(tmp_path), CONSULTA)

    # outline não entrega linha de código: as faixas são só dos corpos
    assert 1 <= len(plano.ranges) <= MAX_BODY_SYMBOLS
    assert all(path == "pkg/pedidos.py" for path, _, _ in plano.ranges)


# ----------------------------------------------------------------------
# Contexto lexical (retrieval)
# ----------------------------------------------------------------------

def test_contexto_lexical_manda_outline_antes_do_codigo(tmp_path):
    _project(tmp_path)
    planner = ContextPlanner(Workspace(tmp_path), _index(tmp_path))

    pack = planner.prepare(CONSULTA)

    assert "OUTLINE (nomes+assinatura+doc" in pack.text
    assert pack.text.count("SÍMBOLO: ") <= MAX_BODY_SYMBOLS
    # o outline vem ANTES do primeiro corpo
    assert pack.text.index("OUTLINE (nomes+assinatura+doc") < pack.text.index("SÍMBOLO: ")


def test_contexto_lexical_sem_outline_volta_ao_antigo(tmp_path):
    _project(tmp_path)
    planner = ContextPlanner(Workspace(tmp_path), _index(tmp_path), outline=False)

    pack = planner.prepare(CONSULTA)

    assert "OUTLINE (nomes+assinatura+doc" not in pack.text


def test_nome_no_outline_nao_conta_como_codigo_entregue(tmp_path):
    _project(tmp_path)
    planner = ContextPlanner(Workspace(tmp_path), _index(tmp_path))

    pack = planner.prepare(CONSULTA)

    # `pack.symbols` = só o que veio com corpo (usado como `skip` pelo plano
    # AST); nome no outline não é código entregue.
    assert len(pack.symbols) <= MAX_BODY_SYMBOLS


# ----------------------------------------------------------------------
# Configuração e fiação
# ----------------------------------------------------------------------

def test_config_le_harness_context_outline(tmp_path):
    assert _config(tmp_path).context_outline is True
    assert _config(tmp_path, HARNESS_CONTEXT_OUTLINE="false").context_outline is False
    assert _config(tmp_path, HARNESS_CONTEXT_OUTLINE="0").context_outline is False
    assert _config(tmp_path, HARNESS_CONTEXT_OUTLINE="true").context_outline is True


def test_build_agent_liga_o_modo_outline_no_toolbox(tmp_path):
    config = _config(tmp_path, HARNESS_CONTEXT_OUTLINE="false")

    agent = build_agent(
        config,
        llm=ScriptedLLM(),
        approver=lambda command, dangerous: False,
        out=lambda mensagem: None,
    )

    assert agent.toolbox.context_outline is False


def test_toolbox_com_outline_false_nao_manda_outline(tmp_path):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(
        workspace,
        Shell(workspace),
        symbol_index=ProjectIndex(tmp_path),
        context_outline=False,
    )

    assert "OUTLINE (nomes+assinatura+doc" not in toolbox.build_context(CONSULTA).text
    assert "OUTLINE (nomes+assinatura+doc" not in toolbox.inspection_plan(CONSULTA).text
    assert "OUTLINE (nomes+assinatura+doc" not in toolbox.execute(
        "inspect_code", {"query": CONSULTA}
    )

    # `inspect_code` respeita o mesmo modo
    toolbox_outline = ToolBox(
        workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path)
    )
    assert "OUTLINE (nomes+assinatura+doc" in toolbox_outline.execute(
        "inspect_code", {"query": CONSULTA}
    )


# ----------------------------------------------------------------------
# O que não pode mudar: arquivo citado continua sendo lido inteiro
# ----------------------------------------------------------------------

def test_arquivo_citado_continua_entrando_inteiro_com_outline_ligado(tmp_path):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))

    plano = toolbox.file_plan("revise pkg/pedidos.py")

    assert plano.files == ("pkg/pedidos.py",)
    assert "[pkg/pedidos.py: linhas 1-10 de 10]" in plano.text
    assert "1: def processar_pedido(valor):" in plano.text
