"""Test cases split from test_mini_harness.py; implementations remain in the support module."""

from ._test_mini_harness_support import *


def test_with_overrides_ignora_none(tmp_path):
    config = Config(workspace=tmp_path, api_key="k")

    novo = config.with_overrides(model="m2", max_turns=None)

    assert novo.model == "m2"
    assert novo.max_turns == config.max_turns
    assert config.model != "m2"

def test_openrouter_normaliza_mensagem_com_tool_calls():
    message = SimpleNamespace(
        role="assistant",
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call_9",
                function=SimpleNamespace(name="read_file", arguments='{"path":"a.txt"}'),
            )
        ],
    )
    llm = OpenRouterLLM(api_key="k", model="m", client=_fake_client(message))

    out = llm.complete([{"role": "user", "content": "oi"}], [], 100)

    assert out == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_9",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
            }
        ],
    }

def test_openrouter_mensagem_simples():
    message = SimpleNamespace(role="assistant", content="Oi!", tool_calls=None)
    llm = OpenRouterLLM(api_key="k", model="m", client=_fake_client(message))

    assert llm.complete([], [], 100) == {"role": "assistant", "content": "Oi!"}

def test_openrouter_erro_vira_llm_error():
    def create(**kwargs):
        raise RuntimeError("api fora do ar")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    llm = OpenRouterLLM(api_key="k", model="m", client=client)

    with pytest.raises(LLMError, match="api fora do ar"):
        llm.complete([], [], 10)

def test_parser_padroes_e_modos():
    args = build_parser().parse_args([])

    assert args.auto is False
    assert args.ask is False
    assert args.model is None
    assert args.workspace is None
    assert build_parser().parse_args(["--auto"]).auto is True

def test_parser_rejeita_auto_e_ask_juntos():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--auto", "--ask"])

def test_build_agent_liga_toolbox_ao_workspace_da_config(tmp_path):
    config = Config(workspace=tmp_path, api_key="k")

    agent = build_agent(
        config,
        llm=ScriptedLLM(),
        approver=lambda command, dangerous: False,
        out=lambda mensagem: None,
    )

    assert agent.toolbox.workspace.root == tmp_path.resolve()
    assert agent.max_turns == config.max_turns
    assert agent.toolbox.execute("read_file", {"path": "nao.txt"}) == (
        "Arquivo não encontrado: nao.txt"
    )

def test_build_agent_aprova_comando_quando_aprovador_libera(tmp_path):
    config = Config(workspace=tmp_path, api_key="k", command_timeout=60)

    agent = build_agent(
        config,
        llm=ScriptedLLM(),
        approver=lambda command, dangerous: True,
        out=lambda mensagem: None,
    )

    result = agent.toolbox.execute("run_command", {"command": "Write-Output 'via-toolbox'"})

    assert "EXIT CODE: 0" in result, result
    assert "via-toolbox" in result

def test_setup_logging_cria_arquivo_e_grava(tmp_path):
    log_path = setup_logging(tmp_path)

    assert log_path.is_file()
    assert log_path.parent == tmp_path / ".mini-harness" / "logs"

    logger = logging.getLogger("mini-harness")
    logger.info("teste de log")

    assert "teste de log" in log_path.read_text(encoding="utf-8")

def test_repl_processa_comandos_locais_e_mensagens(tmp_path):
    config = Config(workspace=tmp_path, api_key="k")
    llm = ScriptedLLM({"role": "assistant", "content": "Feito."})
    printed: list[str] = []
    agent = build_agent(
        config,
        llm=llm,
        approver=lambda command, dangerous: False,
        out=printed.append,
    )

    entradas = iter(["/help", "/clear", "faça algo", "/logs", "/exit"])
    log_path = tmp_path / "agent.log"

    code = repl(
        agent,
        model=config.model,
        workspace=tmp_path,
        auto=False,
        log_path=log_path,
        read=lambda prompt: next(entradas),
        out=printed.append,
    )

    assert code == 0
    assert any("Comandos locais" in linha for linha in printed)
    assert any("Feito." in linha for linha in printed)
    assert any(str(log_path) in linha for linha in printed)
    assert len(llm.calls) == 1

def test_repl_encerra_no_eof(tmp_path):
    config = Config(workspace=tmp_path, api_key="k")
    agent = build_agent(
        config,
        llm=ScriptedLLM(),
        approver=lambda command, dangerous: False,
        out=lambda mensagem: None,
    )

    def read(prompt):
        raise EOFError

    code = repl(
        agent,
        model=config.model,
        workspace=tmp_path,
        auto=False,
        read=read,
        out=lambda mensagem: None,
    )

    assert code == 0

