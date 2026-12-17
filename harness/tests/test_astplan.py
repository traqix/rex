"""Testes do plano estrutural (AST) que entra antes da 1ª volta ao modelo.

Cobre as três correções do diagnóstico:
1. busca por AST deixa de ser opcional (o harness consulta o índice quando o
   contexto lexical sai com 0 símbolos);
2. as faixas entregues pelo plano entram na cobertura de leitura, então pedir
   de novo o mesmo trecho é barrado antes de gastar uma volta;
3. a cobertura não sobrevive à compactação do contexto.
"""

from __future__ import annotations

import json

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.agent.context import drop_evicted
from mini_harness.astplan import looks_like_code_inspection, plan_inspection
from mini_harness.readplan import (
    coverage_key,
    plan_named_files,
    prefetch_reads,
    totals_from_text,
)
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace


def _project(root):
    (root / "pkg").mkdir()
    (root / "pkg" / "service.py").write_text(
        "def process_request(value):\n"
        "    sem_novidade = bool(value)\n"
        "    def validate_nested():\n"
        "        return sem_novidade\n"
        "    return validate_nested()\n",
        encoding="utf-8",
    )


def _index(root):
    index = ProjectIndex(root)
    index.refresh()
    return index


# ----------------------------------------------------------------------
# Detecção
# ----------------------------------------------------------------------

def test_detecta_pedido_de_inspecao_e_ignora_conversa_solta():
    assert looks_like_code_inspection(
        "como funciona o mecanismo de busca por AST?"
    )
    assert looks_like_code_inspection("explique process_request em pkg/service.py")
    assert looks_like_code_inspection("onde fica validate_nested?")

    assert not looks_like_code_inspection("oi, pode me ajudar?")
    assert not looks_like_code_inspection("escreva um poema sobre o mar")
    assert not looks_like_code_inspection("")
    assert not looks_like_code_inspection(None)


def test_gatilho_cobre_pergunta_sobre_codigo_sem_o_verbo_explicar():
    """O pedido real chega em forma de pergunta, sem "explique/analise".

    Era o buraco do gatilho: "como o harness expõe TOOL_SPECS?" e "quem chama
    build_context?" não disparavam, então o plano AST nunca era anexado nesses
    turnos (o modelo lia arquivos inteiros em vez de usar o índice).
    """
    disparam = [
        "como o harness expoe TOOL_SPECS e monta o CONTEXTO local?",
        "verifique se o plano de inspecao esta sendo usado",
        "o plano AST esta sendo usado pelo harness?",
        "por que o agente le o mesmo arquivo 40 vezes?",
        "onde fica self._handlers e como o execute despacha?",
        "quem chama build_context?",
        "qual funcao usa TOOL_SPECS?",
        "o que faz o _shrink_repeat?",
    ]

    for frase in disparam:
        assert looks_like_code_inspection(frase), frase

    nao_disparam = [
        "oi, pode me ajudar?",
        "organize meus arquivos de foto por data",
        "nesse README.md explica como instalar?",
        "qual a melhor pizza da cidade?",
        "revise meu texto",
    ]

    for frase in nao_disparam:
        assert not looks_like_code_inspection(frase), frase


