"""Test cases split from test_mini_harness.py; implementations remain in the support module."""

from ._test_mini_harness_support import *


def test_releitura_em_circulo_nao_vira_turno_infinito(tmp_path):
    """Regressão do log `arquivo_saida.txt`: 37 iterações relendo os mesmos
    arquivos (agent.py 10x, workspace.py 7x), nada escrito e o turno morto
    com "Turno cancelado.".

    Causa: com a janela curta de contexto, o resultado lido já tinha virado
    stub quando o modelo o pedia de novo — e "revivência" pulava a trava de
    repetição (`seen_calls`), então reler era sempre permitido.
    """
    from collections import Counter

    from mini_harness.agent import STOP_STAGNATED

    nomes = [f"f{indice}.txt" for indice in range(6)]

    for nome in nomes:
        (tmp_path / nome).write_text(f"conteudo de {nome}\n" * 20, encoding="utf-8")

    class LLMCircular:
        """LLM que só sabe reler os mesmos arquivos, em círculo, para sempre."""

        def __init__(self) -> None:
            self.n = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.n += 1
            alvo = nomes[(self.n - 1) % len(nomes)]

            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [tool_call(f"c{self.n}", "read_file", {"path": alvo})],
            }

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))

    # `on_tool_call` só dispara quando a ferramenta roda DE FATO (revivência
    # pelo cache não conta): é a medida de "quantas vezes leu o disco".
    execucoes: list[str] = []
    agent = Agent(
        LLMCircular(),
        caixa,
        build_system_prompt(tmp_path),
        on_tool_call=lambda nome, args: execucoes.append(str(args.get("path"))),
    )

    resultado = agent.run("leia tudo e diga qual é o erro")

    # 1) o turno fecha com uma explicação (parada macia), não em círculo
    assert resultado.stopped_reason == STOP_STAGNATED
    assert "não trouxeram dados novos" in resultado.final_message

    # 2) nada de reler o mesmo arquivo do disco várias vezes
    por_arquivo = Counter(execucoes)
    assert por_arquivo, "nenhuma leitura foi executada"
    assert max(por_arquivo.values()) == 1
    assert set(por_arquivo) == set(nomes)

    # 3) e o número de voltas é finito e pequeno (antes: rodava até ser morto)
    assert resultado.turns < 40

def test_extract_usage_le_cached_tokens():
    from mini_harness.llm import extract_usage

    em_detalhes = {
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 60},
        }
    }
    no_topo = {"usage": {"prompt_tokens": 10, "total_tokens": 10, "cached_tokens": 4}}

    assert extract_usage(em_detalhes)["cached_tokens"] == 60
    assert extract_usage(no_topo)["cached_tokens"] == 4
    assert "cached_tokens" not in extract_usage({"usage": {"prompt_tokens": 1}})

def test_slide_in_blocks_corta_em_blocos_e_respeita_o_limite_pequeno():
    from mini_harness.history import slide_in_blocks

    itens = list(range(25))

    # bloco de 10: tira 10 de uma vez quando o excesso cabe no bloco
    assert slide_in_blocks(itens, 10) == list(range(10, 25))
    # excesso menor que o bloco: não corta (prefixo estável)
    assert slide_in_blocks(itens[:15], 10) == list(range(0, 15))
    # limite menor que o bloco: bloco encolhe para o limite (fica entre
    # `limit` e `limit + bloco - 1`)
    assert slide_in_blocks(itens[:5], 2) == [2, 3, 4]
    assert slide_in_blocks(itens[:5], 1) == [4]
    assert slide_in_blocks(itens, 0) == itens