def test_main_monta_agente_e_repassa_argumentos(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "OPENROUTER_API_KEY=chave-de-teste\nMODEL=modelo-de-teste\n", encoding="utf-8"
    )

    chamadas = {}

    def fake_repl(agent, **kwargs):
        chamadas["model"] = kwargs["model"]
        chamadas["workspace"] = kwargs["workspace"]
        chamadas["auto"] = kwargs["auto"]
        chamadas["agent"] = agent
        return 0

    monkeypatch.setattr(cli, "repl", fake_repl)

    code = cli.main(["--workspace", str(tmp_path), "--auto", "--model", "modelo-cli"])

    assert code == 0
    assert chamadas["model"] == "modelo-cli"
    assert chamadas["auto"] is True
    assert chamadas["workspace"] == tmp_path.resolve()
    assert isinstance(chamadas["agent"], Agent)

def test_main_sem_chave_retorna_erro(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    code = cli.main(["--workspace", str(tmp_path)])

    assert code == 1
    assert "ERRO" in capsys.readouterr().out

def test_config_le_harness_context_budget(tmp_path):
    padrao = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x"},
    )

    # 600.000: o teto tem de comportar o que a política retém (resultados
    # inteiros + os pins de 60% do orçamento, com até 240.000 por arquivo em
    # estudo). Com 60.000 o arquivo em estudo não cabia nos pins e o turno
    # virava serrote de releitura (ver agent/constants.py).
    assert padrao.context_budget == 600_000

    apertado = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x", "HARNESS_CONTEXT_BUDGET": "12000"},
    )

    assert apertado.context_budget == 12_000
    assert build_agent(apertado, llm=ScriptedLLM()).context_budget == 12_000

def test_configure_console_aceita_acentuacao(capsys):
    cli.configure_console()
    print("Configuração e histórico")

    capturado = capsys.readouterr().out

    assert "Configuração e histórico" in capturado

def test_entry_point_agent_py_responde_help():
    process = subprocess.run(
        [sys.executable, "agent.py", "--help"],
        cwd=str(HARNESS_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert process.returncode == 0, process.stderr
    assert "--auto" in process.stdout
    assert "--workspace" in process.stdout

def test_negativa_de_politica_devolve_o_motivo_acionavel(tmp_path):
    shell = Shell(
        Workspace(tmp_path),
        authorize=lambda command, dangerous: False,
        deny_message=lambda command, dangerous: DENIED_AUTO_OFF,
    )

    result = shell.run("git status")

    assert result.authorized is False
    assert result.to_text() == DENIED_AUTO_OFF
    assert "/auto on" in result.to_text()

def test_negativa_perigosa_usa_o_motivo_de_perigo(tmp_path):
    shell = Shell(
        Workspace(tmp_path),
        authorize=lambda command, dangerous: False,
        deny_message=lambda command, dangerous: (
            DENIED_DANGEROUS if dangerous else DENIED_AUTO_OFF
        ),
    )

    assert shell.run("Remove-Item .\\x").to_text() == DENIED_DANGEROUS

def test_sem_deny_message_vale_a_mensagem_de_usuario(tmp_path):
    shell = Shell(Workspace(tmp_path), authorize=lambda command, dangerous: False)

    assert shell.run("git status").to_text() == DENIED_MESSAGE

def test_explicacao_que_falha_nao_derruba_a_execucao(tmp_path):
    def explode(command, dangerous):
        raise RuntimeError("boom")

    shell = Shell(
        Workspace(tmp_path),
        authorize=lambda command, dangerous: False,
        deny_message=explode,
    )

    assert shell.run("git status").to_text() == DENIED_MESSAGE

def test_comando_vazio_reporta_o_motivo_e_nao_falta_de_autorizacao(tmp_path):
    shell = Shell(Workspace(tmp_path), authorize=lambda command, dangerous: True)

    result = shell.run("   ")

    assert result.authorized is False
    assert result.error == "Comando vazio."
    assert result.to_text() == "Comando vazio."

def test_config_le_harness_auto_approve(tmp_path):
    ligado = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x", "HARNESS_AUTO_APPROVE": "true"},
    )
    desligado = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x", "HARNESS_AUTO_APPROVE": "false"},
    )
    ausente = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x"},
    )

    assert ligado.auto_approve is True
    assert desligado.auto_approve is False
    assert ausente.auto_approve is False

