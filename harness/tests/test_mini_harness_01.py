"""Test cases split from test_mini_harness.py; implementations remain in the support module."""

from ._test_mini_harness_support import *


def test_resolve_bloqueia_escapar_do_workspace(tmp_path):
    workspace = Workspace(tmp_path)

    with pytest.raises(WorkspaceError, match="fora do workspace bloqueado"):
        workspace.resolve("..\\fora.txt")

    outside = str(tmp_path.parent / "fora.txt")
    with pytest.raises(WorkspaceError, match="fora do workspace bloqueado"):
        workspace.resolve(outside)

def test_write_read_list_ignorando_pastas_de_ruido(tmp_path):
    workspace = Workspace(tmp_path)

    assert workspace.write_file("pkg/nota.txt", "olá") == "Arquivo salvo: pkg/nota.txt"
    assert workspace.read_file("pkg/nota.txt") == "olá"

    (tmp_path / "__pycache__").mkdir()
    listing = workspace.list_files(".")

    assert "DIR  pkg" in listing
    assert "__pycache__" not in listing

def test_list_files_em_diretorio_vazio(tmp_path):
    workspace = Workspace(tmp_path)

    assert workspace.list_files(".") == "Diretório vazio."

def test_list_files_recusa_arquivo_como_alvo(tmp_path):
    workspace = Workspace(tmp_path)
    workspace.write_file("a.txt", "x")

    with pytest.raises(WorkspaceError, match="Diretório não encontrado"):
        workspace.list_files("a.txt")

def test_read_file_limite_e_arquivo_ausente(tmp_path):
    workspace = Workspace(tmp_path, max_read_bytes=4)
    workspace.write_file("a.txt", "12345")

    with pytest.raises(WorkspaceError, match="limite de leitura"):
        workspace.read_file("a.txt")

    with pytest.raises(WorkspaceError, match="Arquivo não encontrado"):
        workspace.read_file("nao_existe.txt")

