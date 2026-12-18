"""Diag 3: retencao entre turnos e alcance multi-arquivo do plano AST."""
from __future__ import annotations

import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS))

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.astplan import plan_inspection
from mini_harness.codeindex import ProjectIndex
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

ROOT = HARNESS.parent

idx = ProjectIndex(ROOT)
idx.refresh()

for q in [
    "como funciona o contexto de aninhadas em varios arquivos",
    "explique a compactacao de resultados de ferramenta e as aninhadas",
    "onde o drop_evicted e usado",
]:
    p = plan_inspection(idx, q, max_chars=6000)
    print(f"\n### pedido: {q}")
    print("  matched=", bool(p.matched), "chars=", p.chars,
          "simbolos=", len(p.symbols), "ranges=", len(p.ranges),
          "arquivos=", sorted({r[0] for r in p.ranges}))


class LLM:
    def __init__(self):
        self.prompts = []

    def complete(self, messages, tools, max_tokens=8000):
        self.prompts.append(messages[0]["content"])
        return {"role": "assistant", "content": "ok"}


ws = Workspace(ROOT)
tb = ToolBox(ws, Shell(ws, authorize=lambda c, d: False), symbol_index=ProjectIndex(ROOT))
llm = LLM()
ag = Agent(llm, tb, build_system_prompt(ROOT), context_builder=tb.build_context)
ag.run("explique a compactacao de resultados de ferramenta em harness/mini_harness/agent/context.py")
ag.run("agora explique o drop_evicted")
print("\n### turno 1 prompt chars:", len(llm.prompts[0]))
print("### turno 2 prompt chars:", len(llm.prompts[1]))
print("### turno2 ainda tem o codigo do turno 1?", "def _compact" in llm.prompts[1])
print("### turno2 ainda tem o bloco ARQUIVO CITADO?", "ARQUIVO(S) CITADO(S)" in llm.prompts[1])
