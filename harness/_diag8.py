"""Diag 8: por que materialize_studied_files nao dispara?"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS))

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.agent import inspection
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

tmp = Path(tempfile.mkdtemp(prefix="diag8_"))
lines = []
for i in range(200):
    lines.append(f"def funcao_{i}(x):")
    lines.append(f"    return x + {i}")
(tmp / "big.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("tamanho big.py:", (tmp / "big.py").stat().st_size)

orig = inspection.materialize_studied_files


def espiao(agent, read_coverage, read_totals, context_coverage, read_versions, metrics, context_totals=None):
    print("  [mate] chamado; read_coverage=", {k: v for k, v in read_coverage.items()})
    print("  [mate] read_totals=", read_totals)
    caminhos, contagem = inspection._turn_reads(agent)
    print("  [mate] caminhos=", caminhos, "contagem=", contagem)
    return orig(agent, read_coverage, read_totals, context_coverage, read_versions, metrics, context_totals)


inspection.materialize_studied_files = espiao
import mini_harness.agent.turn as turm
turm.materialize_studied_files = espiao


class LLM:
    def __init__(self):
        self.plano = [
            {"tool": "read_file", "args": {"path": "big.py", "offset": 1, "limit": 120}},
            {"tool": "read_file", "args": {"path": "big.py", "offset": 121, "limit": 120}},
            None,
        ]

    def complete(self, messages, tools, max_tokens=8000):
        acao = self.plano.pop(0) if self.plano else None
        if acao is None:
            return {"role": "assistant", "content": "fim"}
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c" + str(len(self.plano)),
                    "type": "function",
                    "function": {"name": acao["tool"], "arguments": json.dumps(acao["args"])},
                }
            ],
        }


ws = Workspace(tmp)
tb = ToolBox(ws, Shell(ws, authorize=lambda c, d: False), symbol_index=ProjectIndex(tmp))
agent = Agent(LLM(), tb, build_system_prompt(tmp), tool_keep_full=4, context_builder=None)
r = agent.run("estude big.py")
print("metrics:", {k: v for k, v in r.metrics.items() if v})
shutil.rmtree(tmp, ignore_errors=True)