def test_read_file_recusa_binario(tmp_path):
    workspace = Workspace(tmp_path)
    (tmp_path / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")

    with pytest.raises(WorkspaceError, match="não é texto UTF-8"):
        workspace.read_file("bin.dat")

def test_write_file_recusa_diretorio_como_destino(tmp_path):
    workspace = Workspace(tmp_path)
    (tmp_path / "sub").mkdir()

    with pytest.raises(WorkspaceError, match="não é um arquivo"):
        workspace.write_file("sub", "x")

def test_write_file_respeita_limite(tmp_path):
    workspace = Workspace(tmp_path, max_write_bytes=3)

    with pytest.raises(WorkspaceError, match="limite de escrita"):
        workspace.write_file("a.txt", "1234")

def test_edit_file_exige_trecho_unico(tmp_path):
    workspace = Workspace(tmp_path)
    workspace.write_file("a.py", "x = 1\ny = 1\n")

    with pytest.raises(WorkspaceError, match="encontrado 2 vezes"):
        workspace.edit_file("a.py", "1", "2")

    with pytest.raises(WorkspaceError, match="não encontrado"):
        workspace.edit_file("a.py", "z", "w")

    with pytest.raises(WorkspaceError, match="não pode ser vazio"):
        workspace.edit_file("a.py", "", "w")

    assert workspace.edit_file("a.py", "x = 1", "x = 2") == "Arquivo editado: a.py"
    assert workspace.read_file("a.py") == "x = 2\ny = 1\n"

def test_toolbox_despacha_as_ferramentas_de_arquivo(tmp_path):
    toolbox = make_toolbox(tmp_path)

    assert toolbox.execute("create_directory", {"path": "novo"}) == "Diretório criado: novo"
    assert toolbox.execute("list_files", {"path": "novo"}) == "Diretório vazio."
    assert toolbox.execute(
        "write_file", {"path": "novo/a.txt", "content": "oi"}
    ).startswith("Arquivo salvo")
    assert toolbox.execute("read_file", {"path": "novo/a.txt"}) == "oi"
    assert toolbox.execute(
        "edit_file", {"path": "novo/a.txt", "old_text": "oi", "new_text": "tchau"}
    ) == "Arquivo editado: novo/a.txt"
    assert toolbox.execute("read_file", {"path": "novo/a.txt"}) == "tchau"

def test_toolbox_erros_viram_texto(tmp_path):
    toolbox = make_toolbox(tmp_path)

    assert toolbox.execute("apagar_tudo", {}) == "Ferramenta desconhecida: apagar_tudo"
    assert "Argumentos inválidos" in toolbox.execute("read_file", {"caminho": "a.txt"})
    assert toolbox.execute("read_file", {"path": "nao_existe.txt"}) == (
        "Arquivo não encontrado: nao_existe.txt"
    )
    assert toolbox.execute("run_command", {"command": "  "}) == "Comando vazio."

def test_toolbox_bloqueia_escrita_fora_do_workspace(tmp_path):
    toolbox = make_toolbox(tmp_path)

    result = toolbox.execute(
        "write_file", {"path": "..\\escapou.txt", "content": "x"}
    )

    assert result.startswith("Acesso fora do workspace bloqueado")

def test_specs_cobrem_todos_os_handlers_e_nao_sao_mutaveis(tmp_path):
    toolbox = make_toolbox(tmp_path)

    assert {spec["function"]["name"] for spec in toolbox.specs()} == set(TOOL_NAMES)

    specs = toolbox.specs()
    specs[0]["function"]["name"] = "hackeado"
    assert toolbox.specs()[0]["function"]["name"] == "list_files"

@pytest.mark.parametrize(
    "command",
    [
        "Remove-Item -Recurse .\\build",
        "Clear-Content .\\a.txt",
        "git clean -fdx",
        "del /q *.*",
        "rd /s /q tmp",
        "Invoke-Expression 'calma'",
        "Start-Process notepad",
        "Set-ExecutionPolicy Bypass",
        "shutdown /s",
        "reg delete HKLM\\Software\\Teste",
        "git reset --hard HEAD~1",
        "git push --force origin main",
    ],
)
def test_comandos_perigosos_sao_detectados(command):
    assert is_dangerous(command) is True

@pytest.mark.parametrize(
    "command",
    [
        "Get-ChildItem",
        "python -m pytest",
        "Write-Output 'ola'",
        "git status",
        "git add .",
        "git commit -m 'mensagem'",
        "git log --oneline -3",
    ],
)
def test_comandos_comuns_nao_sao_perigosos(command):
    assert is_dangerous(command) is False

def test_shell_nega_por_padrao_sem_aprovador(tmp_path):
    shell = Shell(Workspace(tmp_path))

    result = shell.run("Write-Output 'oi'")

    assert result.authorized is False
    assert result.succeeded is False
    assert result.to_text() == "Comando não autorizado pelo usuário."

def test_shell_recusa_comando_vazio(tmp_path):
    shell = Shell(Workspace(tmp_path), authorize=lambda command, dangerous: True)

    result = shell.run("   ")

    assert result.authorized is False
    assert result.error == "Comando vazio."

def test_shell_informa_aprovador_se_comando_e_perigoso(tmp_path):
    seen = []

    def approver(command, dangerous):
        seen.append((command, dangerous))
        return False

    shell = Shell(Workspace(tmp_path), authorize=approver)
    shell.run("Remove-Item .\\x")

    assert seen == [("Remove-Item .\\x", True)]

@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell só existe no Windows")
def test_shell_executa_powershell_real(tmp_path):
    shell = Shell(Workspace(tmp_path), authorize=lambda c, d: True, timeout=60)

    result = shell.run("Write-Output 'ola-mundo'")

    assert result.authorized is True
    assert result.succeeded is True, result.to_text()
    assert "ola-mundo" in result.stdout
    assert result.to_text().startswith("EXIT CODE: 0")

@pytest.mark.skipif(shutil.which("git") is None, reason="git não instalado")
def test_git_commit_pelo_toolbox(tmp_path):
    toolbox = make_toolbox(tmp_path, authorize=lambda command, dangerous: True)

    init = toolbox.execute("run_command", {"command": "git init -q"})
    assert "EXIT CODE: 0" in init, init

    identity = toolbox.execute(
        "run_command",
        {
            "command": (
                "git config user.email agente@exemplo.com; "
                "git config user.name Agente"
            )
        },
    )
    assert "EXIT CODE: 0" in identity, identity

    toolbox.execute("write_file", {"path": "nota.txt", "content": "primeiro commit\n"})

    commit = toolbox.execute(
        "run_command",
        {"command": "git add nota.txt; git commit -q -m 'primeiro commit'"},
    )
    assert "EXIT CODE: 0" in commit, commit

    log = toolbox.execute("run_command", {"command": "git log --oneline -1"})
    assert "primeiro commit" in log, log

def test_aprovador_auto_exige_confirmacao_em_comando_perigoso():
    asked = []
    approver = make_approver(
        True,
        ask=lambda pergunta: asked.append(pergunta) or "n",
        out=lambda mensagem: None,
    )

    assert approver("Get-ChildItem", False) is True
    assert approver("Remove-Item .\\x", True) is False
    assert asked == ["Executar? [s/N]: "]

def test_aprovador_em_modo_confirmacao_le_a_resposta():
    printed = []
    confirm = make_approver(False, ask=lambda pergunta: "s", out=printed.append)

    assert confirm("git status", False) is True
    assert any("COMANDO SOLICITADO" in linha for linha in printed)

    deny = make_approver(False, ask=lambda pergunta: "n", out=lambda m: None)
    assert deny("git status", False) is False

def test_agente_executa_ferramenta_e_conclui(tmp_path):
    printed = []
    agent, llm = make_agent(
        tmp_path,
        {
            "role": "assistant",
            "content": "Vou criar o arquivo.",
            "tool_calls": [
                tool_call("call_1", "write_file", {"path": "nota.txt", "content": "conteudo"})
            ],
        },
        {"role": "assistant", "content": "Arquivo criado."},
        on_assistant=printed.append,
        on_tool_result=lambda name, result: printed.append(f"{name}:{result}"),
    )

    result = agent.run("crie nota.txt")

    assert result.completed is True
    assert result.stopped_reason == STOP_COMPLETED
    assert result.turns == 2
    assert result.tool_calls == ["write_file"]
    assert result.final_message == "Arquivo criado."
    assert (tmp_path / "nota.txt").read_text(encoding="utf-8") == "conteudo"

    assert [m["role"] for m in agent.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert agent.messages[3]["tool_call_id"] == "call_1"
    assert agent.messages[3]["content"] == "Arquivo salvo: nota.txt"

    assert printed == [
        "Vou criar o arquivo.",
        "write_file:Arquivo salvo: nota.txt",
        "Arquivo criado.",
    ]
    assert len(llm.calls[0]["tools"]) == len(TOOL_NAMES)

def test_agente_executa_varias_ferramentas_no_mesmo_turno(tmp_path):
    agent, _ = make_agent(
        tmp_path,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                tool_call("a", "create_directory", {"path": "src"}),
                tool_call("b", "write_file", {"path": "src/x.py", "content": "print('x')\n"}),
            ],
        },
        {"role": "assistant", "content": "Pronto."},
    )

    result = agent.run("monte src")

    assert result.tool_calls == ["create_directory", "write_file"]
    assert result.completed is True
    assert (tmp_path / "src" / "x.py").is_file()
    assert [m["role"] for m in agent.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]

