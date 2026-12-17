"""Leitura de arquivo grande: teto, aviso de continuação e mapa do que falta.

Três defeitos que, juntos, faziam o modelo reler o mesmo arquivo centenas de
vezes num turno real (133 leituras de `tools.py`, 97% de linhas repetidas):

1. o teto por resultado (8.000 chars) não cabia um módulo de ~400 linhas;
2. o filtro de sobreposição reconstruía a resposta só com as linhas numeradas
   e **apagava o aviso "… continua; use offset=N"** — o corte chegava cego;
3. nada dizia ao modelo quais símbolos existem depois do corte, então ele
   pedia outra janela em vez de usar `read_symbol`.
"""

from __future__ import annotations

import json

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.config import Config
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import MAX_RESULT_CHARS, Workspace

GRANDE = "".join(
    f"def funcao_{numero:03d}(valor):\n    return valor + {numero}\n\n"
    for numero in range(900)
)


def _toolbox(tmp_path, *, max_result_chars=None):
    workspace = (
        Workspace(tmp_path)
        if max_result_chars is None
        else Workspace(tmp_path, max_result_chars=max_result_chars)
    )
    shell = Shell(workspace, authorize=lambda command, dangerous: False)
    return ToolBox(workspace, shell, symbol_index=ProjectIndex(tmp_path))


def test_teto_de_resultado_cabe_um_arquivo_de_400_linhas(tmp_path):
    config = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x"},
    )

    assert config.max_tool_chars == 16_000
    assert MAX_RESULT_CHARS == 16_000

    corpo = "".join(
        f"def funcao_{numero:03d}(valor):\n    return valor + {numero}\n\n"
        for numero in range(140)
    )
    (tmp_path / "modulo.py").write_text(corpo, encoding="utf-8")

    saida = _toolbox(tmp_path).execute("read_file", {"path": "modulo.py"})

    # o arquivo inteiro volta numa leitura só, sem corte
    assert "… continua" not in saida
    assert saida == corpo

def test_leitura_truncada_preserva_o_aviso_de_continuacao(tmp_path):
    (tmp_path / "modulo.py").write_text(GRANDE, encoding="utf-8")

    saida = _toolbox(tmp_path).execute("read_file", {"path": "modulo.py"})

    assert "[modulo.py: linhas 1-" in saida
    assert "… continua; use offset=" in saida
    assert "linhas restantes" in saida

def test_leitura_truncada_de_python_traz_mapa_do_que_falta(tmp_path):
    (tmp_path / "modulo.py").write_text(GRANDE, encoding="utf-8")

    saida = _toolbox(tmp_path).execute("read_file", {"path": "modulo.py"})
    corte = saida.split("… continua; use offset=")[1]
    proxima = int(corte.split()[0])

    mapa = saida.split("A PARTIR DA LINHA")[1]

    assert mapa.startswith(f" {proxima} ")
    assert "read_symbol(name)" in mapa

    # o 1º símbolo listado é o primeiro que começa depois do corte
    linhas = GRANDE.splitlines()
    primeiro = next(
        numero
        for numero in range(proxima, len(linhas) + 1)
        if linhas[numero - 1].startswith("def funcao_")
    )
    nome = linhas[primeiro - 1].split("(")[0].removeprefix("def ")

    assert f"- {nome}  linhas {primeiro}-" in mapa
    assert "search_symbols(pattern)" in mapa  # sobrou símbolo fora da lista

def test_arquivo_nao_python_nao_ganha_mapa(tmp_path):
    (tmp_path / "dados.txt").write_text(
        "\n".join(f"linha {numero}" for numero in range(4000)), encoding="utf-8"
    )

    saida = _toolbox(tmp_path).execute("read_file", {"path": "dados.txt"})

    assert "… continua; use offset=" in saida  # aviso continua lá
    assert "read_symbol" not in saida          # e nada de mapa de símbolos

def test_agente_ve_o_aviso_e_o_mapa_no_resultado_da_leitura(tmp_path):
    (tmp_path / "modulo.py").write_text(GRANDE, encoding="utf-8")

    class LLM:
        def __init__(self):
            self.vezes = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.vezes += 1
            if self.vezes == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "leitura",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "modulo.py"}),
                        },
                    }],
                }
            return {"role": "assistant", "content": "ok"}

    vistas: list[str] = []
    caixa = _toolbox(tmp_path)
    Agent(
        LLM(),
        caixa,
        build_system_prompt(tmp_path),
        stagnation_limit=5,
        on_tool_result=lambda name, text: vistas.append(text),
    ).run("leia modulo.py", prepare_context=False)

    assert "[modulo.py: linhas 1-" in vistas[0]
    assert "… continua; use offset=" in vistas[0]
    assert "A PARTIR DA LINHA" in vistas[0]
    assert "read_symbol(name)" in vistas[0]

def test_arquivo_inteiro_lido_uma_vez_nao_obriga_releitura(tmp_path):
    corpo = "".join(
        f"def funcao_{numero:03d}(valor):\n    return valor + {numero}\n\n"
        for numero in range(140)
    )
    (tmp_path / "modulo.py").write_text(corpo, encoding="utf-8")
    (tmp_path / "outro.py").write_text("def outra():\n    return 1\n", encoding="utf-8")

    class LLM:
        def __init__(self):
            self.vezes = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.vezes += 1
            if self.vezes <= 2:
                alvo = "modulo.py" if self.vezes == 1 else "outro.py"
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"l{self.vezes}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": alvo}),
                        },
                    }],
                }
            return {"role": "assistant", "content": "ok"}

    caixa = _toolbox(tmp_path)
    result = Agent(
        LLM(), caixa, build_system_prompt(tmp_path), stagnation_limit=5
    ).run("leia modulo.py e outro.py", prepare_context=False)

    # uma leitura por arquivo: nada de voltar no mesmo arquivo em faixas
    assert result.metrics["tool_executions"] == 2
    assert result.metrics["read_lines_unique"] == result.metrics["read_lines_requested"]
