"""Diagnóstico: o que o modelo REALMENTE recebe a cada volta (sem LLM real)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS))

from mini_harness.agent import Agent, build_system_prompt
from mini_harness.shell import Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

ROOT = HARNESS.parent
ALVO = "harness/mini_harness/agent/turn.py"


def chamada(cid, nome, args):
    return {
        "id": cid,
        "type": "function",
        "function": {"name": nome, "arguments": json.dumps(args)},
    }


class LLM:
    """Pede faixas do mesmo arquivo; depois tenta reler as primeiras."""

    def __init__(self):
        self.voltas = []

    def complete(self, messages, tools, max_tokens=8000):
        self.voltas.append([dict(m) for m in messages])
        n = len(self.voltas)
        if n <= 6:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    chamada(f"c{n}", "read_file", {"path": ALVO, "offset": 1 + (n - 1) * 100, "limit": 100})
                ],
            }
        if n == 7:
            # reler a PRIMEIRA faixa, que já deve ter saído do contexto
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [chamada("c7", "read_file", {"path": ALVO, "offset": 1, "limit": 100})],
            }
        return {"role": "assistant", "content": "fim"}


def estado(mensagens):
    vivos, stubs = 0, 0
    for m in mensagens:
        if m.get("role") != "tool":
            continue
        c = str(m.get("content") or "")
        if c.startswith("[resultado antigo"):
            stubs += 1
        else:
            vivos += 1
    return vivos, stubs


workspace = Workspace(ROOT)
shell = Shell(workspace, authorize=lambda c, d: False)
toolbox = ToolBox(workspace, shell, symbol_index=None)
llm = LLM()
agent = Agent(
    llm,
    toolbox,
    build_system_prompt(ROOT),
    tool_keep_full=2,
    max_turns=12,
)
resultado = agent.run("leia o arquivo " + ALVO, prepare_context=False)

print("=== por volta: o que o prompt continha ===")
anterior = 0
for i, mensagens in enumerate(llm.voltas, 1):
    vivos, stubs = estado(mensagens)
    total_chars = sum(len(str(m.get("content") or "")) for m in mensagens)
    print(f"volta {i}: tool vivos={vivos} stubs={stubs} chars={total_chars}")
    novos = [m for m in mensagens[anterior:] if m.get("role") in {"tool", "assistant"}]
    for m in novos:
        if m.get("role") == "tool":
            print("    tool  ->", str(m.get("content"))[:110].replace("\n", " "))
    anterior = len(mensagens)
    if i >= 3:
        break

print()
print("=== resultado da releitura da faixa 1-100 na volta 7 ===")
ultima = llm.voltas[-1]
for m in reversed(ultima):
    if m.get("role") == "tool":
        print(str(m.get("content"))[:300])
        break

print()
print("metrics:", {k: v for k, v in resultado.metrics.items() if v})
print("stopped:", resultado.stopped_reason, "turns:", resultado.turns)