def test_agente_para_no_limite_de_iteracoes(tmp_path):
    repetido = {
        "role": "assistant",
        "content": "",
        "tool_calls": [tool_call("c1", "list_files", {"path": "."})],
    }
    agent, llm = make_agent(tmp_path, repetido, repetido, repetido, max_turns=2)

    result = agent.run("liste para sempre")

    assert result.stopped_reason == STOP_MAX_TURNS
    assert result.turns == 2
    assert len(llm.calls) == 2

def test_agente_reporta_json_invalido_sem_quebrar(tmp_path):
    agent, _ = make_agent(
        tmp_path,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "x1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{nao eh json"},
                }
            ],
        },
        {"role": "assistant", "content": "Desisti."},
    )

    result = agent.run("leia algo")

    assert result.completed is True
    assert result.final_message == "Desisti."
    assert "Argumentos inválidos (JSON)" in agent.messages[3]["content"]

def test_agente_trata_erro_do_modelo(tmp_path):
    errors = []
    agent, _ = make_agent(tmp_path, LLMError("sem rede"), on_error=errors.append)

    result = agent.run("oi")

    assert result.stopped_reason == STOP_LLM_ERROR
    assert "sem rede" in result.final_message
    assert errors and isinstance(errors[0], LLMError)

def test_agente_recusa_mensagem_vazia(tmp_path):
    agent, _ = make_agent(tmp_path)

    with pytest.raises(ValueError):
        agent.run("   ")

