"""Testes da entrada do chat: paste multi-linha, cerca, continuação, Ctrl+C.

O leitor de mensagem é injetável (`read`/`has_pending`), então dá para
simular um console com paste sem precisar de terminal de verdade.
"""

from __future__ import annotations

import pytest

from mini_harness.chatinput import (
    CONTINUATION_PROMPT,
    console_has_pending,
    describe_message,
    is_fence,
    read_message,
)


class FakeInput:
    """Console falso: entrega linhas e responde se há mais bufferizadas."""

    def __init__(self, linhas, pendentes=()):
        self.linhas = list(linhas)
        self.pendentes = list(pendentes)
        self.prompts: list[str] = []

    def read(self, prompt: str = "") -> str:
        self.prompts.append(prompt)

        if not self.linhas:
            raise EOFError

        item = self.linhas.pop(0)

        if isinstance(item, type) and issubclass(item, BaseException):
            raise item()

        return item

    def has_pending(self) -> bool:
        return bool(self.pendentes.pop(0)) if self.pendentes else False


def _sem_saida(_mensagem: str) -> None:
    return None


# ----------------------------------------------------------------------
# read_message: casos base
# ----------------------------------------------------------------------

def test_describe_message_so_avisa_multilinha():
    assert describe_message("oi") == ""
    assert describe_message("a\nb") == "mensagem com 2 linhas (3 caracteres)"


def test_linha_unica_sem_pendencia():
    entrada = FakeInput(["oi"])

    texto = read_message(
        "P> ",
        read=entrada.read,
        has_pending=entrada.has_pending,
        out=_sem_saida,
    )

    assert texto == "oi"
    assert entrada.prompts == ["P> "]


def test_paste_multilinha_junta_numa_mensagem_so():
    entrada = FakeInput(
        ["linha 1", "linha 2", "linha 3"], pendentes=[True, True, False]
    )

    texto = read_message(
        "P> ", read=entrada.read, has_pending=entrada.has_pending, out=_sem_saida
    )

    assert texto == "linha 1\nlinha 2\nlinha 3"
    # só a primeira linha tem prompt; as bufferizadas chegam sem prompt
    assert entrada.prompts == ["P> ", "", ""]


def test_paste_preserva_linha_vazia_no_meio():
    entrada = FakeInput(["inicio", "", "fim"], pendentes=[True, True, False])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=entrada.has_pending, out=_sem_saida
    )

    assert texto == "inicio\n\nfim"


def test_eof_no_meio_do_paste_devolve_o_que_veio():
    entrada = FakeInput(["primeira"], pendentes=[True, True])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=entrada.has_pending, out=_sem_saida
    )

    assert texto == "primeira"


def test_detector_com_erro_conta_como_sem_pendencia():
    def detector_ruim() -> bool:
        raise RuntimeError("boom")

    entrada = FakeInput(["oi", "nao deve ser lido"])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=detector_ruim, out=_sem_saida
    )

    assert texto == "oi"


def test_deteccao_de_console_e_falsa_em_stdin_redirecionado():
    # no pytest o stdin é capturado (não é terminal) → automação fica linha a linha
    assert console_has_pending() is False


# ----------------------------------------------------------------------
# Cerca (bloco multi-linha explícito)
# ----------------------------------------------------------------------

def test_is_fence_reconhece_as_tres_cercas():
    assert is_fence('  """  ')
    assert is_fence("'''")
    assert is_fence("```")
    assert not is_fence('""" texto')
    assert not is_fence("~~~")


@pytest.mark.parametrize("cerca", ['"""', "'''", "```"])
def test_bloco_cercado_junta_as_linhas_internas(cerca):
    entrada = FakeInput([cerca, "def f():", "    return 1", cerca, "/exit"])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=lambda: False, out=_sem_saida
    )

    assert texto == "def f():\n    return 1"
    assert entrada.prompts[1] == CONTINUATION_PROMPT


def test_cerca_so_fecha_com_a_mesma_cerca():
    entrada = FakeInput(['"""', "texto", "'''", "mais", '"""'])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=lambda: False, out=_sem_saida
    )

    assert texto == "texto\n'''\nmais"


def test_cerca_nao_fechada_e_truncada_com_aviso():
    entrada = FakeInput(['"""', "l1", "l2", "l3", "l4", "l5", "l6"])
    printed: list[str] = []

    texto = read_message(
        "P> ",
        read=entrada.read,
        has_pending=lambda: False,
        out=printed.append,
        max_fence_lines=5,
    )

    assert texto == "l1\nl2\nl3\nl4\nl5"
    assert any("truncada" in mensagem for mensagem in printed)


# ----------------------------------------------------------------------
# Continuação por barra invertida
# ----------------------------------------------------------------------

def test_continuacao_com_barra_no_fim_da_linha():
    entrada = FakeInput(["echo umo \\", "echo dois \\", "fim"])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=lambda: False, out=_sem_saida
    )

    assert texto == "echo umo \necho dois \nfim"
    assert entrada.prompts[1] == CONTINUATION_PROMPT


def test_continuacao_termina_quando_a_barra_some():
    entrada = FakeInput(["parte 1 \\", "parte 2"])

    texto = read_message(
        "P> ", read=entrada.read, has_pending=lambda: False, out=_sem_saida
    )

    assert texto == "parte 1 \nparte 2"


# ----------------------------------------------------------------------
# Chat cliente (chat_repl)
# ----------------------------------------------------------------------