def test_agente_anexa_o_plano_para_pergunta_em_vez_de_verbo(tmp_path):
    _project(tmp_path)
    prompts: list[str] = []

    class PerguntaLLM:
        def complete(self, messages, tools, max_tokens=8000):
            prompts.append(messages[0]["content"])
            return {"role": "assistant", "content": "entendido"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        PerguntaLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run("por que o agente le o mesmo arquivo 40 vezes?")

    assert result.metrics["inspection_plan"] == 1
    assert "PLANO ESTRUTURAL" in prompts[0]
    assert "process_request" in prompts[0]



# ----------------------------------------------------------------------
# Plano
# ----------------------------------------------------------------------

def test_plano_detalha_simbolo_com_a_aninhada_e_as_faixas(tmp_path):
    _project(tmp_path)

    plan = plan_inspection(_index(tmp_path), "explique process_request em pkg/service.py")

    assert plan.matched is True
    assert "process_request" in plan.text
    assert "validate_nested" in plan.text  # aninhada via AST
    assert "--- pkg/service.py:1-5 ---" in plan.text
    assert ("pkg/service.py", 1, 5) in plan.ranges
    assert plan.files == ("pkg/service.py",)
    assert plan.chars == len(plan.text)


def test_plano_sem_casamento_lexical_lista_os_simbolos_do_indice(tmp_path):
    _project(tmp_path)

    plan = plan_inspection(_index(tmp_path), "como funciona o mecanismo de indexação?")

    assert plan.matched is False
    assert plan.ranges == ()  # listagem não entrega linhas de código
    assert "process_request" in plan.text
    assert "validate_nested" in plan.text
    assert "pkg/service.py" in plan.files
    assert "sem casamento lexical" in plan.text



def test_plano_respeita_o_orcamento_de_caracteres(tmp_path):
    _project(tmp_path)

    plan = plan_inspection(
        _index(tmp_path), "explique process_request em pkg/service.py", max_chars=900
    )

    assert plan.chars <= 900
    assert "cortado pelo orçamento" in plan.text or plan.chars <= 900


def test_plano_vazio_sem_arquivos_python(tmp_path):
    plan = plan_inspection(_index(tmp_path), "explique o mecanismo")

    assert plan.text == ""
    assert plan.symbols == ()
    assert prefetch_reads(plan, {}) == []


# ----------------------------------------------------------------------
# Cobertura
# ----------------------------------------------------------------------

def test_prefetch_nao_devolve_faixa_que_ja_esta_na_cobertura(tmp_path):
    _project(tmp_path)
    plan = plan_inspection(_index(tmp_path), "explique process_request em pkg/service.py")
    coverage: dict[str, list[tuple[int, int]]] = {}

    pendentes = prefetch_reads(plan, coverage)

    assert len(pendentes) == len(plan.ranges) >= 1
    for item in pendentes:
        coverage.setdefault(coverage_key(str(item["path"])), []).append(
            (int(item["start"]), int(item["end"]))
        )

    assert prefetch_reads(plan, coverage) == []


def test_drop_evicted_racha_a_faixa_e_remove_quando_cobre_tudo():
    coverage = {"pkg/service.py": [(1, 10)]}

    assert drop_evicted(coverage, "pkg/service.py", 3, 5) is True
    assert coverage["pkg/service.py"] == [(1, 2), (6, 10)]

    # mesma normalização de chave usada pela cobertura do agente
    assert drop_evicted(coverage, "PKG\\Service.py", 1, 10) is True
    assert "pkg/service.py" not in coverage

    assert drop_evicted(coverage, "pkg/service.py", 1, 2) is False


# ----------------------------------------------------------------------
# Integração com o turno
# ----------------------------------------------------------------------

def test_agente_anexa_o_plano_quando_o_contexto_lexical_vem_vazio(tmp_path):
    _project(tmp_path)
    prompts: list[str] = []

    class PlanLLM:
        def complete(self, messages, tools, max_tokens=8000):
            prompts.append(messages[0]["content"])
            return {"role": "assistant", "content": "entendido"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        PlanLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run("como funciona o mecanismo de indexação?")

    assert result.metrics["inspection_plan"] == 1
    assert result.metrics["context_symbols"] == result.metrics["inspection_plan_symbols"]
    assert result.metrics["inspection_plan_symbols"] >= 1
    assert result.metrics["context_chars"] > 0
    assert result.turns == 1
    assert "PLANO ESTRUTURAL" in prompts[0]
    assert "process_request" in prompts[0]


def test_agente_nao_duplica_plano_quando_o_contexto_lexical_achou_alvo(tmp_path):
    _project(tmp_path)

    class OkLLM:
        def complete(self, messages, tools, max_tokens=8000):
            return {"role": "assistant", "content": "ok"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        OkLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run("explique process_request em pkg/service.py")

    assert result.metrics["context_symbols"] >= 1
    assert result.metrics["inspection_plan"] == 0

    # O arquivo citado entra inteiro pelo bloco de arquivos (ler pelo harness,
    # não pela LLM) e o plano AST não repete os mesmos símbolos.
    assert result.metrics["file_plan"] == 1
    assert result.metrics["file_plan_files"] == 1
    assert result.metrics["file_plan_ranges"] >= 1


# ----------------------------------------------------------------------
# Aquisição pelo harness: arquivo citado no pedido
# ----------------------------------------------------------------------

def test_arquivo_citado_entra_no_prompt_sem_o_modelo_ler(tmp_path):
    _project(tmp_path)
    prompts: list[str] = []

    class NaoLeLLM:
        def complete(self, messages, tools, max_tokens=8000):
            prompts.append(messages[0]["content"])
            return {"role": "assistant", "content": "ok"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        NaoLeLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run("o que faz pkg/service.py?")

    assert result.metrics["file_plan"] == 1
    assert result.metrics["file_plan_chars"] > 0
    assert "ARQUIVO(S) CITADO(S) NO PEDIDO" in prompts[0]
    assert "[pkg/service.py: linhas 1-5 de 5]" in prompts[0]
    assert "1: def process_request(value):" in prompts[0]
    assert result.metrics["tool_executions"] == 0


def test_leitura_do_arquivo_citado_e_barrada_depois_do_plano(tmp_path):
    _project(tmp_path)

    class LeArquivoCitadoLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "read-citado",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "pkg/service.py"}),
                        },
                    }],
                }
            return {"role": "assistant", "content": "já está no contexto"}

    observed: list[str] = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        LeArquivoCitadoLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
        on_tool_result=lambda name, text: observed.append(text),
    ).run("revise pkg/service.py")

    assert result.metrics["file_plan"] == 1
    assert observed[0].startswith("LEITURA BLOQUEADA:")
    assert result.metrics["tool_executions"] == 0
    assert result.metrics["tool_repeats_blocked"] == 1


