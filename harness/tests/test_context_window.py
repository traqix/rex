"""Janela de contexto do turno: retenção por arquivo e sobreposição informada.

O log de um turno real mostrou o ciclo: o modelo lia um arquivo grande por
faixas, a compactação expulsava o que ele tinha acabado de ler e ele pedia o
mesmo arquivo de novo — cada releitura custa uma volta inteira ao LLM. Aqui
ficam as duas correções:

- retenção por arquivo: o resultado MAIS RECENTE de cada arquivo lido fica
  inteiro mesmo fora da janela (só quando é leitura substancial, e soltado se
  o orçamento de contexto não couber);
- leitura parcialmente sobreposta diz QUAIS faixas já foram entregues, para o
  modelo não pedir de novo para "reconstruir" o arquivo.
"""

from __future__ import annotations

import json

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.agent.constants import TOOL_PIN_FILES, TOOL_PIN_MIN_CHARS
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace


class _LLM:
    """Devolve as respostas roteirizadas e guarda o contexto de cada chamada."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.calls = []

    def complete(self, messages, tools, max_tokens=8000):
        self.calls.append([dict(message) for message in messages])
        return self.respostas.pop(0)


def _chamada(path, ident, *, offset=None, limit=None):
    argumentos = {"path": path}
    if offset is not None:
        argumentos["offset"] = offset
    if limit is not None:
        argumentos["limit"] = limit

    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": ident,
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps(argumentos)},
        }],
    }


def _agent(tmp_path, respostas, **kwargs):
    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = _LLM(respostas)
    return Agent(llm, caixa, build_system_prompt(tmp_path), **kwargs), llm


def _textos(llm, indice=-1):
    return [
        message["content"]
        for message in llm.calls[indice]
        if message.get("role") == "tool"
    ]


def _arquivo_grande(tmp_path, nome):
    conteudo = f"# {nome}\n" + "".join(
        f"linha_{numero} = 'valor {numero}'\n" for numero in range(80)
    )
    (tmp_path / nome).write_text(conteudo, encoding="utf-8")
    return len(conteudo) > TOOL_PIN_MIN_CHARS


# ----------------------------------------------------------------------
# Retenção por arquivo
# ----------------------------------------------------------------------

def test_leitura_grande_de_cada_arquivo_fica_inteira_fora_da_janela(tmp_path):
    quantos = TOOL_PIN_FILES + 1
    for indice in range(quantos):
        assert _arquivo_grande(tmp_path, f"g{indice}.py")

    respostas = [
        _chamada(f"g{indice}.py", f"c{indice}") for indice in range(quantos)
    ]
    respostas.append({"role": "assistant", "content": "li tudo"})

    agent, llm = _agent(tmp_path, respostas, tool_keep_full=1)
    agent.run("leia os arquivos")

    tools = _textos(llm)
    inteiros = [
        texto for texto in tools if not texto.startswith("[resultado antigo")
    ]

    # a janela era 1; a retenção por arquivo segura um resultado por arquivo,
    # até `TOOL_PIN_FILES` arquivos — o mais antigo (mesmo peso de cobertura)
    # fica de fora
    assert len(inteiros) == TOOL_PIN_FILES
    assert tools[0].startswith("[resultado antigo de read_file omitido")
    assert all(texto.startswith("# g") for texto in inteiros)


def test_resultado_pequeno_continua_indo_para_stub(tmp_path):
    for indice in range(4):
        (tmp_path / f"p{indice}.txt").write_text(f"conteudo-{indice}", encoding="utf-8")

    respostas = [
        _chamada(f"p{indice}.txt", f"c{indice}") for indice in range(4)
    ]
    respostas.append({"role": "assistant", "content": "li"})

    agent, llm = _agent(tmp_path, respostas, tool_keep_full=1)
    agent.run("leia os quatro")

    tools = _textos(llm)

    # nada de pin para resultado pequeno: só o último fica inteiro
    assert tools[-1] == "conteudo-3"
    for antigo in tools[:-1]:
        assert antigo.startswith("[resultado antigo de read_file omitido")


def test_orcamento_apertado_solta_os_pins_de_leitura(tmp_path):
    for indice in range(4):
        assert _arquivo_grande(tmp_path, f"b{indice}.py")

    respostas = [
        _chamada(f"b{indice}.py", f"c{indice}") for indice in range(4)
    ]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = _agent(
        tmp_path, respostas, tool_keep_full=4, context_budget=1_000
    )
    agent.run("leia os quatro")

    tools = _textos(llm)

    # o orçamento manda mais que a retenção: só o último resultado fica inteiro
    assert tools[-1].startswith("# b3.py")
    for antigo in tools[:-1]:
        assert antigo.startswith("[resultado antigo de read_file omitido")


def test_faixas_do_mesmo_arquivo_ficam_retidas_e_a_releitura_e_barrada(tmp_path):
    """Caso do log real: o arquivo é lido em faixas e o modelo volta na 1ª.

    Duas voltas depois de começar a ler o mesmo arquivo, o harness lê o arquivo
    inteiro (bloco `ARQUIVO EM ESTUDO`, em `messages[0]`, que a compactação não
    apaga) e o resto das faixas passa a ser barrado como já entregue — o modelo
    não fica pedindo a mesma janela a cada volta.
    """
    (tmp_path / "grande.py").write_text(
        "".join(f"valor_{numero:03d} = {numero:07d}\n" for numero in range(280)),
        encoding="utf-8",
    )

    respostas = [
        _chamada("grande.py", "c1", offset=1, limit=70),
        _chamada("grande.py", "c2", offset=71, limit=70),
        _chamada("grande.py", "c3", offset=141, limit=70),
        _chamada("grande.py", "c4", offset=211, limit=70),
        _chamada("grande.py", "c5", offset=1, limit=40),   # faixa já entregue
        _chamada("grande.py", "c6", offset=1, limit=70),   # repetição exata
        {"role": "assistant", "content": "ja tenho o arquivo"},
    ]

    vistas: list[str] = []
    agent, llm = _agent(
        tmp_path,
        respostas,
        tool_keep_full=1,
        on_tool_result=lambda name, text: vistas.append(text),
    )
    result = agent.run("leia o arquivo em faixas")

    # só as 2 primeiras faixas foram executadas: depois delas o arquivo inteiro
    # entrou no prompt de sistema
    assert result.metrics["tool_executions"] == 2
    assert result.metrics["file_materialized"] == 1
    assert result.metrics["file_materialized_chars"] > 0
    assert result.metrics["tool_repeats_blocked"] == 4
    assert vistas[2].startswith("LEITURA BLOQUEADA:")
    assert vistas[5].startswith("Você já chamou")

    # o bloco com o arquivo inteiro está no prompt de sistema
    sistema = llm.calls[-1][0]["content"]
    assert "== ARQUIVO EM ESTUDO (grande.py, 280 linhas)" in sistema
    assert "1: valor_000" in sistema
    assert "280: valor_279" in sistema


def test_pin_evita_reentrega_do_arquivo_que_acabou_de_ser_lido(tmp_path):
    for indice in range(4):
        assert _arquivo_grande(tmp_path, f"h{indice}.py")

    respostas = [
        _chamada(f"h{indice}.py", f"c{indice}") for indice in range(4)
    ]
    # h1 é um dos arquivos retidos (os 3 mais recentes); sem a retenção ele já
    # teria virado stub e a releitura viria do cache
    respostas.append(_chamada("h1.py", "c_volta"))
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = _agent(tmp_path, respostas, tool_keep_full=1)
    result = agent.run("leia os quatro e volte ao segundo")

    # com o resultado ainda inteiro no contexto, repetir é avisado na hora —
    # não precisa restaurar do cache (nem gastar volta reexecutando)
    assert result.metrics["tool_repeats_blocked"] == 1
    assert result.metrics["tool_cache_hits"] == 0

    ultima = _textos(llm)[-1]
    assert ultima.startswith("Você já chamou")


# ----------------------------------------------------------------------
# Sobreposição informada
# ----------------------------------------------------------------------

def test_pino_fica_com_o_arquivo_em_estudo_e_nao_com_os_ultimos_lidos(tmp_path):
    """Log real: o arquivo estudado perdeu TODOS os pinos para os mais recentes.

    `_pinned_tool_results` preenchia os `TOOL_PIN_FILES` slots de trás para
    frente: bastava abrir 3 outros arquivos (testes, uma cópia, um vizinho) para
    `astplan.py` — o arquivo em estudo, lido em 7 janelas — virar stub inteiro,
    a cobertura cair e a releitura da mesma faixa ser liberada. Agora o pino vai
    para quem tem mais linhas entregues no turno.
    """
    (tmp_path / "estudo.txt").write_text(
        "".join(f"valor_{numero:03d} = {numero:07d}\n" for numero in range(300)),
        encoding="utf-8",
    )

    for indice in range(TOOL_PIN_FILES):
        (tmp_path / f"a{indice}.txt").write_text(
            "".join(
                f"outro_{indice}_{numero:03d} = {numero:07d}\n"
                for numero in range(80)
            ),
            encoding="utf-8",
        )

    respostas = [
        _chamada("estudo.txt", "e1", offset=1, limit=50),
        _chamada("estudo.txt", "e2", offset=51, limit=50),
        _chamada("estudo.txt", "e3", offset=101, limit=50),
    ]
    respostas += [_chamada(f"a{indice}.txt", f"a{indice}") for indice in range(TOOL_PIN_FILES)]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = _agent(tmp_path, respostas, tool_keep_full=1)
    agent.run("estude o primeiro arquivo e depois olhe os outros")

    tools = _textos(llm)
    estudo = [texto for texto in tools if "valor_" in texto]
    stubs = [texto for texto in tools if texto.startswith("[resultado antigo")]

    # as 3 janelas do arquivo em estudo continuam inteiras...
    assert len(estudo) == 3
    # ...e quem ficou fora da retenção foi o primeiro dos arquivos abertos
    # depois (mesmo peso de cobertura entre eles, o mais antigo perde)
    assert len(stubs) == 1
    assert not any(texto.startswith("outro_0_") for texto in tools)
    assert any(texto.startswith("outro_1_") for texto in tools)


# ----------------------------------------------------------------------
# Sobreposição informada
# ----------------------------------------------------------------------

def test_sobreposicao_parcial_diz_quais_faixas_ja_foram_entregues(tmp_path):
    (tmp_path / "linhas.py").write_text(
        "".join(f"valor_{numero} = {numero}\n" for numero in range(1, 21)),
        encoding="utf-8",
    )

    respostas = [
        _chamada("linhas.py", "c1", offset=1, limit=10),
        _chamada("linhas.py", "c2", offset=5, limit=11),
        {"role": "assistant", "content": "ok"},
    ]

    agent, llm = _agent(tmp_path, respostas, tool_keep_full=8, context_budget=100_000)
    agent.run("leia duas faixas sobrepostas")

    parcial = _textos(llm)[-1]

    assert (
        "Linhas já entregues anteriormente foram omitidas (6 linhas — faixas 5-10)"
        in parcial
    )
    assert "[linhas.py: linhas 11-15 de 20]" in parcial
    assert "5: valor_5" not in parcial

def test_faixas_omitidas_aparecem_compactas_mesmo_com_buracos(tmp_path):
    (tmp_path / "buracos.py").write_text(
        "".join(f"valor_{numero} = {numero}\n" for numero in range(1, 21)),
        encoding="utf-8",
    )

    from mini_harness.agent import Agent

    assert Agent._spans([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10"
    assert Agent._spans([4]) == "4"
    assert Agent._spans([]) == ""
