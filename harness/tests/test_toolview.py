"""Rótulo do passo no andamento do turno (chat e log).

O que se quer ver na tela é ONDE o agente está entrando — arquivo e faixa de
linhas, o que um `batch` vai executar, e um aviso claro quando a trava de loop
barra uma chamada repetida.
"""

from __future__ import annotations

import json

from mini_harness.agent import (
    DUPLICATE_RESULT_MESSAGE,
    REPEAT_TOOL_MESSAGE,
    STALE_TOOL_MESSAGE,
    Agent,
    build_system_prompt,
    notice_kind,
)
from mini_harness.service.worker import Progress
from mini_harness.shell import Shell
from mini_harness.toolview import tool_target, tool_text
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace


# ----------------------------------------------------------------------
# Alvo e frase do passo
# ----------------------------------------------------------------------

def test_read_file_mostra_a_faixa_de_linhas_pedida():
    assert (
        tool_target("read_file", {"path": "a.py", "offset": 520, "limit": 40})
        == "a.py:520-559"
    )
    assert tool_target("read_file", {"path": "a.py", "offset": 520}) == "a.py:520-"
    assert tool_target("read_file", {"path": "a.py", "limit": 40}) == "a.py:1-40"
    # uma linha só: ":520", não ":520-520"
    assert tool_target("read_file", {"path": "a.py", "offset": 520, "limit": 1}) == "a.py:520"
    # arquivo inteiro: sem faixa inventada
    assert tool_target("read_file", {"path": "a.py"}) == "a.py"


def test_texto_do_passo_tem_verbo_e_alvo_para_toda_ferramenta():
    assert tool_text("read_file", "a.py:520-559") == "lendo a.py:520-559"
    assert (
        tool_text("read_file", "a.py:520-559", done=True, took=0.4)
        == "leu a.py:520-559 (0.4s)"
    )
    # antes saía só "read_symbol", sem verbo e sem alvo (ver arquivo_saida.txt)
    assert tool_text("read_symbol", "Agent.run") == "lendo símbolo Agent.run"
    assert tool_text("search_symbols", "read_file") == "procurando símbolo read_file"
    assert tool_text("project_map", ".") == "mapeando ."


def test_read_files_e_search_text_mostram_o_que_foi_pedido():
    alvo = tool_target(
        "read_files", {"paths": ["a.py", "b.py", "c.py", "d.py"], "limit": 120}
    )

    assert alvo.startswith("a.py, b.py, c.py (+1)")

    assert (
        tool_target("search_text", {"pattern": "REPEAT", "path": "harness/agent.py"})
        == '"REPEAT" em harness/agent.py'
    )
    assert tool_target("list_files", {"path": ".", "pattern": "*.py"}) == ". (*.py)"


def test_batch_mostra_as_operacoes_que_vai_executar():
    lote = {
        "calls": [
            {"tool": "read_file", "args": {"path": "a.py", "offset": 10, "limit": 5}},
            {
                "tool": "edit_file",
                "args": {"path": "b.py", "old_text": "x", "new_text": "y"},
            },
            {"tool": "read_file", "args": {"path": "c.py"}},
            {"tool": "read_file", "args": {"path": "d.py"}},
        ]
    }

    assert (
        tool_target("batch", lote)
        == "read_file a.py:10-14, edit_file b.py, read_file c.py (+1)"
    )

    # nada de texto inventado quando o lote não diz o que faz
    assert tool_target("batch", {}) == ""
    assert tool_target("batch", {"calls": [{"tool": "batch", "args": {}}]}) == ""


def test_alvo_enorme_e_cortado_em_uma_linha_so():
    alvo = tool_target("run_command", {"command": "Write-Output '" + "x" * 400 + "'"})

    assert "\n" not in alvo
    assert alvo.endswith("…")
    assert len(alvo) <= 80


# ----------------------------------------------------------------------
# Aviso de loop visível no andamento
# ----------------------------------------------------------------------

def test_notice_kind_reconhece_os_tres_avisos_de_loop():
    assert notice_kind(REPEAT_TOOL_MESSAGE.format(name="read_file")) == "repetido"
    assert notice_kind(STALE_TOOL_MESSAGE.format(name="read_file")) == "releitura"
    assert (
        notice_kind(DUPLICATE_RESULT_MESSAGE.format(name="run_command")) == "duplicado"
    )
    # resultado normal de ferramenta não é aviso
    assert notice_kind("conteudo do arquivo") == ""
    assert notice_kind("") == ""


