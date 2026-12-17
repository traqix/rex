"""Testes do pacote `mini_harness`.

Sem rede: o LLM é simulado (`ScriptedLLM`). Os testes de PowerShell e git
executam comandos reais quando o ambiente permite (Windows / git instalado).
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import mini_harness.cli as cli
from mini_harness.agent import (
    STOP_COMPLETED,
    STOP_LLM_ERROR,
    STOP_MAX_TURNS,
    Agent,
    build_system_prompt,
)
from mini_harness.cli import (
    build_agent,
    build_parser,
    make_approver,
    repl,
    setup_logging,
)
from mini_harness.config import Config, ConfigError
from mini_harness.llm import LLMError, OpenRouterLLM
from mini_harness.shell import (
    DENIED_AUTO_OFF,
    DENIED_DANGEROUS,
    DENIED_MESSAGE,
    Shell,
    is_dangerous,
)
from mini_harness.tools import TOOL_NAMES, ToolBox
from mini_harness.workspace import Workspace, WorkspaceError

HARNESS_DIR = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------------
# Ajudantes
# ----------------------------------------------------------------------

class ScriptedLLM:
    """LLM falso: devolve respostas pré-definidas, na ordem."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, messages, tools, max_tokens=8000):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
            }
        )

        if not self._responses:
            raise AssertionError("ScriptedLLM: respostas esgotadas")

        item = self._responses.pop(0)

        if isinstance(item, Exception):
            raise item

        return item


def tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def make_toolbox(root, authorize=None) -> ToolBox:
    workspace = Workspace(root)
    shell = Shell(workspace, authorize=authorize or (lambda command, dangerous: False))
    return ToolBox(workspace, shell)


def make_agent(root, *responses, authorize=None, **kwargs):
    toolbox = make_toolbox(root, authorize)
    llm = ScriptedLLM(*responses)
    agent = Agent(llm, toolbox, build_system_prompt(root), **kwargs)
    return agent, llm


# ----------------------------------------------------------------------
# Workspace
# ----------------------------------------------------------------------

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


# ----------------------------------------------------------------------
# ToolBox
# ----------------------------------------------------------------------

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


# ----------------------------------------------------------------------
# Shell / política de autorização
# ----------------------------------------------------------------------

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


# ----------------------------------------------------------------------
# Aprovador (CLI)
# ----------------------------------------------------------------------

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


# ----------------------------------------------------------------------
# Agente
# ----------------------------------------------------------------------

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

    agent, llm = make_agent(tmp_path, *respostas)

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


# ----------------------------------------------------------------------
# Configuração
# ----------------------------------------------------------------------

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


def test_with_overrides_ignora_none(tmp_path):
    config = Config(workspace=tmp_path, api_key="k")

    novo = config.with_overrides(model="m2", max_turns=None)

    assert novo.model == "m2"
    assert novo.max_turns == config.max_turns
    assert config.model != "m2"


# ----------------------------------------------------------------------
# Adaptador do LLM
# ----------------------------------------------------------------------

def _fake_client(message):
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kwargs: SimpleNamespace(
                    choices=[SimpleNamespace(message=message)]
                )
            )
        )
    )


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


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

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

    assert padrao.context_budget == 40_000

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



# ----------------------------------------------------------------------
# Negativa explicada e comando vazio
# ----------------------------------------------------------------------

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



# ----------------------------------------------------------------------
# 1+2: cache de prompt e orçamento de contexto no turno
# ----------------------------------------------------------------------

def _chamada(nome: str, argumentos: dict, ident: str = "c"):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": ident,
                "type": "function",
                "function": {"name": nome, "arguments": json.dumps(argumentos)},
            }
        ],
    }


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


def _textos_de_ferramenta(call) -> list[str]:
    return [m["content"] for m in call["messages"] if m.get("role") == "tool"]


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


def test_so_leitura_nao_tem_teto_nem_aviso_no_meio_do_turno(tmp_path):
    # Nada de limite: o agente lê o que precisar e só para quando o modelo
    # responde sem ferramenta. Nenhum "AVISO" artificial é injetado.
    for indice in range(30):
        (tmp_path / f"f{indice}.txt").write_text(f"c{indice}", encoding="utf-8")

    respostas = [
        _chamada("read_file", {"path": f"f{indice}.txt"}, ident=f"c{indice}")
        for indice in range(30)
    ]
    respostas.append({"role": "assistant", "content": "ok"})

    agent, llm = make_agent(tmp_path, *respostas, tool_keep_full=99)

    resultado = agent.run("leia tudo")

    assert resultado.completed is True
    assert resultado.turns == 31

    avisos = [
        m
        for chamada in llm.calls
        for m in chamada["messages"]
        if m.get("role") == "user" and str(m["content"]).startswith("AVISO:")
    ]
    assert avisos == []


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



# ----------------------------------------------------------------------
# Contra o loop: resultado repetido, estagnação, só-leitura e prazo
# ----------------------------------------------------------------------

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


def test_listar_muitas_vezes_resultados_distintos_nao_para(tmp_path):
    # sem teto de leitura: 30 iterações de listagem (resultados distintos)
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

    assert resultado.completed is True
    assert resultado.turns == 31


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



# ----------------------------------------------------------------------
# Ferramentas para não picotar: search_text, read_file por faixa, list_files
# ----------------------------------------------------------------------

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