def test_agente_sem_limite_de_iteracoes_por_padrao(tmp_path):
    # Cada iteração com argumento diferente (a trava de repetição não entra):
    # o que está sob teste é não existir teto de iterações.
    respostas = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                tool_call(f"c{indice}", "create_directory", {"path": f"d{indice}"})
            ],
        }
        for indice in range(75)
    ]
    respostas.append({"role": "assistant", "content": "terminei"})

    # `turn_ceiling=0` desliga o teto de emergência (padrão 30): aqui o que
    # está sob teste é NÃO existir limite de iterações quando `max_turns` é None.
    agent, llm = make_agent(tmp_path, *respostas, turn_ceiling=0)

    result = agent.run("crie muitas pastas")

    assert agent.max_turns is None
    assert result.completed is True
    assert result.turns == 76           # passou de 60: não há teto automático
    assert len(llm.calls) == 76
    assert result.tool_calls == ["create_directory"] * 75
    assert (tmp_path / "d74").is_dir()

def test_agente_com_limite_explicito_ainda_para(tmp_path):
    repetido = {
        "role": "assistant",
        "content": "",
        "tool_calls": [tool_call("c1", "list_files", {"path": "."})],
    }
    agent, _ = make_agent(tmp_path, repetido, repetido, max_turns=1)

    result = agent.run("liste")

    assert result.stopped_reason == STOP_MAX_TURNS
    assert result.turns == 1
    assert agent.max_turns == 1

def test_parser_aceita_max_turns_zero_e_valor(tmp_path):
    parser = build_parser()

    assert parser.parse_args([]).max_turns is None
    assert parser.parse_args(["--max-turns", "0"]).max_turns == 0
    assert parser.parse_args(["--max-turns", "5"]).max_turns == 5

def test_main_max_turns_zero_remove_limite(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "OPENROUTER_API_KEY=chave\nMODEL=modelo\nHARNESS_MAX_TURNS=9\n",
        encoding="utf-8",
    )

    capturado = {}

    def fake_repl(agent, **kwargs):
        capturado["agent"] = agent
        return 0

    monkeypatch.setattr(cli, "repl", fake_repl)

    assert cli.main(["--workspace", str(tmp_path), "--max-turns", "0"]) == 0
    assert capturado["agent"].max_turns is None

    assert cli.main(["--workspace", str(tmp_path), "--max-turns", "3"]) == 0
    assert capturado["agent"].max_turns == 3

    assert cli.main(["--workspace", str(tmp_path)]) == 0
    assert capturado["agent"].max_turns == 9  # valor do .env