def test_progress_mostra_o_bloqueio_e_nao_finge_uma_leitura():
    vistos: list[dict] = []
    progress = Progress(vistos.append)

    progress.tool_blocked(
        "read_file", {"path": "a.py", "offset": 10, "limit": 5}, "repetido"
    )
    # o `tool_done` chega em seguida, com o aviso no lugar do resultado: não
    # pode virar um "leu a.py (0.0s)" igualzinho a uma leitura de verdade
    progress.tool_done("read_file", REPEAT_TOOL_MESSAGE.format(name="read_file"))

    assert [item["text"] for item in vistos] == ["repetido: lendo a.py:10-14"]
    assert vistos[0]["kind"] == "repetido"
    assert vistos[0]["target"] == "a.py:10-14"


def test_tool_done_normal_continua_mostrando_o_tempo():
    vistos: list[dict] = []
    progress = Progress(vistos.append)

    progress.tool_start("read_file", {"path": "a.py", "offset": 1, "limit": 3})
    progress.tool_done("read_file", "1: conteudo lido")

    textos = [item["text"] for item in vistos]
    assert textos[0] == "lendo a.py:1-3"
    assert textos[1].startswith("leu a.py:1-3 (")


def test_chamada_que_nao_rodou_nunca_vira_leu_X():
    vistos: list[dict] = []
    progress = Progress(vistos.append)

    # `tool_done` sem `tool_start` correspondente = a ferramenta não rodou
    progress.tool_done("read_file", "conteudo que veio do cache")
    assert vistos == []

    progress.tool_blocked("read_file", {"path": "a.py"}, "cache")
    progress.tool_blocked("run_command", {"command": "pytest -q"}, "duplicado")

    assert [item["text"] for item in vistos] == [
        "do cache: lendo a.py",
        "resultado duplicado: executando comando pytest -q",
    ]


def test_read_file_com_faixa_aparece_na_linha_do_andamento(tmp_path):
    """O caso do log: ver QUAL trecho o agente está lendo, não só o arquivo."""
    (tmp_path / "a.txt").write_text("linha\n" * 50, encoding="utf-8")

    class LLM:
        def __init__(self):
            self.respostas = [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": json.dumps(
                                    {"path": "a.txt", "offset": 10, "limit": 5}
                                ),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "ok"},
            ]

        def complete(self, messages, tools, max_tokens=8000):
            return self.respostas.pop(0)

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    vistos: list[dict] = []
    progress = Progress(vistos.append)

    agent = Agent(
        LLM(),
        caixa,
        build_system_prompt(tmp_path),
        on_iteration=progress.iteration,
        on_tool_call=progress.tool_start,
        on_tool_result=progress.tool_done,
        on_tool_skip=progress.tool_blocked,
    )

    agent.run("leia da linha 10")

    textos = [item["text"] for item in vistos]
    assert textos[0] == "pensando (iteração 1)"
    assert textos[1] == "lendo a.txt:10-14"
    assert textos[2].startswith("leu a.txt:10-14 (")


def test_agente_avisa_quando_barra_chamada_repetida(tmp_path):
    (tmp_path / "a.txt").write_text("oi", encoding="utf-8")

    def chamada(ident: str) -> dict:
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": ident,
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(
                            {"path": "a.txt", "offset": 1, "limit": 1}
                        ),
                    },
                }
            ],
        }

    class LLM:
        def __init__(self, respostas):
            self.respostas = list(respostas)

        def complete(self, messages, tools, max_tokens=8000):
            return self.respostas.pop(0)

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))

    bloqueios: list[tuple[str, str, str]] = []
    agent = Agent(
        LLM([chamada("c1"), chamada("c2"), {"role": "assistant", "content": "ok"}]),
        caixa,
        build_system_prompt(tmp_path),
        on_tool_skip=lambda nome, args, tipo: bloqueios.append(
            (nome, tipo, tool_target(nome, args))
        ),
    )

    agent.run("leia")

    assert bloqueios == [("read_file", "repetido", "a.txt:1")]
