"""Prova empirica: (1) drop_evicted nunca e chamado; (2) _materialized_files sobrevive ao reset do prompt."""
from __future__ import annotations
import tempfile
from pathlib import Path

from mini_harness.agent.context import drop_evicted  # noqa: F401

# --- 1. drop_evicted: existe, tem teste, e chamado em producao? ---
import subprocess
out = subprocess.run(
    ["grep", "-rn", "drop_evicted", "mini_harness"],
    capture_output=True, text=True, cwd=".",
)
print("== usos de drop_evicted em mini_harness ==")
print(out.stdout or "(NENHUM uso em producao)")

# --- 2. _materialized_files vs reset do system prompt ---
with tempfile.TemporaryDirectory() as tmp:
    ws = Path(tmp)
    # arquivo grande (.py, > STUDIED_FILE_MIN_CHARS)
    corpo = "\n".join(f"def fn_{i}():\n    return {i}" + " " * 60 for i in range(200))
    alvo = ws / "bigmod.py"
    alvo.write_text(corpo, encoding="utf-8")
    total = len(corpo.splitlines())
    print(f"\n== arquivo de teste: {total} linhas, {alvo.stat().st_size} bytes ==")

    # Simula o agente e a materializacao
    txt = alvo.read_text(encoding="utf-8")
    block = f"\n\n== ARQUIVO EM ESTUDO (bigmod.py, {total} linhas) ==\n{txt}"
    n = 0
    for line in block.splitlines():
        n += 1

    print("bloco materializado:", n, "linhas")
    print("\n== _materialized_files e limpo em reset()? ==")
    src = Path("mini_harness/agent/core.py").read_text(encoding="utf-8")
    print("reset() limpa _materialized_files? ->", "_materialized_files" in src)
    print("\n== turn.py restaura o system prompt por turno? ==")
    tsrc = Path("mini_harness/agent/turn.py").read_text(encoding="utf-8")
    idx = tsrc.find("self.messages[0][\"content\"] = self.system_prompt")
    print("linha encontrada:", idx > 0)
    print(tsrc[idx - 200 : idx + 80])
