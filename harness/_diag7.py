"""Diag 7: o bloco ARQUIVO EM ESTUDO sobrevive ao proximo turno?"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS))

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

tmp = Path(tempfile.mkdtemp(prefix="diag7_"))
body = ["def funcao_%d(x):" % i for i in range(400)]
lines = []
for i in range(200):
    lines.append(f"def funcao_{i}(x):")
    lines.append(f"    return x + {i}")
(tmp / "big.py").write_text("\n".join(lines) + "\n", encoding="utf-8")


class LLM:
    def __init__(self):
        self.plano = []
        self.sys_turno = {}

    def complete(self, messages, tools, max_tokens=8000):
        if not self.plano:
            self.plano = [
                {"tool": "read_file", "args": {"path": "big.py", "offset": 1, "limit": 120}},
                {"tool": "read_file", "args": {"path": "big.py", "offset": 121, "limit": 120}},
                None,
                None,
            ]
        acao = self.plano.pop(0)
        self.sys_turno[len(self.sys_turno) + 1] = messages[0]["content"]
        if acao is None:
            return {"role": "assistant", "content": "fim"}
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"c{len(self.sys_turno)}",
                    "type": "function",
                    "function": {"name": acao["tool"], "arguments": json.dumps(acao["args"])},
                }
            ],
        }


ws = Workspace(tmp)
tb = ToolBox(ws, Shell(ws, authorize=lambda c, d: False), symbol_index=ProjectIndex(tmp))
llm = LLM()
agent = Agent(llm, tb, build_system_prompt(tmp), tool_keep_full=4, context_builder=None)

r1 = agent.run("estude big.py")
print("turno 1 file_materialized:", r1.metrics.get("file_materialized"))
print("turno 1 bloco em messages[0]:", "ARQUIVO EM ESTUDO" in llm.sys_turno[1])
print("turno 1 _materialized_files:", list(getattr(agent, "_materialized_files", {})))

r2 = agent.run("e agora?")
sys2 = llm.sys_turno[max(llm.sys_turno)]
print("turno 2 bloco em messages[0]:", "ARQUIVO EM ESTUDO" in sys2)
print("turno 2 messages[0] chars:", len(sys2))
print("turno 2 file_materialized:", r2.metrics.get("file_materialized"))
print("turno 2 _materialized_files:", list(getattr(agent, "_materialized_files", {})))
shutil.rmtree(tmp, ignore_errors=True)
