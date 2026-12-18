"""Diagnóstico 2: cobertura fantasma (clip) e trava de repeticao pos-materialize."""
from __future__ import annotations

import json
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS))

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

ROOT = HARNESS.parent
ALVO = "harness/mini_harness/agent/turn.py"


def chamada(cid, nome, args):
    return {"id": cid, "type": "function",
            "function": {"name": nome, "arguments": json.dumps(args)}}


class LLM:
    def __init__(self):
        self.voltas = []

    def complete(self, messages, tools, max_tokens=8000):
        self.voltas.append([dict(m) for m in messages])
        n = len(self.voltas)
        if n <= 3:
            return {"role": "assistant", "content": "", "tool_calls": [
                chamada(f"c{n}", "read_file",
                        {"path": ALVO, "offset": 1 + (n - 1) * 100, "limit": 100})]}
        if n == 4:
            # tenta reler a faixa 1-100 (ja stubada pelo materialize)
            return {"role": "assistant", "content": "", "tool_calls": [
                chamada("c4", "read_file", {"path": ALVO, "offset": 1, "limit": 100})]}
        return {"role": "assistant", "content": "fim"}


workspace = Workspace(ROOT)
shell = Shell(workspace, authorize=lambda c, d: False)
toolbox = ToolBox(workspace, shell, symbol_index=ProjectIndex(ROOT))
llm = LLM()
agent = Agent(llm, toolbox, build_system_prompt(ROOT),
              context_builder=toolbox.build_context, tool_keep_full=2, max_turns=8)
res = agent.run("estude harness/mini_harness/agent/turn.py por partes", prepare_context=True)

print("metrics:", {k: v for k, v in res.metrics.items() if v})
print("stopped:", res.stopped_reason, "turns:", res.turns)

prompt0 = llm.voltas[-1][0]["content"]
print("\n== messages[0] contem bloco ARQUIVO EM ESTUDO?", "ARQUIVO EM ESTUDO" in prompt0)
print("== tamanho de messages[0] na ultima volta:", len(prompt0))
print("== linhas de turn.py presentes em messages[0]:",
      prompt0.count("\n1: ") > 0, "| amostra 300:", repr(prompt0[prompt0.find("ARQUIVO EM ESTUDO"):][:300]))

print("\n== ultimo resultado de ferramenta (a releitura da volta 4) ==")
for m in reversed(llm.voltas[-1]):
    if m.get("role") == "tool":
        print(str(m.get("content"))[:400])
        break

print("\n== estado das mensagens tool na ultima volta ==")
for m in llm.voltas[-1]:
    if m.get("role") == "tool":
        c = str(m.get("content") or "")
        print(" -", ("STUB" if c.startswith("[resultado antigo") else "VIVO"), c[:90].replace("\n", " "))
