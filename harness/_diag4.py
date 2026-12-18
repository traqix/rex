"""Diag 4: cobertura fantasma (linhas 'visiveis' que ja sairam do prompt)."""
from __future__ import annotations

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

tmp = Path(tempfile.mkdtemp(prefix="diag4_"))
for name, size in [("a.py", 200), ("b.py", 40), ("c.py", 40), ("d.py", 40), ("e.py", 40)]:
    lines = [f"VAR_{name[0].upper()}_{i} = {i}" for i in range(size)]
    (tmp / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


class LLM:
    """Le a.py, depois 4 arquivos pequenos (forcando compactacao), depois tenta
    reler a faixa ja expulsa do prompt."""

    def __init__(self):
        self.n = 0
        self.vistas = []

    def complete(self, messages, tools, max_tokens=8000):
        self.n += 1
        self.vistas.append(
            [
                (m.get("role"), str(m.get("content") or "")[:60])
                for m in messages
                if m.get("role") == "tool"
            ]
        )
        rotas = {
            1: {"tool": "read_file", "args": {"path": "a.py", "offset": 1, "limit": 60}},
            2: {"tool": "read_file", "args": {"path": "b.py"}},
            3: {"tool": "read_file", "args": {"path": "c.py"}},
            4: {"tool": "read_file", "args": {"path": "d.py"}},
            5: {"tool": "read_file", "args": {"path": "e.py"}},
            # a.py 1-60 foi lido na volta 1; com keep=2 ele ja saiu do prompt
            6: {"tool": "read_file", "args": {"path": "a.py", "offset": 1, "limit": 60}},
        }
        route = rotas.get(self.n)
        if route is None:
            return {"role": "assistant", "content": "fim"}
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"c{self.n}",
                    "type": "function",
                    "function": {
                        "name": route["tool"],
                        "arguments": __import__("json").dumps(route["args"]),
                    },
                }
            ],
        }


ws = Workspace(tmp)
tb = ToolBox(ws, Shell(ws, authorize=lambda c, d: False), symbol_index=ProjectIndex(tmp))
llm = LLM()
agent = Agent(
    llm, tb, build_system_prompt(tmp), tool_keep_full=2, context_builder=None
)
res = agent.run("leia os arquivos")

print("metrics:", {k: v for k, v in res.metrics.items() if v})
print()
for i, vista in enumerate(llm.vistas, 1):
    print(f"volta {i}:")
    for role, content in vista:
        print(f"   [{role}] {content!r}")
print()
print("ultimo tool result da volta 6:")
last = [
    m["content"][:160]
    for m in agent.messages
    if m.get("role") == "tool" and m.get("tool_call_id") == "c6"
]
print(last)
shutil.rmtree(tmp, ignore_errors=True)
