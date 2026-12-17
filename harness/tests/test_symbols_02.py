"""Test cases split from test_symbols.py; implementations remain in the support module."""

from ._test_symbols_support import *


def test_historico_grande_nao_apaga_o_resultado_recente(tmp_path):
    """Bug real: com histórico longo, a compactação apagava ATÉ o último resultado.

    Sintoma relatado: "todas as saídas de ferramenta estão sendo substituídas
    por [resultado antigo de X omitido]", inclusive um `echo OK1`. Causa: o
    orçamento contava o histórico do chat e a janela descia até zero.
    """
    from mini_harness.agent import Agent, build_system_prompt

    class LLM:
        def __init__(self, respostas):
            self.respostas = list(respostas)
            self.calls = []

        def complete(self, messages, tools, max_tokens=8000):
            self.calls.append([dict(m) for m in messages])
            return self.respostas.pop(0)

    (tmp_path / "a.txt").write_text("conteudo-a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("conteudo-b", encoding="utf-8")

    def chamada(ident, arquivo):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": ident,
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": arquivo}),
                    },
                }
            ],
        }

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = LLM(
        [
            chamada("c1", "a.txt"),
            chamada("c2", "b.txt"),
            {"role": "assistant", "content": "ok"},
        ]
    )
    agent = Agent(
        llm,
        caixa,
        build_system_prompt(tmp_path),
        max_tool_chars=8_000,
        tool_keep_full=4,
        context_budget=200,  # orçamento minúsculo: força a compactação
    )

    # histórico de chat grande, como numa sessão longa
    for indice in range(10):
        agent.messages.append({"role": "user", "content": f"pergunta {indice} " * 40})
        agent.messages.append({"role": "assistant", "content": f"resposta {indice} " * 40})

    agent.run("leia os dois arquivos")

    ultima = [m for m in llm.calls[-1] if m.get("role") == "tool"]

    # o resultado mais recente SEMPRE chega inteiro ao modelo
    assert ultima[-1]["content"] == "conteudo-b"
    assert not ultima[-1]["content"].startswith("[resultado antigo")

def test_orcamento_nao_conta_o_historico_do_chat(tmp_path):
    """O orçamento vale para o turno: histórico grande não dispara compactação."""
    from mini_harness.agent import Agent, build_system_prompt

    class LLM:
        def __init__(self, respostas):
            self.respostas = list(respostas)
            self.calls = []

        def complete(self, messages, tools, max_tokens=8000):
            self.calls.append([dict(m) for m in messages])
            return self.respostas.pop(0)

    (tmp_path / "a.txt").write_text("conteudo", encoding="utf-8")

    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    llm = LLM(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "a.txt"}),
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "ok"},
        ]
    )
    agent = Agent(
        llm,
        caixa,
        build_system_prompt(tmp_path),
        tool_keep_full=4,
        context_budget=5_000,
    )

    # 30 KB de histórico (muito acima do orçamento de 5.000)
    for indice in range(10):
        agent.messages.append({"role": "user", "content": "x" * 1_500})
        agent.messages.append({"role": "assistant", "content": "y" * 1_500})

    agent.run("leia a.txt")

    tools = [m for m in llm.calls[-1] if m.get("role") == "tool"]

    assert tools[-1]["content"] == "conteudo"
    assert len(tools) == 1  # nada foi compactado à toa
