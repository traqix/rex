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

    A 1ª leitura já é ANTECIPADA: o harness entrega a maior faixa contígua que
    cabe no orçamento (aqui, o arquivo inteiro) em vez das 70 linhas pedidas, e
    as janelas seguintes passam a ser barradas como já entregues — o modelo não
    fica pedindo a mesma janela a cada volta.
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

    # só a 1ª leitura rodou; o resto virou bloqueio (4 faixas) + repetição (1)
    assert result.metrics["tool_executions"] == 1
    assert result.metrics["tool_repeats_blocked"] == 5
    assert vistas[1].startswith("LEITURA BLOQUEADA:")
    assert vistas[5].startswith("Você já chamou")

    # a antecipação: o arquivo inteiro numa leitura só, com a nota
    assert "1: valor_000" in vistas[0]
    assert "280: valor_279" in vistas[0]
    assert "[harness] pedido original: offset=1, limit=70" in vistas[0]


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

def test_pino_vai_para_o_arquivo_com_mais_cobertura_e_nao_para_o_mais_recente(tmp_path):
    """Log real: o arquivo estudado perdeu TODOS os pinos para os mais recentes.

    `_pinned_tool_results` preenchia os `TOOL_PIN_FILES` slots de trás para
    frente: bastava abrir 3 outros arquivos (testes, uma cópia, um vizinho) para
    `astplan.py` — o arquivo em estudo, lido em 7 janelas — virar stub inteiro,
    a cobertura cair e a releitura da mesma faixa ser liberada. Agora o pino vai
    para quem tem mais linhas entregues no turno.

    O teste monta as mensagens direto (a política de pinos não depende do laço).
    """
    agent, _ = _agent(tmp_path, [])

    def bloco(nome: str, inicio: int, fim: int, total: int) -> str:
        linhas = [f"{numero}: valor_{numero:03d} = 0000000" for numero in range(inicio, fim + 1)]
        return f"[{nome}: linhas {inicio}-{fim} de {total}]\n" + "\n".join(linhas)

    leituras = [("estudo.py", offset, 60) for offset in (1, 61, 121)]
    leituras += [(f"a{indice}.py", 1, 80) for indice in range(TOOL_PIN_FILES)]
    posicoes: dict[str, list[int]] = {}

    for posicao, (nome, inicio, tamanho) in enumerate(leituras):
        ident = f"c{posicao}"
        argumentos = {"path": nome, "offset": inicio, "limit": tamanho}
        agent._call_arguments[ident] = ("read_file", argumentos)
        agent._tool_names[ident] = "read_file"
        agent.messages.append({
            "role": "tool",
            "tool_call_id": ident,
            "content": bloco(nome, inicio, inicio + tamanho - 1, 300),
        })
        posicoes.setdefault(nome, []).append(len(agent.messages) - 1)

    pinados = agent._pinned_tool_results()

    # o arquivo em estudo (180 linhas entregues em 3 janelas) fica retido...
    assert all(indice in pinados for indice in posicoes["estudo.py"])
    # ...e quem sobra fora é o primeiro dos arquivos abertos depois (mesmo peso
    # de cobertura entre eles, o mais antigo perde)
    assert not any(indice in pinados for indice in posicoes["a0.py"])
    assert any(
        indice in pinados for indice in posicoes[f"a{TOOL_PIN_FILES - 1}.py"]
    )


# ----------------------------------------------------------------------
# Sobreposição informada
# ----------------------------------------------------------------------

def test_revivencia_repetida_do_cache_vira_aviso_e_nao_ping_pong(tmp_path):
    """Log real: 22 revivências em 66 execuções — o mesmo texto voltando ao
    prompt a cada volta, cada uma custando uma ida ao LLM.

    Uma revivência é útil (o resultado saiu da janela). A segunda, do mesmo
    trecho, é laço: vira `Você já releu …` e conta como repetição barrada.
    """
    for nome in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / nome).write_text(nome[0] * 1300, encoding="utf-8")

    respostas = [
        _chamada("a.txt", "c1"),
        _chamada("b.txt", "c2"),
        _chamada("a.txt", "c3"),   # 1ª revivência: vem do cache
        _chamada("c.txt", "c4"),
        _chamada("a.txt", "c5"),   # 2ª: laço
        _chamada("a.txt", "c6"),
        {"role": "assistant", "content": "fim"},
    ]
    vistas: list[str] = []
    agent, llm = _agent(
        tmp_path,
        respostas,
        tool_keep_full=1,
        context_budget=1_000,
        on_tool_result=lambda nome, texto: vistas.append(texto),
    )

    result = agent.run("leia")

    assert result.metrics["tool_cache_hits"] == 1
    assert result.metrics["tool_repeats_blocked"] == 2
    assert vistas[2].startswith("a" * 10)          # a revivência legítima veio
    assert vistas[4].startswith("Você já releu")
    assert vistas[5].startswith("Você já releu")


def test_leitura_ja_materializada_nao_e_revivida_do_cache(tmp_path):
    """Arquivo inteiro no prompt de sistema: repetir não restaura do cache."""
    (tmp_path / "a.txt").write_text("a" * 1300, encoding="utf-8")
    (tmp_path / "b.txt").write_text("b" * 1300, encoding="utf-8")

    respostas = [
        _chamada("a.txt", "c1"),
        _chamada("b.txt", "c2"),
        _chamada("a.txt", "c3"),
        {"role": "assistant", "content": "fim"},
    ]
    vistas: list[str] = []
    agent, llm = _agent(
        tmp_path,
        respostas,
        tool_keep_full=1,
        context_budget=1_000,
        on_tool_result=lambda nome, texto: vistas.append(texto),
    )
    agent._materialized_files = {
        agent._coverage_path("a.txt"): agent.toolbox.workspace.file_version("a.txt")
    }

    result = agent.run("leia")

    assert result.metrics["tool_cache_hits"] == 0
    assert vistas[2].startswith("Você já chamou")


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