def _stub_client():
    class Stub:
        url = "http://stub"

        def __init__(self) -> None:
            self.sent: list[str] = []
            self.created = 0

        def create_session(self) -> str:
            self.created += 1
            return f"s{self.created}"

        def status(self):
            return {"alive": True, "pid": 1, "reloads": 0, "service_uptime": 1.0}

        def send(self, session_id, message, *, auto=False, allow_dangerous=False,
                 model=None, timeout=None, progress=None):
            self.sent.append(message)
            return {"reply": "ok", "events": [], "usage": {}}

        def cancel(self, session_id: str) -> bool:
            return False

    return Stub()


def test_chat_repl_paste_multilinha_vira_uma_mensagem():
    from mini_harness.client import chat_repl

    stub = _stub_client()
    entrada = FakeInput(
        ["primeira linha", "segunda linha", "terceira linha", "/exit"],
        pendentes=[True, True, False],
    )
    printed: list[str] = []

    code = chat_repl(
        stub, read=entrada.read, has_pending=entrada.has_pending, out=printed.append
    )

    assert code == 0
    assert stub.sent == ["primeira linha\nsegunda linha\nterceira linha"]
    assert any("mensagem com 3 linhas" in linha for linha in printed)


def test_chat_repl_paste_com_exit_no_inicio_nao_e_comando():
    from mini_harness.client import chat_repl

    stub = _stub_client()
    entrada = FakeInput(
        ["/exit", "isso nao e comando", "/exit"], pendentes=[True, False]
    )
    printed: list[str] = []

    code = chat_repl(
        stub, read=entrada.read, has_pending=entrada.has_pending, out=printed.append
    )

    assert code == 0
    assert stub.sent == ["/exit\nisso nao e comando"]  # colado: virou mensagem
    assert any("Mini Harness encerrado" in linha for linha in printed)


def test_chat_repl_bloco_com_cerca_vira_uma_mensagem():
    from mini_harness.client import chat_repl

    stub = _stub_client()
    entrada = FakeInput(['"""', "def f():", "    return 1", '"""', "/exit"])
    printed: list[str] = []

    code = chat_repl(
        stub, read=entrada.read, has_pending=lambda: False, out=printed.append
    )

    assert code == 0
    assert stub.sent == ["def f():\n    return 1"]


def test_chat_repl_ctrl_c_no_prompt_cancela_linha_e_continua():
    from mini_harness.client import chat_repl

    stub = _stub_client()
    entrada = FakeInput([KeyboardInterrupt, "oi", "/exit"])
    printed: list[str] = []

    code = chat_repl(
        stub, read=entrada.read, has_pending=lambda: False, out=printed.append
    )

    assert code == 0
    assert stub.sent == ["oi"]
    assert any("Ctrl+C cancela a linha" in linha for linha in printed)


def test_chat_repl_eof_encerra_sem_enviar():
    from mini_harness.client import chat_repl

    stub = _stub_client()
    entrada = FakeInput([])
    printed: list[str] = []

    code = chat_repl(
        stub, read=entrada.read, has_pending=lambda: False, out=printed.append
    )

    assert code == 0
    assert stub.sent == []


# ----------------------------------------------------------------------
# Agente único (cli.repl)
# ----------------------------------------------------------------------

def _agent_para_repl(tmp_path):
    from mini_harness.agent import Agent, build_system_prompt
    from mini_harness.shell import Shell
    from mini_harness.tools import ToolBox
    from mini_harness.workspace import Workspace

    class Scripted:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def complete(self, messages, tools, max_tokens=8000):
            self.calls.append([dict(m) for m in messages])
            return {"role": "assistant", "content": "ok"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = Scripted()
    agent = Agent(llm, toolbox, build_system_prompt(tmp_path), max_turns=None)
    return agent, llm


def test_repl_do_agente_junta_paste_numa_unica_mensagem(tmp_path):
    from mini_harness.cli import repl

    agent, llm = _agent_para_repl(tmp_path)
    entrada = FakeInput(["linha a", "linha b", "/exit"], pendentes=[True, False])
    printed: list[str] = []

    code = repl(
        agent,
        model="modelo-teste",
        workspace=tmp_path,
        auto=False,
        read=entrada.read,
        has_pending=entrada.has_pending,
        out=printed.append,
    )

    assert code == 0
    assert len(llm.calls) == 1
    assert [
        m["content"] for m in llm.calls[0] if m["role"] == "user"
    ] == ["linha a\nlinha b"]
    assert any("mensagem com 2 linhas" in linha for linha in printed)


def test_repl_do_agente_ctrl_c_cancela_linha_e_continua(tmp_path):
    from mini_harness.cli import repl

    agent, llm = _agent_para_repl(tmp_path)
    entrada = FakeInput([KeyboardInterrupt, "/exit"])
    printed: list[str] = []

    code = repl(
        agent,
        model="modelo-teste",
        workspace=tmp_path,
        auto=False,
        read=entrada.read,
        has_pending=lambda: False,
        out=printed.append,
    )

    assert code == 0
    assert llm.calls == []
    assert any("Ctrl+C" in linha for linha in printed)


def test_repl_do_agente_bloco_com_continua_por_barra(tmp_path):
    from mini_harness.cli import repl

    agent, llm = _agent_para_repl(tmp_path)
    entrada = FakeInput(["parte 1 \\", "parte 2", "/exit"])
    printed: list[str] = []

    code = repl(
        agent,
        model="modelo-teste",
        workspace=tmp_path,
        auto=False,
        read=entrada.read,
        has_pending=lambda: False,
        out=printed.append,
    )

    assert code == 0
    assert [
        m["content"] for m in llm.calls[0] if m["role"] == "user"
    ] == ["parte 1 \nparte 2"]