def test_reset_mantem_apenas_prompt_de_sistema(tmp_path):
    agent, _ = make_agent(tmp_path, {"role": "assistant", "content": "ok"})

    agent.run("oi")
    assert len(agent.messages) == 3

    agent.reset()
    assert [m["role"] for m in agent.messages] == ["system"]

def test_run_command_negado_vira_resultado_para_o_modelo(tmp_path):
    agent, _ = make_agent(
        tmp_path,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                tool_call("r1", "run_command", {"command": "Write-Output oi"})
            ],
        },
        {"role": "assistant", "content": "Sem permissão."},
    )

    result = agent.run("rode algo")

    assert result.tool_calls == ["run_command"]
    assert agent.messages[3]["content"] == "Comando não autorizado pelo usuário."

def test_prompt_de_sistema_cita_workspace(tmp_path):
    prompt = build_system_prompt(tmp_path)

    assert str(tmp_path.resolve()) in prompt
    assert "run_command" in prompt

def test_config_le_arquivo_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "OPENROUTER_API_KEY=do-arquivo\nMODEL=modelo-do-arquivo\nHARNESS_MAX_TURNS=7\n",
        encoding="utf-8",
    )

    config = Config.load(workspace=tmp_path, env_file=env, environ={})

    assert config.api_key == "do-arquivo"
    assert config.model == "modelo-do-arquivo"
    assert config.max_turns == 7
    assert config.max_turn_tokens is None
    assert config.max_model_calls is None
    assert config.workspace == tmp_path.resolve()

def test_config_ambiente_tem_precedencia_sobre_arquivo(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "OPENROUTER_API_KEY=do-arquivo\nMODEL=modelo-do-arquivo\n", encoding="utf-8"
    )

    config = Config.load(
        workspace=tmp_path,
        env_file=env,
        environ={"OPENROUTER_API_KEY": "do-ambiente", "MODEL": "modelo-do-ambiente"},
    )

    assert config.api_key == "do-ambiente"
    assert config.model == "modelo-do-ambiente"

def test_config_max_turns_sem_limite_por_padrao(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=x\n", encoding="utf-8")

    assert Config.load(workspace=tmp_path, env_file=env, environ={}).max_turns is None

    for valor in ("0", "sem limite", "ilimitado", "unlimited", "none"):
        env.write_text(
            f"OPENROUTER_API_KEY=x\nHARNESS_MAX_TURNS={valor}\n", encoding="utf-8"
        )
        config = Config.load(workspace=tmp_path, env_file=env, environ={})
        assert config.max_turns is None, valor

    env.write_text(
        "OPENROUTER_API_KEY=x\nHARNESS_MAX_TURNS=7\n", encoding="utf-8"
    )
    assert Config.load(workspace=tmp_path, env_file=env, environ={}).max_turns == 7

def test_orcamentos_de_tokens_e_chamadas_so_limitam_se_configurados(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=x\n", encoding="utf-8")
    default = Config.load(workspace=tmp_path, env_file=env, environ={})
    assert default.max_turn_tokens is None
    assert default.max_model_calls is None

    configured = Config.load(
        workspace=tmp_path,
        env_file=env,
        environ={"HARNESS_MAX_TURN_TOKENS": "250000", "HARNESS_MAX_MODEL_CALLS": "1000"},
    )
    assert configured.max_turn_tokens == 250_000
    assert configured.max_model_calls == 1_000

def test_config_exige_api_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MODEL=qualquer\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="OPENROUTER_API_KEY"):
        Config.load(workspace=tmp_path, env_file=env, environ={})

def test_config_rejeita_inteiro_invalido(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=x\nHARNESS_MAX_TURNS=abc\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="HARNESS_MAX_TURNS"):
        Config.load(workspace=tmp_path, env_file=env, environ={})