def test_arquivo_citado_cortado_pelo_orcamento_registra_so_o_entregue(tmp_path):
    (tmp_path / "grande.py").write_text(
        "\n".join(f"valor_{numero} = {numero}" for numero in range(1, 201)) + "\n",
        encoding="utf-8",
    )
    workspace = Workspace(tmp_path)

    plano = plan_named_files(workspace, None, "veja grande.py", max_chars=1_200)

    assert plano.files == ("grande.py",)
    (caminho, inicio, fim) = plano.ranges[0]
    assert caminho == "grande.py" and inicio == 1 and fim < 200
    assert f"linhas 1-{fim} de 200" in plano.text
    assert "continua; use offset=" in plano.text
    assert totals_from_text(plano.text) == {"grande.py": 200}


# ----------------------------------------------------------------------
# Plano AST: roda mesmo com contexto lexical e não repete o que já entrou
# ----------------------------------------------------------------------

def test_plano_ast_pula_o_que_ja_esta_no_prompt(tmp_path):
    _project(tmp_path)
    indice = _index(tmp_path)
    consulta = "explique process_request em pkg/service.py"

    completo = plan_inspection(indice, consulta)
    assert completo.symbols

    novo = plan_inspection(indice, consulta, skip=completo.symbols)

    # nada novo para dizer: volta vazio em vez de repetir o código ou cair na
    # listagem genérica do índice (que gastaria tokens sem informação nova)
    assert novo.text == ""
    assert novo.symbols == ()
    assert novo.ranges == ()


def test_plano_ast_mantem_os_simbolos_que_faltam(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "service.py").write_text(
        "def process_request(value):\n    return value\n", encoding="utf-8"
    )
    (tmp_path / "pkg" / "fila.py").write_text(
        "def enfileirar(item):\n    return item\n", encoding="utf-8"
    )
    indice = _index(tmp_path)

    plano = plan_inspection(
        indice,
        "explique process_request e enfileirar",
        skip=["process_request"],
    )

    assert "process_request" not in plano.symbols
    assert any("enfileirar" in nome for nome in plano.symbols)
    assert "enfileirar" in plano.text


def test_leitura_da_faixa_que_o_plano_ja_entregou_e_barrada(tmp_path):
    _project(tmp_path)

    class ReadPlanRangeLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "read-plan-range",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": "pkg/service.py", "offset": 1, "limit": 5
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "já tenho o contexto"}

    observed: list[str] = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        ReadPlanRangeLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
        on_tool_result=lambda name, text: observed.append(text),
    ).run("explique o arquivo service")

    assert result.metrics["inspection_plan_ranges"] >= 1
    assert observed[0].startswith("LEITURA BLOQUEADA:")
    assert result.metrics["tool_executions"] == 0
    assert result.metrics["tool_repeats_blocked"] == 1


def test_cobertura_de_leitura_nao_sobrevive_a_compactacao(tmp_path):
    (tmp_path / "modulo.py").write_text(
        "\n".join(f"linha_{numero} = {numero}" for numero in range(1, 13)) + "\n",
        encoding="utf-8",
    )
    alvos = [(offset, 1) for offset in range(2, 11)] + [(2, 2)]

    class ManyReadsLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls > len(alvos):
                return {"role": "assistant", "content": "fim"}
            offset, limit = alvos[self.calls - 1]
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"read-{self.calls}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({
                            "path": "modulo.py", "offset": offset, "limit": limit
                        }),
                    },
                }],
            }

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        ManyReadsLLM(), toolbox, build_system_prompt(tmp_path), stagnation_limit=5
    ).run("leia as linhas do módulo")

    # a releitura do trecho que a compactação tirou do contexto continua
    # LIBERADA (quem decide o que está visível é `_visible_read_state`, lido das
    # mensagens vivas) — mas as MÉTRICAS contam o fato como ele é: as mesmas
    # linhas foram entregues outra vez neste turno. Antes o histórico era rolado
    # para trás junto com a compactação, e um arquivo de 12 linhas reportava 11
    # "linhas novas" em 10 releituras — o loop de releitura ficava invisível no
    # log e nos indicadores.
    assert result.metrics["tool_executions"] == len(alvos)
    assert result.metrics["read_lines_requested"] == 11
    assert result.metrics["read_lines_unique"] == 9
    assert result.metrics["read_lines_overlap"] == 2
