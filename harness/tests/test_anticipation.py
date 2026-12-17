"""Antecipação: o harness adianta o próximo passo sem gastar uma volta ao LLM.

Duas frentes (ver `mini_harness/readtools.py` e `agent/inspection.py`):

- `read_file` de faixa grande devolve a MAIOR faixa contígua que cabe no
  orçamento (em vez de exatamente `limit` linhas) e, se o arquivo continuar
  cortado, o harness materializa o arquivo inteiro no prompt de sistema;
- `search_text` anexa o código dos símbolos que contêm as ocorrências.
"""

from __future__ import annotations

import json

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tool_specs import SEARCH_CODE_MARKER
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace


def _toolbox(root, **kwargs):
    workspace = Workspace(root)
    return ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False), **kwargs)


def _arquivo(tmp_path, nome, linhas):
    (tmp_path / nome).write_text(
        "".join(
            f"valor_{numero:04d} = {numero:07d}\n" for numero in range(1, linhas + 1)
        ),
        encoding="utf-8",
    )


class _LLM:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools, max_tokens=8000):
        self.calls.append([dict(mensagem) for mensagem in messages])
        return self.respostas.pop(0)


def _chamada(nome, ident, **argumentos):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": ident,
            "type": "function",
            "function": {
                "name": nome,
                "arguments": json.dumps(argumentos),
            },
        }],
    }


# ----------------------------------------------------------------------
# read_file antecipado
# ----------------------------------------------------------------------

def test_leitura_de_faixa_grande_traz_o_arquivo_inteiro_de_uma_vez(tmp_path):
    _arquivo(tmp_path, "modulo.txt", 200)
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("read_file", {"path": "modulo.txt", "offset": 1, "limit": 60})

    assert "60: valor_0060" in saida
    assert "200: valor_0200" in saida
    assert "… continua" not in saida
    assert "[harness] pedido original: offset=1, limit=60" in saida


def test_janela_pequena_e_respeitada(tmp_path):
    _arquivo(tmp_path, "modulo.txt", 200)
    caixa = _toolbox(tmp_path)

    saida = caixa.execute("read_file", {"path": "modulo.txt", "offset": 1, "limit": 10})

    assert "10: valor_0010" in saida
    assert "11: valor_0011" not in saida
    assert "… continua; use offset=11" in saida


def test_arquivo_que_nao_cabe_nao_estoura_o_orcamento(tmp_path):
    _arquivo(tmp_path, "enorme.txt", 2_000)
    caixa = _toolbox(tmp_path)
    orcamento = caixa.workspace.max_result_chars

    saida = caixa.execute("read_file", {"path": "enorme.txt", "offset": 1, "limit": 60})

    assert len(saida) <= orcamento + 400  # + a nota do harness
    assert "… continua; use offset=" in saida
    assert "valor_0060" in saida  # muito além das 60 linhas pedidas
    assert "[harness] pedido original: offset=1, limit=60" in saida


# ----------------------------------------------------------------------
# search_text com o código do símbolo
# ----------------------------------------------------------------------

def _projeto(pasta):
    (pasta / "pkg").mkdir()
    (pasta / "pkg" / "calculadora.py").write_text(
        "def somar(a, b):\n"
        "    return a + b\n"
        "\n"
        "\n"
        "def dividir(a, b):\n"
        "    if b == 0:\n"
        "        return None\n"
        "    return a / b\n",
        encoding="utf-8",
    )
    return pasta


def test_busca_anexa_o_codigo_do_simbolo_encontrado(tmp_path):
    _projeto(tmp_path)
    caixa = _toolbox(tmp_path, symbol_index=ProjectIndex(tmp_path))

    saida = caixa.execute(
        "search_text", {"pattern": "return a / b", "path": "pkg/calculadora.py"}
    )

    assert "pkg/calculadora.py:8:" in saida
    assert SEARCH_CODE_MARKER in saida
    assert "SÍMBOLO: dividir" in saida
    assert "return a / b" in saida.split(SEARCH_CODE_MARKER)[1]


def test_busca_sem_ocorrencia_nao_anexa_nada(tmp_path):
    _projeto(tmp_path)
    caixa = _toolbox(tmp_path, symbol_index=ProjectIndex(tmp_path))

    saida = caixa.execute(
        "search_text", {"pattern": "nao_existe_em_lugar_nenhum", "path": "pkg"}
    )

    assert SEARCH_CODE_MARKER not in saida


def test_cobertura_do_search_text_inclui_o_codigo_anexado():
    metrics = {
        "tool_output_chars": 0,
        "search_requests": 0,
        "read_requests": 0,
        "read_lines_requested": 0,
        "read_lines_unique": 0,
        "read_lines_overlap": 0,
    }
    cobertura: dict[str, list[tuple[int, int]]] = {}
    texto = (
        "pkg/calculadora.py:8: return a / b"
        + SEARCH_CODE_MARKER
        + "\nSÍMBOLO: dividir  (function)\n--- pkg/calculadora.py:5-8 ---\n5: def dividir(a, b):\n"
    )

    Agent._record_metrics(
        "search_text",
        {"pattern": "return a / b"},
        texto,
        metrics,
        cobertura,
        include_output_chars=False,
    )

    # a ocorrência (linha 8) e a faixa do código anexado (5-8) contam como lidas
    assert (5, 8) in cobertura["pkg/calculadora.py"]


# ----------------------------------------------------------------------
# Leitura cortada → arquivo inteiro no prompt de sistema
# ----------------------------------------------------------------------

def test_leitura_cortada_materializa_o_arquivo_no_prompt(tmp_path):
    _arquivo(tmp_path, "enorme.py", 700)
    caixa = _toolbox(tmp_path)
    respostas = [
        _chamada("read_file", "c1", path="enorme.py", offset=1, limit=60),
        _chamada("read_file", "c2", path="enorme.py", offset=400, limit=60),
        {"role": "assistant", "content": "ja tenho tudo"},
    ]
    llm = _LLM(respostas)
    agent = Agent(
        llm,
        caixa,
        build_system_prompt(tmp_path),
        context_builder=caixa.build_context,
        on_tool_result=lambda nome, texto: None,
    )

    result = agent.run("leia o arquivo enorme")

    # o 1º read_file já foi ampliado; como ainda cortou, o harness leu o arquivo
    # inteiro para `messages[0]` e a janela seguinte foi barrada
    assert result.metrics["file_materialized"] == 1
    assert result.metrics["tool_executions"] == 1
    assert result.metrics["tool_repeats_blocked"] == 1
    sistema = llm.calls[-1][0]["content"]
    assert "== ARQUIVO EM ESTUDO (enorme.py, 700 linhas)" in sistema
    assert "700: valor_0700" in sistema
