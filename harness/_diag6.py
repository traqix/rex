"""Diag 6: o bloco ARQUIVO EM ESTUDO sobrevive de um turno para o outro?"""
import json, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from mini_harness.agent import Agent, build_system_prompt  # noqa
from mini_harness.codeindex import ProjectIndex  # noqa
from mini_harness.shell import Shell  # noqa
from mini_harness.tools import ToolBox  # noqa
from mini_harness.workspace import Workspace  # noqa

root = pathlib.Path(tempfile.mkdtemp())
(root / "pkg").mkdir()
(root / "pkg" / "big.py").write_text(
    "\n".join(f"def f{i}(a, b):\n    return a + b + {i}\n" for i in range(200)),
    encoding="utf-8",
)


class LLM:
    def __init__(self, scripts):
        self.scripts = list(scripts)

    def complete(self, messages, tools, max_tokens=8000):
        return self.scripts.pop(0)


def read(i, off):
    return {"role": "assistant", "content": "", "tool_calls": [{
        "id": f"c{i}", "type": "function",
        "function": {"name": "read_file",
                     "arguments": json.dumps({"path": "pkg/big.py", "offset": off, "limit": 30})}}]}


fim = {"role": "assistant", "content": "fim", "tool_calls": []}

workspace = Workspace(root)
toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(root))
llm = LLM([read(0, 1), read(1, 40), fim, read(2, 80), read(3, 120), fim])
agent = Agent(llm, toolbox, build_system_prompt(root), max_turns=6,
              context_builder=toolbox.build_context)
agent.messages = [{"role": "system", "content": agent.system_prompt}]

agent.run("explique pkg/big.py")
t1 = "ARQUIVO EM ESTUDO" in agent.messages[0]["content"]
mat1 = sorted(getattr(agent, "_materialized_files", {}))

agent.run("agora explique pkg/big.py de novo")
t2 = "ARQUIVO EM ESTUDO" in agent.messages[0]["content"]
mat2 = sorted(getattr(agent, "_materialized_files", {}))

print("turno1 bloco EM ESTUDO:", t1)
print("turno1 materializados:", mat1)
print("turno2 bloco EM ESTUDO:", t2)
print("turno2 materializados:", mat2)
print("chars messages[0] fim turno2:", len(agent.messages[0]["content"]))
print("total mensagens:", len(agent.messages))