def test_resultado_identico_nao_conta_como_informacao_nova(tmp_path):
    alvo = tmp_path / "grande.txt"
    alvo.write_text("linha repetida\n" * 50, encoding="utf-8")

    from mini_harness.agent import DUPLICATE_RESULT_MESSAGE

    # dois comandos DIFERENTES que produzem exatamente a mesma saída
    respostas = [
        _chamada("run_command", {"command": "Get-Content grande.txt"}, ident="c1"),
        _chamada("run_command", {"command": "type grande.txt"}, ident="c2"),
        {"role": "assistant", "content": "parei"},
    ]

    agent, llm = make_agent(
        tmp_path, *respostas, authorize=lambda command, dangerous: True
    )

    agent.run("leia o arquivo")

    ultimas = [m for m in llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert ultimas[-1]["content"] == DUPLICATE_RESULT_MESSAGE.format(name="run_command")

def test_comando_bloqueado_repetido_avisa_sem_parar_o_turno(tmp_path):
    from mini_harness.agent import DUPLICATE_RESULT_MESSAGE

    # comando perigoso sempre bloqueado, com variações (nunca é "repetido"
    # pelos argumentos, mas o resultado é sempre o mesmo aviso)
    respostas = [
        _chamada("run_command", {"command": f"Remove-Item .\\x{indice}"}, ident=f"c{indice}")
        for indice in range(8)
    ]
    respostas.append({"role": "assistant", "content": "desisti"})

    agent, llm = make_agent(tmp_path, *respostas)

    resultado = agent.run("apague")

    # não limita: continua até o modelo desistir por conta própria
    assert resultado.completed is True
    assert resultado.turns == 9

    ultimas = [m["content"] for m in llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert ultimas[0].startswith("Comando não autorizado")
    assert ultimas[-1] == DUPLICATE_RESULT_MESSAGE.format(name="run_command")

def test_listar_muitas_vezes_resultados_distintos_para_na_maratona(tmp_path):
    # 30 iterações de listagem (resultados distintos, nenhuma ação): fecha no
    # freio de maratona de leitura em vez de rodar até o modelo cansar.
    from mini_harness.agent import READ_MARATHON_LIMIT, STOP_READ_MARATHON

    respostas = []

    for indice in range(30):
        pasta = tmp_path / f"pasta{indice}"
        pasta.mkdir()
        (pasta / f"arq{indice}.txt").write_text("x", encoding="utf-8")
        respostas.append(
            _chamada("list_files", {"path": f"pasta{indice}"}, ident=f"c{indice}")
        )

    respostas.append({"role": "assistant", "content": "terminei"})

    agent, llm = make_agent(tmp_path, *respostas)

    resultado = agent.run("liste")

    assert resultado.stopped_reason == STOP_READ_MARATHON
    assert resultado.turns == READ_MARATHON_LIMIT

def test_prazo_do_turno_fecha_antes_do_timeout(tmp_path):
    import time as _time

    from mini_harness.agent import DEADLINE_STOP_MESSAGE, STOP_DEADLINE

    (tmp_path / "a.txt").write_text("oi", encoding="utf-8")

    agent, llm = make_agent(
        tmp_path,
        _chamada("read_file", {"path": "a.txt"}),
        {"role": "assistant", "content": "nao deveria chegar aqui"},
        deadline=_time.monotonic() - 1,  # já vencido
    )

    resultado = agent.run("leia")

    assert resultado.stopped_reason == STOP_DEADLINE
    assert resultado.turns == 0
    assert resultado.final_message == DEADLINE_STOP_MESSAGE
    assert llm.calls == []  # não chamou o modelo depois do prazo

def test_read_file_com_offset_e_limit_devolve_faixa_numerada(tmp_path):
    alvo = tmp_path / "longo.txt"
    alvo.write_text("\n".join(f"linha {n}" for n in range(1, 31)), encoding="utf-8")

    conteudo = Workspace(tmp_path).read_file("longo.txt", offset=10, limit=5)

    assert "linhas 10-14 de 30" in conteudo
    assert "10: linha 10" in conteudo
    assert "14: linha 14" in conteudo
    assert "linha 9" not in conteudo
    assert "use offset=15 para seguir" in conteudo

    with pytest.raises(WorkspaceError, match="passa do fim"):
        Workspace(tmp_path).read_file("longo.txt", offset=999)

    # sem offset/limit continua devolvendo o arquivo cru (compatível)
    assert Workspace(tmp_path).read_file("longo.txt").startswith("linha 1\n")

def test_search_text_acha_ocorrencias_em_pasta(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.py").write_text("def alvo():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("x = 1\n# nada aqui\n", encoding="utf-8")

    saida = Workspace(tmp_path).search_text("def alvo", ".")

    assert "sub/a.py:1: def alvo():" in saida
    assert "b.py" not in saida

def test_search_text_limita_resultados_e_valida_regex(tmp_path):
    (tmp_path / "muitos.txt").write_text("erro\n" * 30, encoding="utf-8")

    saida = Workspace(tmp_path).search_text("erro", ".", 5)

    assert saida.count("muitos.txt:") == 5
    assert "refine o pattern" in saida

    with pytest.raises(WorkspaceError, match="Regex inválida"):
        Workspace(tmp_path).search_text("[", ".")

def test_list_files_recursivo_e_com_pattern(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.py").write_text("x", encoding="utf-8")
    (tmp_path / "b.txt").write_text("x", encoding="utf-8")

    workspace = Workspace(tmp_path)

    achados = workspace.list_files(".", recursive=True, pattern="*.py")
    assert achados == "FILE sub/a.py"

    tudo = workspace.list_files(".", recursive=True)
    assert "FILE b.txt" in tudo and "FILE sub/a.py" in tudo

    # sem recursive continua no formato antigo (só o diretório pedido)
    assert workspace.list_files(".") == "FILE b.txt\nDIR  sub"

def test_toolbox_expoe_search_text_e_dica_contra_shell_de_leitura(tmp_path):
    toolbox = make_toolbox(tmp_path, authorize=lambda c, d: True)
    specs = {spec["function"]["name"] for spec in toolbox.specs()}

    assert "search_text" in specs

    (tmp_path / "a.txt").write_text("ola mundo\n", encoding="utf-8")

    leitura = toolbox.execute("search_text", {"pattern": "ola", "path": "a.txt"})
    assert "a.txt:1: ola mundo" in leitura

    via_shell = toolbox.execute("run_command", {"command": "Get-Content a.txt"})
    assert "ola mundo" in via_shell
    assert "[DICA]" in via_shell and "search_text" in via_shell

    sem_leitura = toolbox.execute("run_command", {"command": "Write-Output 'oi'"})
    assert "[DICA]" not in sem_leitura

def test_prompt_manda_agrupar_chamadas_e_usar_as_ferramentas_de_leitura(tmp_path):
    prompt = build_system_prompt(tmp_path)

    assert "search_text" in prompt
    assert "read_file (offset/limit)" in prompt or "offset/limit" in prompt
    assert "NÃO use run_command com" in prompt
    assert "MESMA resposta" in prompt

def test_repetir_e_permitido_quando_o_resultado_anterior_foi_stubado(tmp_path):
    alvo = tmp_path / "a.txt"
    alvo.write_text("conteudo importante\n" * 10, encoding="utf-8")

    # 5 leituras de arquivos distintos + a repetição do PRIMEIRO no fim:
    # o primeiro resultado já virou stub, então reler é útil e não é avisado.
    arquivos = []
    for indice in range(1, 5):
        (tmp_path / f"f{indice}.txt").write_text(f"c{indice}", encoding="utf-8")
        arquivos.append(f"f{indice}.txt")

    respostas = [
        _chamada("read_file", {"path": nome}, ident=f"c{indice}")
        for indice, nome in enumerate(["a.txt", *arquivos])
    ]
    respostas.append(_chamada("read_file", {"path": "a.txt"}, ident="c_volta"))
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=2)

    agent.run("leia")

    ultimas = [m["content"] for m in llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert ultimas[-1].startswith("conteudo importante")
