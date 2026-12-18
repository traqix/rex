import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from mini_harness.astplan import plan_inspection, looks_like_code_inspection
from mini_harness.astrank import _terms, _rank_symbols
from mini_harness.codeindex import ProjectIndex

root = Path(__file__).resolve().parents[1]
idx = ProjectIndex(root)
idx.refresh()

todos = list(idx.symbols())
aninhadas = [s for s in todos if "." in s.qualname]
print("simbolos:", len(todos), "com qualname aninhado:", len(aninhadas))

pedidos = [
    "como funciona o contexto de aninhadas em varios arquivos",
    "onde o drop_evicted e usado",
    "explique a compactacao de resultados de ferramenta e as aninhadas",
    "como o harness monta o plano estrutural por ast",
]

for q in pedidos:
    termos = _terms(q)
    print("\n###", q)
    print("  inspecao:", looks_like_code_inspection(q), "termos:", termos)
    ranked = _rank_symbols(idx, q, termos, limit=8)
    print("  top:", [(s.qualname, s.path.split('/')[-1], s.kind) for s in ranked])
    plano = plan_inspection(idx, q)
    print(
        "  plano matched=%s chars=%d simb=%d ranges=%d arquivos=%s"
        % (plano.matched, len(plano.text), len(plano.symbols), len(plano.ranges), list(plano.files)[:3])
    )
