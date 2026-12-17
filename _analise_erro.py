"""Análise do erro.txt: quantas leituras de astplan.py repetem faixa já pedida.

Só lê o log (não altera nada). Uso:  python _analise_erro.py
"""

from __future__ import annotations

import pathlib
import re

TXT = pathlib.Path(__file__).with_name("erro.txt").read_text(
    encoding="utf-8", errors="replace"
)
ALVO = "harness/mini_harness/astplan.py:"

print("bloqueios (read_coverage) no log:", len(re.findall(r"read_coverage: lendo", TXT)))

acoes = [
    linha.strip()
    for linha in TXT.splitlines()
    if linha.strip().startswith(("· executando", "· lendo", "· buscando", "· read_coverage"))
]

pedidos: list[tuple[int, int, int, str]] = []

for indice, acao in enumerate(acoes, 1):
    for achado in re.finditer(re.escape(ALVO) + r"(\d+)-(\d+)", acao):
        pedidos.append((
            indice,
            int(achado.group(1)),
            int(achado.group(2)),
            "BLOQ" if "read_coverage" in acao else "ok",
        ))

anteriores: list[tuple[int, int]] = []
subfaixas = 0

for iteracao, inicio, fim, status in pedidos:
    dentro = [
        f"{velho_inicio}-{velho_fim}"
        for velho_inicio, velho_fim in anteriores
        if velho_inicio <= inicio and fim <= velho_fim
    ]
    if dentro:
        subfaixas += 1
    marca = ("SUBFAIXA de " + dentro[0]) if dentro else "faixa nova"
    print(f"{iteracao:4d} | {inicio:3d}-{fim:3d} | {marca:24s} | {status}")
    anteriores.append((inicio, fim))

print()
print("pedidos de astplan.py:", len(pedidos), "| subfaixas de pedido anterior:", subfaixas)