def test_resultado_de_ferramenta_e_limitado_no_contexto(tmp_path):
    (tmp_path / "grande.txt").write_text("x" * 500, encoding="utf-8")

    agent, llm = make_agent(
        tmp_path,
        _chamada("read_file", {"path": "grande.txt"}),
        {"role": "assistant", "content": "pronto"},
        max_tool_chars=100,
    )

    agent.run("leia")

    contexto = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"]
    conteudo = contexto[0]["content"]

    assert conteudo.startswith("x" * 100)
    assert "truncado: 400 caracteres omitidos" in conteudo
    assert len(conteudo) < 250

def test_resultados_antigos_de_ferramenta_viram_stub(tmp_path):
    for indice in range(4):
        (tmp_path / f"f{indice}.txt").write_text(f"conteudo-{indice}", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(4)
    ]
    respostas.append({"role": "assistant", "content": "li tudo"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=1)

    agent.run("leia os quatro")

    # Na última chamada ao modelo: só o último resultado está inteiro; os
    # anteriores viraram stub de uma linha (o contexto não cresce sem fim).
    mensagens = llm.calls[-1]["messages"]
    tools = [m["content"] for m in mensagens if m.get("role") == "tool"]

    assert tools[-1] == "conteudo-3"
    for antigo in tools[:-1]:
        assert antigo.startswith("[resultado antigo de read_file omitido")

    assert any("repita a chamada para rever" in c for c in tools[:-1])
    assert any("read_file com offset/search_text" in c for c in tools[:-1])

def test_contexto_compacta_em_blocos_e_nao_a_cada_volta(tmp_path):
    # 5 leituras: a janela é 2 e o bloco é 2, então só compacta quando passa
    # de 4 resultados inteiros. Entre um corte e outro o prefixo enviado ao
    # modelo é IDÊNTICO — é isso que faz o cache de prompt do provedor bater.
    for indice in range(5):
        (tmp_path / f"f{indice}.txt").write_text(f"conteudo-{indice}", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(5)
    ]
    respostas.append({"role": "assistant", "content": "li tudo"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=2)

    agent.run("leia os cinco")

    # voltas 3 e 4: nada foi tocado (nenhum stub no meio do caminho)
    assert _textos_de_ferramenta(llm.calls[2]) == ["conteudo-0", "conteudo-1"]
    assert _textos_de_ferramenta(llm.calls[3]) == [
        "conteudo-0",
        "conteudo-1",
        "conteudo-2",
    ]

    # 5º resultado: um corte só, em bloco (os 3 primeiros viram stub)
    ultimos = _textos_de_ferramenta(llm.calls[-1])
    assert [texto.startswith("[resultado antigo") for texto in ultimos] == [
        True,
        True,
        True,
        False,
        False,
    ]
    assert ultimos[-2:] == ["conteudo-3", "conteudo-4"]

def test_argumentos_volumosos_de_chamadas_antigas_viram_stub(tmp_path):
    respostas = [
        _chamada("write_file", {"path": f"w{i}.txt", "content": "x" * 900}, ident=f"w{i}")
        for i in range(5)
    ]
    respostas.append({"role": "assistant", "content": "escrevi"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=2)

    agent.run("escreva cinco")

    argumentos = [
        chamada["function"]["arguments"]
        for message in llm.calls[-1]["messages"]
        if message.get("role") == "assistant"
        for chamada in (message.get("tool_calls") or [])
    ]

    # o conteúdo já está no disco: os argumentos antigos não voltam inteiros
    # em cada chamada ao modelo, e o que fica no lugar é JSON válido
    assert len(argumentos) == 5
    for antigo in argumentos[:3]:
        assert json.loads(antigo)["omitido"].startswith("argumentos de write_file")
    assert json.loads(argumentos[-1])["content"] == "x" * 900

    # e o trabalho foi feito de verdade
    assert (tmp_path / "w0.txt").read_text(encoding="utf-8") == "x" * 900
    assert (tmp_path / "w4.txt").read_text(encoding="utf-8") == "x" * 900

def test_orcamento_de_contexto_forca_a_compactacao(tmp_path):
    for indice in range(4):
        (tmp_path / f"f{indice}.txt").write_text(
            "x" * 200 + str(indice), encoding="utf-8"
        )

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(4)
    ]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=4, context_budget=300)

    agent.run("leia")

    # 4 resultados de 200 chars = 800 > orçamento de 300: mesmo com a janela
    # cheia (keep=4), o contexto é compactado até caber — o último resultado
    # NUNCA é apagado (senão o modelo fica sem ver o que acabou de pedir).
    tools = _textos_de_ferramenta(llm.calls[-1])
    assert all(texto.startswith("[resultado antigo") for texto in tools[:-1])
    assert tools[-1] == "x" * 200 + "3"

    # sem orçamento (0) nada disso acontece
    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"z{indice}")
        for indice in range(4)
    ]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = make_agent(
        tmp_path, *respostas, tool_keep_full=4, context_budget=0
    )

    agent.run("leia de novo")

    assert _textos_de_ferramenta(llm.calls[-1]) == ["x" * 200 + str(i) for i in range(4)]

def test_read_files_respeita_orcamento_total(tmp_path):
    for indice in range(3):
        (tmp_path / f"g{indice}.txt").write_text("a" * 150, encoding="utf-8")

    workspace = Workspace(tmp_path, max_result_chars=200)

    saida = workspace.read_files(["g0.txt", "g1.txt", "g2.txt"], limit=50)

    assert "=== g0.txt ===" in saida
    assert "=== g1.txt ===" not in saida
    assert "2 arquivo(s) não lidos" in saida
    assert "read_files de novo" in saida

    # com orçamento folgado cabem os três
    workspace = Workspace(tmp_path, max_result_chars=10_000)
    saida = workspace.read_files(["g0.txt", "g1.txt", "g2.txt"], limit=50)

    for indice in range(3):
        assert f"=== g{indice}.txt ===" in saida
    assert "não lidos" not in saida

def test_read_files_divide_orcamento_entre_arquivos(tmp_path):
    # Antes: o primeiro arquivo consumia o orçamento inteiro e os outros dois
    # eram descartados. Agora a fatia é dividida e os três vêm (truncados,
    # cada um com o offset para continuar).
    for indice in range(3):
        (tmp_path / f"l{indice}.txt").write_text(
            "\n".join(f"linha {n:03d} " + "a" * 30 for n in range(300)),
            encoding="utf-8",
        )

    workspace = Workspace(tmp_path, max_result_chars=3_000)

    saida = workspace.read_files(["l0.txt", "l1.txt", "l2.txt"])

    for indice in range(3):
        assert f"=== l{indice}.txt ===" in saida
    assert "não lidos" not in saida
    # cada um foi cortado e diz como seguir
    assert saida.count("continua; use offset=") == 3
    assert len(saida) <= 3_000 + 600

def test_search_text_para_no_teto_de_caracteres(tmp_path):
    (tmp_path / "muitos.txt").write_text(
        "\n".join(f"erro numero {indice} " + "x" * 80 for indice in range(60)),
        encoding="utf-8",
    )

    workspace = Workspace(tmp_path, max_result_chars=400)

    saida = workspace.search_text("erro", ".")

    assert saida.count("muitos.txt:") < 60
    assert "parei em" in saida and "400 caracteres" in saida

def test_ferramenta_repetida_com_os_mesmos_argumentos_nao_reexecuta(tmp_path):
    (tmp_path / "a.txt").write_text("oi", encoding="utf-8")

    agent, llm = make_agent(
        tmp_path,
        _chamada("read_file", {"path": "a.txt"}, ident="c1"),
        _chamada("read_file", {"path": "a.txt"}, ident="c2"),
        {"role": "assistant", "content": "chega"},
    )

    from mini_harness.agent import REPEAT_TOOL_MESSAGE

    resultado = agent.run("leia a.txt")

    assert resultado.completed
    # na última chamada ao modelo, a segunda chamada idêntica já tinha recebido
    # o aviso em vez do arquivo de novo
    ultimas = [m for m in llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert ultimas[-1]["content"] == REPEAT_TOOL_MESSAGE.format(name="read_file")

def test_so_leitura_para_na_maratona_sem_aviso_no_meio_do_turno(tmp_path):
    # Maratona de leitura: 30 voltas só lendo (nada escrito/editado/executado)
    # fecham no freio `READ_MARATHON_LIMIT` — o turno real foi a 41 chamadas ao
    # modelo (2,3 M de tokens de prompt) lendo 55 faixas sem produzir mudança.
    # Continua sem "AVISO" artificial no meio do turno: a parada vem como
    # resposta final explicando o motivo.
    from mini_harness.agent import READ_MARATHON_LIMIT, STOP_READ_MARATHON

    for indice in range(30):
        (tmp_path / f"f{indice}.txt").write_text(f"c{indice}", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(30)
    ]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=99)

    resultado = agent.run("leia tudo")

    assert resultado.stopped_reason == STOP_READ_MARATHON
    assert resultado.turns == READ_MARATHON_LIMIT
    assert "só leram/buscaram" in resultado.final_message

    avisos = [
        m
        for chamada in llm.calls
        for m in chamada["messages"]
        if m.get("role") == "user" and str(m["content"]).startswith("AVISO:")
    ]
    assert avisos == []
